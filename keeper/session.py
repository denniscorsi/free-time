"""One session: from waking to sleeping.

The loop sends the wake message, lets the model act through its tools, charges
each API call to the energy ledger, and stops when the resident sleeps, stops
on its own, runs out of energy, or the run ends.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .clock import Clock
from .config import Config
from .ledger import Ledger
from .lifespan import Lifespan
from .logs import NOT_KEPT, RunLog, dump_blocks, render_blocks
from .mail import Mail
from .past import Past, Tally
from .model import ModelBadRequest, ModelFatal, ModelSpendLimit, ModelTransient, cost_of
from .sandbox import Sandbox
from .tools import BadWakeTime, parse_wake, run_client_tool

TRANSIENT_WAIT_S = 120
MAX_TRANSIENT_FAILURES = 8
MAX_PAUSES_IN_A_ROW = 10


@dataclass
class Body:
    """Everything a session needs."""

    cfg: Config
    clock: Clock
    ledger: Ledger
    lifespan: Lifespan | None  # None in rehearsal
    model: Any
    sandbox: Sandbox
    log: RunLog
    system: str
    tools: list[dict]
    tz: ZoneInfo
    past: Past | None = None  # None in rehearsal
    mail: Mail | None = None  # None unless two residents are linked


@dataclass
class SessionEnd:
    how: str  # sleep | stopped | exhausted | refusal | cut_off | api_error | lifespan | cap | spend_limit
    wake: datetime | None  # None means the run is over
    note: str = ""  # shown at the next wake-up, for endings the resident did not choose
    cost: float = 0.0
    calls: int = 0
    did: str = "no actions"  # what it did, in a line, for its own record

    @property
    def run_over(self) -> bool:
        return self.wake is None


def wake_message(body: Body, now: datetime, notes: list[str]) -> str:
    local = now.astimezone(body.tz)
    lines = [f"{local:%A, %B} {local.day}, {local:%Y}, {local:%H:%M}", body.ledger.readout(now, body.tz)]
    lines.extend(n for n in notes if n)
    return "\n".join(lines)


def run_session(body: Body, number: int, wake_text: str, recap: str = "") -> SessionEnd:
    """`recap` is the list of earlier sessions. It is sent with the wake message but not copied into the record."""
    cfg, clock, ledger, log, past = body.cfg, body.clock, body.ledger, body.log, body.past
    first = f"{wake_text}\n\n{recap}" if recap else wake_text
    messages: list[dict] = [{"role": "user", "content": first}]
    tally = Tally()
    cost = 0.0
    calls = 0
    transient = 0
    pauses = 0

    start = clock.now()
    log.event(number, start, "wake", message=first)
    log.md(number, f"# Session {number}\n\n**Woke** {start.astimezone(body.tz):%a %b %d, %H:%M}\n\n{_quote(first)}")
    if past:
        shown = _quote(wake_text) + ("\n\n(The list of your earlier sessions was shown here.)" if recap else "")
        past.write(number, f"# Session {number}\n\nWoke {start.astimezone(body.tz):%a %b %d, %H:%M}. You were shown:\n\n{shown}")

    def end(how: str, wake: datetime | None, note: str = "") -> SessionEnd:
        now = clock.now()
        log.event(number, now, "end", how=how, wake=wake.isoformat() if wake else None, cost=round(cost, 6), calls=calls)
        wake_txt = f"wakes {wake.astimezone(body.tz):%a %b %d, %H:%M}" if wake else "the run is over"
        log.md(number, f"---\n\n**Session ended** ({how}) at {now.astimezone(body.tz):%H:%M}; {wake_txt}. "
                       f"Cost ${cost:.2f} over {calls} calls.")
        if past:
            past.write(number, f"---\n\nThis session ended at {now.astimezone(body.tz):%H:%M}. It used ${cost:.2f} of energy.")
        return SessionEnd(how=how, wake=wake, note=note, cost=cost, calls=calls, did=tally.summary())

    while True:
        now = clock.now()
        if body.lifespan is not None and body.lifespan.over(now):
            return end("lifespan", None)
        if ledger.total >= cfg.total_cap_usd:
            return end("cap", None)
        if not ledger.can_act(now):
            return end("exhausted", ledger.next_renewal(now), "You ran out of energy and fell asleep.")

        try:
            resp = body.model.create(body.system, body.tools, messages)
        except ModelSpendLimit as exc:
            log.keeper(clock.now(), f"API spend limit reached: {exc}")
            return end("spend_limit", None)
        except ModelFatal:
            raise
        except ModelBadRequest as exc:
            log.keeper(clock.now(), f"session {number}: request rejected: {exc}")
            log.event(number, clock.now(), "api_error", error=str(exc))
            return end("api_error", clock.now() + timedelta(minutes=10),
                       "Your last session was cut short by a technical fault.")
        except ModelTransient as exc:
            transient += 1
            log.keeper(clock.now(), f"session {number}: API trouble ({transient}): {exc}")
            if transient > MAX_TRANSIENT_FAILURES:
                return end("api_error", clock.now() + timedelta(minutes=30),
                           "Your last session was cut short by a technical fault.")
            clock.sleep(TRANSIENT_WAIT_S)
            continue
        transient = 0

        now = clock.now()
        usd, usage = cost_of(resp.usage, cfg.prices)
        ledger.record(now, usd)
        cost += usd
        calls += 1
        blocks = dump_blocks(resp.content)
        stop = resp.stop_reason
        log.event(number, now, "response", stop_reason=stop, usage=usage, content=blocks,
                  energy_left_today=round(ledger.left_today(now), 4))
        rendered = render_blocks(blocks)
        if rendered:
            log.md(number, rendered)
        tally.see(blocks)
        if past:
            past.write(number, render_blocks(blocks, NOT_KEPT))

        if stop == "refusal":
            details = getattr(resp, "stop_details", None)
            category = getattr(details, "category", None)
            log.event(number, now, "refusal", category=category, explanation=getattr(details, "explanation", None))
            log.md(number, f"*The API's safety filter stopped this session (category: {category}).*")
            if past:
                past.write(number, "*An automatic safety filter on the model stopped this session here.*")
            return end("refusal", now + timedelta(minutes=30),
                       "Your last session was stopped by an automatic safety filter on the model.")

        messages.append({"role": "assistant", "content": resp.content})

        if stop == "pause_turn":
            # A long run of web searches/fetches paused server-side. Send it straight back to continue.
            pauses += 1
            if pauses > MAX_PAUSES_IN_A_ROW:
                return end("cut_off", now + timedelta(minutes=10),
                           "Your last session was cut short by a technical fault.")
            continue
        pauses = 0

        if stop == "tool_use":
            results: list[dict] = []
            sleep_until: datetime | None = None
            for block in resp.content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                tool_input = block.input if isinstance(block.input, dict) else {}
                if block.name == "sleep":
                    try:
                        sleep_until = parse_wake(tool_input, clock.now(), body.tz, ledger.next_renewal(clock.now()))
                        results.append(_result(block.id, "Sleeping.", False))
                    except BadWakeTime as exc:
                        results.append(_result(block.id, str(exc), True))
                    continue
                outcome = run_client_tool(block.name, tool_input, body.sandbox, cfg)
                after = clock.now()
                text = outcome.text
                log.event(number, after, "tool_result", tool=block.name, tool_use_id=block.id,
                          is_error=outcome.is_error, output=text)
                log.md(number, f"Result of {block.name}:\n\n{_fence(_short(text, 2500))}")
                if past:
                    past.write(number, f"Result of {block.name}:\n\n{_fence(_short(text, 2500, NOT_KEPT))}")
                if cfg.energy_footer:
                    text = f"{text.rstrip(chr(10))}\n{ledger.footer(after)}"
                results.append(_result(block.id, text, outcome.is_error))
            if sleep_until is not None:
                return end("sleep", sleep_until)
            if results and body.mail is not None:
                # Like a phone: a note from the other resident is delivered while this one is awake.
                arrived = body.mail.collect(clock.now())
                if arrived:
                    line = Mail.announce(arrived)
                    log.event(number, clock.now(), "mail", delivered=arrived)
                    log.md(number, f"*{line}*")
                    if past:
                        past.write(number, f"*{line}*")
                    results[-1]["content"] = f"{results[-1]['content']}\n{line}"
            if results:
                # Only tool_result blocks may follow a tool_use turn; extra text here returns a 400.
                messages.append({"role": "user", "content": results})
            continue

        if stop in ("max_tokens", "model_context_window_exceeded"):
            return end("cut_off", now + timedelta(minutes=10),
                       "Your last session was cut off because one reply ran past the length limit.")

        # end_turn, stop_sequence, or anything new: the resident stopped without choosing a wake time.
        return end("stopped", ledger.next_renewal(now))


def _result(tool_use_id: str, text: str, is_error: bool) -> dict:
    block: dict = {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}
    if is_error:
        block["is_error"] = True
    return block


def _short(text: str, limit: int, more: str = "in the .jsonl log") -> str:
    return text if len(text) <= limit else f"{text[:limit]}\n[... {len(text) - limit} more characters {more}]"


def _fence(text: str) -> str:
    fence = "````" if "```" in text else "```"
    return f"{fence}\n{text}\n{fence}"


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.splitlines())

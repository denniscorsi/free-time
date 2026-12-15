"""Talking to the Claude API, and pricing what each call cost.

Request shape follows the Claude Fable 5.2 docs as of 2026-12-15:
  * adaptive thinking is always on; we only ask for summaries so the logs are readable
  * no temperature / top_p / top_k and no forced tool choice (both return 400 on this model)
  * streaming, because the SDK requires it for large max_tokens
  * automatic prompt caching via the top-level cache_control field
"""

from __future__ import annotations

import importlib
from typing import Any

from .config import Config, Prices


class ModelError(Exception):
    """Base class. The session loop only ever sees these, never SDK exceptions."""


class ModelFatal(ModelError):
    """Bad API key or no permission. The keeper should stop and wait for a person."""


class ModelSpendLimit(ModelError):
    """The account's own spend limit was reached. The run is over."""


class ModelBadRequest(ModelError):
    """The API rejected this request. Retrying the same request will not help."""


class ModelTransient(ModelError):
    """Network trouble, overload or rate limit that outlasted the SDK's own retries."""


def cost_of(usage: Any, prices: Prices) -> tuple[float, dict]:
    """Dollar cost of one API response, from its usage block."""

    def num(obj: Any, name: str) -> int:
        return int(getattr(obj, name, 0) or 0) if obj is not None else 0

    inp = num(usage, "input_tokens")
    out = num(usage, "output_tokens")
    read = num(usage, "cache_read_input_tokens")
    created = num(usage, "cache_creation_input_tokens")
    detail = getattr(usage, "cache_creation", None)
    # The total is authoritative: while streaming, the 5m/1h breakdown arrives once at the start,
    # but the total can still grow (for example after a web search adds content mid-request).
    w1h = num(detail, "ephemeral_1h_input_tokens")
    w5m = max(created - w1h, num(detail, "ephemeral_5m_input_tokens"), 0)
    searches = num(getattr(usage, "server_tool_use", None), "web_search_requests")
    fetches = num(getattr(usage, "server_tool_use", None), "web_fetch_requests")

    usd = (
        inp * prices.input
        + out * prices.output
        + w5m * prices.cache_write_5m
        + w1h * prices.cache_write_1h
        + read * prices.cache_read
    ) / 1_000_000 + searches * prices.web_search_each

    return usd, {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_input_tokens": read,
        "cache_write_5m_tokens": w5m,
        "cache_write_1h_tokens": w1h,
        "web_searches": searches,
        "web_fetches": fetches,
        "usd": round(usd, 6),
    }


def _network_error_types() -> tuple[type[BaseException], ...]:
    """Raw transport errors that can escape the SDK mid-stream. The SDK's HTTP library
    has been `httpx` and, in newer releases, `httpx2`, so look for whichever is installed."""
    kinds: tuple[type[BaseException], ...] = (OSError,)
    for name in ("httpx2", "httpx"):
        try:
            kinds += (importlib.import_module(name).HTTPError,)
        except ImportError:
            pass
    return kinds


class AnthropicModel:
    def __init__(self, cfg: Config, client: Any | None = None):
        import anthropic  # imported here so tests of other modules don't need the SDK

        self._anthropic = anthropic
        self._network_errors = _network_error_types()
        self.cfg = cfg
        # ANTHROPIC_API_KEY is read from the environment by the SDK.
        self.client = client or anthropic.Anthropic(max_retries=4, timeout=1800.0)

    def create(self, system: str, tools: list[dict], messages: list[dict]) -> Any:
        a = self._anthropic
        kwargs: dict[str, Any] = dict(
            model=self.cfg.model,
            max_tokens=self.cfg.max_tokens,
            system=system,
            tools=tools,
            messages=messages,
            thinking={"type": "adaptive", "display": self.cfg.thinking_display},
            cache_control={"type": "ephemeral"},
        )
        if self.cfg.effort:
            kwargs["output_config"] = {"effort": self.cfg.effort}
        try:
            with self.client.messages.stream(**kwargs) as stream:
                return stream.get_final_message()
        except (a.AuthenticationError, a.PermissionDeniedError) as exc:
            raise ModelFatal(str(exc)) from exc
        except a.RateLimitError as exc:
            if "enforced_spend_limit_reached" in str(getattr(exc, "body", "")) or "usage limits" in str(exc):
                raise ModelSpendLimit(str(exc)) from exc
            raise ModelTransient(str(exc)) from exc
        except a.BadRequestError as exc:
            if "usage limits" in str(exc):
                raise ModelSpendLimit(str(exc)) from exc
            raise ModelBadRequest(str(exc)) from exc
        except a.APIError as exc:
            # Connection errors, timeouts, 5xx, overloads, and errors that arrive mid-stream.
            raise ModelTransient(str(exc)) from exc
        except self._network_errors as exc:
            raise ModelTransient(f"network: {exc}") from exc

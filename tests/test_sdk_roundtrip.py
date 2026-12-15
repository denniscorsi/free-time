"""Drive the real Anthropic SDK against a fake HTTP server.

This checks the exact JSON the keeper sends (model, thinking, caching, tools) and that
a thinking block and tool results are sent back in the shape the API requires. It cannot
check the live API's own validation; `python -m keeper rehearse` does that with a real key.
"""

import json

import anthropic
import pytest

try:  # the SDK's HTTP library: httpx2 in current releases, httpx in older ones
    import httpx2 as httpx
except ImportError:  # pragma: no cover
    import httpx

from conftest import BIRTH, TZ
from keeper.clock import FakeClock
from keeper.config import Config
from keeper.ledger import Ledger
from keeper.logs import RunLog
from keeper.model import AnthropicModel, ModelBadRequest, ModelFatal, ModelSpendLimit, ModelTransient, cost_of
from keeper.sandbox import LocalSandbox
from keeper.session import Body, run_session
from keeper.tools import tool_definitions


def sse(events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def stream_for(blocks, stop_reason, usage_in, out_tokens):
    events = [{
        "type": "message_start",
        "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-fable-5-2",
                    "content": [], "stop_reason": None, "stop_sequence": None,
                    "usage": {**usage_in, "output_tokens": 1}},
    }]
    for i, block in enumerate(blocks):
        if block["type"] == "thinking":
            events += [
                {"type": "content_block_start", "index": i, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
                {"type": "content_block_delta", "index": i, "delta": {"type": "thinking_delta", "thinking": block["thinking"]}},
                {"type": "content_block_delta", "index": i, "delta": {"type": "signature_delta", "signature": block["signature"]}},
            ]
        elif block["type"] == "text":
            events += [
                {"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": block["text"]}},
            ]
        elif block["type"] == "tool_use":
            events += [
                {"type": "content_block_start", "index": i,
                 "content_block": {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}},
                {"type": "content_block_delta", "index": i,
                 "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}},
            ]
        events.append({"type": "content_block_stop", "index": i})
    events += [
        {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
         "usage": {"output_tokens": out_tokens}},
        {"type": "message_stop"},
    ]
    return sse(events)


def client_with(handler):
    return anthropic.Anthropic(api_key="test-key", max_retries=0,
                               http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_requests_and_round_trip(tmp_path):
    seen = []
    replies = [
        stream_for(
            [{"type": "thinking", "thinking": "I should look around first.", "signature": "SIG-ABC"},
             {"type": "tool_use", "id": "toolu_1", "name": "shell", "input": {"command": "echo hi"}}],
            "tool_use",
            {"input_tokens": 900, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}, 120),
        stream_for(
            [{"type": "text", "text": "That is enough for now."},
             {"type": "tool_use", "id": "toolu_2", "name": "sleep", "input": {"wake_in_minutes": 45}}],
            "tool_use",
            {"input_tokens": 60, "cache_creation_input_tokens": 300, "cache_read_input_tokens": 900,
             "cache_creation": {"ephemeral_5m_input_tokens": 300, "ephemeral_1h_input_tokens": 0}}, 80),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request, json.loads(request.content)))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=replies.pop(0))

    cfg = Config(sandbox="local", base_dir=str(tmp_path / "srv"))
    clock = FakeClock(BIRTH)
    ledger = Ledger(cfg.state_dir / "ledger.json", BIRTH, cfg.daily_energy_usd, cfg.borrow_limit_usd)
    body = Body(cfg=cfg, clock=clock, ledger=ledger, lifespan=None, model=AnthropicModel(cfg, client_with(handler)),
                sandbox=LocalSandbox(cfg.home_dir), log=RunLog(cfg.log_dir, TZ),
                system="BIRTH MESSAGE", tools=tool_definitions(cfg), tz=TZ)
    end = run_session(body, 1, "WAKE")
    assert end.how == "sleep" and end.calls == 2

    request, first = seen[0]
    assert request.url.path == "/v1/messages" and request.headers["authorization"] == "Bearer test-key"
    assert first["model"] == "claude-fable-5-2"
    assert first["stream"] is True
    assert first["max_tokens"] == 32000
    assert first["system"] == "BIRTH MESSAGE"
    assert first["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert first["cache_control"] == {"type": "ephemeral"}
    assert first["messages"] == [{"role": "user", "content": "WAKE"}]
    assert [t.get("name") for t in first["tools"]] == ["shell", "read_file", "write_file", "sleep", "web_search", "web_fetch"]
    # Things this model rejects with a 400 must never be sent.
    for forbidden in ("temperature", "top_p", "top_k", "tool_choice"):
        assert forbidden not in first
    assert "output_config" not in first  # effort left at the model's default

    _, second = seen[1]
    assert second["system"] == first["system"] and second["tools"] == first["tools"]  # prefix never changes mid-session
    assistant = second["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "thinking", "thinking": "I should look around first.", "signature": "SIG-ABC"}
    assert assistant["content"][1]["type"] == "tool_use" and assistant["content"][1]["input"] == {"command": "echo hi"}
    results = second["messages"][2]
    assert results["role"] == "user" and [b["type"] for b in results["content"]] == ["tool_result"]
    assert results["content"][0]["tool_use_id"] == "toolu_1"
    assert results["content"][0]["content"].startswith("hi\n[energy: $")

    # Cost: call 1 = 900 in + 120 out; call 2 = 60 in + 300 cache write + 900 cache read + 80 out.
    expected = (900 * 8 + 120 * 40) / 1e6 + (60 * 8 + 300 * 10 + 900 * 0.20 + 80 * 40) / 1e6
    assert ledger.total == pytest.approx(expected)


def test_effort_is_sent_only_when_set(tmp_path):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=stream_for([{"type": "text", "text": "ok"}], "end_turn", {"input_tokens": 5}, 2))

    cfg = Config(effort="low")
    AnthropicModel(cfg, client_with(handler)).create("s", [], [{"role": "user", "content": "hi"}])
    assert seen[0]["output_config"] == {"effort": "low"}


@pytest.mark.parametrize(
    "status, body, expected",
    [
        (401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}, ModelFatal),
        (403, {"type": "error", "error": {"type": "permission_error", "message": "no access to model"}}, ModelFatal),
        (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "tools.5: bad field"}}, ModelBadRequest),
        (400, {"type": "error", "error": {"type": "invalid_request_error",
               "message": "You have reached your specified API usage limits. You will regain access on 2027-01-01."}}, ModelSpendLimit),
        (429, {"type": "error", "error": {"type": "rate_limit_error", "message": "You have reached your API usage limits",
               "details": {"error_code": "enforced_spend_limit_reached"}}}, ModelSpendLimit),
        (429, {"type": "error", "error": {"type": "rate_limit_error", "message": "rate limited"}}, ModelTransient),
        (529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}, ModelTransient),
        (500, {"type": "error", "error": {"type": "api_error", "message": "boom"}}, ModelTransient),
    ],
)
def test_api_errors_are_sorted_into_the_right_kind(status, body, expected):
    model = AnthropicModel(Config(), client_with(lambda request: httpx.Response(status, json=body)))
    with pytest.raises(expected):
        model.create("s", [], [{"role": "user", "content": "hi"}])


def test_network_failure_is_transient():
    def handler(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(ModelTransient):
        AnthropicModel(Config(), client_with(handler)).create("s", [], [{"role": "user", "content": "hi"}])


def test_cost_of_counts_every_kind_of_token():
    usage = anthropic.types.Usage.model_validate({
        "input_tokens": 1000, "output_tokens": 2000, "cache_read_input_tokens": 50_000,
        "cache_creation_input_tokens": 4000,
        "cache_creation": {"ephemeral_5m_input_tokens": 3000, "ephemeral_1h_input_tokens": 1000},
        "server_tool_use": {"web_search_requests": 3, "web_fetch_requests": 2},
    })
    usd, detail = cost_of(usage, Config().prices)
    assert usd == pytest.approx((1000 * 8 + 2000 * 40 + 50_000 * 0.20 + 3000 * 10 + 1000 * 16) / 1e6 + 0.03)
    assert detail["web_searches"] == 3 and detail["web_fetches"] == 2

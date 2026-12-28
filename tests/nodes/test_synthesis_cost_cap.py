"""The synthesis node is the only place TitleTrace spends money.

On a public URL that matters more than it does locally: anyone can hold the
button down. These tests pin the two halves of the guard, refusing before the
call and recording what the call actually cost, and the degradation path when
it refuses.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from titletrace.nodes import synthesize_report as node


@pytest.fixture(autouse=True)
def fresh_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(node, "_LEDGER_PATH", tmp_path / "spend.json")
    monkeypatch.setattr(node, "_CAP", node._build_cap(monthly_budget=1.00))
    monkeypatch.setattr(node, "_CLIENT", None)
    yield


def _state(**over):
    base = {
        "raw_address": "812 Morris Rd, Wayne, PA 19087", "parcel_id": None,
        "state": "PA", "city": "Wayne", "parcel": None, "ownership_history": [],
        "liens": [], "encumbrances": [], "zoning": None, "tax_status": None,
        "flood_zone": None, "lienholder_details": [], "tax_claim_detail": None,
        "report": None, "error": None,
    }
    base.update(over)
    return base


@pytest.mark.asyncio
async def test_an_exhausted_budget_refuses_before_the_api_call(monkeypatch):
    """The point of a pre-flight check. evaluate() records after the fact, by
    which time the money is gone, so a public endpoint has to ask first."""
    called = False

    async def must_not_run(*a, **kw):
        nonlocal called
        called = True
        raise AssertionError("the model was called after the budget was spent")

    node._CAP.record(1.00)  # month's budget consumed
    monkeypatch.setattr(node, "_call_model", must_not_run)

    out = await node.synthesize_report(_state())

    assert called is False
    assert out.get("error")
    assert "budget" in out["error"].lower()


@pytest.mark.asyncio
async def test_the_reserved_cost_is_the_estimate_not_the_measured_usage(monkeypatch):
    """This asserted the measured usage until the reservation landed.

    Recording what the call actually used means recording it after the call,
    and the await in between is the window every concurrent request passes
    through on the same unspent budget. Reserving first closes that, and the
    ledger is append-only so the over-reservation cannot be corrected back
    down. The estimate assumes the full max_tokens, so the budget drains ahead
    of real spend, which is the direction worth being wrong in."""
    class Usage:
        input_tokens = 2_000
        output_tokens = 500

    class Block:
        type = "tool_use"
        input = {"lien_count": 2, "confidence": "partial"}

    class Resp:
        content = [Block()]
        usage = Usage()

    async def fake_call(prompt):
        return Resp()

    monkeypatch.setattr(node, "_call_model", fake_call)
    before = node._CAP.monthly_spend

    await node.synthesize_report(_state())

    spent = node._CAP.monthly_spend - before
    measured = (2_000 / 1e6) * 3.00 + (500 / 1e6) * 15.00
    assert spent == pytest.approx(node._estimate(node._build_prompt(_state())), abs=1e-9)
    assert spent > measured, "the reservation must not undercount what the call could cost"


@pytest.mark.asyncio
async def test_a_refusal_is_not_a_crash(monkeypatch):
    """Everything before synthesis succeeded. Losing the narrative must not
    throw away the traced data that cost five lookups to gather."""
    async def must_not_run(*a, **kw):
        raise AssertionError("called despite an exhausted budget")

    node._CAP.record(1.00)
    monkeypatch.setattr(node, "_call_model", must_not_run)

    out = await node.synthesize_report(_state(liens=[], encumbrances=[]))

    assert isinstance(out, dict)
    assert out.get("report") is None


@pytest.mark.asyncio
async def test_the_cap_is_shared_across_requests(monkeypatch):
    """Per-request caps would cap nothing: every visitor gets a fresh budget
    and the monthly total is unbounded."""
    class Usage:
        input_tokens = 1_000
        output_tokens = 100

    class Block:
        type = "tool_use"
        input = {}

    class Resp:
        content = [Block()]
        usage = Usage()

    monkeypatch.setattr(node, "_call_model", lambda prompt: _coro(Resp()))

    await node.synthesize_report(_state())
    after_one = node._CAP.monthly_spend
    await node.synthesize_report(_state())

    assert node._CAP.monthly_spend > after_one


async def _coro(value):
    return value


@pytest.mark.asyncio
async def test_a_failed_trace_never_reaches_the_model(monkeypatch):
    called = []

    async def must_not_run(prompt):
        called.append(prompt)

    monkeypatch.setattr(node, "_call_model", must_not_run)

    result = await node.synthesize_report(
        {"raw_address": "nonsense", "error": "Could not parse PA or NJ address"}
    )

    # Every node downstream of parse_address runs regardless, so this is the
    # guard that stops a dollar being spent writing a report about an address
    # the regex already rejected.
    assert result == {}
    assert called == []


@pytest.mark.asyncio
async def test_a_response_with_no_tool_block_degrades_instead_of_raising(monkeypatch):
    class _TextOnly:
        content = [type("B", (), {"type": "text", "text": "I am not sure."})()]

    async def text_only(prompt):
        return _TextOnly()

    monkeypatch.setattr(node, "_call_model", text_only)

    result = await node.synthesize_report(_state())

    # tool_use_blocks[0] on an empty list is an IndexError, which would surface
    # as a 500 rather than a page saying to retry. The spend is already
    # reserved either way, so the caller at least learns why.
    assert "Model did not return a structured report" in result["error"]


def _restored_spend(monkeypatch, tmp_path, payload) -> float:
    """monthly_spend after _restore_spend, which is the only thing it moves.

    Probed with 0.01 because the per-call absolute ceiling is $0.25: a larger
    amount is refused for a reason that has nothing to do with the ledger.
    """
    import json

    ledger = tmp_path / "spend.json"
    ledger.write_text(json.dumps(payload))
    monkeypatch.setattr(node, "_LEDGER_PATH", ledger)
    cap = node._build_cap(monthly_budget=1.00)
    node._restore_spend(cap)
    return cap.check(0.01).monthly_spend


def _this_month() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m")


def test_this_months_spend_is_carried_across_a_restart(monkeypatch, tmp_path):
    # The control. Without it, the two zeros below could mean "the probe cannot
    # see a restore" rather than "nothing was restored".
    spend = _restored_spend(
        monkeypatch, tmp_path, {"month": _this_month(), "spend": 0.42}
    )

    assert spend == pytest.approx(0.42)


def test_a_ledger_from_last_month_does_not_carry_forward(monkeypatch, tmp_path):
    spend = _restored_spend(monkeypatch, tmp_path, {"month": "1999-01", "spend": 0.99})

    # The budget is monthly. Replaying a spent month into a new one would
    # refuse the first request of every month following a busy one.
    assert spend == 0.0


def test_a_ledger_recording_nothing_spent_records_nothing(monkeypatch, tmp_path):
    spend = _restored_spend(monkeypatch, tmp_path, {"month": _this_month(), "spend": 0})

    # Zero would be replayed as one entry if the guard went, and the rolling
    # median window would carry a 0.0 sample for a call that never happened.
    #
    # Note: `if amount > 0` survives deletion here on purpose. Recording 0.0
    # adds nothing to the monthly total, and the median needs min_samples=5
    # before it reports anything, so a single phantom sample is invisible to
    # any assertion a one-entry ledger can make. Kept as a stated intent.
    assert spend == 0.0


def test_the_anthropic_client_is_built_once(monkeypatch):
    built = []

    class _FakeAsyncAnthropic:
        def __init__(self, api_key):
            built.append(api_key)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(node.anthropic, "AsyncAnthropic", _FakeAsyncAnthropic)
    monkeypatch.setattr(node, "_CLIENT", None)

    first = node._get_client()
    second = node._get_client()

    # One client per process. A second would open its own connection pool for
    # every request, and the key is read here and nowhere else.
    assert first is second
    assert built == ["test-key"]


def test_a_missing_anthropic_key_fails_at_construction(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(node, "_CLIENT", None)

    # os.environ[...] rather than .get: an unset key is a KeyError here instead
    # of a 401 from Anthropic after the budget has already been reserved.
    with pytest.raises(KeyError):
        node._get_client()


def test_the_spend_ledger_is_written_atomically(monkeypatch, tmp_path):
    import json

    ledger = tmp_path / "nested" / "spend.json"
    monkeypatch.setattr(node, "_LEDGER_PATH", ledger)
    cap = node._build_cap(monthly_budget=1.00)
    cap.record(0.10)

    node._persist_spend(cap)

    # Written to a .tmp and renamed, so a crash mid-write cannot leave a
    # truncated file that _restore_spend would read as nothing spent.
    assert json.loads(ledger.read_text())["spend"] == pytest.approx(0.10)
    assert not list(ledger.parent.glob("*.tmp"))


def test_an_unwritable_ledger_is_logged_and_not_raised(monkeypatch, tmp_path, caplog):
    import logging

    # A path whose parent is a file, so mkdir raises. The alternative is a
    # report that fails after the model has already been paid for.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    monkeypatch.setattr(node, "_LEDGER_PATH", blocker / "spend.json")
    cap = node._build_cap(monthly_budget=1.00)

    with caplog.at_level(logging.WARNING, logger="titletrace.nodes.synthesize_report"):
        node._persist_spend(cap)

    assert any("spend_ledger_write_failed" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_call_model_forces_the_report_tool(monkeypatch):
    sent = {}

    class _Messages:
        async def create(self, **kwargs):
            sent.update(kwargs)
            return "response"

    class _FakeClient:
        messages = _Messages()

    monkeypatch.setattr(node, "_get_client", lambda: _FakeClient())
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-test")

    assert await node._call_model("prompt text") == "response"

    # tool_choice forced, because the node reads tool_use_blocks[0] and a
    # prose-only reply degrades to "retry the request" after paying for it.
    assert sent["tool_choice"] == {"type": "tool", "name": "submit_report"}
    assert sent["tools"] == [node._REPORT_TOOL]
    assert sent["model"] == "claude-test"
    assert sent["max_tokens"] == node._MAX_OUTPUT_TOKENS


@pytest.mark.asyncio
async def test_a_blank_model_setting_means_the_default(monkeypatch):
    """Compose passes on a setting nobody filled in as an empty string."""
    asked = []

    async def create(**kwargs):
        asked.append(kwargs["model"])

    monkeypatch.setattr(node, "_get_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    await node._call_model("prompt text")
    monkeypatch.setenv("ANTHROPIC_MODEL", "")
    await node._call_model("prompt text")

    assert asked[0]
    assert asked[1] == asked[0]


@pytest.mark.asyncio
async def test_a_refusal_for_one_costly_report_does_not_blame_the_month(monkeypatch):
    monkeypatch.setenv("TITLETRACE_CALL_CEILING_USD", "0.0001")
    monkeypatch.setattr(node, "_CAP", node._build_cap(monthly_budget=1.00))

    out = await node.synthesize_report(_state())

    assert "limit for a single report" in out["error"]
    assert "month" not in out["error"]


@pytest.mark.asyncio
async def test_a_refusal_for_an_unusual_cost_does_not_blame_the_month():
    for _ in range(5):
        node._CAP.record(0.0001)

    out = await node.synthesize_report(_state())

    assert "recent ones" in out["error"]
    assert "month" not in out["error"]

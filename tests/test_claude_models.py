"""Offline tests for orchestration/claude_models.py (issue #506). No API key, no FreeCAD.

    python tests/test_claude_models.py
"""
import os
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from orchestration import claude_models as cm  # noqa: E402


def _blk(**kw):
    return types.SimpleNamespace(**kw)


def test_aliases_point_at_priced_models():
    for alias, mid in cm.MODELS.items():
        assert mid in cm.PRICING, f"alias {alias} -> {mid} has no pricing row"


def test_resolve_precedence(monkeypatch_env):
    monkeypatch_env("ANKUSDRIVE_EVAL_MODEL", None)
    assert cm.resolve_model() == cm.MODELS["opus"]
    assert cm.resolve_model(default="haiku") == cm.MODELS["haiku"]
    monkeypatch_env("ANKUSDRIVE_EVAL_MODEL", "sonnet")
    assert cm.resolve_model(default="haiku") == cm.MODELS["sonnet"]
    assert cm.resolve_model("claude-haiku-4-5") == "claude-haiku-4-5"  # explicit wins
    for bad in ("", "  ", "claude-not-a-priced-model"):
        try:
            cm.resolve_model(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad!r} must raise before any spend")
    assert cm.resolve_model("claude-new-x", require_pricing=False) == "claude-new-x"
    try:
        cm.resolve_model("gpt")
    except ValueError as e:
        assert "opus" in str(e)
    else:
        raise AssertionError("unknown alias must raise")


def test_cost_matches_list_price():
    # 1M of each bucket on Opus 4.8 = 5 + 6.25 + 0.5 + 25 — NOT the old 15/75 row
    one_m = {"in_tokens": 1e6, "cache_write": 1e6, "cache_read": 1e6, "out_tokens": 1e6}
    assert abs(cm.cost_of(one_m, "claude-opus-4-8") - 36.75) < 1e-9
    assert abs(cm.cost_of({"out_tokens": 1e6}, "claude-opus-5-5") - 20.0) < 1e-9
    try:
        cm.cost_of(one_m, "claude-unknown")
    except KeyError as e:
        assert "PRICING" in str(e)
    else:
        raise AssertionError("unpriced model must raise")


def test_first_text_skips_thinking():
    resp = _blk(content=[_blk(type="thinking", thinking=""),
                         _blk(type="text", text="a cube "), _blk(type="text", text="with a hole")])
    assert cm.first_text(resp) == "a cube with a hole"
    assert cm.first_text(_blk(content=[_blk(type="tool_use", name="x")])) == ""


def test_tool_choice_fallback():
    assert cm.tool_choice_for("claude-opus-5-5", "t") == {"type": "auto"}
    assert cm.tool_choice_for("claude-sonnet-5-5", "t") == {"type": "auto"}
    assert cm.tool_choice_for("claude-haiku-5-5", "t") == {"type": "tool", "name": "t"}
    assert cm.tool_choice_for("claude-opus-4-8", "t") == {"type": "tool", "name": "t"}


def test_usage_dict_tolerates_missing_cache_fields():
    u = cm.usage_dict(_blk(usage=_blk(input_tokens=3, output_tokens=4)))
    assert u == {"in_tokens": 3, "out_tokens": 4, "cache_read": 0, "cache_write": 0}


def test_response_cache_name_is_model_keyed():
    a = cm.response_cache_name("cube_iso", "claude-sonnet-5-5")
    b = cm.response_cache_name("cube_iso", "claude-opus-5-5")
    assert a != b and a.endswith(".txt") and "/" not in a


# --- spend cap (orchestration/spend_cap.py; the meter sits in usage_dict) ----------

def _resp(model, in_tokens=0, out_tokens=0, cache_read=0, cache_write=0):
    u = _blk(input_tokens=in_tokens, output_tokens=out_tokens,
             cache_read_input_tokens=cache_read, cache_creation_input_tokens=cache_write)
    return _blk(usage=u, model=model) if model else _blk(usage=u)


def _quiet():
    """Swallow the ::error:: annotation a cap hit prints, so this test's own run in CI
    does not show up as an error on the fast-checks page."""
    import contextlib
    import io
    return contextlib.redirect_stderr(io.StringIO())


# One M2-sized agent turn: a cached tool block read back, a short fresh prompt, and
# thinking + a tool call out. The weekly run makes a few hundred of these.
TURN = {"in_tokens": 2_000, "cache_read": 20_000, "out_tokens": 1_500}


def test_spend_cap_off_by_default(setenv):
    import tempfile
    from orchestration import spend_cap
    setenv(spend_cap.ENV_CAP, None)
    with tempfile.TemporaryDirectory() as d:
        ledger = os.path.join(d, "spend.jsonl")
        setenv(spend_cap.ENV_LEDGER, ledger)
        cm.usage_dict(_resp("claude-opus-5-5", out_tokens=10_000_000))   # $200, no cap: no-op
        assert not os.path.exists(ledger), "with no cap set, usage_dict must only read"


def test_spend_cap_accumulates_and_stops_at_the_crossing_call(setenv):
    import tempfile
    from orchestration import spend_cap
    with tempfile.TemporaryDirectory() as d:
        ledger = os.path.join(d, "spend.jsonl")
        setenv(spend_cap.ENV_LEDGER, ledger)
        setenv(spend_cap.ENV_CAP, "1.00")
        # $0.40 of output a call on Opus 5.5 ($20/MTok): two fit, the third crosses.
        cm.usage_dict(_resp("claude-opus-5-5", out_tokens=20_000))
        cm.usage_dict(_resp("claude-opus-5-5", out_tokens=20_000))
        assert abs(spend_cap.ledger_total(ledger) - 0.80) < 1e-9
        try:
            with _quiet():
                cm.usage_dict(_resp("claude-opus-5-5", out_tokens=20_000))
        except spend_cap.SpendCapExceeded as e:
            assert e.code == spend_cap.EXIT_CODE == 3 and abs(e.spent - 1.20) < 1e-9 and e.cap == 1.0
            assert "spend cap" in str(e)
        else:
            raise AssertionError("the call that crosses the cap must stop the process")
        # Harnesses wrap trials in `except Exception`; the cap must pass through those.
        assert not issubclass(spend_cap.SpendCapExceeded, Exception)
        assert issubclass(spend_cap.SpendCapExceeded, SystemExit)


def test_spend_cap_is_cumulative_across_processes_through_the_ledger(setenv):
    import tempfile
    from orchestration import spend_cap
    with tempfile.TemporaryDirectory() as d:
        ledger = os.path.join(d, "spend.jsonl")
        spend_cap.add(ledger, 0.95, note="earlier jobs")   # what the workflow carries forward
        setenv(spend_cap.ENV_LEDGER, ledger)
        setenv(spend_cap.ENV_CAP, "1.00")
        try:
            with _quiet():
                cm.usage_dict(_resp("claude-haiku-5-5", out_tokens=200_000))   # $0.10
        except spend_cap.SpendCapExceeded:
            pass
        else:
            raise AssertionError("an earlier job's spend must count toward the cap")


def test_spend_cap_skips_stubs_and_prices_unknown_models_high(setenv):
    from orchestration import spend_cap
    setenv(spend_cap.ENV_LEDGER, None)
    setenv(spend_cap.ENV_CAP, "1000")
    spend_cap._process_total = 0.0
    assert spend_cap.charge(TURN, None) is None, "a stub response (no model) is not billed"
    cm.usage_dict(_resp(None, out_tokens=10**9))                     # agentkit StubClient shape
    assert spend_cap._process_total == 0.0
    assert spend_cap.priced_model("claude-haiku-5-5-20261101") == "claude-haiku-5-5"
    assert spend_cap.priced_model("claude-opus-5-5") == "claude-opus-5-5"
    dearest = max(cm.PRICING, key=lambda k: cm.PRICING[k][3])
    assert spend_cap.priced_model("claude-next-9") == dearest, "unknown models must over-count"


def test_default_cap_fits_the_weekly_haiku_run_but_not_an_opus_dispatch(setenv):
    """The workflow's default cap ($5) against the same call pattern on each model.

    Weekly Haiku is estimated at $1-3 (tests/RELIABILITY.md). Here 400 M2-sized
    turns, more than the weekly run makes, cost Haiku well under the cap, while the
    same work is stopped under a third of the way in on Opus and two thirds on Sonnet."""
    import re
    from orchestration import spend_cap
    wf = (REPO / ".github" / "workflows" / "paid-evals.yml").read_text(encoding="utf-8")
    m = re.search(r"SPEND_CAP_USD: \$\{\{ inputs\.spend_cap_usd \|\| '([0-9.]+)' \}\}", wf)
    assert m, "paid-evals.yml must default SPEND_CAP_USD from the spend_cap_usd input"
    cap = float(m.group(1))
    setenv(spend_cap.ENV_LEDGER, None)
    setenv(spend_cap.ENV_CAP, str(cap))
    stopped_at = {}
    for model in ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"):
        spend_cap._process_total = 0.0
        for i in range(400):
            try:
                with _quiet():
                    spend_cap.charge(TURN, model)
            except spend_cap.SpendCapExceeded:
                stopped_at[model] = i + 1
                break
    assert "claude-haiku-5-5" not in stopped_at, \
        f"400 Haiku turns cost ${400 * cm.cost_of(TURN, 'claude-haiku-5-5'):.2f}, must fit ${cap}"
    assert 400 * cm.cost_of(TURN, "claude-haiku-5-5") < cap / 2, "the default cap leaves Haiku 2x headroom"
    assert stopped_at["claude-opus-5-5"] < 400 / 3, stopped_at      # ~120 turns
    assert stopped_at["claude-sonnet-5-5"] < 400 * 2 / 3, stopped_at  # ~240 turns


def test_spend_cap_cli(setenv):
    import contextlib
    import io
    import tempfile
    from orchestration import spend_cap
    with tempfile.TemporaryDirectory() as d:
        ledger = os.path.join(d, "spend.jsonl")
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            assert spend_cap.main(["check", ledger, "--cap", "5"]) == 0   # no file yet: $0
            assert spend_cap.main(["add", ledger, "--usd", "4.5", "--note", "tool selection"]) == 0
            assert spend_cap.main(["check", ledger, "--cap", "5"]) == 0
            assert spend_cap.main(["add", ledger, "--usd", "0.5"]) == 0
            assert spend_cap.main(["check", ledger, "--cap", "5"]) == spend_cap.EXIT_CODE
            assert spend_cap.main(["total", ledger]) == 0
        assert out.getvalue().strip().endswith("5.000000"), out.getvalue()
        assert "spend cap reached" in err.getvalue()
        # the stand-in report scripts/paid_eval_report.py reads for a capped suite
        stub = os.path.join(d, "m2.json")
        assert spend_cap.main(["stub", ledger, "--cap", "5", "--stage", "not_started",
                               "--out", stub]) == 0
        import json
        with open(stub, encoding="utf-8") as f:
            assert json.load(f) == {"spend_capped": True, "stage": "not_started",
                                    "cap_usd": 5.0, "spent_usd": 5.0}
        with open(ledger, "a", encoding="utf-8") as f:
            f.write("not json\n")
        try:
            spend_cap.ledger_total(ledger)
        except ValueError:
            pass
        else:
            raise AssertionError("an unreadable ledger must not read as $0")


def _env_patcher():
    saved = {}

    def setenv(k, v):
        saved.setdefault(k, os.environ.get(k))
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

    def restore():
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return setenv, restore


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_"):
            continue
        setenv, restore = _env_patcher()
        try:
            fn(setenv) if fn.__code__.co_argcount else fn()
            print(f"  PASS  {name}")
        except AssertionError as e:
            fails += 1
            print(f"  FAIL  {name}: {e}")
        finally:
            restore()
    print(f"{'FAILED' if fails else 'OK'}: claude_models")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())

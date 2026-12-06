"""
A dollar ceiling for a paid eval run (the scheduled ``paid-evals.yml``).

Without one, a ``workflow_dispatch`` with ``model=opus`` bills about 40x the weekly
Haiku run, and nothing stops it before the last suite finishes. With
``ANKUSDRIVE_SPEND_CAP_USD`` set, every billed API response is costed at list price
(:func:`orchestration.claude_models.cost_of`) as it arrives and added to a ledger.
The response that takes the total past the cap ends the process with
:class:`SpendCapExceeded` (exit code :data:`EXIT_CODE`), so the overshoot is at
most one call, not one suite.

Where the hook sits: :func:`orchestration.claude_models.usage_dict` calls
:func:`charge`. Every harness that bills (Layers A-D, the Layer A judge, tool
selection, M2 through ``agentkit.tool_loop``, the coordinator) reads each
response's tokens through ``usage_dict`` exactly once, so one hook meters them all,
and a new harness that reports cost the usual way is metered with no extra code.

* No ``ANKUSDRIVE_SPEND_CAP_USD`` -> :func:`charge` does nothing. Local runs and
  every offline test are unaffected.
* ``ANKUSDRIVE_SPEND_LEDGER`` names a JSON-lines file shared by every process of a
  run, so the total is cumulative across harnesses (the workflow runs one python
  process per suite and carries the total from job to job). Without it the total
  is kept per process.
* A response with no ``model`` attribute is a scripted stub (agentkit's
  ``StubClient``, the selftests' fakes), not a billed call, and is not charged.
* A model with no exact ``PRICING`` row (a dated snapshot ID) is priced at the
  row it extends; one matching no row at all is priced at the dearest row, so an
  unknown model over-counts instead of slipping past the cap.

:class:`SpendCapExceeded` derives from ``SystemExit`` on purpose. The harnesses
wrap trials in ``except Exception`` so one broken trial does not end the run; a
cap hit caught there would let every later trial make one more paid call. A
``SystemExit`` passes those handlers, still runs ``finally`` / ``with`` cleanup
(the FreeCAD worker shuts down), and leaves a distinctive exit code for the
workflow to report.

Dependency-free, like ``claude_models``. CLI used by the workflow::

    python3 -m orchestration.spend_cap total LEDGER
    python3 -m orchestration.spend_cap add LEDGER --usd 1.23 --note "earlier jobs"
    python3 -m orchestration.spend_cap check LEDGER --cap 5   # exit 3 when no room left
    python3 -m orchestration.spend_cap stub LEDGER --cap 5 --stage stopped --out layer_d.json

``stub`` writes what the workflow puts in place of a suite's report when the cap
stopped it (``stopped``) or kept it from starting (``not_started``), so
``scripts/paid_eval_report.py`` says the cap did it instead of "harness crashed".
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from orchestration.claude_models import PRICING, cost_of

ENV_CAP = "ANKUSDRIVE_SPEND_CAP_USD"
ENV_LEDGER = "ANKUSDRIVE_SPEND_LEDGER"
EXIT_CODE = 3

# Per-process running total when no ledger file is named.
_process_total = 0.0


class SpendCapExceeded(SystemExit):
    """The run has billed more than ``ANKUSDRIVE_SPEND_CAP_USD``. Ends the process."""

    def __init__(self, spent: float, cap: float):
        self.spent, self.cap = spent, cap
        super().__init__(EXIT_CODE)

    def __str__(self) -> str:
        return (f"spend cap reached: ${self.spent:.4f} billed against a ${self.cap:.2f} cap "
                f"({ENV_CAP}); stopping before any further paid call")


def priced_model(model: str) -> str:
    """The ``PRICING`` key to bill ``model`` at (see the module docstring)."""
    if model in PRICING:
        return model
    prefixes = [k for k in PRICING if model.startswith(k + "-")]
    if prefixes:
        return max(prefixes, key=len)
    return max(PRICING, key=lambda k: PRICING[k][3])   # dearest output rate


def ledger_total(path: str) -> float:
    """Sum of the ``usd`` field over a ledger file; 0.0 when it does not exist yet.

    A line that does not parse raises: a ledger that can't be read must not be read
    as zero, or the cap would silently stop applying.
    """
    if not os.path.exists(path):
        return 0.0
    total = 0.0
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if line.strip():
                try:
                    total += float(json.loads(line)["usd"])
                except (ValueError, KeyError, TypeError) as e:
                    raise ValueError(f"{path}:{n}: unreadable spend ledger line {line!r}") from e
    return total


def add(path: str, usd: float, note: str = "", model: str | None = None) -> float:
    """Append one entry to the ledger and return the new total."""
    entry = {"usd": round(float(usd), 6)}
    if model:
        entry["model"] = model
    if note:
        entry["note"] = note
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return ledger_total(path)


def charge(usage: dict, model, env=None) -> float | None:
    """Bill one API response against the cap; raise once the total passes it.

    Returns the running total, or ``None`` when no cap is set or the response is a
    stub (no ``model``). Called from ``claude_models.usage_dict``.
    """
    global _process_total
    env = os.environ if env is None else env
    raw = (env.get(ENV_CAP) or "").strip()
    if not raw or not isinstance(model, str) or not model.startswith("claude-"):
        return None
    cap = float(raw)
    usd = cost_of(usage, priced_model(model))
    ledger = (env.get(ENV_LEDGER) or "").strip()
    if ledger:
        total = add(ledger, usd, model=model)
    else:
        _process_total += usd
        total = _process_total
    if total > cap:
        err = SpendCapExceeded(total, cap)
        # A GitHub annotation, so the run page says why the suite stopped.
        print(f"::error::{err}", file=sys.stderr, flush=True)
        raise err
    return total


def stub_report(ledger: str, cap: float, stage: str) -> dict:
    """The ``spend_capped`` report that stands in for a suite the cap stopped."""
    if stage not in ("stopped", "not_started"):
        raise ValueError(f"stage must be 'stopped' or 'not_started', not {stage!r}")
    return {"spend_capped": True, "stage": stage, "cap_usd": cap,
            "spent_usd": round(ledger_total(ledger), 4)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Spend ledger for a paid eval run.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("total", help="print the ledger total in USD")
    t.add_argument("ledger")
    a = sub.add_parser("add", help="append an amount (e.g. what earlier jobs billed)")
    a.add_argument("ledger")
    a.add_argument("--usd", type=float, required=True)
    a.add_argument("--note", default="")
    c = sub.add_parser("check", help=f"exit {EXIT_CODE} when the ledger has reached the cap")
    c.add_argument("ledger")
    c.add_argument("--cap", type=float, required=True)
    st = sub.add_parser("stub", help="write the report that stands in for a capped suite")
    st.add_argument("ledger")
    st.add_argument("--cap", type=float, required=True)
    st.add_argument("--stage", choices=("stopped", "not_started"), required=True)
    st.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "stub":
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(stub_report(args.ledger, args.cap, args.stage), f)
        return 0
    if args.cmd == "total":
        print(f"{ledger_total(args.ledger):.6f}")
        return 0
    if args.cmd == "add":
        print(f"{add(args.ledger, args.usd, args.note):.6f}")
        return 0
    total = ledger_total(args.ledger)
    if total >= args.cap:
        print(f"::error::spend cap reached: ${total:.4f} billed against a ${args.cap:.2f} cap; "
              "the remaining suites are not started", file=sys.stderr)
        return EXIT_CODE
    print(f"${total:.4f} of the ${args.cap:.2f} cap billed so far")
    return 0


if __name__ == "__main__":
    sys.exit(main())

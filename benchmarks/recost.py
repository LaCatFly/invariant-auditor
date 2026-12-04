#!/usr/bin/env python3
"""Reprice stored benchmark predictions at the served model's rates.

Predictions written before the route-fact plumbing priced token usage at the `sonnet` alias's
Anthropic list rate. Behind the CC-Switch proxy that alias resolves to
`deepseek/deepseek-v4-flash` ($0.28/$0.42 per Mtok), so those costs overstate real spend by
roughly an order of magnitude. This tool recomputes cost from each record's stored
`token_usage` (the result envelope's session totals, which the rerun-safe estimator expects)
and keeps the superseded figure under `cost_usd_as_recorded`.

Records that already carry `route.served_model` are repriced at that model. Records that do not
are repriced at deepseek rates only when the stored `cost_usd` equals this tool's sonnet-rate
estimate of the same usage to within 1e-6 — that exact match is what proves the record was
priced at list rates rather than billed. Anything else is left untouched and reported.
"""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import run_eval

REPO_ROOT = Path(__file__).resolve().parent.parent
INFERRED_SERVED_MODEL = "deepseek/deepseek-v4-flash"


def _usage(rec: Dict[str, Any]) -> Optional[Dict[str, int]]:
    tu = rec.get("token_usage") or {}
    fields = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    if not any(int(tu.get(f) or 0) for f in fields):
        return None
    return {f: int(tu.get(f) or 0) for f in fields}


def _cost(model: str, usage: Dict[str, int]) -> float:
    return run_eval.estimate_cost_usd(
        model,
        usage["input_tokens"],
        usage["output_tokens"],
        usage["cache_read_input_tokens"],
        usage["cache_creation_input_tokens"],
    )


def reprice(rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return a reprice decision for one prediction, or None when it must be left alone."""
    usage = _usage(rec)
    if usage is None:
        return None
    if "cost_usd_as_recorded" in rec:
        return {"action": "already_repriced", "cost_usd": float(rec.get("cost_usd") or 0.0)}
    recorded = float(rec.get("cost_usd") or 0.0)
    route = rec.get("route") or {}
    served = route.get("served_model")

    if served:
        source = "route"
    else:
        # No route block: the record is only safely repricable when it provably used list rates.
        if abs(recorded - _cost("sonnet", usage)) > 1e-6:
            return {"action": "skip", "reason": "no route block and cost is not a sonnet-rate estimate of its usage"}
        served = INFERRED_SERVED_MODEL
        source = "inferred_from_list_rate_match"

    new_cost = _cost(served, usage)
    if abs(new_cost - recorded) <= 1e-9:
        return {"action": "unchanged", "served_model": served, "cost": new_cost}
    return {
        "action": "reprice",
        "served_model": served,
        "served_model_source": source,
        "cost_usd_as_recorded": recorded,
        "cost_usd": new_cost,
        "ratio": round(recorded / new_cost, 4) if new_cost else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Reprice benchmark predictions at served-model rates")
    parser.add_argument("--results-dirs", nargs="+", default=["benchmarks/results"], help="Run dirs (or a parent) to scan")
    parser.add_argument("--apply", action="store_true", help="Write the repriced cost back into each prediction")
    args = parser.parse_args()

    roots = [(REPO_ROOT / p) if not Path(p).is_absolute() else Path(p) for p in args.results_dirs]
    pred_files: List[Path] = []
    for root in roots:
        pred_files.extend(sorted(root.glob("*/predictions/*.json")) if root.is_dir() else [])
    pred_files = sorted(set(pred_files))

    report: List[Dict[str, Any]] = []
    total_old = total_new = 0.0
    for pf in pred_files:
        rec = json.loads(pf.read_text(encoding="utf-8"))
        if rec.get("arm") == "A":
            continue
        decision = reprice(rec)
        if decision is None:
            continue
        entry = {
            "path": str(pf.relative_to(REPO_ROOT)),
            "unit_id": rec.get("unit_id"),
            "arm": rec.get("arm"),
            "status": rec.get("status"),
            **decision,
        }
        report.append(entry)
        if decision["action"] == "reprice":
            total_old += decision["cost_usd_as_recorded"]
            total_new += decision["cost_usd"]
            if args.apply:
                rec["cost_usd_as_recorded"] = decision["cost_usd_as_recorded"]
                rec["cost_usd"] = decision["cost_usd"]
                rec["cost_basis"] = ("estimated_at_route_served_model_rates"
                                     if decision["served_model_source"] == "route"
                                     else "estimated_at_inferred_served_model_rates")
                rec["cost_reprice_note"] = (
                    f"repriced from {decision['served_model']} rates; superseded figure kept in "
                    "cost_usd_as_recorded"
                )
                pf.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")

    repriced = [r for r in report if r["action"] == "reprice"]
    skipped = [r for r in report if r["action"] == "skip"]
    for r in report:
        if r["action"] == "reprice":
            print(f"[reprice] {r['path']}: ${r['cost_usd_as_recorded']:.6f} -> ${r['cost_usd']:.6f} "
                  f"({r['ratio']}x, {r['served_model']}, {r['served_model_source']})")
        elif r["action"] == "skip":
            print(f"[skip]    {r['path']}: {r['reason']}")
        elif r["action"] == "already_repriced":
            print(f"[done]    {r['path']}: already repriced at ${r['cost_usd']:.6f}")
    print(f"[{'APPLIED' if args.apply else 'DRY RUN'}] repriced={len(repriced)} skipped={len(skipped)} "
          f"already_done={sum(1 for r in report if r['action'] == 'already_repriced')} "
          f"total ${total_old:.6f} -> ${total_new:.6f}"
          + (f" ({total_old / total_new:.2f}x)" if total_new else ""))


if __name__ == "__main__":
    main()

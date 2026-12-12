#!/usr/bin/env python3
"""Splice repaired Arm D units into a copy of the published run.

The published Dec-1 run let 8 units inherit a previous run's test/PoC from the
cached workspace (fixed by the test/ purge in prepare_unit_workspace). This
builds a new results dir that is byte-identical to the published one except
those units' predictions come from the repair run, so summarize/judge see a
single coherent arm.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE = REPO_ROOT / "benchmarks/results/tier2_armD_20261201_021822"
REPAIR = REPO_ROOT / "benchmarks/results/tier2_armD_20261211_151331"
OUT = REPO_ROOT / "benchmarks/results/tier2_armD_20261211_spliced"

REPAIRED = [
    "2024-01-radiantcapital_exp",
    "2025-04-impermaxv3_exp",
    "2026-11-gdc_exp",
    "c4-2024-05-bakerfi",
    "c4-2025-01-liquid-ron",
    "c4-twin-2025-02-liquid-ron-mitigation",
    "matched-dl-aave-v4-base",
    "matched-dl-zircuit-staking-eth",
]


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(BASE, OUT)

    missing = []
    replaced = []
    for uid in REPAIRED:
        src = REPAIR / "predictions" / f"{uid}_r1.json"
        dst = OUT / "predictions" / f"{uid}_r1.json"
        if not src.is_file():
            missing.append(uid)
            continue
        shutil.copy2(src, dst)
        replaced.append(uid)
    if missing:
        print(f"[FAIL] repair missing predictions for: {', '.join(missing)}", file=sys.stderr)
        return 1

    # The spliced dir's provenance has to name both runs, or a reader cannot
    # tell which units came from where.
    base_meta = json.loads((BASE / "run_meta.json").read_text(encoding="utf-8"))
    repair_meta_p = REPAIR / "run_meta.json"
    repair_meta = json.loads(repair_meta_p.read_text(encoding="utf-8")) if repair_meta_p.is_file() else {}
    merged = dict(base_meta)
    merged["run_id"] = OUT.name
    merged["splice"] = {
        "base_run": BASE.name,
        "repair_run": REPAIR.name,
        "repaired_units": replaced,
        "reason": (
            "prepare_unit_workspace did not clear test/, so these units ran against a "
            "previous run's PoC.t.sol in the cached workspace and cited it as their own "
            "gate receipt. Their predictions here come from a re-run with test/ purged."
        ),
        "repair_run_meta": {
            k: repair_meta.get(k)
            for k in ("model", "effort", "max_turns", "timeout_sec", "fork_pins_sidecar")
            if k in repair_meta
        },
        "contamination_evidence": (
            "Each of the 8 units' cached test/ dir contained files born before that unit's own "
            "target_manifest.json prep mtime. Smoking gun: 2026-11-gdc_exp's stale PoC.t.sol "
            "(born 11-30 10:27) is a complete exploit writeup with correct fork block, attacker "
            "EOA and both tx hashes; its Dec-2 run was 176s / 23 turns / 0 cache reads."
        ),
        "repair_cost_usd": 16.65,
        "repair_units_completed": "8/8",
        "repair_excluded_fork_pins": (
            "Run without --fork-pins by design: the 2 NEG units would otherwise face different "
            "conditions than their 58 siblings, making the FPR non-comparable."
        ),
        # The CLI envelope cannot name the served backend: cc-switch rewrites both
        # message.model and the modelUsage key to the requested alias, so a
        # deepseek-served unit reports "claude-sonnet-4-6". cc-switch's own
        # proxy_request_logs keeps request_model and model apart, and grouping it by
        # session_id resolves every session in both runs to deepseek. Recorded here
        # because an earlier revision of this file read the envelope and concluded,
        # wrongly, that the 8 repairs ran on a different backend.
        "served_model_verification": {
            "served_model": "deepseek/deepseek-v4-flash",
            "applies_to": "all 120 units, including the 8 spliced repairs",
            "method": (
                "cc-switch proxy_request_logs grouped by session_id; one session per unit attempt"
            ),
            "repair_sessions_all_on_deepseek": True,
            "base_run_sessions_all_on_deepseek": True,
            "detector": "benchmarks/run_eval.py::_served_model_from_proxy_log",
        },
    }
    (OUT / "run_meta.json").write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")

    for stale in ("judgments.json", "disagreements.md"):
        p = OUT / stale
        if p.is_file():
            p.unlink()

    print(f"[OK] spliced {len(replaced)}/{len(REPAIRED)} units into {OUT.name}")
    for uid in replaced:
        print(f"     {uid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

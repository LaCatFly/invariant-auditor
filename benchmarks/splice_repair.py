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

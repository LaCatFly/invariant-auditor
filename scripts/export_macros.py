#!/usr/bin/env python3
"""Export LaTeX \\newcommand macros from the benchmark summary.json.

Single-source-of-truth bridge between benchmarks/results/summary.json and the
manuscript: every headline number in the paper is injected as a macro so
copy-paste drift is impossible.

Input:  summary.json produced by benchmarks/summarize.py
        (top-level keys: table1_core_ablation [list], paired_mcnemar [dict],
         table2_model_portability, cross_model_pairs, ...)
Output: a .tex file of \\newcommand definitions, one group per arm in
        table1_core_ablation, plus a corpus block when --corpus is supplied.

Naming (per arm X in A/B/C/D):
    \\ArmXRecall, \\ArmXRecallLo, \\ArmXRecallHi, \\ArmXRecallCI
    \\ArmXFPR,    \\ArmXFPRLo,   \\ArmXFPRHi,   \\ArmXCI
    \\ArmXBayesPrec, \\ArmXCostUSD, \\ArmXLatencySec
    \\ArmXNPos, \\ArmXTP, \\ArmXN, \\ArmXNScanned
Plus per-arm McNemar vs Arm D (when summary carries paired_mcnemar):
    \\McnemarXvsDShared, \\McnemarXvsDP
Corpus block (when --corpus supplied):
    \\CorpusRaw, \\CorpusEligible, \\CorpusNegatives, \\CorpusFreezeDate,
    \\CorpusYearA/B/C (2024/2025/2026 eligible POS-EXPLOIT)

Usage:
    python scripts/export_macros.py \
        --summary benchmarks/results/summary.json \
        --corpus benchmarks/corpus.json \
        --out paper/generated/macros.tex \
        --verify paper/generated/macros.tex

Exit codes: 0 ok, 2 input missing/unparseable, 3 --verify drift.
Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def _fmt_pct(x: Optional[float]) -> str:
    """Render a proportion as a percentage string without a literal '%' (paper adds it)."""
    if x is None:
        return "n/a"
    return f"{x * 100:.1f}"


def _fmt_money(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return f"{x:.2f}"


def _fmt_sec(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return f"{x:.1f}"


def _fmt_p(x: Optional[float], a_only: Optional[int] = None, b_only: Optional[int] = None) -> str:
    """p-value; compute exact two-sided binomial if JSON rounded to 0."""
    if x is None:
        return "n/a"
    if x == 0 and a_only is not None and b_only is not None and (a_only + b_only) > 0:
        n = int(a_only) + int(b_only)
        k = min(int(a_only), int(b_only))
        x = min(1.0, 2.0 * sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n))
    if x == 0:
        return "\\ensuremath{< 10^{-12}}"
    if x < 0.001:
        exp = int(math.floor(math.log10(x)))
        mant = x / (10 ** exp)
        return f"\\ensuremath{{{mant:.1f} \\times 10^{{{exp}}}}}"
    return f"{x:.4g}"


def _fmt_int(x: Optional[int]) -> str:
    return "n/a" if x is None else str(int(x))


def _ci(pair: Optional[List[float]]) -> tuple[str, str]:
    if not pair or len(pair) != 2 or pair[0] is None or pair[1] is None:
        return "n/a", "n/a"
    return _fmt_pct(pair[0]), _fmt_pct(pair[1])


def _def(name: str, value: str) -> str:
    return f"\\newcommand{{\\{name}}}{{{value}}}"


def _pick_arm_row(rows: List[Dict[str, Any]], arm: str) -> Optional[Dict[str, Any]]:
    """Choose the representative row for an arm.

    Prefer the largest total_scored run (the full sweep), then the newest
    created_at, so a later full N beats an earlier pilot. This ordering makes
    the macro export what the paper should report, never a stale pilot.
    """
    cand = [r for r in rows if str(r.get("arm")) == arm]
    if not cand:
        return None
    cand.sort(key=lambda r: (r.get("total_scored") or 0, r.get("created_at") or ""), reverse=True)
    return cand[0]


def _fmt_model(row: Dict[str, Any]) -> str:
    """Render the served model name; mark with \\S when served != declared."""
    served = row.get("served_models") or {}
    real_served = [k for k in served.keys() if k and k != "None"]
    mismatch = bool(row.get("served_model_mismatch"))
    if mismatch and real_served:
        name = real_served[0].replace("_", "\\_").replace("/", "/\\allowbreak{}")
        return f"\\texttt{{{name}}}\\textsuperscript{{\\S}}"
    raw = str(row.get("model") or "n/a").replace("_", "\\_").replace("/", "/\\allowbreak{}")
    return f"\\texttt{{{raw}}}"


def _arm_block(arm: str, row: Dict[str, Any]) -> List[str]:
    lo, hi = _ci(row.get("root_cause_recall_ci95"))
    flo, fhi = _ci(row.get("fpr_ci95"))
    slo, shi = _ci(row.get("recall_ci95"))
    status_counts = row.get("status_counts") or {}
    ok_count = status_counts.get("ok")
    unscanned = row.get("unscanned_units")
    if unscanned is None and ok_count is not None and row.get("total_scored") is not None:
        unscanned = int(row["total_scored"]) - int(ok_count)
    n_scanned = ok_count if ok_count is not None else (
        len(row["unit_scanned"]) if row.get("unit_scanned") else None
    )
    by_year = row.get("by_year") or {}
    lines = [
        f"% ---- Arm {arm}: {row.get('run_id')} (N={row.get('total_scored')}, pilot={row.get('pilot')}) ----",
        _def(f"Arm{arm}Recall", _fmt_pct(row.get("root_cause_recall"))),
        _def(f"Arm{arm}RecallLo", lo),
        _def(f"Arm{arm}RecallHi", hi),
        _def(f"Arm{arm}RecallCI", f"{lo}--{hi}"),
        _def(f"Arm{arm}StrictRecall", _fmt_pct(row.get("recall"))),
        _def(f"Arm{arm}StrictCI", f"{slo}--{shi}"),
        _def(f"Arm{arm}FPR", _fmt_pct(row.get("fpr"))),
        _def(f"Arm{arm}FPRLo", flo),
        _def(f"Arm{arm}FPRHi", fhi),
        _def(f"Arm{arm}FPRCI", f"{flo}--{fhi}"),
        _def(f"Arm{arm}FOne", _fmt_pct(row.get("f1_1to1"))),
        _def(f"Arm{arm}BayesPrec", _fmt_pct(row.get("bayes_precision_5pct"))),
        _def(f"Arm{arm}CostUSD", _fmt_money(row.get("mean_cost_usd"))),
        _def(f"Arm{arm}CostMeasured", _fmt_money(row.get("mean_cost_usd_envelope_only"))),
        _def(f"Arm{arm}TimeoutCeil", _fmt_int(row.get("cost_ceiling_units"))),
        _def(f"Arm{arm}LatencySec", _fmt_sec(row.get("mean_duration_sec"))),
        _def(f"Arm{arm}NPos", _fmt_int(row.get("n_pos"))),
        _def(f"Arm{arm}TP", _fmt_int(row.get("root_cause_tp"))),
        _def(f"Arm{arm}StrictTP", _fmt_int(row.get("tp"))),
        _def(f"Arm{arm}FP", _fmt_int(row.get("fp"))),
        _def(f"Arm{arm}N", _fmt_int(row.get("total_scored"))),
        _def(f"Arm{arm}NScanned", _fmt_int(n_scanned)),
        _def(f"Arm{arm}StatusOk", _fmt_int(ok_count)),
        _def(f"Arm{arm}NoScan", _fmt_int(unscanned)),
        _def(f"Arm{arm}YearA", _fmt_pct((by_year.get("2024") or {}).get("recall"))),
        _def(f"Arm{arm}YearB", _fmt_pct((by_year.get("2025") or {}).get("recall"))),
        _def(f"Arm{arm}YearC", _fmt_pct((by_year.get("2026") or {}).get("recall"))),
        _def(f"Arm{arm}Model", _fmt_model(row)),
    ]
    return lines


def _arm_tbc_block(arm: str) -> List[str]:
    return [
        f"% ---- Arm {arm}: pending full N=120 run (TBC) ----",
        _def(f"Arm{arm}Recall", "TBC"),
        _def(f"Arm{arm}RecallLo", "TBC"),
        _def(f"Arm{arm}RecallHi", "TBC"),
        _def(f"Arm{arm}RecallCI", "TBC--TBC"),
        _def(f"Arm{arm}StrictRecall", "TBC"),
        _def(f"Arm{arm}StrictCI", "TBC--TBC"),
        _def(f"Arm{arm}FPR", "TBC"),
        _def(f"Arm{arm}FPRLo", "TBC"),
        _def(f"Arm{arm}FPRHi", "TBC"),
        _def(f"Arm{arm}FPRCI", "TBC--TBC"),
        _def(f"Arm{arm}FOne", "TBC"),
        _def(f"Arm{arm}BayesPrec", "TBC"),
        _def(f"Arm{arm}CostUSD", "TBC"),
        _def(f"Arm{arm}CostMeasured", "TBC"),
        _def(f"Arm{arm}TimeoutCeil", "TBC"),
        _def(f"Arm{arm}LatencySec", "TBC"),
        _def(f"Arm{arm}NPos", "TBC"),
        _def(f"Arm{arm}TP", "TBC"),
        _def(f"Arm{arm}StrictTP", "TBC"),
        _def(f"Arm{arm}FP", "TBC"),
        _def(f"Arm{arm}N", "TBC"),
        _def(f"Arm{arm}NScanned", "TBC"),
        _def(f"Arm{arm}StatusOk", "TBC"),
        _def(f"Arm{arm}NoScan", "TBC"),
        _def(f"Arm{arm}YearA", "TBC"),
        _def(f"Arm{arm}YearB", "TBC"),
        _def(f"Arm{arm}YearC", "TBC"),
        _def(f"Arm{arm}Model", "TBC"),
    ]


def _mcnemar_block(mcn: Dict[str, Any]) -> List[str]:
    out: List[str] = ["% ---- paired McNemar vs Arm D ----"]
    for arm in ("A", "B", "C"):
        key = f"arm_{arm}_vs_D"
        v = mcn.get(key)
        if v:
            out.append(_def(f"Mcnemar{arm}vsDShared", _fmt_int(v.get("n_shared"))))
            out.append(_def(f"Mcnemar{arm}vsDP", _fmt_p(v.get("p_value"), v.get("a_only_correct"), v.get("b_only_correct"))))
            out.append(_def(f"Mcnemar{arm}vsDOnly", _fmt_int(v.get("b_only_correct"))))
            out.append(_def(f"Mcnemar{arm}vsDOther", _fmt_int(v.get("a_only_correct"))))
        else:
            out.append(_def(f"Mcnemar{arm}vsDShared", "TBC"))
            out.append(_def(f"Mcnemar{arm}vsDP", "TBC"))
            out.append(_def(f"Mcnemar{arm}vsDOnly", "TBC"))
            out.append(_def(f"Mcnemar{arm}vsDOther", "TBC"))
    return out


def _corpus_block(corpus: Dict[str, Any]) -> List[str]:
    funnel = corpus.get("funnel", {})
    by_year = funnel.get("by_year", {})
    excluded = funnel.get("excluded_by_reason", {})
    eligible = funnel.get("verified_source_confirmed")
    negatives = (
        (funnel.get("neg_twin_count") or 0)
        + (funnel.get("neg_matched_count") or 0)
        + (funnel.get("neg_hardened_count") or 0)
    )
    return [
        "% ---- Corpus provenance (build_corpus.py -> corpus.json) ----",
        _def("CorpusRaw", _fmt_int(funnel.get("defihacklabs_2024_plus_total"))),
        _def("CorpusEligible", _fmt_int(eligible)),
        _def("CorpusNegatives", _fmt_int(negatives)),
        _def("CorpusFreezeDate", str(corpus.get("freeze_date") or "n/a")),
        _def("CorpusWindowStart", str(corpus.get("window_start") or "n/a")),
        _def("CorpusCommit", str(corpus.get("defihacklabs_commit") or "n/a")[:12]),
        _def("CorpusDOI", str(corpus.get("doi") or "TBC").replace("_", "\\_")),
        _def("CorpusYearA", _fmt_int(by_year.get("2024"))),
        _def("CorpusYearB", _fmt_int(by_year.get("2025"))),
        _def("CorpusYearC", _fmt_int(by_year.get("2026"))),
        _def("CorpusExclForkChain", _fmt_int(excluded.get("missing_fork_or_chain"))),
        _def("CorpusExclChain", _fmt_int(excluded.get("unsupported_etherscan_v2_chain"))),
        _def("CorpusExclSource", _fmt_int(excluded.get("unverified_source_or_lookup_failed"))),
    ]


def build_macros(summary: Dict[str, Any], corpus: Optional[Dict[str, Any]]) -> str:
    rows = summary.get("table1_core_ablation") or []
    if not isinstance(rows, list):
        raise ValueError("summary.table1_core_ablation must be a list")
    lines: List[str] = [
        "% AUTO-GENERATED by scripts/export_macros.py -- do not edit by hand.",
        "% Source of truth: analysis/metrics.json (+ optional corpus.json).",
    ]

    present_arms = []
    ref_row: Optional[Dict[str, Any]] = None
    for arm in ("A", "B", "C", "D"):
        row = _pick_arm_row(rows, arm)
        if row is None:
            lines.extend(_arm_tbc_block(arm))
            continue
        present_arms.append(arm)
        if ref_row is None:
            ref_row = row
        lines.extend(_arm_block(arm, row))

    lines.append("% ---- run-level shared counts ----")
    if ref_row is not None:
        n_pos = ref_row.get("n_pos") or 0
        strict_scorable = ref_row.get("strict_scorable")
        needs_review_pct = (
            _fmt_pct((n_pos - strict_scorable) / n_pos)
            if (strict_scorable is not None and n_pos > 0)
            else "TBC"
        )
        lines.append(_def("ArmN", _fmt_int(ref_row.get("total_scored"))))
        lines.append(_def("StrictScorable", _fmt_int(strict_scorable)))
        lines.append(_def("NeedsReviewShare", needs_review_pct))
    else:
        lines.append(_def("ArmN", "TBC"))
        lines.append(_def("StrictScorable", "TBC"))
        lines.append(_def("NeedsReviewShare", "TBC"))

    mcn = summary.get("paired_mcnemar") or {}
    lines.extend(_mcnemar_block(mcn if isinstance(mcn, dict) else {}))

    if corpus is not None:
        lines.extend(_corpus_block(corpus))

    lines.append("% ---- arms present: " + ",".join(present_arms) + " ----")
    return "\n".join(lines) + "\n"


def _load(path: Path, label: str) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        sys.stderr.write(f"error: {label} not found: {path}\n")
        raise SystemExit(2)
    except json.JSONDecodeError as exc:
        sys.stderr.write(f"error: {label} is not valid JSON: {path}: {exc}\n")
        raise SystemExit(2)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--summary", required=True, help="benchmarks/results/summary.json")
    ap.add_argument("--corpus", default=None, help="optional benchmarks/corpus.json")
    ap.add_argument("--out", required=True, help="output macros .tex path")
    ap.add_argument("--verify", default=None, help="existing .tex to diff against; exit 3 on drift")
    args = ap.parse_args(argv)

    summary = _load(Path(args.summary), "summary")
    corpus = _load(Path(args.corpus), "corpus") if args.corpus else None

    text = build_macros(summary, corpus)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    sys.stdout.write(f"wrote {len(text.splitlines())} macro lines -> {out}\n")

    if args.verify:
        existing = Path(args.verify)
        if existing.exists():
            prev = existing.read_text(encoding="utf-8")
            if prev != text:
                sys.stderr.write(
                    f"DRIFT: {existing} differs from freshly generated macros.\n"
                )
                return 3
            sys.stdout.write(f"verify OK: {existing} matches\n")
        else:
            sys.stdout.write(f"verify: {existing} not present yet; wrote fresh copy\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""
Step 2A.5: Reproducible Benchmark Statistical Aggregator & Table Generator.

Computes exact pure-Python statistics (zero scipy dependency):
- Wilson 95% confidence intervals
- Exact two-sided McNemar's test across paired arms (C vs D, B vs D, cross-model)
- 1:1 balanced F1 and Bayes real-world precision at 5% & 10% base rates
- Year strata (2024/2025/2026) and pre- vs post-cutoff recall splits
- Table 1 (Core 4-arm ablation on primary model, single claude harness)
- Table 2 (Cross-model portability on 20-unit subset: Frontier vs DeepSeek, Arms B & D)

Emits JSON, Markdown (SUMMARY.md), and IEEE booktabs LaTeX (tables.tex) with zero drift.
"""

import argparse
import collections
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent


def wilson_ci(k: int, n: int, z: float = 1.959963984540054) -> Tuple[float, float]:
    """Return 95% Wilson score confidence interval (low, high) in [0.0, 1.0]."""
    if n <= 0:
        return 0.0, 0.0
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) / n) + (z2 / (4.0 * n * n)))
    return max(0.0, round(center - half, 6)), min(1.0, round(center + half, 6))


def mcnemar_exact_p(b: int, c: int) -> float:
    """Exact two-sided McNemar binomial p-value for paired discordant counts (b, c)."""
    n = b + c
    if n <= 0:
        return 1.0
    m = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, m + 1)) * (0.5 ** n)
    return min(1.0, round(2.0 * tail, 8))


def bayes_precision(recall: float, fpr: float, prevalence: float) -> float:
    """Project real-world precision at a given base rate via Bayes' rule."""
    if prevalence <= 0.0 or prevalence >= 1.0:
        return 0.0
    num = prevalence * recall
    den = num + (1.0 - prevalence) * fpr
    return round(num / den, 6) if den > 0.0 else 0.0


def _fmt_pct_ci(k: int, n: int) -> str:
    if n == 0:
        return "—"
    p = 100.0 * k / n
    lo, hi = wilson_ci(k, n)
    return f"{p:.1f}% [{lo * 100:.1f}–{hi * 100:.1f}%]"


def _aggregate_run(meta: Dict[str, Any], judgments: Dict[str, Any]) -> Dict[str, Any]:
    recs = judgments.get("records") or []
    pos = [r for r in recs if r.get("is_positive")]
    neg = [r for r in recs if not r.get("is_positive")]
    n_pos, n_neg = len(pos), len(neg)
    # Strict recall only over units whose label defines a mechanism; the rest are undefined,
    # and dividing by them reports a failure the metric never measured.
    pos_strict = [r for r in pos if r.get("strict_defined")]
    n_strict = len(pos_strict)
    tp = sum(1 for r in pos if r.get("strict_tp"))
    rc_tp = sum(1 for r in pos if r.get("root_cause_tp"))
    c_tp = sum(1 for r in pos if r.get("contract_only_tp"))
    fp = sum(1 for r in neg if r.get("fp"))
    fp_gate = sum(1 for r in neg if r.get("fp") and r.get("gate_confirmed_hits", 0) > 0)

    rec = tp / n_strict if n_strict else 0.0
    rc_rec = rc_tp / n_pos if n_pos else 0.0
    fpr = fp / n_neg if n_neg else 0.0
    # Precision/F1/Bayes all pair with the headline root-cause tier so a row never mixes tiers.
    prec_bal = (rc_tp / (rc_tp + fp)) if (rc_tp + fp) > 0 else 0.0
    f1_bal = (2.0 * prec_bal * rc_rec / (prec_bal + rc_rec)) if (prec_bal + rc_rec) > 0 else 0.0

    # Year & cutoff strata on positives
    cutoff_raw = str(meta.get("model_cutoff") or "")
    cutoff_yr = int(cutoff_raw[:4]) if cutoff_raw[:4].isdigit() else None
    by_year: Dict[str, Dict[str, Any]] = {}
    pre_k = pre_n = post_k = post_n = 0
    for yr in ("2024", "2025", "2026"):
        yr_pos = [r for r in pos if str(r.get("year_stratum")) == yr]
        yk = sum(1 for r in yr_pos if r.get("root_cause_tp"))
        yn = len(yr_pos)
        by_year[yr] = {"tp": yk, "n": yn, "recall": round(yk / yn, 6) if yn else None}
        if cutoff_yr is not None and yn:
            if int(yr) < cutoff_yr:
                pre_k += yk
                pre_n += yn
            else:
                post_k += yk
                post_n += yn

    total_n = len(recs)
    refusals = sum(1 for r in recs if r.get("prediction_status") == "refused")
    # Units whose run produced no scan at all still score as zero findings. Keep the count on
    # the row so a reader can tell a clean arm from one whose coverage rests on unrun units.
    status_counts = dict(collections.Counter(str(r.get("prediction_status") or "ok") for r in recs))
    unscanned = sum(v for k, v in status_counts.items() if k not in ("ok", "refused"))
    mean_cost = sum(float(r.get("cost_usd") or 0.0) for r in recs) / total_n if total_n else 0.0
    mean_sec = sum(float(r.get("duration_sec") or 0.0) for r in recs) / total_n if total_n else 0.0
    # A timeout has no result envelope, so its cost is the stream sum, which double-counts
    # cumulative per-turn usage. Report the envelope-only mean alongside so a headline cost
    # is not carried by a few ceiling estimates.
    env_recs = [r for r in recs if r.get("cost_usage_source") == "result_envelope"]
    ceiling_recs = [r for r in recs if r.get("cost_usage_source") == "stream_sum"]
    # Neither the deterministic arms (which report no usage at all, so cost is an exact $0)
    # nor records written before `cost_usage_source` existed carry a source. Bucket them as
    # unrecorded rather than assuming either; only `stream_sum` is a ceiling.
    unrecorded_recs = [r for r in recs if r.get("cost_usage_source") is None]
    mean_cost_env = (
        sum(float(r.get("cost_usd") or 0.0) for r in env_recs) / len(env_recs) if env_recs else None
    )

    unit_outcomes = {
        f"{r['unit_id']}__r{r.get('repeat', 1)}": (bool(r["root_cause_tp"]) if r["is_positive"] else not bool(r["fp"]))
        for r in recs
    }
    # A unit that never produced a scan (timeout, runner_error, compile failure) scores zero
    # findings. On a negative that reads as a correct TN and on a positive as a miss, but it is
    # not evidence the arm looked. Keeping the ok-subset separately lets the paired cross-model
    # test pair only on units both models actually scanned, instead of counting mutual silence
    # as agreement.
    unit_scanned = {
        f"{r['unit_id']}__r{r.get('repeat', 1)}": (r.get("prediction_status") in (None, "ok"))
        for r in recs
    }

    # The declared alias is not the model that answered: behind a proxy, `--model sonnet` can be
    # served by a cheaper backend. Record what actually answered so a table row cannot claim a
    # model the run never touched. `None` means the record predates route capture — unverified,
    # not "sonnet".
    served_models = dict(collections.Counter(
        str(r.get("served_model")) for r in recs
    ))
    served_set = {m for m in served_models if m not in ("None", "")}
    declared = meta.get("model")
    model_mismatch = bool(served_set) and declared not in served_set

    return {
        "run_id": meta.get("run_id"),
        "arm": meta.get("arm"),
        "runner": meta.get("runner"),
        "model": meta.get("model"),
        "served_models": served_models,
        "served_model_mismatch": model_mismatch,
        "created_at": meta.get("created_at"),
        "model_cutoff": meta.get("model_cutoff"),
        "blind_names": bool(meta.get("blind_names", False)),
        "portability_subset": bool(meta.get("portability_subset", False)),
        "pilot": bool(meta.get("pilot", False)),
        "total_scored": total_n,
        "status_counts": status_counts,
        "unscanned_units": unscanned,
        "n_pos": n_pos,
        "tp": tp,
        "contract_only_tp": c_tp,
        "recall": round(rec, 6),
        "recall_ci95": list(wilson_ci(tp, n_strict)),
        "strict_scorable": n_strict,
        "root_cause_tp": rc_tp,
        "root_cause_recall": round(rc_rec, 6),
        "root_cause_recall_ci95": list(wilson_ci(rc_tp, n_pos)),
        "n_neg": n_neg,
        "fp": fp,
        "fp_gate_confirmed": fp_gate,
        "fpr": round(fpr, 6),
        "fpr_ci95": list(wilson_ci(fp, n_neg)),
        "precision_1to1": round(prec_bal, 6),
        "f1_1to1": round(f1_bal, 6),
        "bayes_precision_5pct": bayes_precision(rc_rec, fpr, 0.05),
        "bayes_precision_10pct": bayes_precision(rc_rec, fpr, 0.10),
        "mean_cost_usd": round(mean_cost, 4),
        "mean_cost_usd_envelope_only": round(mean_cost_env, 4) if mean_cost_env is not None else None,
        "cost_envelope_units": len(env_recs),
        "cost_ceiling_units": len(ceiling_recs),
        "cost_unrecorded_units": len(unrecorded_recs),
        "cost_bases": dict(collections.Counter(
            str(r.get("cost_basis") or "unrecorded") for r in recs
        )),
        "mean_duration_sec": round(mean_sec, 2),
        "refusals": refusals,
        "by_year": by_year,
        "pre_cutoff": {"tp": pre_k, "n": pre_n, "recall": round(pre_k / pre_n, 6) if pre_n else None},
        "post_cutoff": {"tp": post_k, "n": post_n, "recall": round(post_k / post_n, 6) if post_n else None},
        "cohens_kappa": judgments.get("cohens_kappa"),
        "unit_outcomes": unit_outcomes,
        "unit_scanned": unit_scanned,
    }


def _paired_mcnemar(run_a: Dict[str, Any], run_b: Dict[str, Any], scanned_only: bool = False) -> Dict[str, Any]:
    oa = run_a.get("unit_outcomes") or {}
    ob = run_b.get("unit_outcomes") or {}
    shared = sorted(set(oa.keys()) & set(ob.keys()))
    if scanned_only:
        # A unit neither run actually scanned cannot testify that the two models agree. Pairing
        # on uncovered units counts mutual silence as concordance and drives p toward 1.
        sa = run_a.get("unit_scanned") or {}
        sb = run_b.get("unit_scanned") or {}
        shared = [k for k in shared if sa.get(k) and sb.get(k)]
    b = sum(1 for k in shared if oa[k] and not ob[k])  # A correct, B wrong
    c = sum(1 for k in shared if not oa[k] and ob[k])  # A wrong, B correct
    return {
        "n_shared": len(shared),
        "a_only_correct": b,
        "b_only_correct": c,
        "p_value": mcnemar_exact_p(b, c),
    }


def _cross_model_pairs(runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Paired McNemar for the same arm scored under two different served models.

    Cross-model portability is only meaningful as a *paired* test: the same units, the same
    arm, two backends. Comparing two models' unpaired means confounds the model with which
    units each run happened to cover. This pairs runs on the unit keys they share (a unit
    scored only by one model cannot contribute) and reports the two discordant counts so a
    reader sees how many units actually moved. Runs are matched on served model — not the
    declared alias — because a proxy can serve a different backend than requested.
    """
    by_group: Dict[Tuple[str, str], List[Dict[str, Any]]] = collections.defaultdict(list)
    for r in runs:
        if not r.get("unit_outcomes"):
            continue
        served = sorted(m for m in (r.get("served_models") or {}) if m not in ("None", ""))
        model_key = served[0] if served else str(r.get("model") or "unknown")
        by_group[(str(r.get("arm")), model_key)].append(r)

    pairs: Dict[str, Any] = {}
    for arm in sorted({k[0] for k in by_group}):
        models = sorted(k[1] for k in by_group if k[0] == arm)
        # One representative per (arm, model): the most complete run, mirroring _pick_one_per_key.
        reps = {}
        for model in models:
            reps[model] = max(
                by_group[(arm, model)],
                key=lambda r: (int(r.get("total_scored") or 0), str(r.get("created_at") or "")),
            )
        for i in range(len(models)):
            for j in range(i + 1, len(models)):
                a_model, b_model = models[i], models[j]
                stat = _paired_mcnemar(reps[a_model], reps[b_model], scanned_only=True)
                if stat["n_shared"] == 0:
                    continue
                a_scanned = sum(1 for v in (reps[a_model].get("unit_scanned") or {}).values() if v)
                b_scanned = sum(1 for v in (reps[b_model].get("unit_scanned") or {}).values() if v)
                pairs[f"arm_{arm}__{a_model}_vs_{b_model}"] = {
                    "arm": arm,
                    "model_a": a_model,
                    "model_b": b_model,
                    "model_a_scanned": a_scanned,
                    "model_b_scanned": b_scanned,
                    **stat,
                }
    return pairs


def _pick_one_per_key(
    runs: List[Dict[str, Any]], key_fn
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Keep one run per key, preferring the most complete and then the most recent.

    A table row must correspond to exactly one run. Several directories can share an arm
    (pilots, abandoned launches, resumed runs), and stacking them would let one arm occupy
    three rows of Table 1. Preference order: non-pilot before pilot, more scored records
    before fewer, later `created_at` before earlier, then `run_id` for a total order so the
    choice is reproducible from the committed directories alone.
    """
    groups: Dict[Any, List[Dict[str, Any]]] = collections.defaultdict(list)
    for r in runs:
        groups[key_fn(r)].append(r)

    def _rank(r: Dict[str, Any]) -> Tuple[int, int, str, str]:
        return (
            0 if r.get("pilot") else 1,
            int(r.get("total_scored") or 0),
            str(r.get("created_at") or ""),
            str(r.get("run_id") or ""),
        )

    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    for _, group in groups.items():
        ordered = sorted(group, key=_rank, reverse=True)
        kept.append(ordered[0])
        for r in ordered[1:]:
            dropped.append(
                {
                    "run_id": r.get("run_id"),
                    "arm": r.get("arm"),
                    "model": r.get("model"),
                    "total_scored": r.get("total_scored"),
                    "pilot": r.get("pilot"),
                    "reason": f"superseded by {ordered[0].get('run_id')} for the same key",
                }
            )
    return kept, dropped


def build_summary(results_dirs: List[Path]) -> Dict[str, Any]:
    runs: List[Dict[str, Any]] = []
    for d in results_dirs:
        meta_p = d / "run_meta.json"
        judg_p = d / "judgments.json"
        if not (meta_p.is_file() and judg_p.is_file()):
            continue
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        judg = json.loads(judg_p.read_text(encoding="utf-8"))
        runs.append(_aggregate_run(meta, judg))

    table1_runs, t1_dropped = _pick_one_per_key(
        [r for r in runs if not r["portability_subset"] and not r["blind_names"]],
        key_fn=lambda r: str(r.get("arm")),
    )
    table1_runs = sorted(table1_runs, key=lambda x: str(x.get("arm")))
    table2_runs, t2_dropped = _pick_one_per_key(
        [r for r in runs if r["portability_subset"]],
        key_fn=lambda r: (str(r.get("model")), str(r.get("arm"))),
    )
    table2_runs = sorted(table2_runs, key=lambda x: (str(x.get("model")), str(x.get("arm"))))
    blind_runs = [r for r in runs if r["blind_names"]]

    # Strip internal unit_outcomes from emitted JSON summary but compute paired McNemar first
    t1_by_arm = {r["arm"]: r for r in table1_runs}
    mcnemar_pairs: Dict[str, Any] = {}
    for a_key, b_key in (("C", "D"), ("B", "D"), ("A", "D")):
        if a_key in t1_by_arm and b_key in t1_by_arm:
            mcnemar_pairs[f"arm_{a_key}_vs_{b_key}"] = _paired_mcnemar(t1_by_arm[a_key], t1_by_arm[b_key])

    clean_runs = [{k: v for k, v in r.items() if k != "unit_outcomes"} for r in runs]
    return {
        "schema_version": "1.0.0",
        "table1_core_ablation": [{k: v for k, v in r.items() if k != "unit_outcomes"} for r in table1_runs],
        "table2_model_portability": [{k: v for k, v in r.items() if k != "unit_outcomes"} for r in table2_runs],
        "cross_model_pairs": _cross_model_pairs(runs),
        "name_blinded_runs": [{k: v for k, v in r.items() if k != "unit_outcomes"} for r in blind_runs],
        "paired_mcnemar": mcnemar_pairs,
        "superseded_runs": t1_dropped + t2_dropped,
        "all_runs": clean_runs,
    }


def render_summary_md(summary: Dict[str, Any]) -> str:
    lines = ["# Invariant Auditor Benchmark Summary", ""]

    def _emit_table(title: str, rows: List[Dict[str, Any]]) -> None:
        lines.extend([f"## {title}", ""])
        if not rows:
            lines.extend(["_No completed runs in this group yet._", ""])
            return
        lines.extend(
            [
                "| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | 1:1 F1 | Bayes Prec @5% | Mean Cost | Mean Time |",
                "|---|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for r in rows:
            # A dagger marks an arm whose mean cost includes at least one stream-sum ceiling,
            # so a table cell never reads as a fully measured figure when it is not.
            cost_cell = f"${r['mean_cost_usd']:.2f}"
            if r.get("cost_ceiling_units"):
                cost_cell += f"†({r['cost_ceiling_units']})"
            rc_cell = _fmt_pct_ci(r['root_cause_tp'], r['n_pos'])
            if r.get("unscanned_units"):
                rc_cell += f"‡({r['unscanned_units']})"
            # Report the model that actually answered. A proxy can serve a different backend than
            # the requested alias; showing only the alias would attribute results to a model the
            # run never called. `§` marks a declared/served mismatch.
            served = sorted(m for m in (r.get("served_models") or {}) if m not in ("None", ""))
            if r.get("served_model_mismatch"):
                model_cell = f"`{r['model']}`§ served {', '.join(f'`{m}`' for m in served)}"
            else:
                model_cell = f"`{r['model']}`"
            lines.append(
                f"| Arm {r['arm']} | {model_cell} | {rc_cell} | "
                f"{_fmt_pct_ci(r['tp'], r['strict_scorable'])} | {_fmt_pct_ci(r['fp'], r['n_neg'])} | "
                f"{r['f1_1to1'] * 100:.1f}% | "
                f"{r['bayes_precision_5pct'] * 100:.1f}% | {cost_cell} | {r['mean_duration_sec']:.1f}s |"
            )
        lines.append("")
        if any(r.get("served_model_mismatch") for r in rows):
            lines.append(
                "_A model cell marked `§` means the run was launched under one alias but the "
                "proxy served a different backend (`served_models` in `summary.json` names it). "
                "The results belong to the served model, not the declared alias; published "
                "attribution must use the served model._"
            )
            lines.append("")
        lines.append(
            "_Root-cause recall = Crit/High on the labeled root contract and function; the highest bar the "
            "labels substantiate. Strict recall is measured only over the units whose label defines a "
            "mechanism (`strict_defined`) — `mechanism_class: needs_review` units have no defined "
            "mechanism, so strict TP is undefined for them, not zero. Denominator shown is that scorable "
            "subset; do not report strict recall over all positives._"
        )
        lines.append("")
        lines.append(
            "_Mean Cost is over all units and includes timeout units, whose cost is a stream-sum "
            "ceiling rather than a measured figure (no result envelope arrives). A cost marked "
            "`†(n)` includes `n` such ceiling units; the unmarked mean is fully measured. "
            "`mean_cost_usd_envelope_only` in `summary.json` is the measured-only mean._"
        )
        lines.append("")
        lines.append(
            "_A recall cell marked `‡(n)` includes `n` units whose run produced no scan "
            "(`compile_failed`, `no_contracts_analyzed`, `skipped_no_local_source`, "
            "`skipped_clone_timeout`). Those units score zero findings, so they lower the recall "
            "denominator's numerator without being a claim that the arm looked and found nothing. "
            "`skipped_clone_timeout` specifically means the source clone exceeded its network "
            "budget — a harness/environment failure, not evidence the target is clean or invisible. "
            "`status_counts` in each aggregate names every status present._"
        )
        lines.append("")

    _emit_table("Table 1 — Core 4-Arm Ablation (Single Harness: `claude`)", summary["table1_core_ablation"])
    _emit_table("Table 2 — Cross-Model Portability (20-Unit Subset, Single Harness: `claude`)", summary["table2_model_portability"])

    if summary["paired_mcnemar"]:
        lines.extend(["## Paired McNemar Tests (Table 1)", "", "| Comparison | Shared Units | A-only | B-only | Two-sided p |", "|---|---:|---:|---:|---:|"])
        for label, m in sorted(summary["paired_mcnemar"].items()):
            lines.append(
                f"| `{label}` | {m['n_shared']} | {m['a_only_correct']} | {m['b_only_correct']} | `{m['p_value']:.4g}` |"
            )
        lines.append("")

    if summary.get("cross_model_pairs"):
        lines.extend(
            [
                "## Cross-Model Paired McNemar (same arm, two served models)",
                "",
                "The same arm scored by two different backends, paired only on units **both** "
                "runs actually scanned (`status == ok`). A unit that timed out or errored on "
                "either side is excluded: it produced zero findings, which would otherwise read "
                "as a correct true-negative (or a miss) and count mutual silence as agreement. "
                "`Shared Units` is therefore the coverage intersection, the only denominator on "
                "which a cross-model correctness claim is valid.",
                "",
                "| Comparison | model A | A scanned | model B | B scanned | Shared Units | A-only correct | B-only correct | Two-sided p |",
                "|---|---|---:|---|---:|---:|---:|---:|---:|",
            ]
        )
        for label, m in sorted(summary["cross_model_pairs"].items()):
            lines.append(
                f"| `{m['arm']}` | `{m['model_a']}` | {m.get('model_a_scanned', '—')} | "
                f"`{m['model_b']}` | {m.get('model_b_scanned', '—')} | {m['n_shared']} | "
                f"{m['a_only_correct']} | {m['b_only_correct']} | `{m['p_value']:.4g}` |"
            )
        lines.append("")
        lines.append(
            "_`A/B scanned` are each model's own scanned-unit count; `Shared Units` is the "
            "intersection. When `Shared Units` is far below either scanned count the two runs "
            "cover mostly different units and the paired test has little to say — report the "
            "coverage gap, not the p-value. A large p-value on a healthy intersection means "
            "correctness did not differ between backends on the units both handled; it does not "
            "prove the models are equal._"
        )
        lines.append("")
    return "\n".join(lines)


def render_summary_tex(summary: Dict[str, Any]) -> str:
    lines = [
        "% Auto-generated by benchmarks/summarize.py — do not edit manually",
        "\\begin{table}[t]",
        "\\centering",
        "\\caption{Core 4-Arm Ablation (Table 1, Single Harness \\texttt{claude})}",
        "\\begin{tabular}{llrrrrr}",
        "\\toprule",
        "Arm & Model & Root-Cause Recall & Strict Recall & FPR & 1:1 F1 & Cost/Unit \\\\",
        "\\midrule",
    ]
    for r in summary["table1_core_ablation"]:
        rc_p = (100.0 * r["root_cause_tp"] / r["n_pos"]) if r["n_pos"] else 0.0
        rec_p = (100.0 * r["tp"] / r["strict_scorable"]) if r["strict_scorable"] else 0.0
        fpr_p = (100.0 * r["fp"] / r["n_neg"]) if r["n_neg"] else 0.0
        rc_cell = f"{rc_p:.1f}\\%"
        if r.get("unscanned_units"):
            rc_cell += "^{\\ddagger}"
        cost_cell = f"\\${r['mean_cost_usd']:.2f}"
        if r.get("cost_ceiling_units"):
            cost_cell += "^{\\dagger}"
        # A paper table must not attribute results to a model the run never called.
        served = sorted(m for m in (r.get("served_models") or {}) if m not in ("None", ""))
        if r.get("served_model_mismatch"):
            model_cell = f"\\texttt{{{r['model']}}}^{{\\S}}\\,\\texttt{{{served[0] if served else '?'}}}"
        else:
            model_cell = f"\\texttt{{{r['model']}}}"
        lines.append(
            f"Arm {r['arm']} & {model_cell} & {rc_cell} & {rec_p:.1f}\\% & {fpr_p:.1f}\\% & "
            f"{r['f1_1to1'] * 100:.1f}\\% & {cost_cell} \\\\"
        )
    lines.extend(["\\bottomrule", "\\end{tabular}", "\\end{table}", ""])
    if any(r.get("served_model_mismatch") for r in summary["table1_core_ablation"]):
        lines.extend(
            [
                "% \\S: the run was launched under the declared alias but the proxy served the",
                "% model named beside it. The results belong to the served model; publish that",
                "% attribution, not the alias.",
                "",
            ]
        )
    if any(r.get("cost_ceiling_units") for r in summary["table1_core_ablation"]):
        lines.extend(
            [
                "% \\dagger: mean cost includes at least one unit whose cost is a stream-sum",
                "% ceiling (timeout, no result envelope), not a measured figure.",
                "",
            ]
        )
    if any(r.get("unscanned_units") for r in summary["table1_core_ablation"]):
        lines.extend(
            [
                "% \\ddagger: recall denominator includes at least one unit whose run produced no",
                "% scan (compile_failed / no_contracts_analyzed / skipped_no_local_source /",
                "% skipped_clone_timeout). It scores zero findings, which is not the same as an arm",
                "% that looked and found nothing. skipped_clone_timeout is a harness/network failure.",
                "",
            ]
        )

    if summary["table2_model_portability"]:
        lines.extend(
            [
                "\\begin{table}[t]",
                "\\centering",
                "\\caption{Cross-Model Portability on 20-Unit Subset (Table 2, Single Harness \\texttt{claude})}",
                "\\begin{tabular}{llrrrrr}",
                "\\toprule",
                "Arm & Model & Root-Cause Recall & Strict Recall & FPR & 1:1 F1 & Cost/Unit \\\\",
                "\\midrule",
            ]
        )
        for r in summary["table2_model_portability"]:
            # Same tiers as Table 1: headline root-cause recall, strict recall over the
            # scorable subset only, so no row divides strict TP by units that lack a mechanism.
            rc_p = (100.0 * r["root_cause_tp"] / r["n_pos"]) if r["n_pos"] else 0.0
            rec_p = (100.0 * r["tp"] / r["strict_scorable"]) if r["strict_scorable"] else 0.0
            fpr_p = (100.0 * r["fp"] / r["n_neg"]) if r["n_neg"] else 0.0
            rc_cell = f"{rc_p:.1f}\\%"
            if r.get("unscanned_units"):
                rc_cell += "^{\\ddagger}"
            cost_cell = f"\\${r['mean_cost_usd']:.2f}"
            if r.get("cost_ceiling_units"):
                cost_cell += "^{\\dagger}"
            lines.append(
                f"Arm {r['arm']} & \\texttt{{{r['model']}}} & {rc_cell} & {rec_p:.1f}\\% & "
                f"{fpr_p:.1f}\\% & {r['f1_1to1'] * 100:.1f}\\% & {cost_cell} \\\\"
            )
        lines.extend(["\\bottomrule", "\\end{tabular}", "\\end{table}", ""])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize Invariant Auditor Benchmark Runs")
    parser.add_argument("--results-dirs", nargs="+", required=True, help="Scored run directories")
    parser.add_argument("--output-json", default="benchmarks/results/summary.json", help="Summary JSON path")
    parser.add_argument("--output-md", default="benchmarks/results/SUMMARY.md", help="Summary Markdown path")
    parser.add_argument("--output-tex", default="benchmarks/results/tables.tex", help="Summary LaTeX tables path")
    parser.add_argument("--verify", action="store_true", help="Fail if regenerated JSON differs from --output-json")
    args = parser.parse_args()

    dirs = [(REPO_ROOT / p) if not Path(p).is_absolute() else Path(p) for p in args.results_dirs]
    summary = build_summary(dirs)

    out_json = (REPO_ROOT / args.output_json) if not Path(args.output_json).is_absolute() else Path(args.output_json)
    out_md = (REPO_ROOT / args.output_md) if not Path(args.output_md).is_absolute() else Path(args.output_md)
    out_tex = (REPO_ROOT / args.output_tex) if not Path(args.output_tex).is_absolute() else Path(args.output_tex)

    if args.verify:
        if not out_json.is_file():
            raise SystemExit(f"[FAIL] Cannot verify: missing {out_json}")
        existing = json.loads(out_json.read_text(encoding="utf-8"))
        if existing != summary:
            raise SystemExit(f"[FAIL] Drift detected between {out_json} and regenerated summary!")
        label = out_json.relative_to(REPO_ROOT) if out_json.is_relative_to(REPO_ROOT) else out_json
        print(f"[PASS] Zero drift verified for {label}")
        return

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    out_md.write_text(render_summary_md(summary), encoding="utf-8")
    out_tex.write_text(render_summary_tex(summary), encoding="utf-8")
    print(f"[OK] Wrote {out_json}, {out_md}, and {out_tex} ({len(summary['all_runs'])} runs)")


if __name__ == "__main__":
    main()

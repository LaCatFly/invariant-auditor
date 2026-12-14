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
from typing import Any, Dict, List, Optional, Set, Tuple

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


def _unit_ym(r: Dict[str, Any]) -> Optional[str]:
    """Incident month for a scored record as 'YYYY-MM', or None when unknown.

    Falls back to the year stratum's December so a unit with a year but no month still lands
    on the correct side of a coarser cutoff rather than being dropped from both buckets.
    """
    dt = str(r.get("date") or "")
    if len(dt) >= 7 and dt[:4].isdigit():
        return dt[:7]
    yr = str(r.get("year_stratum") or "")
    return f"{yr}-12" if yr.isdigit() else None


def _fmt_pct_ci(k: int, n: int) -> str:
    if n == 0:
        return "—"
    p = 100.0 * k / n
    lo, hi = wilson_ci(k, n)
    return f"{p:.1f}% [{lo * 100:.1f}–{hi * 100:.1f}%]"


def _loc_quartiles(neg_recs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """FPR stratified by code size, in equal-count LOC quartiles.

    A reader must be able to rule out that a false-positive rate is just a code-size or
    code-quality artifact. Units with no cached source (github_repo POS-AUDIT/NEG units) carry
    `loc: None` and are excluded here, not bucketed as zero. Buckets are rank-based so the
    strata stay balanced when LOC is heavily skewed.
    """
    with_loc = sorted(
        (r for r in neg_recs if isinstance(r.get("loc"), int) and r["loc"] > 0),
        key=lambda r: r["loc"],
    )
    n = len(with_loc)
    if n == 0:
        return []
    n_q = min(4, n)
    out: List[Dict[str, Any]] = []
    for q in range(n_q):
        lo_i = (q * n) // n_q
        hi_i = ((q + 1) * n) // n_q
        bucket = with_loc[lo_i:hi_i]
        if not bucket:
            continue
        k = sum(1 for r in bucket if r.get("fp"))
        m = len(bucket)
        out.append(
            {
                "quartile": q + 1,
                "loc_min": bucket[0]["loc"],
                "loc_max": bucket[-1]["loc"],
                "fp": k,
                "n": m,
                "fpr": round(k / m, 6),
                "fpr_ci95": list(wilson_ci(k, m)),
                "bayes_precision_1pct": None,  # filled by caller where recall is in scope
            }
        )
    return out


def _fpr_by_category(neg_recs: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """FPR per negative unit type, the only audit-status signal in the corpus.

    The manifest carries no audited/unaudited boolean, so the honest axis is the negative's
    type: `NEG-HARDENED` (audited upstream release), `NEG-TWIN` (post-audit mitigation fork),
    `NEG-MATCHED` (live deployed, audit status unknown). Reporting per type keeps the code-size
    and audit-provenance differences visible instead of pooling them into one FPR.
    """
    by_cat: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for r in neg_recs:
        by_cat[str(r.get("category") or "unknown")].append(r)
    out: Dict[str, Dict[str, Any]] = {}
    for cat in sorted(by_cat):
        rows = by_cat[cat]
        k = sum(1 for r in rows if r.get("fp"))
        m = len(rows)
        out[cat] = {"fp": k, "n": m, "fpr": round(k / m, 6), "fpr_ci95": list(wilson_ci(k, m))}
    return out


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
    proof_path_unavailable = sum(1 for r in pos if r.get("proof_path_unavailable"))
    gate_forged_pos = sum(1 for r in pos if r.get("gate_forged"))
    gate_forged_neg = sum(1 for r in neg if r.get("gate_forged"))
    # Two negative denominators. `clean` drops units an adjudication confirmed carry a real
    # defect (they are bugs, not true negatives) — the FPR an auditor's precision should use.
    # `documentary-defect` is a defect asserted from source review without an executable
    # fork receipt (the unit has no pinned fork); it leaves the denominator the same way but is
    # counted separately so a reader can see the evidential basis, not just a shrunken pool.
    EXCLUDED_FROM_CLEAN = (
        "plausible-new-bug",
        "out-of-scope",
        "documentary-defect",
        # Adjudicated a false positive that this run failed to emit. Not an FP emission (so it
        # must not sit in the numerator) and not a clean negative (so it must not sit in the
        # denominator) — it is a miss on a known-bad unit.
        "missed-FP",
    )
    clean_neg = [r for r in neg if r.get("adjudication_bucket") not in EXCLUDED_FROM_CLEAN]
    n_clean = len(clean_neg)
    fp_clean = sum(1 for r in clean_neg if r.get("fp"))
    fpr_clean = fp_clean / n_clean if n_clean else 0.0
    documentary_neg = sum(1 for r in neg if r.get("adjudication_bucket") == "documentary-defect")
    # Gate coverage: how many units could actually be checked against pinned chain state. A gate
    # claim on a unit with no fork block is the model's self-report; only a pinned unit lets the
    # harness falsify it. Reported per side because the two sides differ sharply.
    fork_pos = sum(1 for r in pos if r.get("has_fork"))
    fork_neg = sum(1 for r in neg if r.get("has_fork"))
    fork_temporal_neg = sum(1 for r in neg if r.get("fork_pin_temporal_match"))
    gate_hit_neg = sum(1 for r in neg if r.get("gate_confirmed_hits", 0) > 0)
    gate_hit_neg_fork_backed_ids = sorted(
        r["unit_id"] for r in neg
        if r.get("gate_confirmed_hits", 0) > 0 and r.get("has_fork")
    )
    # A repo-only unit (no closure address) can still carry a falsifiable gate claim when the
    # agent archived its own PoC during the run: the test runs in-workspace, so no fork is
    # needed. Naming them separately keeps "no fork" from being read as "unverifiable". This is
    # a provenance class, not a verdict — whether the replay actually established anything is
    # read from the sidecar's per-unit bucket, since a reconstructed PoC proves nothing.
    gate_hit_neg_local_ids = sorted(
        r["unit_id"] for r in neg
        if r.get("gate_confirmed_hits", 0) > 0 and not r.get("has_fork")
    )
    gate_hit_neg_fork_backed = len(gate_hit_neg_fork_backed_ids)

    rec = tp / n_strict if n_strict else 0.0
    rc_rec = rc_tp / n_pos if n_pos else 0.0
    fpr = fp / n_neg if n_neg else 0.0
    # Precision/F1/Bayes all pair with the headline root-cause tier so a row never mixes tiers.
    prec_bal = (rc_tp / (rc_tp + fp)) if (rc_tp + fp) > 0 else 0.0
    f1_bal = (2.0 * prec_bal * rc_rec / (prec_bal + rc_rec)) if (prec_bal + rc_rec) > 0 else 0.0

    loc_quartiles = _loc_quartiles(neg)
    for bucket in loc_quartiles:
        bucket["bayes_precision_1pct"] = bayes_precision(rc_rec, bucket["fpr"], 0.01)

    # Year & cutoff strata on positives.
    # `model_cutoff` is "YYYY-MM" or "YYYY-MM-DD"; compare at month granularity so a
    # 2026-07-31 cutoff does not silently pull January-July 2026 units into "post-cutoff".
    cutoff_raw = str(meta.get("model_cutoff") or "")
    cutoff_ym = cutoff_raw[:7] if len(cutoff_raw) >= 7 else None
    by_year: Dict[str, Dict[str, Any]] = {}
    pre_k = pre_n = post_k = post_n = 0
    for yr in ("2024", "2025", "2026"):
        yr_pos = [r for r in pos if str(r.get("year_stratum")) == yr]
        yk = sum(1 for r in yr_pos if r.get("root_cause_tp"))
        yn = len(yr_pos)
        # `recall` is the pooled figure; `recall_provable` removes units whose proof gate could
        # not run (no pinned fork), so a POS-AUDIT-heavy year is not read as an auditor miss.
        provable = [r for r in yr_pos if not r.get("proof_path_unavailable")]
        pk = sum(1 for r in provable if r.get("root_cause_tp"))
        by_year[yr] = {
            "tp": yk,
            "n": yn,
            "recall": round(yk / yn, 6) if yn else None,
            "tp_provable": pk,
            "n_provable": len(provable),
            "recall_provable": round(pk / len(provable), 6) if provable else None,
        }

    # Month-granular pre/post cut. Units are placed by incident `date` (YYYY-MM); a unit with
    # no date falls back to its year stratum boundary so it is never silently dropped.
    cut_pos = [r for r in pos if cutoff_ym is not None and _unit_ym(r) is not None]
    pre = [r for r in cut_pos if _unit_ym(r) < cutoff_ym]
    post = [r for r in cut_pos if _unit_ym(r) >= cutoff_ym]
    pre_k = sum(1 for r in pre if r.get("root_cause_tp"))
    pre_n = len(pre)
    post_k = sum(1 for r in post if r.get("root_cause_tp"))
    post_n = len(post)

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
    # Pooled McNemar over 50/50 prevalence can hide two opposite effects (recall gained on
    # positives vs FPR avoided on negatives). Reporting the two strata separately keeps a
    # significance claim from depending on the corpus's positive/negative balance.
    unit_outcomes_pos = {
        f"{r['unit_id']}__r{r.get('repeat', 1)}": bool(r["root_cause_tp"]) for r in pos
    }
    unit_outcomes_neg = {
        f"{r['unit_id']}__r{r.get('repeat', 1)}": not bool(r["fp"]) for r in neg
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
        "cutoff_basis": meta.get("cutoff_basis"),
        "cutoff_sources": meta.get("cutoff_sources"),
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
        "n_clean_neg": n_clean,
        "fp_clean": fp_clean,
        "fpr_clean": round(fpr_clean, 6),
        "fpr_clean_ci95": list(wilson_ci(fp_clean, n_clean)),
        "documentary_defect_neg": documentary_neg,
        "gate_coverage": {
            "fork_pos": fork_pos,
            "fork_neg": fork_neg,
            "n_pos": n_pos,
            "n_neg": n_neg,
            "fork_temporal_neg": fork_temporal_neg,
            "gate_hit_neg": gate_hit_neg,
            "gate_hit_neg_fork_backed": gate_hit_neg_fork_backed,
            "gate_hit_neg_fork_backed_ids": gate_hit_neg_fork_backed_ids,
            "gate_hit_neg_local_ids": gate_hit_neg_local_ids,
            "fork_pos_by_category": dict(collections.Counter(
                str(r.get("category") or "unknown") for r in pos if r.get("has_fork")
            )),
            "pos_by_category": dict(collections.Counter(
                str(r.get("category") or "unknown") for r in pos
            )),
        },

        "fpr_by_category": _fpr_by_category(neg),
        "fpr_by_loc_quartile": loc_quartiles,
        "proof_path_unavailable": proof_path_unavailable,
        "gate_forged_positives": gate_forged_pos,
        "gate_forged_negatives": gate_forged_neg,
        "precision_1to1": round(prec_bal, 6),
        "f1_1to1": round(f1_bal, 6),
        "bayes_precision_1pct": bayes_precision(rc_rec, fpr, 0.01),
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
        "unit_outcomes_pos": unit_outcomes_pos,
        "unit_outcomes_neg": unit_outcomes_neg,
        "unit_scanned": unit_scanned,
    }


def _paired_mcnemar(
    run_a: Dict[str, Any],
    run_b: Dict[str, Any],
    scanned_only: bool = False,
    outcomes_key: str = "unit_outcomes",
) -> Dict[str, Any]:
    oa = run_a.get(outcomes_key) or {}
    ob = run_b.get(outcomes_key) or {}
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
    mcnemar_pos: Dict[str, Any] = {}
    mcnemar_neg: Dict[str, Any] = {}
    for a_key, b_key in (("C", "D"), ("B", "D"), ("A", "D")):
        if a_key in t1_by_arm and b_key in t1_by_arm:
            ra, rb = t1_by_arm[a_key], t1_by_arm[b_key]
            mcnemar_pairs[f"arm_{a_key}_vs_{b_key}"] = _paired_mcnemar(ra, rb)
            pos_stat = _paired_mcnemar(ra, rb, outcomes_key="unit_outcomes_pos")
            if pos_stat["n_shared"]:
                mcnemar_pos[f"arm_{a_key}_vs_{b_key}"] = pos_stat
            neg_stat = _paired_mcnemar(ra, rb, outcomes_key="unit_outcomes_neg")
            if neg_stat["n_shared"]:
                mcnemar_neg[f"arm_{a_key}_vs_{b_key}"] = neg_stat

    internal_keys = ("unit_outcomes", "unit_outcomes_pos", "unit_outcomes_neg")
    clean_runs = [{k: v for k, v in r.items() if k not in internal_keys} for r in runs]
    return {
        "schema_version": "1.1.0",
        "table1_core_ablation": [{k: v for k, v in r.items() if k not in internal_keys} for r in table1_runs],
        "table2_model_portability": [{k: v for k, v in r.items() if k not in internal_keys} for r in table2_runs],
        "cross_model_pairs": _cross_model_pairs(runs),
        "name_blinded_runs": [{k: v for k, v in r.items() if k not in internal_keys} for r in blind_runs],
        "paired_mcnemar": mcnemar_pairs,
        "paired_mcnemar_positives": mcnemar_pos,
        "paired_mcnemar_negatives": mcnemar_neg,
        "superseded_runs": t1_dropped + t2_dropped,
        "all_runs": clean_runs,
    }


def _emit_fpr_strata(rows: List[Dict[str, Any]]) -> List[str]:
    """FPR by code-size quartile and by negative type, per arm with data."""
    out: List[str] = []
    have = [r for r in rows if r.get("fpr_by_loc_quartile") or r.get("fpr_by_category")]
    if not have:
        return out
    out.extend(["## Stratified FPR (Table 1 arms)", ""])
    for r in have:
        qrows = r.get("fpr_by_loc_quartile") or []
        if qrows:
            out.extend(
                [
                    f"**Arm {r['arm']} — FPR by Solidity LOC quartile** "
                    f"(units with cached source only):",
                    "",
                    "| Quartile | LOC range | FP / N | FPR (95% CI) |",
                    "|---|---|---:|---|",
                ]
            )
            for q in qrows:
                out.append(
                    f"| Q{q['quartile']} | {q['loc_min']}–{q['loc_max']} | "
                    f"{q['fp']} / {q['n']} | {_fmt_pct_ci(q['fp'], q['n'])} |"
                )
            out.append("")
        catrows = r.get("fpr_by_category") or {}
        if catrows:
            out.extend(
                [
                    f"**Arm {r['arm']} — FPR by negative type**:",
                    "",
                    "| Negative type | FP / N | FPR (95% CI) |",
                    "|---|---:|---|",
                ]
            )
            for cat in sorted(catrows):
                c = catrows[cat]
                out.append(f"| `{cat}` | {c['fp']} / {c['n']} | {_fmt_pct_ci(c['fp'], c['n'])} |")
            out.append("")
    out.append(
        "_The corpus carries no audited/unaudited boolean, so negative *type* is the only "
        "audit-provenance axis: `NEG-HARDENED` is an audited upstream release, `NEG-TWIN` a "
        "post-audit mitigation fork, `NEG-MATCHED` a live deployment of unknown audit status. "
        "Quartiles use only units with cached source; github-repo units have no LOC here._"
    )
    out.append("")
    return out


def _emit_cutoff_strata(rows: List[Dict[str, Any]]) -> List[str]:
    """Root-cause recall split at the recorded model cutoff, month-granular per unit date."""
    have = [r for r in rows if r.get("model_cutoff") and r.get("pre_cutoff")]
    if not have:
        return []
    out: List[str] = ["## Pre/Post Cutoff Recall (month-granular, by incident date)", ""]
    basis = have[0].get("cutoff_basis") or "unspecified"
    cutoff = have[0].get("model_cutoff")
    out.append(
        f"Model cutoff `{cutoff}` (basis: `{basis}`). Units are placed by incident month; a "
        "cutoff mid-year splits that year's units, not the whole year. A unit dated on/after the "
        "cutoff is guaranteed post-**release** — a safe upper bound on training data, not proof it "
        "was post-training (the vendor publishes no knowledge cutoff)."
    )
    out.append("")
    out.extend(["| Arm | Pre-cutoff TP / N | Pre Recall | Post-cutoff TP / N | Post Recall |", "|---|---:|---:|---:|---:|"])
    for r in have:
        pre, post = r["pre_cutoff"], r["post_cutoff"]
        out.append(
            f"| Arm {r['arm']} | {pre['tp']} / {pre['n']} | {_fmt_pct_ci(pre['tp'], pre['n'])} | "
            f"{post['tp']} / {post['n']} | {_fmt_pct_ci(post['tp'], post['n'])} |"
        )
    out.append("")
    return out


def _gate_replay_coverage() -> Dict[str, Any]:
    """What the gate replay established, keyed by unit.

    Returns `run_id`, `date`, `retracted_ids`, `replayed_ids`, `run_ids`, `survived_ids` and
    `inconclusive_ids`.

    Survival and inconclusiveness must stay apart. A replay can only test the agent's own
    artifact; when that artifact was never archived, replaying a PoC the auditor reconstructed
    from the finding text proves the mechanism is expressible, not that the agent's gate receipt
    was real. Counting those as survivors would credit the gate with a check nobody performed.
    """
    empty = {
        "run_id": None, "date": None, "retracted_ids": set(), "replayed_ids": set(),
        "run_ids": [], "survived_ids": set(), "inconclusive_ids": set(),
    }
    path = REPO_ROOT / "benchmarks" / "gate_replay.json"
    if not path.is_file():
        return empty
    replay = json.loads(path.read_text(encoding="utf-8"))
    units = replay.get("units", [])
    # A replay can grow past its first run; each unit records the run that retracted it, and
    # the top-level `replay_runs` lists them all. Falling back to `replay_run` keeps the older
    # single-run sidecar readable.
    runs = replay.get("replay_runs") or (
        [replay["replay_run"]] if replay.get("replay_run") else []
    )
    return {
        "run_id": replay.get("replay_run"),
        "date": replay.get("replayed_on"),
        "retracted_ids": {u["unit_id"] for u in units if u.get("gate_claim_retracted")},
        "replayed_ids": {u["unit_id"] for u in units},
        "run_ids": runs,
        "survived_ids": {u["unit_id"] for u in units if u.get("replay_bucket") == "gate-survived"},
        "inconclusive_ids": {
            u["unit_id"] for u in units if str(u.get("replay_bucket", "")).startswith("inconclusive")
        },
    }


def _survives_cell(fork_backed: int, retracted: int, untested: int = 0,
                   local_survived: int = 0, local_inconclusive: int = 0) -> str:
    """Gate hits still standing after replay; `n/a` when nothing was replayable.

    Zero and not-applicable are different claims. An arm with nothing the replay could test
    never had a claim, so writing `0` there reads as "checked, all retracted". The same holds
    one level down: a fork-backed hit the replay never re-ran is untested, not a survivor, so
    it is named separately instead of inflating the count.

    `local_survived` counts hits reproduced from a PoC the agent archived during its own run,
    which needs no fork. `local_inconclusive` counts hits whose PoC was never archived; those
    are reported as untested rather than folded into the survivor count.
    """
    if not fork_backed and not local_survived and not local_inconclusive:
        return "n/a"
    tested = fork_backed - untested
    survived = max(tested - retracted, 0)
    local = f" + {local_survived} local" if local_survived else ""
    local += f" ({local_inconclusive} inconclusive)" if local_inconclusive else ""
    if untested:
        return f"{survived} of {tested} tested ({untested} untested){local}"
    return f"{survived}{local}"


def _emit_gate_coverage(rows: List[Dict[str, Any]]) -> List[str]:
    """Report what the fail-closed gate could actually be checked against, per arm.

    A gate claim on an unpinned unit is the auditor's self-report: nothing in the harness can
    falsify it. Showing the pinned fraction keeps the claim scoped to what was verified rather
    than implying the gate was replayed on every unit.
    """
    have = [r for r in rows if r.get("gate_coverage")]
    if not have:
        return []
    # A replay can retract a fork-backed gate hit: the pinned state no longer reproduces it. The
    # counts below come from the published judgments, so without this the summary would keep
    # asserting a gate claim that a later run refuted.
    replay = _gate_replay_coverage()
    retracted, replayed_ids = replay["retracted_ids"], replay["replayed_ids"]
    replay_run, replay_date = replay["run_id"], replay["date"]
    out = [
        "## Gate coverage — what the fail-closed gate could be checked against",
        "",
        "The gate is only falsifiable where a unit has pinned chain state. Elsewhere a "
        "`gate_confirmed_hits` count is the auditor's own claim; it cannot be replayed.",
        "",
        "| Arm | Positives with pinned fork | Negatives with pinned fork | Negatives temporally matched | Gate-hit negatives | of those, fork-backed | surviving replay |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in have:
        g = r["gate_coverage"]
        # Only a hit this arm actually produced, on a unit the replay actually re-ran, can be
        # retracted. Counting every replay row against every arm would understate an arm whose
        # fork-backed hits lie outside the replay's unit set. A fork-backed hit outside that set
        # is untested, not survived, so it is counted apart rather than credited to the gate.
        arm_fork_ids = set(g.get("gate_hit_neg_fork_backed_ids") or ())
        arm_retracted = len(arm_fork_ids & set(retracted))
        arm_untested = len(arm_fork_ids - replayed_ids)
        arm_local_ids = set(g.get("gate_hit_neg_local_ids") or ()) & replayed_ids
        arm_local_ok = arm_local_ids & replay["survived_ids"]
        arm_local_bad = arm_local_ids & replay["inconclusive_ids"]
        survives = _survives_cell(
            g["gate_hit_neg_fork_backed"], arm_retracted, arm_untested,
            len(arm_local_ok), len(arm_local_bad),
        )
        out.append(
            f"| Arm {r['arm']} | {g['fork_pos']} / {g['n_pos']} | {g['fork_neg']} / {g['n_neg']} | "
            f"{g['fork_temporal_neg']} | {g['gate_hit_neg']} | {g['gate_hit_neg_fork_backed']} | "
            f"{survives} |"
        )
    out.append("")
    for r in have:
        g = r["gate_coverage"]
        unpinned = g["gate_hit_neg"] - g["gate_hit_neg_fork_backed"]
        local_ids = set(g.get("gate_hit_neg_local_ids") or ())
        arm_local_ok = local_ids & replay["survived_ids"]
        arm_local_bad = local_ids & replay["inconclusive_ids"]
        arm_local_untested = local_ids - replayed_ids
        if not unpinned and not arm_local_untested:
            continue
        arm_fork_ids = set(g.get("gate_hit_neg_fork_backed_ids") or ())
        arm_retracted = len(arm_fork_ids & set(retracted))
        arm_untested = len(arm_fork_ids - replayed_ids)
        parts = []
        if g["gate_hit_neg_fork_backed"]:
            parts.append(
                f"Of the {g['gate_hit_neg_fork_backed']} fork-backed, {arm_retracted} "
                f"reproduced nothing on replay"
            )
        if arm_untested:
            parts.append(
                f"{arm_untested} fork-backed ({', '.join(sorted(arm_fork_ids - replayed_ids))}) "
                f"has a pin but was never re-run, so it is untested rather than standing"
            )
        if arm_local_ok:
            n = len(arm_local_ok)
            parts.append(
                f"{n} repo-only ({', '.join(sorted(arm_local_ok))}) "
                f"{'archived its own PoC' if n == 1 else 'archived their own PoCs'} during the "
                f"scored run, so the replay tested the agent's artifact with no fork — and it "
                f"reproduced"
            )
        if arm_local_bad:
            n = len(arm_local_bad)
            parts.append(
                f"{n} repo-only ({', '.join(sorted(arm_local_bad))}) never archived a PoC, and "
                f"the file in {'its' if n == 1 else 'their'} workspace was reconstructed by the "
                f"auditor afterward, so {'it is' if n == 1 else 'they are'} inconclusive rather "
                f"than survived: replaying a PoC written from the finding text only shows the "
                f"mechanism is expressible, not that the gate receipt was real"
            )
        if arm_local_untested:
            parts.append(
                f"{len(arm_local_untested)} repo-only "
                f"({', '.join(sorted(arm_local_untested))}) was never re-run"
            )
        out.append(
            f"_**Arm {r['arm']}**: {g['gate_hit_neg']} negatives carry a gate-confirmed hit. "
            + (" ".join(p + "." for p in parts) or "All were replayed.")
            + (" Any unit above that was never re-run is gate-asserted, not gate-verified: "
               "nothing in this harness falsified it."
               if (arm_untested or arm_local_untested) else "")
            + "_"
        )
        out.append("")
    if any(r["gate_coverage"]["gate_hit_neg_fork_backed"] for r in have):
        runs = replay["run_ids"]
        run_note = f"`{replay_run}`" if len(runs) <= 1 else " + ".join(f"`{r}`" for r in sorted(runs))
        out.append(
            f"_Replay {run_note} ({replay_date}); see [`GATE_REPLAY.md`](GATE_REPLAY.md) for "
            f"each unit's outcome._"
        )
        out.append("")
    cats = have[0]["gate_coverage"].get("pos_by_category") or {}
    fpos = have[0]["gate_coverage"].get("fork_pos_by_category") or {}
    if any(n - fpos.get(c, 0) for c, n in cats.items()):
        detail = ", ".join(f"{c} {fpos.get(c, 0)}/{n}" for c, n in sorted(cats.items()))
        out.append(
            f"_Positive-side coverage by category (pinned / total): {detail}. POS-AUDIT units "
            f"carry no fork pin, so their recall is measured without the gate and is not "
            f"evidence about it._"
        )
        out.append("")
    return out


def render_summary_md(summary: Dict[str, Any]) -> str:
    lines = ["# Invariant Auditor Benchmark Summary", ""]

    def _emit_table(title: str, rows: List[Dict[str, Any]]) -> None:
        lines.extend([f"## {title}", ""])
        if not rows:
            lines.extend(["_No completed runs in this group yet._", ""])
            return
        lines.extend(
            [
                "| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | Clean FPR (95% CI) | 1:1 F1 | Bayes Prec @1% | Bayes Prec @5% | Mean Cost | Mean Time |",
                "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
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
            if r.get("proof_path_unavailable"):
                rc_cell += f"¶({r['proof_path_unavailable']})"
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
                f"{_fmt_pct_ci(r['fp_clean'], r['n_clean_neg'])} | "
                f"{r['f1_1to1'] * 100:.1f}% | "
                f"{r['bayes_precision_1pct'] * 100:.1f}% | "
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
        lines.append(
            "_A recall cell marked `¶(n)` includes `n` POS-AUDIT units with no pinned fork state "
            "(`fork_block: null`). The fail-closed proof gate needs a fork to run against, so those "
            "units cannot score a proof-backed TP regardless of auditor quality; they are reported "
            "in `proof_path_unavailable`, not read as architectural misses._"
        )
        lines.append("")
        lines.append(
            "_Clean FPR drops negative units adjudicated to carry a real defect "
            "(`adjudication_bucket` in {plausible-new-bug, out-of-scope, documentary-defect}) and "
            "units whose adjudicated defect the arm missed (`missed-FP`); those units are bugs, not "
            "true negatives, so counting them against the auditor penalizes a correct detection. "
            "`documentary-defect` is a defect asserted from source review without "
            "an executable fork receipt (the unit has no pinned fork); it leaves the denominator but "
            "is reported separately in `documentary_defect_neg` so the evidential basis is visible. "
            "Total-pool FPR (left) is the conservative figure; Clean FPR (right) is the negative "
            "denominator an auditor's precision should use._"
        )
        lines.append("")

    _emit_table("Table 1 — Core 4-Arm Ablation (Single Harness: `claude`)", summary["table1_core_ablation"])
    _emit_table("Table 2 — Cross-Model Portability (20-Unit Subset, Single Harness: `claude`)", summary["table2_model_portability"])
    lines.extend(_emit_gate_coverage(summary["table1_core_ablation"]))

    lines.extend(_emit_fpr_strata(summary["table1_core_ablation"]))
    lines.extend(_emit_cutoff_strata(summary["table1_core_ablation"]))

    if summary["paired_mcnemar"]:
        lines.extend(["## Paired McNemar Tests (Table 1, pooled N)", "", "| Comparison | Shared Units | A-only | B-only | Two-sided p |", "|---|---:|---:|---:|---:|"])
        for label, m in sorted(summary["paired_mcnemar"].items()):
            lines.append(
                f"| `{label}` | {m['n_shared']} | {m['a_only_correct']} | {m['b_only_correct']} | `{m['p_value']:.4g}` |"
            )
        lines.append("")

    pos_mc = summary.get("paired_mcnemar_positives") or {}
    neg_mc = summary.get("paired_mcnemar_negatives") or {}
    if pos_mc or neg_mc:
        lines.extend(
            [
                "## Paired McNemar — positives and negatives tested separately",
                "",
                "The pooled test mixes two opposite directions on a 50/50 corpus (recall won on "
                "positives vs FPR avoided on negatives), so a single p-value can hide a real effect "
                "in one stratum. These split tests use the same pairing but score only one unit type.",
                "",
                "| Comparison | Positive units | A-only correct | B-only correct | p | Negative units | A-only correct | B-only correct | p |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for label in sorted(set(pos_mc) | set(neg_mc)):
            p = pos_mc.get(label)
            n = neg_mc.get(label)
            pos_cells = (
                f"{p['n_shared']} | {p['a_only_correct']} | {p['b_only_correct']} | `{p['p_value']:.4g}` |"
                if p else "— | — | — | — |"
            )
            neg_cells = (
                f"{n['n_shared']} | {n['a_only_correct']} | {n['b_only_correct']} | `{n['p_value']:.4g}` |"
                if n else "— | — | — | — |"
            )
            lines.append(f"| `{label}` | {pos_cells} {neg_cells}")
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
            rc_cell += "$^{\\ddagger}$"
        cost_cell = f"\\${r['mean_cost_usd']:.2f}"
        if r.get("cost_ceiling_units"):
            cost_cell += "$^{\\dagger}$"
        # A paper table must not attribute results to a model the run never called.
        served = sorted(m for m in (r.get("served_models") or {}) if m not in ("None", ""))
        if r.get("served_model_mismatch"):
            model_cell = f"\\texttt{{{r['model']}}}$^{{\\S}}$\\,\\texttt{{{served[0] if served else '?'}}}"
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

    gc_rows = [r for r in summary["table1_core_ablation"] if r.get("gate_coverage")]
    if gc_rows:
        replay = _gate_replay_coverage()
        retracted, replayed_ids = replay["retracted_ids"], replay["replayed_ids"]
        lines.extend(
            [
                "\\begin{table}[t]",
                "\\centering",
                "\\caption{Gate Coverage: Units With Pinned Chain State Against Which the Fail-Closed Gate Can Be Replayed}",
                "\\begin{tabular}{lrrrrrr}",
                "\\toprule",
                "Arm & Pos pinned & Neg pinned & Neg temporal & Gate-hit neg & Fork-backed & Survives replay \\\\",
                "\\midrule",
            ]
        )
        for r in gc_rows:
            g = r["gate_coverage"]
            arm_fork_ids = set(g.get("gate_hit_neg_fork_backed_ids") or ())
            arm_retracted = len(arm_fork_ids & set(retracted))
            arm_untested = len(arm_fork_ids - replayed_ids)
            arm_local_ids = set(g.get("gate_hit_neg_local_ids") or ()) & replayed_ids
            survives = _survives_cell(
                g["gate_hit_neg_fork_backed"], arm_retracted, arm_untested,
                len(arm_local_ids & replay["survived_ids"]),
                len(arm_local_ids & replay["inconclusive_ids"]),
            )
            lines.append(
                f"Arm {r['arm']} & {g['fork_pos']}/{g['n_pos']} & {g['fork_neg']}/{g['n_neg']} & "
                f"{g['fork_temporal_neg']} & {g['gate_hit_neg']} & {g['gate_hit_neg_fork_backed']} & "
                f"{survives} \\\\"
            )
        lines.extend(["\\bottomrule", "\\end{tabular}", "\\end{table}", ""])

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
                rc_cell += "$^{\\ddagger}$"
            cost_cell = f"\\${r['mean_cost_usd']:.2f}"
            if r.get("cost_ceiling_units"):
                cost_cell += "$^{\\dagger}$"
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

# Invariant Auditor Benchmark Summary

## Table 1 — Core 4-Arm Ablation (Single Harness: `claude`)

| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | 1:1 F1 | Bayes Prec @5% | Mean Cost | Mean Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Arm A | `slither` | 23.3% [14.4–35.4%]‡(16) | 5.3% [0.9–24.6%] | 66.7% [54.1–77.3%] | 24.6% | 1.8% | $0.00 | 80.4s |
| Arm D | `sonnet`§ served `deepseek/deepseek-v4-flash` | 48.3% [36.2–60.7%]‡(7) | 26.3% [11.8–48.8%] | 8.3% [3.6–18.1%] | 61.7% | 23.4% | $0.18†(1) | 802.1s |

_A model cell marked `§` means the run was launched under one alias but the proxy served a different backend (`served_models` in `summary.json` names it). The results belong to the served model, not the declared alias; published attribution must use the served model._

_Root-cause recall = Crit/High on the labeled root contract and function; the highest bar the labels substantiate. Strict recall is measured only over the units whose label defines a mechanism (`strict_defined`) — `mechanism_class: needs_review` units have no defined mechanism, so strict TP is undefined for them, not zero. Denominator shown is that scorable subset; do not report strict recall over all positives._

_Mean Cost is over all units and includes timeout units, whose cost is a stream-sum ceiling rather than a measured figure (no result envelope arrives). A cost marked `†(n)` includes `n` such ceiling units; the unmarked mean is fully measured. `mean_cost_usd_envelope_only` in `summary.json` is the measured-only mean._

_A recall cell marked `‡(n)` includes `n` units whose run produced no scan (`compile_failed`, `no_contracts_analyzed`, `skipped_no_local_source`, `skipped_clone_timeout`). Those units score zero findings, so they lower the recall denominator's numerator without being a claim that the arm looked and found nothing. `skipped_clone_timeout` specifically means the source clone exceeded its network budget — a harness/environment failure, not evidence the target is clean or invisible. `status_counts` in each aggregate names every status present._

## Table 2 — Cross-Model Portability (20-Unit Subset, Single Harness: `claude`)

_No completed runs in this group yet._

## Paired McNemar Tests (Table 1)

| Comparison | Shared Units | A-only | B-only | Two-sided p |
|---|---:|---:|---:|---:|
| `arm_A_vs_D` | 120 | 3 | 53 | `0` |

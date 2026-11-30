# Invariant Auditor Benchmark Summary

## Table 1 — Core 4-Arm Ablation (Single Harness: `claude`)

| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | 1:1 F1 | Bayes Prec @5% | Mean Cost | Mean Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Arm A | `slither` | 0.0% [0.0–43.4%] | 0.0% [0.0–79.3%] | 60.0% [23.1–88.2%] | 0.0% | 0.0% | $0.00 | 125.3s |
| Arm B | `sonnet`§ served `deepseek/deepseek-v4-flash` | 0.0% [0.0–43.4%]‡(1) | 0.0% [0.0–79.3%] | 20.0% [3.6–62.4%] | 0.0% | 0.0% | $0.06†(1) | 486.5s |
| Arm C | `sonnet`§ served `deepseek/deepseek-v4-flash` | 20.0% [3.6–62.4%] | 0.0% [0.0–79.3%] | 20.0% [3.6–62.4%] | 28.6% | 5.0% | $0.05 | 451.6s |
| Arm D | `sonnet`§ served `deepseek/deepseek-v4-flash` | 20.0% [3.6–62.4%]‡(3) | 0.0% [0.0–79.3%] | 20.0% [3.6–62.4%] | 28.6% | 5.0% | $0.08†(2) | 865.0s |

_A model cell marked `§` means the run was launched under one alias but the proxy served a different backend (`served_models` in `summary.json` names it). The results belong to the served model, not the declared alias; published attribution must use the served model._

_Root-cause recall = Crit/High on the labeled root contract and function; the highest bar the labels substantiate. Strict recall is measured only over the units whose label defines a mechanism (`strict_defined`) — `mechanism_class: needs_review` units have no defined mechanism, so strict TP is undefined for them, not zero. Denominator shown is that scorable subset; do not report strict recall over all positives._

_Mean Cost is over all units and includes timeout units, whose cost is a stream-sum ceiling rather than a measured figure (no result envelope arrives). A cost marked `†(n)` includes `n` such ceiling units; the unmarked mean is fully measured. `mean_cost_usd_envelope_only` in `summary.json` is the measured-only mean._

_A recall cell marked `‡(n)` includes `n` units whose run produced no scan (`compile_failed`, `no_contracts_analyzed`, `skipped_no_local_source`, `skipped_clone_timeout`). Those units score zero findings, so they lower the recall denominator's numerator without being a claim that the arm looked and found nothing. `skipped_clone_timeout` specifically means the source clone exceeded its network budget — a harness/environment failure, not evidence the target is clean or invisible. `status_counts` in each aggregate names every status present._

## Table 2 — Cross-Model Portability (20-Unit Subset, Single Harness: `claude`)

| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | 1:1 F1 | Bayes Prec @5% | Mean Cost | Mean Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Arm A | `slither` | 0.0% [0.0–27.8%] | 0.0% [0.0–56.1%] | 100.0% [72.2–100.0%] | 0.0% | 0.0% | $0.00 | 17.1s |
| Arm B | `z-ai/glm-5.3-flash` | 30.0% [10.8–60.3%]‡(14) | 33.3% [6.1–79.2%] | 0.0% [0.0–27.8%] | 46.2% | 100.0% | $0.08†(10) | 691.1s |

_Root-cause recall = Crit/High on the labeled root contract and function; the highest bar the labels substantiate. Strict recall is measured only over the units whose label defines a mechanism (`strict_defined`) — `mechanism_class: needs_review` units have no defined mechanism, so strict TP is undefined for them, not zero. Denominator shown is that scorable subset; do not report strict recall over all positives._

_Mean Cost is over all units and includes timeout units, whose cost is a stream-sum ceiling rather than a measured figure (no result envelope arrives). A cost marked `†(n)` includes `n` such ceiling units; the unmarked mean is fully measured. `mean_cost_usd_envelope_only` in `summary.json` is the measured-only mean._

_A recall cell marked `‡(n)` includes `n` units whose run produced no scan (`compile_failed`, `no_contracts_analyzed`, `skipped_no_local_source`, `skipped_clone_timeout`). Those units score zero findings, so they lower the recall denominator's numerator without being a claim that the arm looked and found nothing. `skipped_clone_timeout` specifically means the source clone exceeded its network budget — a harness/environment failure, not evidence the target is clean or invisible. `status_counts` in each aggregate names every status present._

## Paired McNemar Tests (Table 1)

| Comparison | Shared Units | A-only | B-only | Two-sided p |
|---|---:|---:|---:|---:|
| `arm_A_vs_D` | 10 | 1 | 4 | `0.375` |
| `arm_B_vs_D` | 10 | 0 | 1 | `1` |
| `arm_C_vs_D` | 10 | 0 | 0 | `1` |

## Cross-Model Paired McNemar (same arm, two served models)

The same arm scored by two different backends, paired only on units **both** runs actually scanned (`status == ok`). A unit that timed out or errored on either side is excluded: it produced zero findings, which would otherwise read as a correct true-negative (or a miss) and count mutual silence as agreement. `Shared Units` is therefore the coverage intersection, the only denominator on which a cross-model correctness claim is valid.

| Comparison | model A | A scanned | model B | B scanned | Shared Units | A-only correct | B-only correct | Two-sided p |
|---|---|---:|---|---:|---:|---:|---:|---:|
| `B` | `deepseek/deepseek-v4-flash` | 9 | `z-ai/glm-5.3-flash` | 6 | 1 | 0 | 0 | `1` |

_`A/B scanned` are each model's own scanned-unit count; `Shared Units` is the intersection. When `Shared Units` is far below either scanned count the two runs cover mostly different units and the paired test has little to say — report the coverage gap, not the p-value. A large p-value on a healthy intersection means correctness did not differ between backends on the units both handled; it does not prove the models are equal._

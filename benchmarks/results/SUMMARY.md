# Invariant Auditor Benchmark Summary

## Table 1 — Core 4-Arm Ablation (Single Harness: `claude`)

| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | Clean FPR (95% CI) | 1:1 F1 | Bayes Prec @1% | Bayes Prec @5% | Mean Cost | Mean Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Arm A | `slither` | 0.0% [0.0–43.4%] | 0.0% [0.0–79.3%] | 60.0% [23.1–88.2%] | 75.0% [30.1–95.4%] | 0.0% | 0.0% | 0.0% | $0.00 | 125.3s |
| Arm B | `sonnet`§ served `deepseek/deepseek-v4-flash` | 0.0% [0.0–43.4%]‡(1) | 0.0% [0.0–79.3%] | 0.0% [0.0–43.4%] | 0.0% [0.0–56.1%] | 0.0% | 0.0% | 0.0% | $0.06†(1) | 486.5s |
| Arm C | `sonnet`§ served `deepseek/deepseek-v4-flash` | 40.0% [11.8–76.9%] | 0.0% [0.0–79.3%] | 0.0% [0.0–43.4%] | 0.0% [0.0–56.1%] | 57.1% | 100.0% | 100.0% | $0.05 | 451.6s |
| Arm D | `sonnet`§ served `deepseek/deepseek-v4-flash` | 40.0% [11.8–76.9%] | 0.0% [0.0–79.3%] | 0.0% [0.0–43.4%] | 0.0% [0.0–56.1%] | 57.1% | 100.0% | 100.0% | $0.10 | 627.7s |

_A model cell marked `§` means the run was launched under one alias but the proxy served a different backend (`served_models` in `summary.json` names it). The results belong to the served model, not the declared alias; published attribution must use the served model._

_Root-cause recall = Crit/High on the labeled root contract and function; the highest bar the labels substantiate. Strict recall is measured only over the units whose label defines a mechanism (`strict_defined`) — `mechanism_class: needs_review` units have no defined mechanism, so strict TP is undefined for them, not zero. Denominator shown is that scorable subset; do not report strict recall over all positives._

_Mean Cost is over all units and includes timeout units, whose cost is a stream-sum ceiling rather than a measured figure (no result envelope arrives). A cost marked `†(n)` includes `n` such ceiling units; the unmarked mean is fully measured. `mean_cost_usd_envelope_only` in `summary.json` is the measured-only mean._

_A recall cell marked `‡(n)` includes `n` units whose run produced no scan (`compile_failed`, `no_contracts_analyzed`, `skipped_no_local_source`, `skipped_clone_timeout`). Those units score zero findings, so they lower the recall denominator's numerator without being a claim that the arm looked and found nothing. `skipped_clone_timeout` specifically means the source clone exceeded its network budget — a harness/environment failure, not evidence the target is clean or invisible. `status_counts` in each aggregate names every status present._

_A recall cell marked `¶(n)` includes `n` POS-AUDIT units with no pinned fork state (`fork_block: null`). The fail-closed proof gate needs a fork to run against, so those units cannot score a proof-backed TP regardless of auditor quality; they are reported in `proof_path_unavailable`, not read as architectural misses._

_Clean FPR drops negative units adjudicated to carry a real defect (`adjudication_bucket` in {plausible-new-bug, out-of-scope, documentary-defect}) and units whose adjudicated defect the arm missed (`missed-FP`); those units are bugs, not true negatives, so counting them against the auditor penalizes a correct detection. `documentary-defect` is a defect asserted from source review without an executable fork receipt (the unit has no pinned fork); it leaves the denominator but is reported separately in `documentary_defect_neg` so the evidential basis is visible. Total-pool FPR (left) is the conservative figure; Clean FPR (right) is the negative denominator an auditor's precision should use._

## Table 2 — Cross-Model Portability (20-Unit Subset, Single Harness: `claude`)

| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | Clean FPR (95% CI) | 1:1 F1 | Bayes Prec @1% | Bayes Prec @5% | Mean Cost | Mean Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Arm A | `slither` | 10.0% [1.8–40.4%] | 0.0% [0.0–56.1%] | 80.0% [49.0–94.3%] | 100.0% [67.6–100.0%] | 10.5% | 0.1% | 0.7% | $0.00 | 17.1s |
| Arm B | `z-ai/glm-5.3-flash` | 30.0% [10.8–60.3%]‡(14) | 33.3% [6.1–79.2%] | 0.0% [0.0–27.8%] | 0.0% [0.0–27.8%] | 46.2% | 100.0% | 100.0% | $0.08†(10) | 691.1s |

_Root-cause recall = Crit/High on the labeled root contract and function; the highest bar the labels substantiate. Strict recall is measured only over the units whose label defines a mechanism (`strict_defined`) — `mechanism_class: needs_review` units have no defined mechanism, so strict TP is undefined for them, not zero. Denominator shown is that scorable subset; do not report strict recall over all positives._

_Mean Cost is over all units and includes timeout units, whose cost is a stream-sum ceiling rather than a measured figure (no result envelope arrives). A cost marked `†(n)` includes `n` such ceiling units; the unmarked mean is fully measured. `mean_cost_usd_envelope_only` in `summary.json` is the measured-only mean._

_A recall cell marked `‡(n)` includes `n` units whose run produced no scan (`compile_failed`, `no_contracts_analyzed`, `skipped_no_local_source`, `skipped_clone_timeout`). Those units score zero findings, so they lower the recall denominator's numerator without being a claim that the arm looked and found nothing. `skipped_clone_timeout` specifically means the source clone exceeded its network budget — a harness/environment failure, not evidence the target is clean or invisible. `status_counts` in each aggregate names every status present._

_A recall cell marked `¶(n)` includes `n` POS-AUDIT units with no pinned fork state (`fork_block: null`). The fail-closed proof gate needs a fork to run against, so those units cannot score a proof-backed TP regardless of auditor quality; they are reported in `proof_path_unavailable`, not read as architectural misses._

_Clean FPR drops negative units adjudicated to carry a real defect (`adjudication_bucket` in {plausible-new-bug, out-of-scope, documentary-defect}) and units whose adjudicated defect the arm missed (`missed-FP`); those units are bugs, not true negatives, so counting them against the auditor penalizes a correct detection. `documentary-defect` is a defect asserted from source review without an executable fork receipt (the unit has no pinned fork); it leaves the denominator but is reported separately in `documentary_defect_neg` so the evidential basis is visible. Total-pool FPR (left) is the conservative figure; Clean FPR (right) is the negative denominator an auditor's precision should use._

## Gate coverage — what the fail-closed gate could be checked against

The gate is only falsifiable where a unit has pinned chain state. Elsewhere a `gate_confirmed_hits` count is the auditor's own claim; it cannot be replayed.

| Arm | Positives with pinned fork | Negatives with pinned fork | Negatives temporally matched | Gate-hit negatives | of those, fork-backed | surviving replay |
|---|---:|---:|---:|---:|---:|---:|
| Arm A | 0 / 5 | 0 / 5 | 0 | 0 | 0 | n/a |
| Arm B | 0 / 5 | 0 / 5 | 0 | 0 | 0 | n/a |
| Arm C | 0 / 5 | 0 / 5 | 0 | 0 | 0 | n/a |
| Arm D | 0 / 5 | 0 / 5 | 0 | 2 | 0 | 0 + 1 local |

_**Arm D**: 2 negatives carry a gate-confirmed hit. 1 repo-only (c4-twin-2025-01-bakerfi-mitigation) archived its own PoC during the scored run, so the replay tested the agent's artifact with no fork — and it reproduced. 1 repo-only (c4-twin-2025-02-liquid-ron-mitigation) was never re-run. Any unit above that was never re-run is gate-asserted, not gate-verified: nothing in this harness falsified it._

_Positive-side coverage by category (pinned / total): POS-AUDIT 0/2, POS-EXPLOIT 0/3. POS-AUDIT units carry no fork pin, so their recall is measured without the gate and is not evidence about it._

## Stratified FPR (Table 1 arms)

**Arm A — FPR by negative type**:

| Negative type | FP / N | FPR (95% CI) |
|---|---:|---|
| `NEG-HARDENED` | 1 / 1 | 100.0% [20.7–100.0%] |
| `NEG-MATCHED` | 2 / 2 | 100.0% [34.2–100.0%] |
| `NEG-TWIN` | 0 / 2 | 0.0% [0.0–65.8%] |

**Arm B — FPR by negative type**:

| Negative type | FP / N | FPR (95% CI) |
|---|---:|---|
| `NEG-HARDENED` | 0 / 1 | 0.0% [0.0–79.3%] |
| `NEG-MATCHED` | 0 / 2 | 0.0% [0.0–65.8%] |
| `NEG-TWIN` | 0 / 2 | 0.0% [0.0–65.8%] |

**Arm C — FPR by negative type**:

| Negative type | FP / N | FPR (95% CI) |
|---|---:|---|
| `NEG-HARDENED` | 0 / 1 | 0.0% [0.0–79.3%] |
| `NEG-MATCHED` | 0 / 2 | 0.0% [0.0–65.8%] |
| `NEG-TWIN` | 0 / 2 | 0.0% [0.0–65.8%] |

**Arm D — FPR by negative type**:

| Negative type | FP / N | FPR (95% CI) |
|---|---:|---|
| `NEG-HARDENED` | 0 / 1 | 0.0% [0.0–79.3%] |
| `NEG-MATCHED` | 0 / 2 | 0.0% [0.0–65.8%] |
| `NEG-TWIN` | 0 / 2 | 0.0% [0.0–65.8%] |

_The corpus carries no audited/unaudited boolean, so negative *type* is the only audit-provenance axis: `NEG-HARDENED` is an audited upstream release, `NEG-TWIN` a post-audit mitigation fork, `NEG-MATCHED` a live deployment of unknown audit status. Quartiles use only units with cached source; github-repo units have no LOC here._

## Paired McNemar Tests (Table 1, pooled N)

| Comparison | Shared Units | A-only | B-only | Two-sided p |
|---|---:|---:|---:|---:|
| `arm_A_vs_D` | 10 | 0 | 5 | `0.0625` |
| `arm_B_vs_D` | 10 | 0 | 2 | `0.5` |
| `arm_C_vs_D` | 10 | 0 | 0 | `1` |

## Paired McNemar — positives and negatives tested separately

The pooled test mixes two opposite directions on a 50/50 corpus (recall won on positives vs FPR avoided on negatives), so a single p-value can hide a real effect in one stratum. These split tests use the same pairing but score only one unit type.

| Comparison | Positive units | A-only correct | B-only correct | p | Negative units | A-only correct | B-only correct | p |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `arm_A_vs_D` | 5 | 0 | 2 | `0.5` | 5 | 0 | 3 | `0.25` |
| `arm_B_vs_D` | 5 | 0 | 2 | `0.5` | 5 | 0 | 0 | `1` |
| `arm_C_vs_D` | 5 | 0 | 0 | `1` | 5 | 0 | 0 | `1` |

## Cross-Model Paired McNemar (same arm, two served models)

The same arm scored by two different backends, paired only on units **both** runs actually scanned (`status == ok`). A unit that timed out or errored on either side is excluded: it produced zero findings, which would otherwise read as a correct true-negative (or a miss) and count mutual silence as agreement. `Shared Units` is therefore the coverage intersection, the only denominator on which a cross-model correctness claim is valid.

| Comparison | model A | A scanned | model B | B scanned | Shared Units | A-only correct | B-only correct | Two-sided p |
|---|---|---:|---|---:|---:|---:|---:|---:|
| `B` | `deepseek/deepseek-v4-flash` | 9 | `z-ai/glm-5.3-flash` | 6 | 1 | 0 | 0 | `1` |

_`A/B scanned` are each model's own scanned-unit count; `Shared Units` is the intersection. When `Shared Units` is far below either scanned count the two runs cover mostly different units and the paired test has little to say — report the coverage gap, not the p-value. A large p-value on a healthy intersection means correctness did not differ between backends on the units both handled; it does not prove the models are equal._

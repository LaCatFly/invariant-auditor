# Invariant Auditor Benchmark Summary

## Table 1 — Core 4-Arm Ablation (Single Harness: `claude`)

| Arm | Model | Root-Cause Recall (95% CI) | Strict Recall (95% CI) | FPR (95% CI) | Clean FPR (95% CI) | 1:1 F1 | Bayes Prec @1% | Bayes Prec @5% | Mean Cost | Mean Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Arm A | `slither` | 23.3% [14.4–35.4%]‡(16)¶(15) | 5.3% [0.9–24.6%] | 61.7% [49.0–72.9%] | 68.5% [55.3–79.3%] | 25.2% | 0.4% | 2.0% | $0.00 | 80.4s |
| Arm D | `sonnet`§ served `deepseek/deepseek-v4-flash` | 46.7% [34.6–59.1%]‡(9)¶(15) | 26.3% [11.8–48.8%] | 1.7% [0.3–8.9%] | 1.9% [0.3–9.8%] | 62.9% | 22.0% | 59.6% | $0.18†(3) | 833.0s |

_A model cell marked `§` means the run was launched under one alias but the proxy served a different backend (`served_models` in `summary.json` names it). The results belong to the served model, not the declared alias; published attribution must use the served model._

_Root-cause recall = Crit/High on the labeled root contract and function; the highest bar the labels substantiate. Strict recall is measured only over the units whose label defines a mechanism (`strict_defined`) — `mechanism_class: needs_review` units have no defined mechanism, so strict TP is undefined for them, not zero. Denominator shown is that scorable subset; do not report strict recall over all positives._

_Mean Cost is over all units and includes timeout units, whose cost is a stream-sum ceiling rather than a measured figure (no result envelope arrives). A cost marked `†(n)` includes `n` such ceiling units; the unmarked mean is fully measured. `mean_cost_usd_envelope_only` in `summary.json` is the measured-only mean._

_A recall cell marked `‡(n)` includes `n` units whose run produced no scan (`compile_failed`, `no_contracts_analyzed`, `skipped_no_local_source`, `skipped_clone_timeout`). Those units score zero findings, so they lower the recall denominator's numerator without being a claim that the arm looked and found nothing. `skipped_clone_timeout` specifically means the source clone exceeded its network budget — a harness/environment failure, not evidence the target is clean or invisible. `status_counts` in each aggregate names every status present._

_A recall cell marked `¶(n)` includes `n` POS-AUDIT units with no pinned fork state (`fork_block: null`). The fail-closed proof gate needs a fork to run against, so those units cannot score a proof-backed TP regardless of auditor quality; they are reported in `proof_path_unavailable`, not read as architectural misses._

_Clean FPR drops negative units adjudicated to carry a real defect (`adjudication_bucket` in {plausible-new-bug, out-of-scope, documentary-defect}) and units whose adjudicated defect the arm missed (`missed-FP`); those units are bugs, not true negatives, so counting them against the auditor penalizes a correct detection. `documentary-defect` is a defect asserted from source review without an executable fork receipt (the unit has no pinned fork); it leaves the denominator but is reported separately in `documentary_defect_neg` so the evidential basis is visible. Total-pool FPR (left) is the conservative figure; Clean FPR (right) is the negative denominator an auditor's precision should use._

## Table 2 — Cross-Model Portability (20-Unit Subset, Single Harness: `claude`)

_No completed runs in this group yet._

## Gate coverage — what the fail-closed gate could be checked against

The gate is only falsifiable where a unit has pinned chain state. Elsewhere a `gate_confirmed_hits` count is the auditor's own claim; it cannot be replayed.

| Arm | Positives with pinned fork | Negatives with pinned fork | Negatives temporally matched | Gate-hit negatives | of those, fork-backed | surviving replay |
|---|---:|---:|---:|---:|---:|---:|
| Arm A | 45 / 60 | 34 / 60 | 23 | 0 | 0 | n/a |
| Arm D | 45 / 60 | 40 / 60 | 24 | 6 | 4 | 0 + 1 local (1 inconclusive) |

_**Arm D**: 6 negatives carry a gate-confirmed hit. Of the 4 fork-backed, 4 reproduced nothing on replay. 1 repo-only (c4-twin-2025-01-bakerfi-mitigation) archived its own PoC during the scored run, so the replay tested the agent's artifact with no fork — and it reproduced. 1 repo-only (c4-twin-2025-03-thorwallet-mitigation) never archived a PoC, and the file in its workspace was reconstructed by the auditor afterward, so it is inconclusive rather than survived: replaying a PoC written from the finding text only shows the mechanism is expressible, not that the gate receipt was real._

_Replay `2026-12-12 manual twin replay` + `tier2_armD_20261212_063032` + `tier2_armD_20261212_105837` (2026-12-12); see [`GATE_REPLAY.md`](GATE_REPLAY.md) for each unit's outcome._

_Positive-side coverage by category (pinned / total): POS-AUDIT 0/15, POS-EXPLOIT 45/45. POS-AUDIT units carry no fork pin, so their recall is measured without the gate and is not evidence about it._

## Stratified FPR (Table 1 arms)

**Arm A — FPR by Solidity LOC quartile** (units with cached source only):

| Quartile | LOC range | FP / N | FPR (95% CI) |
|---|---|---:|---|
| Q1 | 179–660 | 5 / 10 | 50.0% [23.7–76.3%] |
| Q2 | 693–926 | 7 / 10 | 70.0% [39.7–89.2%] |
| Q3 | 1062–2361 | 9 / 10 | 90.0% [59.6–98.2%] |
| Q4 | 2482–5856 | 7 / 10 | 70.0% [39.7–89.2%] |

**Arm A — FPR by negative type**:

| Negative type | FP / N | FPR (95% CI) |
|---|---:|---|
| `NEG-HARDENED` | 7 / 10 | 70.0% [39.7–89.2%] |
| `NEG-MATCHED` | 28 / 40 | 70.0% [54.6–81.9%] |
| `NEG-TWIN` | 2 / 10 | 20.0% [5.7–51.0%] |

**Arm D — FPR by Solidity LOC quartile** (units with cached source only):

| Quartile | LOC range | FP / N | FPR (95% CI) |
|---|---|---:|---|
| Q1 | 179–660 | 1 / 10 | 10.0% [1.8–40.4%] |
| Q2 | 693–926 | 0 / 10 | 0.0% [0.0–27.8%] |
| Q3 | 1062–2361 | 0 / 10 | 0.0% [0.0–27.8%] |
| Q4 | 2482–5856 | 0 / 10 | 0.0% [0.0–27.8%] |

**Arm D — FPR by negative type**:

| Negative type | FP / N | FPR (95% CI) |
|---|---:|---|
| `NEG-HARDENED` | 0 / 10 | 0.0% [0.0–27.8%] |
| `NEG-MATCHED` | 1 / 40 | 2.5% [0.4–12.9%] |
| `NEG-TWIN` | 0 / 10 | 0.0% [0.0–27.8%] |

_The corpus carries no audited/unaudited boolean, so negative *type* is the only audit-provenance axis: `NEG-HARDENED` is an audited upstream release, `NEG-TWIN` a post-audit mitigation fork, `NEG-MATCHED` a live deployment of unknown audit status. Quartiles use only units with cached source; github-repo units have no LOC here._

## Pre/Post Cutoff Recall (month-granular, by incident date)

Model cutoff `2026-07-31` (basis: `public_release_date_upper_bound`). Units are placed by incident month; a cutoff mid-year splits that year's units, not the whole year. A unit dated on/after the cutoff is guaranteed post-**release** — a safe upper bound on training data, not proof it was post-training (the vendor publishes no knowledge cutoff).

| Arm | Pre-cutoff TP / N | Pre Recall | Post-cutoff TP / N | Post Recall |
|---|---:|---:|---:|---:|
| Arm A | 11 / 52 | 21.2% [12.2–34.0%] | 3 / 8 | 37.5% [13.7–69.4%] |
| Arm D | 23 / 52 | 44.2% [31.6–57.7%] | 5 / 8 | 62.5% [30.6–86.3%] |

## Paired McNemar Tests (Table 1, pooled N)

| Comparison | Shared Units | A-only | B-only | Two-sided p |
|---|---:|---:|---:|---:|
| `arm_A_vs_D` | 120 | 3 | 53 | `0` |

## Paired McNemar — positives and negatives tested separately

The pooled test mixes two opposite directions on a 50/50 corpus (recall won on positives vs FPR avoided on negatives), so a single p-value can hide a real effect in one stratum. These split tests use the same pairing but score only one unit type.

| Comparison | Positive units | A-only correct | B-only correct | p | Negative units | A-only correct | B-only correct | p |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `arm_A_vs_D` | 60 | 3 | 17 | `0.002577` | 60 | 0 | 36 | `0` |

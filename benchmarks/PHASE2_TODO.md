# Phase 2 — Close-Out & Handoff

Status: draft, 2026-11-29
Branch: `feat/phase2-benchmark-corpus` (PR #4)
Milestone: Phase 2 benchmark corpus + eval harness

---

## Milestone definition

Phase 2 is **done** when a reader can clone the repo and regenerate the paper's Table 1
(4-arm ablation, one harness) and Table 2 (cross-model portability, 20 units) from committed
artifacts, with every headline number traceable to a run directory.

That decomposes into four things:

1. Corpus + labels — built and committed.
2. Eval harness — runner, judge, summarizer, cost accounting — built and tested.
3. Runs — every Tier 2 arm completed at the pilot N, then the full N.
4. Documentation — README results section rewritten from the committed summary.

Items 1–2 are code (PR #4). Items 3–4 are the remaining work.

---

## Done

| Item | Where | Evidence |
|---|---|---|
| 2024+ corpus (526 raw → 468 eligible POS-EXPLOIT, 61 negatives) | `benchmarks/corpus.json`, `FUNNEL.md` | funnel committed, 3 year strata |
| Tier 2 120-unit manifest (45 POS-EXPLOIT, 15 POS-AUDIT, 60 NEG) | `benchmarks/tier2_manifest.json` | 10 pilot, 20 portability |
| Four-arm runner with watchdog + stream-json | `benchmarks/run_eval.py` | 24 unit tests |
| Root-cause judge + Cohen's kappa + 20% spot-check queue | `benchmarks/judge.py` | scored pilot_armA |
| Statistical summarizer (Wilson CI, McNemar, Bayes precision) | `benchmarks/summarize.py` | zero-drift `--verify` |
| Correct cost accounting (served-model rates, envelope usage) | `run_eval.py`, `recost.py` | 8 records $4.11 → $0.25 |
| Route facts recorded pre-run, post-run, per unit | `run_meta.json`, `predictions/*.json` | `route_capability`, `route_observed` |
| Tier 1 Arm A deterministic full sweep | `tier1_armA_20261128_144911/` | 443 ok / 509 |
| Tier 3 descriptive case studies (never pooled) | `tier3_cases_20261128/` | `pool_into_pr: false` |
| **Blocker fixed**: every previously timing-out unit now completes | `RUN_SMOOTHNESS_PLAN.md` §3 | radiant 355s, impermax 573s |

---

## Remaining Phase 2 (core — must finish for the milestone)

### A. Finish the Tier 2 multi-arm runs

The pilot is only complete for Arm A (9/10 ok) and partially B. C and D carry deadline
timeouts from the pre-fix runner.

- [ ] **Arm B pilot at `medium`** — running (`pilot2_armB_medium`, 10 units, 900s ceiling,
      `--budget-usd 5`). Target ≥ 9/10 `status=ok`. Liveness verified: both live children hold
      established sockets to the proxy and their session transcripts advance, so a long run is
      latency-bound on deepseek, not stuck. Note: this launch inherited the default
      `--workers 2`, so two units share the one proxy — acceptable for a pilot, but the full
      run must pass `--workers 1` (Step 6 isolation).
- [ ] **Arm C pilot at `medium`** — `pilot2_armC_medium`, chained to start when B exits so the
      arms never contend for the proxy. Same settings, `--workers 1`.
- [ ] **Arm D pilot at `medium`** — `pilot2_armD_medium`, chained after C. Slowest arm; record
      the surviving N explicitly rather than assuming parity.
- [ ] **Judge each completed run** (`judge.py --results-dir ...`) and record TP/FP/kappa.
- [ ] **Decide final N** from observed ok-rate and cost per unit. If the pilot sustains ≥ 90%,
      scale to the full 45-positive/60-negative Tier 2 set; otherwise fix and re-pilot rather
      than pre-commit to N.
- [ ] **Run the full Tier 2 set** for each arm at the decided N, within `--budget-usd`.
- [ ] **Table 2 portability** — 20-unit subset on a second model. Route is unverified for
      `--effort`, so record `route_observed` and state the caveat; do not over-claim a
      cross-model result on a proxy that maps aliases.

### B. Regenerate and publish the summary

- [ ] `summarize.py` over the completed run dirs → `summary.json`, `SUMMARY.md`, `tables.tex`.
- [ ] Verify zero drift: `summarize.py --verify`.
- [ ] Confirm no summary row mixes `cost_basis` values (`cost_bases` in each aggregate must be
      a single key).

### C. Rewrite the README results section (Do NOT merge without this)

`README.md` §"Empirical Benchmark & Detection Results" currently claims **1,260 incidents,
879 PoCs, 100.0% PoC-invariant detection, 94.5% coverage** with a per-class matrix. None of
that is produced by the harness in this PR, and the 100% figure is not a measured
out-of-sample number. This is the largest correctness risk in the milestone.

- [ ] Replace the hand-entered table with numbers from the committed `SUMMARY.md`, or label
      the existing table explicitly as a historical aggregate with its provenance and date.
- [ ] Every headline number must name the run directory that produced it.
- [ ] Do not present Tier 3 descriptive cases inside pooled precision/recall.
- [ ] **Report root-cause recall, not strict recall.** Strict TP requires a mechanism match,
      but 26 of 45 POS-EXPLOIT labels are `mechanism_class: needs_review`, so strict recall is
      structurally 0 for most units. Table 1 leads with root-cause recall (contract +
      function); strict recall is reported alongside with the footnote already in
      `SUMMARY.md`. Do not publish strict recall alone.
- [ ] **State the residual label gap.** Piloting arm B on the two POS-EXPLOIT pilot units that
      miss root-cause TP: both scored `function_matched_any_contract=1` — radiantcapital's
      label names the proxy while the model found the AToken logic, and impermax's label names
      `ImpermaxV3Borrowable.restructureBadDebt` while the model found the same function on
      `ImpermaxV3Collateral`. Root-cause recall is therefore a lower bound on detection skill
      until the labels bind to the contract the finding must name. Say so in the report.

---

## Known defects to close (small, quality-only)

- [x] `write_target_summary` emits contracts in manifest order rather than by role and
      doesn't skip empty headings. Fixed: role-sorted, empty headings skipped, regression test
      added (`TestTargetSummaryOrdering`), commit `98174b8`.
- [x] `route_observed.effort_honored` tallies a `"None"` bucket because the proxy returns
      `null` for `per_turn_effort_active`. Fixed: null coerces to `unknown` and yields
      `unverified`; commit `438bdaf`.
- [x] `macportal/` (a stray pasted PNG) — removed to Trash; not part of this PR.
- [x] README results section claimed non-reproducible numbers — replaced with corpus facts
      and an arms table; commit `b1c6c4e`. Remaining README work is the detection tables,
      which land only once Tier 2 runs complete.

## Defects found and left open

- [x] `--workers` defaulted to 2 for every arm, so an LLM launch that omitted it ran two units
      against one proxy. Fixed: `resolve_workers` defaults Arm A to 2 and LLM arms to 1, and
      refuses `--workers > 1` for B/C/D. Help text and 4 tests updated; `workers` now recorded
      in `run_meta.json`.

---

## Explicitly out of scope for Phase 2 (defer to Phase 3)

- Release artifacts: version tag, DOI (Zenodo), archival bundle.
- The 6-page paper and its figures.
- New detection lenses or skill changes — Phase 2 measures the current skill, it does not
  improve it. Any detection-rate change invalidates the corpus numbers.
- Direct Anthropic billing route. Blocked on an operator-supplied key; until then every cost
  is an *estimate* at served-model rates and the paper must say so.
- Fixing `--effort` semantics. The route reports `per_turn_effort_active: null`; nothing in
  this repo can make effort measurable through the proxy.

---

## Verification gates before merging PR #4

```bash
python3 test/check_portability.py          # 100% portable
python3 -m unittest discover -s test       # 47 tests, 1 skipped
python3 test/test_benchmarks.py            # 30 tests
python3 benchmarks/recost.py               # idempotent: 0 repriced
python3 benchmarks/summarize.py --results-dirs <completed> --verify
```

Merge criteria for the milestone: README results section reflects committed numbers, at least
one arm completes the full Tier 2 set, and the summary regenerates with zero drift.

---

## Live pilot notes (2026-11-29)

Arm B at `medium`, unit-by-unit as they land:

| Unit | Status | Turns | Duration | Deepseek cost |
|---|---|---|---|---|
| `2024-01-radiantcapital_exp` | ok | 21 | 626.7s | $0.0722 |
| `2025-04-impermaxv3_exp` | ok | 12 | 660.8s | $0.0492 |
| `c4-2024-05-bakerfi` | ok | 12 | 289.8s | $0.0328 |
| `c4-2025-01-liquid-ron` | ok | 12 | 494.2s | $0.0379 |
| `2026-11-gdc_exp` | **timeout** | — | 900.0s | $0.2591 |
| `c4-twin-2025-01-bakerfi-mitigation` | ok | 14 | 223.2s | $0.0351 |

`2026-11-gdc_exp` is the 6th unit of 10 and the first to hit the 900s ceiling; it did not
finish. Everything else is `ok`. Current judge read (7 scored): strict TP 0/5, root-cause TP
0/5, `function_matched_any_contract` 1/5, FP 1/1.

The single FP is the NEG-TWIN `c4-twin-2025-01-bakerfi-mitigation`, where the model reported
two Highs with line-level evidence. Verified against
`benchmarks/.cache/repos/c4-twin-2025-01-bakerfi-mitigation__sponsor`: both lines are present
and unchanged from the original `c4-2024-05-bakerfi` tree.

- `StrategyLeverage.totalAssets()` (L219) hardcodes `PriceOptions({maxAge: 0, maxConf: 0})`, and
  `PythOracle._getPriceInternal` (L56-58) therefore calls `getPriceUnsafe`. Unchanged by the
  mitigation.
- `_convertToCollateral()` (L668) and `_convertToDebt()` (L703) initialise `amountOutMinimum = 0`
  and only compute a bound inside `if (getMaxSlippage() > 0)`. Unchanged by the mitigation.

Neither is a disclosed 2024-05 finding, and the mitigation did not target them. Fail-closed
keeps the unit `unadjudicated-FP`; promoting either to `plausible-new-bug` or `out-of-scope`
(un-FP) is a measurement decision that requires a recorded adjudication, not a rubric change.

**Cost accounting confirmed on real data.** `2024-01-radiantcapital_exp` stored
`cost_reported_usd = $1.4567` (the proxy's sonnet-list figure) against
`cost_usd = $0.0722` at deepseek rates — a 20× overstatement removed, `cost_usage_source`
= `result_envelope`, `cache_read_input_tokens` = 913,408 (caching live). This is the
end-to-end proof of the double-count fix that the unit test only simulated.

**Duration expectation.** ~290–660s per unit at `medium` through the proxy. A 10-unit arm
takes ~60–90 min wall-clock; three arms serialized ~3–4.5 h. Not a harness defect — the
per-unit ceiling is 900s and nothing has approached it.

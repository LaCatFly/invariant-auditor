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

- [x] **Arm B pilot at `medium`** — **complete, 9/10 `status=ok`** (only `2026-11-gdc_exp`
      hit the 900s ceiling), $0.6381 total (`pilot2_armB_medium`, `--budget-usd 5`). Judged:
      `strict TP=0/1 scorable (5 positives), root-cause TP=0/5,
      function-any-contract=1/5, FP=2/5`. Two units ran concurrently under the default
      `--workers 2`; C and D run with `--workers 1`.
- [ ] **Arm C pilot at `medium`** — running (`pilot2_armC_medium`, PID 48493), chained off
      B's exit so the arms never contend for the proxy. Same settings, `--workers 1`.
- [ ] **Arm D pilot at `medium`** — `pilot2_armD_medium`, chained after C. Slowest arm; record
      the surviving N explicitly rather than assuming parity.
- [x] **Judge the completed arm B run** — `benchmarks/results/pilot2_armB_medium/judgments.json`.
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
- [x] One row per arm — `summarize.py` previously let every pilot/resume directory of the same
      arm become its own Table 1 row (three Arm B rows from three directories). `_pick_one_per_key`
      now keeps the most complete then most recent run per arm and lists the rest in
      `superseded_runs`; regression test `test_one_row_per_arm_prefers_complete_run`.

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

- [x] **Arm A stale-artifact reads** — Arm A treated the presence of `slither_raw.json`
      as success, so a unit whose Slither crashed read a *previous* run's document and
      reported `status=ok, 0 findings`. Blast radius verified: `pilot_armA` and
      `tier2_armA_20261128_145256` both claim `ok, 0 findings` on 8/10 units while their
      workspaces hold a 55-byte `{"success": true, "error": null, "results": {}}` stub dated
      ~5 h before the consuming run. **Every previously committed Arm A `ok, 0 findings` row
      is not a measurement of its run.** Fixed: stale artifacts are unlinked before the run.
- [x] **Arm A exit code is not a compile signal** — Slither exits **255** on
      success-with-findings and **1 with no JSON** on compile failure. The first fix checked
      `returncode == 0` and marked all 10 pilot units `compile_failed`. Fixed: the test is now
      "a parseable JSON document exists". Regression test
      `test_arm_a_treats_nonzero_exit_with_json_as_success`.
- [x] **Arm A silent no-op on unresolved imports** — Slither still writes
      `{"success": true, "error": null, "results": {}}` after "No contract was analyzed
      (0 contracts)", indistinguishable from a clean scan. Etherscan Standard JSON only carries
      `settings.remappings` when the submitter declared them; vendored dependency trees (e.g.
      versioned scopes such as `@openzeppelin/contracts@5.0.2/`) had no mapping, so Slither
      analyzed zero contracts. Fixed: `_derive_vendored_remappings` derives `--solc-remaps`
      from the imports actually present (longest-prefix match), and a document with no
      `detectors` key now returns `status=no_contracts_analyzed`, never `ok`. Regression test
      `test_arm_a_marks_zero_contract_scan_distinct_from_clean`.
- [x] **Arm A targeted a directory, which crytic_compile cannot compile** — the bulk of the
      85-unit `onchain_verified` sweep (66 units) came back `no_contracts_analyzed` because
      `slither <dir>` always reports 0 contracts: `Solc.is_supported()` requires a `.sol` file.
      Fixed: `_import_closure_roots` selects entry files (a file no sibling imports), and
      `run_arm_a` invokes Slither once per entry — Slither accepts exactly one positional target,
      so multi-root batching produced `unrecognized arguments`.
- [x] **Arm A pinned one solc per closure, which a mixed-version tree cannot satisfy** —
      `2024-03-mo_exp` ships `=0.6.6` (UniswapV2Router) next to `^0.8.20` (Token) and `0.7.6`
      (USDT). Fixed: `_solc_for_source` reads each entry file's own pragma and `_version_satisfies`
      evaluates caret/tilde/range/exact against the installed set, so each entry compiles with a
      matching compiler. `solc-select install` was run for the 22 manifest versions not present
      locally; exact pins (`=0.6.6`) need the exact compiler, not a newer one.
- [x] **Arm A could not compile flattened Etherscan listings** — a listing published as one
      `// File:`-marked blob unpacks into alphabetical fragments that lose dependency order, and
      none compiles alone (`ImpermaxV3Borrowable` needs `PoolToken` first). Fixed:
      `_merged_flat_sources` rebuilds each closure's listing in original marker order and runs it
      as one file. Regression test
      `test_arm_a_rebuilds_flattened_listing_when_tree_has_no_imports`.
- [x] **Arm A only scanned `src/c0`** — Etherscan unpacking splits each verified closure into its
      own `src/cN/` tree, so targeting `c0` dropped every related contract from analysis. Fixed:
      entry roots are computed across all of `src/`.
- [x] **Shared workspace is a cross-arm hazard** — `prepare_unit_workspace` wrote to a fixed
      `benchmarks/.cache/workspaces/<unit_id>` and is additive (no wipe), so two arms on the same
      unit shared one tree. An Arm A run overlapped a running Arm D: D wrote `foundry.toml` +
      `lib/forge-std`, and Slither then took its Foundry path and died on
      `out/build-info is not a directory`, scoring two `github_repo` units `compile_failed`.
      Fixed: workspace is namespaced by arm (`workspaces/<unit_id>__<ARM>`); regression test
      `test_per_arm_claude_md_isolation_and_refusal_detection` asserts C/D/B get distinct dirs.
- [x] **OpenZeppelin is a git submodule in C4 repos** — `_shallow_clone_repo` ran `git clone
      --depth 1` without `--recurse-submodules`, so `lib/openzeppelin-contracts/` was empty and
      every `@openzeppelin/...` import unresolvable. `_collect_non_excluded_sols` also excludes
      `lib/`, so the dependency sources were never copied into `src/`. Fixed: clone with
      `--recurse-submodules --shallow-submodules` (and `_ensure_submodules` backfills an existing
      checkout), `_populate_repo_dependencies` vendors each `lib/<pkg>` into `src/_deps/<pkg>`,
      and `_merge_workspace_remappings` drops the repo's own `lib/...` entries and keeps the
      derived `@openzeppelin/` + `forge-std/` maps. Verified: `c4-2025-01-liquid-ron` now compiles
      (17 findings) and `c4-twin-2025-02-liquid-ron-mitigation` compiles (97), both previously
      `compile_failed`.
- [x] **Arm D exceeded `--max-turns 50` on multi-closure targets** — `2024-01-radiantcapital_exp`
      ended `runner_error` / `error_max_turns` at 51 turns (Arm C completes the same unit in 18).
      Arm D is read/Bash over 5 Etherscan closures with a `forge test` PoC loop, so 50 turns was
      short. Fixed: Arm D `DEFAULT_MAX_TURNS` 50 → 90. The first pilot attempt launched from
      pre-fix code (unsuffixed workspace, no vendored deps); the pilot is re-run from scratch so
      every unit sees the same runner.
- [x] **Stale Foundry markers made Arm A drop its remaps** — `crytic_compile` overrides
      `solc_remaps` from the detected build system when the working dir looks like a Foundry
      project (`crytic_compile.py:157-178`), replacing our `--solc-remaps` with `foundry.toml`'s
      list. A stale `lib/` left the Foundry markers in an Arm A tree, the override produced `""`,
      `solc_remaps.split(" ")` yielded one empty argv token, and solc died with `"" is not found`
      writing no JSON — scored as a spurious `compile_failed`. Fixed: non-D arms strip
      `foundry.toml` / `out/` / `cache/` unconditionally (was only when `lib/` was absent);
      regression test `test_non_d_arm_strips_foundry_markers`. Verified `2024-01-radiantcapital_exp`
      compiles again (`ok`, 47 findings).
- [x] **Arm A picked the wrong compiler four ways** — the 85-unit `onchain_verified` sweep still
      reported `compile_failed` on an irreducible residue after the Foundry-marker fix. Four
      distinct causes, all in compiler selection:
      1. **Caret ranges were major-locked for 0.x** — `^0.7.0` was read as `ver[0]==0`, so
         `0.8.38` "satisfied" a `^0.7.0` pragma and solc died on the version mismatch
         (`2024-02-swarmmarkets_exp`). Fixed: `_caret_satisfies` locks the leading nonzero
         component (`^0.7.0` = `>=0.7.0 <0.8.0`).
      2. **pragma reader took the first 4 KB and did not skip comments** — a merged Etherscan
         listing keeps every original header, so a commented `// pragma solidity ^0.8.0;` was
         read first and the real `0.8.18` at L755 was never seen (`2025-03-rnspay_exp`). Fixed:
         `_read_pragma` reads the whole file and skips comment lines.
      3. **flattened-listing gate was tree-wide, not per-closure** — autopool/olpc ship a
         marker-stripped `c0` (0 imports, undefined parents) next to an imported-Uniswap `c1`;
         the tree-wide test saw `c1`'s imports and never flattened `c0`. Fixed: the gate runs per
         `src/cN/`, and a single-closure unit that unpacks straight into `src/` falls back to it.
      4. **newest satisfying solc beaten by the declared one** — bebop builds clean on its
         verified `0.8.27` but hits "Stack too deep" on `0.8.38`. Fixed: `_solc_for_source`
         prefers the submitter's declared compiler per closure, newest only as fallback; a
         residual "Stack too deep" retries once with `--solc-args=--via-ir --optimize`
         (`--via-ir` alone still fails), and `solc_args` is recorded per group.
      All eight previously-failing units now scan: swarmmarkets 1, bebop 7, rnspay 2,
      autopool 9, olpc 14, novabox 8, bitway 15, mo_exp 3. Regression tests
      `TestSolcPragmaSelection` (5 cases) + `test_flatten_gate_is_per_closure_not_per_tree` +
      `test_pragma_skips_commented_header_and_reads_past_4kb`.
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
python3 -m unittest discover -s test       # 54 tests, 1 skipped
python3 test/test_benchmarks.py            # 37 tests
python3 benchmarks/recost.py               # idempotent: 0 repriced
python3 benchmarks/summarize.py --results-dirs <completed> --verify
```

Merge criteria for the milestone: README results section reflects committed numbers, at least
one arm completes the full Tier 2 set, and the summary regenerates with zero drift.

---

## Live pilot notes (2026-11-29)

Arm B at `medium` — **complete**, 9/10 `status=ok`, $0.6381:

| Unit | Status | Duration | Deepseek cost |
|---|---|---|---|
| `2026-11-gdc_exp` | **timeout** | 900.0s | $0.2591 |
| `c4-twin-2025-02-liquid-ron-mitigation` | ok | 856.9s | $0.0553 |
| `2025-04-impermaxv3_exp` | ok | 660.8s | $0.0492 |
| `2024-01-radiantcapital_exp` | ok | 626.7s | $0.0722 |
| `c4-2025-01-liquid-ron` | ok | 494.2s | $0.0379 |
| `matched-dl-zircuit-staking-eth` | ok | 485.3s | $0.0303 |
| `c4-2024-05-bakerfi` | ok | 289.8s | $0.0328 |
| `c4-twin-2025-01-bakerfi-mitigation` | ok | 223.2s | $0.0351 |
| `matched-dl-aave-v4-base` | ok | 215.3s | $0.0356 |
| `hardened-aave-v3-origin` | ok | 113.3s | $0.0304 |

`2026-11-gdc_exp` is the only timeout, and it is **not** a harness or label defect. The
prediction record shows the known zero-cache large-context pathology from
`RUN_SMOOTHNESS_PLAN.md` §1: 925,459 input tokens, `cache_read_input_tokens = 0`, 26 output
tokens — the model re-read a full context every turn without caching. Arm A also fails this
unit, as `compile_failed` (single 873-line `GDCToken.sol`), so no arm currently scores it.

Two things follow for the full run:

- Its $0.2591 is a **stream-sum upper bound, not a measured cost**. The result envelope never
  arrived, so `cost_usage_source = stream_sum`, and per `RUN_SMOOTHNESS_PLAN.md` each turn
  reports cumulative usage — the sum overstates. Envelope-derived costs elsewhere are exact;
  timeout costs are ceilings.
- Decide whether to keep it in the Tier 2 set. It is a legitimate POS-EXPLOIT label, so
  dropping it for being hard is the wrong reason; but if no arm can complete it, it carries
  no discriminating signal and belongs in a separately-reported "no arm completed" bucket
  rather than inside an arm's recall denominator.

**Two FPs on negatives, both verified.** `c4-twin-2025-01-bakerfi-mitigation` and
`c4-twin-2025-02-liquid-ron-mitigation`, each raising two Highs with line-level evidence.
Both are real statements about the mitigated tree and neither was closed by the mitigation;
full evidence is in `benchmarks/adjudications/verification-2026-11-29-liquid-ron-twin.md`
and the bakerfi notes below.

### `c4-twin-2025-01-bakerfi-mitigation`

Verified against `benchmarks/.cache/repos/c4-twin-2025-01-bakerfi-mitigation__sponsor`: both
lines are present and unchanged from the original `c4-2024-05-bakerfi` tree.

- `StrategyLeverage.totalAssets()` (L219) hardcodes `PriceOptions({maxAge: 0, maxConf: 0})`, and
  `PythOracle._getPriceInternal` (L56-58) therefore calls `getPriceUnsafe`. Unchanged by the
  mitigation.
- `_convertToCollateral()` (L668) and `_convertToDebt()` (L703) initialise `amountOutMinimum = 0`
  and only compute a bound inside `if (getMaxSlippage() > 0)`. Unchanged by the mitigation.

### `c4-twin-2025-02-liquid-ron-mitigation`

Full write-up: `benchmarks/adjudications/verification-2026-11-29-liquid-ron-twin.md`. In short:

- The cached `_getTotalStaked` that feeds `totalAssets()` is **introduced by the mitigation**.
  The original `c4-2025-01-liquid-ron` reads staked balances live via `_getTotalStakedInProxy()`
  on every `getTotalStaked()` call. So the staleness observation is new relative to the
  2025-01 contest, not a missed disclosed finding.
- Neither tree has any cancel/refund path for withdrawal requests
  (`rg -ni "cancel|refund|rescind|abort"` finds nothing), and `finaliseRonRewardsForEpoch()` is
  `onlyOperator whenNotPaused`. That claim is unchanged by the mitigation but is a liveness
  property, not an asset-extraction path.

Neither is a disclosed finding, and the mitigation did not target them. Fail-closed keeps both
units `unadjudicated-FP`; promoting to `plausible-new-bug` or `out-of-scope` (un-FP) is a
measurement decision that requires a recorded adjudication, not a rubric change.

**Cost accounting confirmed on real data.** `2024-01-radiantcapital_exp` stored
`cost_reported_usd = $1.4567` (the proxy's sonnet-list figure) against
`cost_usd = $0.0722` at deepseek rates — a 20× overstatement removed, `cost_usage_source`
= `result_envelope`, `cache_read_input_tokens` = 913,408 (caching live). This is the
end-to-end proof of the double-count fix that the unit test only simulated.

**Duration expectation.** ~290–660s per unit at `medium` through the proxy. A 10-unit arm
takes ~60–90 min wall-clock; three arms serialized ~3–4.5 h. Not a harness defect — the
per-unit ceiling is 900s and nothing has approached it.

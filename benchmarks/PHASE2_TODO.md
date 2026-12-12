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
| Four-arm runner with watchdog + stream-json | `benchmarks/run_eval.py` | 73 unit tests |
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
      hit the 900s ceiling), $0.6381 total (`pilot2_armB_medium`, `--budget-usd 5`). Judged
      with the liquid-ron verdict applied: `strict TP=0/1 scorable (5 positives),
      root-cause TP=0/5, function-any-contract=1/5, FP=1/5` (FPR 2/5 → 1/5 after the
      adjudication). Two units ran concurrently under the default `--workers 2`.
- [x] **Arm C pilot at `medium`** — **complete, 10/10 `status=ok`**, $0.4524, no timeouts
      (`pilot2_armC_medium`, `--workers 1`). Judged: `strict TP=0/1 scorable,
      root-cause TP=1/5, function-any-contract=1/5, FP=1/5`. The one root-cause hit is
      `2025-04-impermaxv3_exp`. `2026-11-gdc_exp` completes here (2 Crit/High) where B and D
      timeout — C is the only arm that scores it.
- [x] **Arm D pilot at `medium`** — `pilot2_armD_medium` ran under `--budget-usd 5` and
      **stopped at 6/10**: 1 `ok` (`2024-01-radiantcapital_exp`, root-cause TP), 5 timeouts
      (2 on the 150 s idle ceiling, 3 on the 900 s hard ceiling). The 4 units after the stop
      were never attempted. Judged over the 6 written: `root-cause TP=1/5, FP=0/1`. The pilot
      is **not** at parity with C. The budget stopped a run that had really spent ~$0.60 — see
      the cost bullet below.
- [x] **Diagnose the 5 Arm D timeouts — none is a PoC loop, and none is a dead backend.**
      Cross-checked each unit against the provider's own request log (`~/.cc-switch/cc-switch.db`,
      table `proxy_request_logs`, one `session_id` per unit), with `created_at` read as request
      completion so `start = created_at − latency_ms`. That reading reproduces every unit's
      recorded wall clock to within ~2 s (radiant 438.0 vs 438.7; twin 898.3 vs 900.1), so the
      timestamps are trustworthy. The timeouts split into two causes:
      - **Idle-ceiling kills — `2025-04-impermaxv3_exp` (601.8 s) and `2026-11-gdc_exp` (379.9 s).**
        Each ends with a single request the proxy held for exactly **150.0 s** and returned
        **0 output tokens**; no further events reached the runner, so the 150 s idle watchdog
        fired. ~220 s and ~209 s of silence precede each kill. This is a genuine upstream hang.
      - **Hard-ceiling kills — `c4-2024-05-bakerfi`, `c4-2025-01-liquid-ron`,
        `c4-twin-2025-01-bakerfi-mitigation` (900 s).** Their sessions were still issuing
        requests at the ceiling (twin's last request started 5 s before its kill), so these are
        slow runs, not stalls.
      `--timeout-sec` is therefore not a single lever: raising it cannot help the two idle
      kills, and the three hard kills are dominated by deepseek-flash latency on large
      multi-closure targets. The route is deterministic and healthy throughout — 753 HTTP 200s
      in the window, zero error statuses.
- [x] **The `error_subtype` on every timeout is a parser artifact, not a diagnosis.** All five
      carry `thinking_tokens` or `task_notification`, which reads like the model sat thinking.
      It does not: `extract_json_from_llm_output` reverse-scans for any JSON object with a
      `"subtype"` key (`run_eval.py:796-803`), so on a killed stream the last match is a
      *progress* event (`{"type":"system","subtype":"thinking_tokens"}`), never the result
      envelope. `run_eval.py:1896` then prefers that value over the real exit reason:
      `parsed.get("error_subtype") or (exit_reason if timed_out else None)`. **So the record
      loses whether a unit died on the 150 s idle ceiling or the 900 s hard ceiling** — the one
      fact that separates a stall from a slow run. That is exactly how the first version of this
      note came to claim all five died at 900 s; they did not. Left open below.
- [x] **SURPRISING: every Arm B/C/D pilot number was produced by deepseek-v4-flash, not
      Sonnet.** `route.served_model` is `deepseek/deepseek-v4-flash` on all 30 scored units
      across `pilot2_armB_medium`, `pilot2_armC_medium`, `pilot2_armD_medium`, and
      `route_observed.served_by_anthropic_units` is 0. The runs were launched with `--model sonnet`; the active
      claude provider in cc-switch (`Command Code`, id `35f3cd5a…`) sets
      `ANTHROPIC_DEFAULT_SONNET_MODEL=deepseek/deepseek-v4-flash[1m]`, so the alias resolves to
      deepseek **by configuration, not by a proxy defect**. `proxy_request_logs` held 5,848 such
      `claude-sonnet-4-6 → deepseek/deepseek-v4-flash` requests when this line was written on
      2026-11-30 (24,263 by 2026-12-12).
      Published Table 1 labelled all three `sonnet`. Fixed in rendering: `judge.py` records
      `served_model`/`declared_model` per record, `summarize.py` emits `served_models` +
      `served_model_mismatch` and renders `§ served <name>` in both MD and LaTeX, README §Table 1
      states the mismatch. **Table 1 is now a deepseek-v4-flash result**; any Sonnet claim must
      wait for a run on a provider that actually serves Claude.
- [x] **Arm D's `--budget-usd 5` stop was triggered by inflated cost, not real spend.** The six
      written units record $5.1972 of `stream_sum`-derived cost. The same six sessions in
      `proxy_request_logs` total **$0.5958** — 8.7× lower — and repricing those proxy token
      counts at the runner's own rate table gives $0.6067, i.e. the supervision stream
      over-counts tokens by ~8×. The budget cap therefore fired on a number roughly 8× the
      truth, and D stopped at 6/10 having really spent ~$0.60 of its $5. Recorded `cost_usd`
      for any timeout unit is an upper ceiling, not a measurement.
- [x] **Stop the stream-sum from squaring cumulative usage.** `_iter_stream_events` added every
      assistant event's usage, but those events carry *cumulative* session totals, so N turns
      multiplied the count by ~N: the Arm D pilot's 8.6M input tokens against 115 output tokens
      is a squared cumulative read, not a real session. Merged with `max` per field instead, so a
      killed unit's ceiling is the last snapshot rather than a sum of snapshots. Defaults raised
      in the same pass (`--timeout-sec` 300→1800, `--idle-timeout-sec` 120→150, `--budget-usd`
      10→25) so the still-honest ceiling no longer trips the cap mid-run.
- [x] **Re-run D.** `benchmarks/results/tier2_armD_20261130_093449/` — 10/10 attempted,
      **7 `ok` / 3 `timeout`**, $0.82 total (**$0.082/unit**, vs the old stream-sum's $0.87).
      Ceiling 900→1800 recovered the two slow-but-progressing units (radiantcapital 809s,
      impermaxv3 624s, liquid-ron 1072s). The three that still timed out are true hangers that
      burn the full ceiling: `gdc` (3 turns then silence), `bakerfi` (whole-repo POS-AUDIT, zero
      closure addresses), `twin-liquid-ron-mitigation`. Root-cause TP=1/5, FP=1/5 (one false
      positive on `twin-bakerfi-mitigation`). Per TODO rule this is an **80%-at-best,
      actual-70% ok-rate → below the 90% gate**, so the decision below is fix-and-re-pilot.
- [x] **Decide final N** — **blocked by the 90% gate; do not scale to 120 yet.** D sustains only
      7/10 on the pilot because three units hang at the full ceiling regardless of timeout value.
      The full manifest is **120 units** (`benchmarks/tier2_manifest.json`: 45 POS-EXPLOIT +
      15 POS-AUDIT + 60 NEG; 105 scored + 15 audit-only). Scaling now would burn ~30 min × the
      hang rate per stuck unit and yield nothing on them. Fix the hangers first (see below), then
      re-pilot to confirm ≥90% before committing to N.
- [x] **The three hangers are transient stalls, not uncompletable units.** All three pilot
      timeouts recover on a standalone re-run: gdc `ok`/40 turns/603s, bakerfi `ok`/26 turns/463s
      (`benchmarks/results/tier2_armD_hang_diag_20261130/`), twin-liquid-ron `ok`/41 turns/749s.
      Their captured streams show max gaps of 8–17s and no blank lines, so none was the idle
      watchdog. Effective pilot coverage is therefore 10/10, but a 120-unit run will still eat
      ~30 min per transient stall. `--retries N` (below) re-runs a `timeout` only, so the
      scale-up can absorb a stall without dropping the unit; that feature, not a timeout bump, is
      the unblock for N. Re-pilot at `--retries 2` before scaling to confirm the effective
      ok-rate clears 90%.
- [x] **Diagnose the gdc hang** — **not reproducible; the idle watchdog is not the cause.** Re-ran
      gdc alone (Arm D, same flags) at `benchmarks/results/tier2_armD_gdc_diag_20261130/`: `ok`,
      40 turns, 603s, $0.093, with a Critical on the root contract. The pilot's hard timeout at
      1800s did not recur. `--debug-events` captured the raw stream (10,873 lines, 0 blanks, max
      inter-event gap 17s), so the child streams continuously and the 150s idle ceiling is never
      in play. The `last_event`-before-blank-check ordering in `_iter_stream_events` is
      technically wrong but is not what stalled that run; left unpatched per confirm-before-fix.
      The real fix that made gdc scorable was the label bug below, not a hang fix.
- [x] **`root_function: "CAUSE"` placeholder blocked root-cause TP.** Six POS-EXPLOIT labels
      carried a literal `"CAUSE"` (gdc, spiralhookv2, mus, nimiq, internettoken, x7finance), which
      `judge._match_function` substring-matched but could never hit: a perfect finding on the right
      contract and function scored `root_cause_tp=False`. Treated `"cause"` as unlabeled, like an
      empty `root_function`. gdc's correct-contract finding now scores TP; the committed pilot's
      gdc (a timeout with no findings) is unchanged, so published Table 1 numbers do not move.
- [x] **`--debug-events` stream sidecar** — persist every raw line per unit to
      `<unit>_r<N>.events.jsonl` so a future hang can be diagnosed from the captured stream
      instead of a re-run.

- [x] **Judge the completed arm B run** — `benchmarks/results/pilot2_armB_medium/judgments.json`.
- [x] **Re-pilot Arm D at `--retries 2` — 90% gate CLEARED.** `tier2_armD_20261130_134854/`:
      **10/10 `ok`** (100% ok-rate ≥ 90%), total $0.9842, fully measured (zero timeout units).
      The retry fired once — `twin-liquid-ron-mitigation` attempt 1 hit the hard ceiling, attempt
      2 returned `ok` (906s) — and was absorbed; the other 9 needed no retry. Judged with the
      liquid-ron adjudication applied: `strict TP=0/1 scorable, root-cause TP=2/5,
      function-any-contract=2/5, FP=1/5`. Root-cause TP doubled vs `093449` (1→2) because
      `gdc` now completes and its CAUSE-label finding scores. This run **supersedes**
      `tier2_armD_20261130_093449` in Table 1 (summarize keeps the more complete run per arm;
      `093449` moves to `superseded_runs`). Table 1 Arm D is now 40% root-cause recall / 20% FPR /
      F1 50% / $0.10 / 628s, up from the stale `pilot2_armD_medium` row earlier in the README.
- [x] **Judge double-count fixed.** `judge.py` globbed every `predictions/*.json`, so a retried
      unit's archived `{unit}_r{rep}_attempt{N}.json` scored as a second record (11 records for 10
      units, and a timeout scored alongside the recovered `ok`). Now excluded by `_attempt` in the
      stem; regression test `test_retry_attempt_archive_is_not_double_counted`. No committed run
      before the retry had attempt files, so no published number moved.
- [x] **Decide final N** — **gate now cleared at 100% ok-rate; scale to N=120 is unblocked.**
      The `--retries 2` re-pilot confirms a 120-unit run absorbs transient stalls without dropping
      units. Scale-up is the next action, not a blocked decision.
- [x] **`c4-twin-2025-01-bakerfi-mitigation` FP verified as a PoC-confirmed new defect.**
      Arm D's Critical there (`StrategySwapAnd.undeploy` missing `onlyOwner`, pays `msg.sender`)
      reproduces from a clean compile: `forge test --match-test test_unauthorized_undeploy_drain`
      `[PASS]`, attacker with zero shares/capital extracts the full 100e18 deployed. The whole
      `StrategySwapAnd` family is absent from the original `c4-2024-05-bakerfi` tree, so this is
      mitigation-introduced (new code), not a pre-existing or disclosed 2025-01 finding. Evidence:
      `benchmarks/adjudications/verification-2026-12-01-bakerfi-twin.md`. Candidate verdict
      `plausible-new-bug` (same bucket approved for liquid-ron claim 1), **not yet recorded** —
      recording it moves Arm D FPR from 1/5 to 0/5, an adjudication decision left to the user.
- [x] **Record the bakerfi-twin adjudication** — recorded as `plausible-new-bug` in
      `benchmarks/adjudications/verdicts.json` (`approved_by: user`); re-judge moved Arm D FPR
      1/5 → 0/5.
- [x] **Adjudicate the remaining Arm D FP pool against the fail-closed gate** (Step 2 of the
      handoff). First pass (2026-12-11) recorded all 5 unadjudicated FPs (`thorwallet`,
      `accountable-arbitrum`, `bitway-earn-bsc`, `brickken-base`, `lagoon-arbitrum`) as
      `plausible-new-bug`, `gate_forged: false`, on a documentary source review. **That first pass
      is superseded** — the final buckets are 4 × `documentary-defect` and 1 × `confirmed-FP`
      (`lagoon`, via a separate-pin fork PoC), and the FPR effect below no longer holds. See the
      "Adjudication reclassified" entry further down for the current values.
- [x] **Adjudication reclassified, and 4 of 5 still await sign-off.** The reclassification
      (2026-12-11) replaced two of the first-pass buckets. Current state in
      `benchmarks/adjudications/verdicts.json`: `documentary-defect` — `accountable-arbitrum`,
      `bitway-earn-bsc`, `brickken-base`, `thorwallet` (the last also flagged
      `disclosed_unmitigated: true`, since it matches a public Code4rena THORWallet High rather
      than an undisclosed bug); `confirmed-FP` — `lagoon-arbitrum`, backed by
      `benchmarks/pocs/` and `gate_basis: executable-fork-free-poc`. `documentary-defect` units
      leave the clean-FPR denominator but are counted in `documentary_defect_neg` (4 on Arm D), so
      the pool shrinks visibly instead of silently. **Approved 2026-12-12:** all four
      `documentary-defect` verdicts carry `approved_by: user`; `lagoon-arbitrum` is
      `poc-verified`. Current scored effect is Arm D total FPR 1/60 and clean
      FPR 1/54 (1.9%) — the earlier `5/60 → 0/60, 0/53` figures are void.
- [x] **Arm D was single-backend; an earlier "8 units on a different model" claim was wrong.**
      The 8 contaminated units re-run on 2026-12-11 were reported by `_route_facts` as
      `claude-sonnet-4-6`, which suggested the proxy re-routed between the Dec-2 base run and the
      Dec-11 repair. It did not. `_route_facts` read `message.model` from the CLI envelope, and
      cc-switch rewrites both that field and the `modelUsage` key to the *requested* alias, so a
      deepseek-served unit reports `claude-sonnet-4-6` and an envelope-based reader cannot tell
      the two apart. cc-switch's own `proxy_request_logs` keeps `request_model` and `model`
      separate: grouped by `session_id`, **all 67 base-run sessions and all 11 repair sessions
      resolve to `deepseek/deepseek-v4-flash`**. Detector fixed —
      `run_eval.py::_served_model_from_proxy_log` now reads the proxy log by `session_id` and
      records `served_model_source` (`proxy_request_log` vs `cli_envelope`) so a fallback is
      visible instead of silent. `splice.run_meta` carries `served_model_verification`; the
      README row names one backend. No recall number moved — the fix is attribution only.
- [x] **Run the full Tier 2 set** for each arm at the decided N, within `--budget-usd`.
      Arm A full 120-unit set complete: `tier2_armA_20261129_234633/` — 104 `ok`, 4 `timeout`,
      5 `compile_failed`, 7 `skipped_no_local_source`.
      Arm D full 120-unit set: base run `tier2_armD_20261201_021822/` — 113 `ok`, 6
      `runner_error`, 1 `timeout`. **Superseded by `tier2_armD_20261211_spliced/`** (111 `ok`,
      6 `runner_error`, 3 `timeout`):
      8 units had inherited a prior run's `test/` directory, so their PoC receipts were not
      their own; re-run clean after the `prepare_unit_workspace` purge fix (`875e3f3`), 8/8
      complete at $16.65. Scored **28/60 root-cause recall, 1/60 FPR (1.9% clean FPR)**. A vs D
      at N=120 in README Table 3 (`benchmarks/results/summary_full120.{json,md,tex}`). Arms B
      and C remain at the 10-unit pilot.
- [x] **Table 2 portability** — 20-unit subset run on `z-ai/glm-5.3-flash` (Arm B) and Slither
      (Arm A): `tier2_armB_20261130_050341/`, `tier2_armA_20261130_043100/`. Result is a
      **coverage collapse**: glm completed only 6/20 units at the pilot budget (10 `timeout`,
      4 `runner_error`), so recall rests on 6 units and the cross-model paired test shares just
      1 unit with the deepseek pilot — no valid paired comparison. Recorded in README Table 2
      with the `route_observed: null` / effort-unverified caveat. Do not present this as a
      model ranking; it is a fixed-budget coverage finding. Raising `--timeout-sec`/`--max-turns`
      for glm was declined (hours of spend for a number still incomparable to deepseek).

### B. Regenerate and publish the summary

- [x] `summarize.py` over the completed run dirs → `summary.json`, `SUMMARY.md`, `tables.tex`.
      Done over the four 10-unit pilot dirs: `tier2_armA_20261130_015728` (fresh post-fix Arm A,
      10/10 `ok`), `pilot2_armB_medium`, `pilot2_armC_medium`, `pilot2_armD_medium`. The
      superseded `pilot_armA` is documented as stale-artifact-poisoned (0 findings on 8/10 units).
- [x] Verify zero drift: `summarize.py --verify` → `[PASS] Zero drift verified`.
- [x] Confirm no summary row mixes `cost_basis` values — all rows carry a single key.
- [x] One row per arm — `_pick_one_per_key` keeps the most complete then most recent run per arm
      and lists the rest in `superseded_runs`; regression test
      `test_one_row_per_arm_prefers_complete_run`.
- [x] **Positive/negative McNemar split** (Step 5.1). A pooled paired test over a 50/50 corpus can
      hide a two-directional effect (recall won on positives, FPR avoided on negatives) behind one
      p-value. `summarize.py` now emits a split table scoring each unit type separately. A-vs-D:
      positives A-only 3 / D-only 17 (p=0.0026), negatives A-only 0 / D-only 36 (p≈0).
- [x] **Stratified FPR** (Step 5.2). No `audit_status` boolean exists in the manifest/corpus, so
      FPR is stratified by measured Solidity LOC quartile (`fpr_by_loc_quartile`, from cached
      sources via `judge.estimate_solidity_loc`) and by negative type (`fpr_by_category`).
      Documented honestly rather than fabricating an audit-status field. Arm A FPR climbs 0.5 →
      0.9 then dips to 0.7 across LOC quartiles 1 → 4; Arm D is 0.1 (q1, a single FP) then 0.0 in
      q2–q4.
- [x] **Bayes precision at 1% / 5% / 10% base rates** (Step 5.3). Emitted per arm
      (`bayes_precision_{1,5,10}pct`) and per LOC stratum. Arm D: 22.0% / 59.6% / 75.7%; Arm A:
      0.4% / 2.0% / 4.0%.
- [x] **Clean-FPR column** — total-pool FPR penalizes an auditor for correctly flagging a real,
      previously-undisclosed defect in a nominally-negative unit. `fpr_clean` drops
      `adjudication_bucket ∈ {plausible-new-bug, out-of-scope, documentary-defect, missed-FP}` from
      the denominator; both columns are shown. Arm A: total 61.7% vs clean 68.5% (6 excluded units
      leave 54 truly-negative, 37 still FP).
- [x] **POS-AUDIT `proof_path_unavailable`** (Step 4). All 15 POS-AUDIT units have
      `fork_block: null`, so the fail-closed gate cannot run against them and a proof-backed TP is
      unreachable regardless of auditor quality. `judge.py` marks these
      `proof_path_unavailable: true` and `summarize.py` surfaces the count per arm (15) instead of
      reading them as architectural misses.
- [x] **Combined full-N summary regenerated** — Arm A re-judged under the new
      manifest/cache wiring to populate `loc`/`has_fork`/`proof_path_unavailable`, then
      `summarize.py` over both full 120-unit dirs → `summary_full120.{json,md,tex}`,
      zero-drift `--verify` PASS. (Supersedes `fullset_120_ad.*` for the methods columns; that
      file predates the gate-adjudication and split-statistics fields.)

### C. Rewrite the README results section (Do NOT merge without this)

`README.md` §"Empirical Benchmark & Detection Results" currently claims **1,260 incidents,
879 PoCs, 100.0% PoC-invariant detection, 94.5% coverage** with a per-class matrix. None of
that is produced by the harness in this PR, and the 100% figure is not a measured
out-of-sample number. This is the largest correctness risk in the milestone.

- [x] Replace the hand-entered table with numbers from the committed `SUMMARY.md`, or label
      the existing table explicitly as a historical aggregate with its provenance and date.
      Done: README §"Empirical Benchmark Corpus" now carries measured Table 1 from the four
      pilot dirs; the old 1,260/100% aggregate was already removed in `b1c6c4e`.
- [x] Every headline number must name the run directory that produced it — arms table and the
      Table 1 caption name all four run dirs.
- [x] Do not present Tier 3 descriptive cases inside pooled precision/recall — Table 1 is Tier 2
      only; Tier 3 stays `pool_into_pr: false`.
- [x] **Report root-cause recall, not strict recall.** Table 1 leads with root-cause recall;
      strict recall is in `SUMMARY.md` with the `needs_review` footnote.
- [x] **State the residual label gap.** README now says root-cause recall is a lower bound and
      names the radiantcapital/impermax proxy-vs-AToken mismatches.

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

- [x] **`error_subtype` reports a progress event instead of the timeout cause.** On a killed
      unit the runner recorded `error_subtype: thinking_tokens` (or `task_notification`) and
      lost the real exit reason. Two faults compounded:
      1. `extract_json_from_llm_output` reverse-scanned for the last JSON object carrying a
         `"subtype"` key. A stream-json run emits progress events like
         `{"type":"system","subtype":"thinking_tokens"}` before the result envelope; when the
         process is killed no envelope arrives, so the progress event won and was returned as
         `parse_error: cli_thinking_tokens`.
      2. The record then preferred it over the watchdog's verdict.
      Fixed: the scan is tiered (a `result` envelope always wins, a progress event is only a
      fallback and never becomes a `parse_error`; a stream with neither reports
      `stream_ended_without_result`), and on a timeout the watchdog's `exit_reason` takes
      precedence (`idle_timeout` vs `hard_timeout`). Regression tests in
      `TestKilledStreamReportsExitReason`. No published table was affected — `status=timeout`
      derives from `timed_out`, never from `error_subtype`.

- [x] **Hardhat/`node_modules` and nested-`lib` dependencies are now vendored.** All five
      `compile_failed` units from the full-set Arm A run were recoverable by fetching what the
      sources import. Implemented in `run_eval.py`:
      - `_lockfile_versions` / `_declared_npm_versions` — pin each declared package to the
        version the submitter's lockfile selected, read from the root *or* every workspace
        `package.json`/lockfile. Keying by `(name, declared spec)` keeps erc4337's two OZ majors
        apart (transitive `3.4.2-solc-0.7` vs declared `5.x`).
      - `_source_import_packages` — install only what the repo's Solidity imports, not its whole
        `package.json` (thorwallet: 16 s / 33 MB instead of 8 min / 1.3 GB).
      - `_npm_install_package` — one exact `(name, version)` per cached tree, so a private
        sibling dependency that npm cannot resolve no longer aborts the whole install.
      - `_local_packages` / `_vendor_local_packages` — vendor workspace packages the contracts
        import by name (`@equilibria/root`, `@equilibria/perennial-v2`, …) from the clone itself;
        npm has no registry copy of them. Local copies win over a registry version.
      - `_lib_dirs_to_vendor` — find root *and* per-package nested `lib/` directories
        (`sherlock-2024-11-tally` ships `staker/lib` + `govstaking/lib`, no root `lib/`).
      Verified against the real trees: `c4-2025-02-thorwallet` ok/1,
      `c4-twin-2025-03-thorwallet-mitigation` ok/1, `hardened-erc4337-entrypoint` ok/21,
      `sherlock-2024-11-tally` ok/72, `sherlock-2024-02-perennial-v2-3` ok/28 — all six
      previously `compile_failed`. Regression tests in `TestNpmAndWorkspaceVendoring`.
      Residual: a repo that vendors a dependency *only* as a git URL with no lockfile entry is
      still not fetched — none in the current corpus.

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
- [x] **Arm A dropped declared remappings for the `matched-dl-*` cluster** — 12 downloaded-mainnet
      units still `compile_failed` after the compiler fixes. Five distinct causes, all in how
      remappings are read and where Slither runs:
      1. **declared file never read** — `run_arm_a` only looked at `ws/remappings.txt`. Units whose
         Standard JSON declared `settings.remappings` write them to `src/remappings.txt` (closure-
         wrapped: `out_src_dir.parent = src/`) or `ws/remappings.txt` (flat: `out_src_dir.parent =
         ws/`). Fixed: read declared remappings from either location, declared first.
      2. **derive cannot map a scoped prefix to a differently-named dir** — `_derive_vendored_
         remappings` matches by path suffix, so it cannot bridge `@openzeppelin/contracts-
         upgradeable` to a vendored dir named `openzeppelin-contracts-upgradeable`. Declared files
         are authoritative for scoped prefixes; derived stays the fallback for absolute in-source
         prefixes (`import "src/FeeManager.sol"`).
      3. **remap targets resolve against cwd** — solc resolves a remap target relative to the
         subprocess cwd, and declared targets are relative to the submitter's **project root**
         (each `src/cN/` when wrapped, `src/` when flat). Fixed: `_project_root_for` maps a target
         back to its closure root and Slither runs with `cwd` set there, so declared remaps resolve
         verbatim with no rebasing.
      4. **derived output clobbered the declared file** — the old code wrote derived remaps over
         `ws/remappings.txt`, which the unpack also writes declared remaps to, corrupting six flat
         units. Fixed: derived output goes to `derived_remappings.txt`; `ws/remappings.txt` is never
         written by derive.
      5. **viaIR trigger too narrow** — the retry only fired on "Stack too deep". `Copying of type
         struct ... to storage is not supported in legacy (only supported by the IR pipeline)` needs
         the same `--solc-args=--via-ir --optimize` (`usd-ai-arbitrum`). Broadened the trigger.
      6. **additive preparation let a stale remap file shadow the fresh one** — `prepare_unit_workspace`
         never wiped the workspace, so a `remappings.txt` left by an older unpack (or a pre-fix run
         that wrote ws-root-relative derived remaps to `ws/remappings.txt`) survived and was then
         misread as a declared, project-root-relative file. cwd set to the closure root turned its
         `src/cN/lib/...` targets into `src/cN/src/cN/lib/...`, so `bebop_dex`, `d3xai`, `ybtoken`
         regressed to `compile_failed` from a clean sweep. Fixed: purge the remap artifacts this
         function can rewrite (`ws/remappings.txt`, `ws/derived_remappings.txt`, and the flat-unit
         `src/remappings.txt`) before unpacking, so the fresh declared file is the only one present.
      7. **github_repo units resolved ws-root-relative remaps from the wrong cwd** — once (1) let a
         `github_repo` unit read its declared remaps from `ws/remappings.txt`, those targets are
         workspace-root-relative (`src/_deps/...`, written by `_merge_workspace_remappings` and
         validated against `ws_dir`). The instance loop still resolved *all* declared remaps from
         `_project_root_for` = `ws/src`, doubling the prefix to `ws/src/src/_deps/...`, so every
         C4-clone unit (`c4-2025-01-liquid-ron`, `c4-2024-05-bakerfi`, twin mitigations) went
         `compile_failed`. The prior run's `ok, 0 findings` on these was the silent zero-contract
         scan (false clean), now caught. Fixed: select cwd by source kind — `github_repo` runs from
         `ws_dir`, Etherscan from its project root. Verified bakerfi 5, liquid-ron 17. `thorwallet`
         stays `compile_failed`: a Hardhat/npm repo whose OZ lives only in never-installed,
         gitignored `node_modules`, so it is not self-contained and needs `npm install`.

      All 12 units now scan: lagoon 9, d2-finance 4, ftusd 22, lend 13, iaero 0, seamless 6,
      usd-ai 5, yieldnest 11, symbiotic 4, piku 0, ethena 4, avant 2. Test suite 46/46 green;
      the flatten regression test's mock now resolves the relative target against `kwargs["cwd"]`,
      matching the new subprocess cwd contract.
- [x] `--workers` defaulted to 2 for every arm, so an LLM launch that omitted it ran two units
      against one proxy. Fixed: `resolve_workers` defaults Arm A to 2 and LLM arms to 1, and
      refuses `--workers > 1` for B/C/D. Help text and 4 tests updated; `workers` now recorded
      in `run_meta.json`.
- [x] **NEG-TWIN/NEG-HARDENED units were reported unreplayable, and that was a harness defect.**
      Two bugs hid the fact that a repo-only unit needs no fork to replay — its PoC is a Foundry
      test that runs in-workspace:
      1. `forge` treated every `.sol` under `src/` as a compile root, including vendored npm
         trees, so package `test/`/`mocks/`/`artifacts/` and OZ<5
         `TransparentUpgradeableProxy.sol` failed to compile (`Undeclared identifier _ADMIN_SLOT`).
         Fixed: `foundry.toml` now emits `skip = ["src/_npm/**", "src/_local/**"]`, so dependencies
         stay importable but stop being roots. A workspace re-prepped from cache can still carry a
         pre-fix `foundry.toml`, so the harness now also patches a `foundry.toml` that has no `skip`
         at all, and the list covers `src/_deps/**` and `src/lib/**` — the OpenZeppelin certora
         harnesses under `src/lib` were the reason `c4-twin-2025-02-liquid-ron-mitigation` still
         failed with `Source "src/lib/openzeppelin-contracts/certora/patched/utils/Pausable.sol" not
         found` long after the first two fixes.
      2. `_source_import_packages` collected only first-hop imports. `@layerzerolabs/oft-evm`
         imports peers never named by the repo's own Solidity, so they were never vendored. Fixed:
         transitive closure. `_vendor_npm_sources` also stopped copying whole packages, including
         their `test/` and `mocks/` trees.
      Result: both gate-hitting twins replay. bakerfi passes from its own archived PoC
      (`2 passed`, gas 546077); thorwallet's PoC is inconclusive (below). A third twin,
      `c4-twin-2025-02-liquid-ron-mitigation`, also replays (6 passed on `test/PoC.t.sol`) but
      carries 0 gate hits, so it is a method control in `GATE_REPLAY.md` and stays out of
      `gate_replay.json`.
- [x] **Corrected negative-side gate accounting: 6 of 9 hits retracted, 1 survived, 2 inconclusive
      — not "4/4 retracted".** Replay provenance decides whether a survivor is real. thorwallet's
      workspace PoC was authored by the auditor on 2026-12-12 *from the finding text*, so replaying
      it proves only that the mechanism is expressible; its 2 hits are `inconclusive-no-archived-poc`.
      bakerfi's PoC was born 7 minutes after its own run's prep marker and reproduces across 4
      independent runs, so its 1 hit is `gate-survived`. `gate_replay.json` and the summary's
      coverage cell (`0 + 1 local (1 inconclusive)`) both carry the split; a test enforces that a
      reconstructed PoC is never counted as a survivor.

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
python3 -m unittest discover -s test       # 136 tests, 1 skipped
python3 test/test_benchmarks.py            # 119 tests
python3 test/test_scripts.py               # 17 tests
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
and the bakerfi notes below. Liquid-ron is now adjudicated (see below); bakerfi remains
`unadjudicated-FP`.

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

Neither is a disclosed finding, and the mitigation did not target them. Liquid-ron is now
adjudicated (below); bakerfi stays `unadjudicated-FP` pending a matching decision.

**Liquid-ron adjudication (approved 2026-11-30).** Recorded in
`benchmarks/adjudications/verdicts.json`:

- Claim 1 (cached `_getTotalStaked` feeding `totalAssets()`) → **`plausible-new-bug`**: a
  mitigation-introduced defect, factual, not a disclosed 2025-01 finding, no PoC proven. This
  is the unit-level bucket.
- Claim 2 (irreversible withdrawal requests frozen by `whenNotPaused` finalisation) →
  **`out-of-scope`**: real in both trees, but a liveness property, not an asset-extraction
  path.

Re-judging `pilot2_armB_medium` with `--adjudications benchmarks/adjudications/verdicts.json`
moves Arm B FPR from 2/5 to 1/5 (`clean-TN` 3, `plausible-new-bug` 1, `unadjudicated-FP` 1).

**Cost accounting confirmed on real data.** `2024-01-radiantcapital_exp` stored
`cost_reported_usd = $1.4567` (the proxy's sonnet-list figure) against
`cost_usd = $0.0722` at deepseek rates — a 20× overstatement removed, `cost_usage_source`
= `result_envelope`, `cache_read_input_tokens` = 913,408 (caching live). This is the
end-to-end proof of the double-count fix that the unit test only simulated.

**Duration expectation.** ~290–660s per unit at `medium` through the proxy. A 10-unit arm
takes ~60–90 min wall-clock; three arms serialized ~3–4.5 h. Not a harness defect — the
per-unit ceiling is 900s and nothing has approached it.

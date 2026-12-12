# Fork-Backed Gate Replay: 3 Negatives Re-run Against Their Pins

Status: confirmatory result, 2026-12-12
Run: `benchmarks/results/tier2_armD_20261212_063032/`
Branch: `feat/phase2-benchmark-corpus`
Cost: **$0.38** for 3 units (not the ~$5 estimate, which assumed the $1.78/unit fork rate
observed on a large audited repo; these are small closures)

---

## What was run

The previous note (`GATE_COVERAGE.md`) reported 6 negatives claiming a `gate_confirmed` hit, of
which 3 had pinned chain state. This run replayed those 3 under the same conditions as the
published Arm D run (model `sonnet` → served `deepseek/deepseek-v4-flash`, effort medium,
max-turns 90, timeout 1800s) with `--fork-pins benchmarks/neg_fork_pins.json`, so each unit's
`fork_block` is populated in the workspace `target_manifest.json`.

Verified the pins reached the agent rather than being silently dropped: each unit's event stream
shows `createSelectFork` / `--fork-block-number` usage naming its own pinned block
(431669930, 11819801, 314548016).

## Result: all 3 gate claims retracted

| unit | published finding | gate hits (before → after) | turns | cost |
|---|---|---:|---:|---:|
| `matched-dl-accountable-arbitrum` | High: permissionless `acceptDefault()` re-freezes covered default | 1 → **0** | 37 | $0.10 |
| `matched-dl-brickken-base` | High: offchain-report nonce replayable | 1 → **0** | 41 | $0.11 |
| `matched-dl-lagoon-arbitrum` | High: uninitialized `lastFeeTime` first-settle underflow | 1 → **0** | 59 | $0.17 |

Each returned `findings: []` with the mechanism retained as an `unconfirmed_findings` entry
(`gate_confirmed: false`). The agent's reasons, all read from real state at the pinned block:

- **lagoon** — live `feeRates()=(100,2000)`. The underflow needs `managementRate > ~181 bps`; the
  deployed rate is 100 bps. With `totalAssets=0` at first settlement the fee mints 0 shares. The
  committed PoC at `benchmarks/pocs/matched-dl-lagoon-arbitrum/` only fires because it sets
  `mgmtRate=200bps` synthetically. Latent bug, not triggerable on live params.
- **brickken** — `_validateOffchainReport` hashes `offchainReport.nonce` but never compares it to
  `_nonces[signer]`; replay re-charges the same spender only, so `netProfit <= 0`. No extraction
  path under the gate.
- **accountable** — the factory is inert at the pin: `strategyImplementation=0`, `feeManager=0`,
  `signer=0`, 0 strategies, 0 balance. Deploy path reverts; no unprivileged path exists.

## Two limits, stated plainly

**1. All 3 pins are `temporal_match: false`, `pin_basis: "first_deployment"`.** This tests the
gate against state at each contract's first deployment, not the state that existed at the audit
date — for these 3 units no contemporaneous state exists (the closure address had no code at any
block ≤ audit date). For `accountable` this is decisive rather than incidental: the factory reads
all-zero because we are at its deploy block, before configuration. "Clean at the pin" is partly a
property of where we pinned, not proof the protocol is safe.

So this run establishes **the gate is replayable and self-correcting on negatives**, not that
these 3 units are false positives in a contemporaneous sense.

**2. Do not splice these into the published run.** The published record for these units carries an
adjudication (`documentary-defect` ×2, `confirmed-FP` ×1) that is a source-level determination
independent of what a re-run emits. `judge.py` assigns `clean-TN` to any negative with zero
Crit/High findings, so before the precedence fix below, splicing would have silently moved 2 units
whose documented defect still stands into the clean denominator — inflating the pool from 54 to 56
and dropping clean FPR to 0/56. That was an artifact of the judge's bucket precedence, not a new
finding. (The precedence has since been fixed: an adjudicated defect now outranks the
empty-findings branch, and a zero-finding `confirmed-FP` replay lands in `missed-FP`, out of both
numerator and denominator. Under that fixed precedence a splice would shrink the clean denominator
to 53, still at 0 FPs, but it is still wrong, because the replay is first-deployment state.)

**Also:** publishing `clean FPR 0/57` off a re-run would misattribute a score to the gate. The
honest statement is the one above: 3 of the 6 gate-hit negatives were replayed (carrying 3 of the
9 negative-side gate hits) and all 3 failed to reproduce at pinned state; the other 3 units
(6 hits) remain asserted.

## Effect on the published numbers

None. `summary_full120.json` is unchanged: recall 28/60 (46.7%), FPR 1/60, clean FPR 1/54
(1.9%). The 1.9% reflects the `judge.py` bucket-precedence fix committed alongside this note,
which moved one pre-existing unit from `clean-TN` to the adjudicated bucket; it is not a result
of the replay.

This run is a sidecar result, not part of the 120-unit corpus. Its value is that the
`gate_coverage` claim in `GATE_COVERAGE.md` can now cite a completed replay instead of only a
coverage table.

## Reproduce

```bash
python3 -I benchmarks/run_eval.py --tier 2 --arm D --model sonnet --effort medium \
  --max-turns 90 --timeout-sec 1800 --budget-usd 15 \
  --fork-pins benchmarks/neg_fork_pins.json \
  --unit-id matched-dl-accountable-arbitrum \
  --unit-id matched-dl-brickken-base \
  --unit-id matched-dl-lagoon-arbitrum \
  --retries 1 --debug-events

python3 -I benchmarks/judge.py --results-dir benchmarks/results/<run_id> \
  --adjudications benchmarks/adjudications/verdicts.json \
  --fork-pins benchmarks/neg_fork_pins.json
```

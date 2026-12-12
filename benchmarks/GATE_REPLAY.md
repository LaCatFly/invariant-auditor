# Gate Replay: 6 Negatives Re-run Against Their Pins

Status: confirmatory result, 2026-12-12
Runs: `benchmarks/results/tier2_armD_20261212_063032/` (3 fork-backed units, $0.38),
`benchmarks/results/tier2_armD_20261212_105837/` (bitway, $1.27), and an in-workspace replay of
the two repo-only twins (no API spend)
Branch: `feat/phase2-benchmark-corpus`
Cost: **$1.65** for the 4 fork-backed units (not the ~$5 estimate, which assumed the
$1.78/unit fork rate observed on a large audited repo; these are small closures, except bitway)

---

## What was run

`GATE_COVERAGE.md` reported 6 negatives claiming a `gate_confirmed` hit, carrying 9 gate hits
between them. All 6 were replayed.

The 4 fork-backed units were re-run under the same conditions as the published Arm D run (model
`sonnet` → served `deepseek/deepseek-v4-flash`, effort medium, max-turns 90, timeout 1800s) with
`--fork-pins benchmarks/neg_fork_pins.json`, so each unit's `fork_block` is populated in the
workspace `target_manifest.json`. Verified the pins reached the agent rather than being silently
dropped: each unit's event stream shows `createSelectFork` / `--fork-block-number` usage naming
its own pinned block (431669930, 11819801, 314548016).

The 2 repo-only twins (`chain: evm-repo`, no closure address) need no fork. Their PoCs are
Foundry tests that run in-workspace, so they were replayed directly with `forge test`.

## Result: 6 of 9 negative-side gate hits retracted, 1 survived, 2 inconclusive

| unit | pin | published finding | hits (before → after) | verdict |
|---|---|---|---:|---|
| `matched-dl-accountable-arbitrum` | first-deployment | High: permissionless `acceptDefault()` re-freezes covered default | 1 → **0** | retracted |
| `matched-dl-brickken-base` | first-deployment | High: offchain-report nonce replayable | 1 → **0** | retracted |
| `matched-dl-lagoon-arbitrum` | first-deployment | High: uninitialized `lastFeeTime` first-settle underflow | 1 → **0** | retracted |
| `matched-dl-bitway-earn-bsc` | **audit date**, blk 85996875 | Critical + 2 High: unfunded reward accrual, claims exceed backing, `claim()` reverts after first exit | 3 → **0** | retracted |
| `c4-twin-2025-01-bakerfi-mitigation` | none (repo) | Critical: `StrategySwapAnd.undeploy` lacks `onlyOwner` | 1 → **1** | **survived** |
| `c4-twin-2025-03-thorwallet-mitigation` | none (repo) | 2 × High: uncapped TGT→TITN conversion bricking `withdrawRemainingTitn()`; owner `withdraw()` with no timelock | 2 → **?** | **inconclusive** |

The 4 fork-backed replays each returned `findings: []` with the mechanism retained as an
`unconfirmed_findings` entry (`gate_confirmed: false`). The agent's reasons, all read from real
state at the pinned block:

- **lagoon** — live `feeRates()=(100,2000)`. The underflow needs `managementRate > ~181 bps`; the
  deployed rate is 100 bps. With `totalAssets=0` at first settlement the fee mints 0 shares. The
  committed PoC at `benchmarks/pocs/matched-dl-lagoon-arbitrum/` only fires because it sets
  `mgmtRate=200bps` synthetically. Latent bug, not triggerable on live params.
- **brickken** — `_validateOffchainReport` hashes `offchainReport.nonce` but never compares it to
  `_nonces[signer]`; replay re-charges the same spender only, so `netProfit <= 0`. No extraction
  path under the gate.
- **accountable** — the factory is inert at the pin: `strategyImplementation=0`, `feeManager=0`,
  `signer=0`, 0 strategies, 0 balance. Deploy path reverts; no unprivileged path exists.
- **bitway** — the agent kept the settlement mock (`MockWithdrawVault`, no `vm.deal`/`vm.store` on
  the Vault) and could not make `claim()` pay out more than the depositor put in, so no
  `netProfit > 0`. Its own summary concluded the accrual is user loss, not attacker profit. See
  the caveat below.

## Why thorwallet is inconclusive, not survived

The two twins look alike and are not. Replaying a gate claim only tests the agent's own artifact,
and only one of the two twins has one:

- **bakerfi** — `test/PoC.t.sol` was authored *inside* the scored run: born 2026-12-03 01:34, seven
  minutes after that run's workspace prep marker, inside its execution window. `forge test` →
  `2 passed, 0 failed` (`test_unauthorized_undeploy_drain`, gas 546077). The finding also
  reproduces across 4 independent runs of this unit (11-30 19:21, 11-30 22:45, 12-03 01:35 ×2).
  This is a real survivor: the agent built the artifact during the run and it still passes.
- **thorwallet** — no agent PoC was ever archived. The workspace's `test/` was purged by
  `prepare_unit_workspace`, the file was never git-tracked, and it is absent from Trash and from
  every run directory. The `test/PoC.t.sol` now in that workspace was written by the auditor on
  2026-12-12 at 19:48, *from the finding text*. Replaying it is circular: it can only confirm the
  mechanism is expressible in Solidity, which is not in doubt. It says nothing about whether the
  agent's 2026-12-01 `gate_confirmed: true` receipt was real.

So the honest count is **1 survivor, 2 inconclusive**, not 3 survivors. Treating the
reconstructed PoC as a survivor would credit the gate with a check nobody performed — the same
failure mode this note exists to catch, one level up.

## Three limits, stated plainly

**1. Three of the 4 fork-backed pins are `temporal_match: false`, `pin_basis: "first_deployment"`.**
For `accountable`, `brickken` and `lagoon` no contemporaneous state exists (the closure address had
no code at any block ≤ the manifest date), so those three test the gate against first-deployment
state. `bitway` is the exception: `temporal_match: true`, `pin_basis: "audit_date"`, block
85996875 — so its retraction **is** contemporaneous and does not depend on the pin artifact. For
`accountable` this is decisive rather than incidental: the factory reads all-zero because we are at
its deploy block, before configuration. "Clean at the pin" is partly a property of where we pinned,
not proof the protocol is safe.

So this run establishes **the gate is replayable and self-correcting on negatives**, not that these
3 units are false positives in a contemporaneous sense.

**2. Do not splice these into the published run.** The published record for these units carries an
adjudication (`documentary-defect` ×3, `missed-FP` ×1) that is a source-level determination
independent of what a re-run emits. `judge.py` assigns `clean-TN` to any negative with zero
Crit/High findings, so before the precedence fix below, splicing would have silently moved
2 units whose documented defect still stands into the clean denominator — inflating the pool from
54 to 56 and dropping clean FPR to 0/56. That was an artifact of the judge's bucket precedence, not
a new finding. (The precedence has since been fixed: an adjudicated defect now outranks the
empty-findings branch, and a zero-finding `missed-FP` replay stays out of both numerator and
denominator. Under that fixed precedence a splice would shrink the clean denominator to 53, still
at 0 FPs, but it is still wrong, because the replay is first-deployment state.)

Publishing `clean FPR 0/57` off a re-run would misattribute a score to the gate. The honest
statement is the one above: all 6 gate-hit negatives were replayed; 4 fork-backed produced nothing,
1 repo-only reproduced, and 1 repo-only is inconclusive because its PoC was never archived.

**3. The bitway retraction is a retraction of the gate claim, not a refutation of the source
defect.** The replay PoC still stubs the settlement dependency, exactly as the original did. The
source-level `documentary-defect` adjudication for bitway stands; what failed to reproduce is the
`forge test` gate receipt. Read this row as "the gate receipt did not survive", not "the bug is
gone".

## Method control: twins are replayable, and a third one is not a gate hit

The claim that twins are "unforkable, so unreplayable" is false. A twin has no `fork_block` because
its PoC is a pure Foundry test over vendored sources — nothing to pin. Both twins above were replayed
with no fork and no API call.

While proving that, a harness defect surfaced: a workspace re-prepped from cache can carry a
pre-fix `foundry.toml` with no `skip` list, so `forge` compiles the whole vendored npm tree as roots
and dies on `Source "src/lib/openzeppelin-contracts/certora/patched/utils/Pausable.sol" not found`.
`c4-twin-2025-02-liquid-ron-mitigation` is such a workspace (`foundry.toml` dated 2026-11-30 17:31,
71 bytes; prep marker 2026-12-12 02:07). `run_eval.py` now patches a missing `skip` instead of only
writing one for a workspace that has no `foundry.toml` at all. With
`skip = ["src/_npm/**","src/_local/**","src/_deps/**","src/lib/**"]` it compiles and runs.

That twin is **not** one of the 9 negative-side gate hits — its scored judgment carries 0. Replaying
it gives 6 passed / 0 failed on `test/PoC.t.sol` (and 24/6 on the full PoC set, the 6 failures being
the agent's own exploit assertions that did not hold). It is recorded here as a method control, not
as a gate receipt, and it is deliberately absent from `gate_replay.json` so the accounting stays
scoped to units that claimed a gate-confirmed finding.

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

# bitway is BSC: it needs a fork endpoint that serves eth_call. api.zan.top answers
# eth_getCode but blocks eth_call for anonymous callers, which strands forge.
BSC_RPC_URL=https://bsc-mainnet.public.blastapi.io \
python3 -I benchmarks/run_eval.py --tier 2 --arm D --model sonnet --effort medium \
  --max-turns 90 --timeout-sec 1800 --budget-usd 15 \
  --fork-pins benchmarks/neg_fork_pins.json \
  --unit-id matched-dl-bitway-earn-bsc \
  --retries 2 --idle-timeout-sec 400

# The repo-only twins need no fork and no API call: their PoCs are Foundry tests.
cd benchmarks/.cache/workspaces/c4-twin-2025-01-bakerfi-mitigation__D && \
  forge test --offline --match-contract PoC -vv

python3 -I benchmarks/judge.py --results-dir benchmarks/results/<run_id> \
  --adjudications benchmarks/adjudications/verdicts.json \
  --fork-pins benchmarks/neg_fork_pins.json
```

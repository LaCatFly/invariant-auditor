# Gate Coverage: Where the Fail-Closed Gate Can Actually Be Replayed

Status: finding note, 2026-12-12; replay completed same day (see `GATE_REPLAY.md`)
Branch: `feat/phase2-benchmark-corpus`
Evidence: `summary_full120.json` (`gate_coverage` block), `tier2_manifest.json`,
`neg_fork_pins.json`, both `judgments.json`

---

## Claim

Arm D's fail-closed Foundry gate ("no executable balance-extraction receipt → not
Critical/High") is the mechanism this benchmark credits for the FPR collapse. A gate claim is
falsifiable only where a unit has pinned chain state; everywhere else it is the auditor's
self-report. This note records exactly how much of the gate claim is replayable.

## Coverage, measured

From `summary_full120.json` → `table1_core_ablation[].gate_coverage`:

| | Arm A | Arm D |
|---|---:|---:|
| Positives with pinned fork | 45 / 60 | 45 / 60 |
| Negatives with pinned fork | 34 / 60 | **40 / 60** |
| Negatives temporally matched to listing date | 23 | **24** |
| Negatives carrying `gate_confirmed_hits > 0` | 0 | **6** |
| …of those, fork-backed | 0 | **4** |
| …of those, repo-only (no fork; test runs in-workspace) | 0 | **2** |
| …of the repo-only, replayed from an agent-authored PoC | 0 | **1** |
| Replayed gate claims: retracted / survived / inconclusive | 0 / 0 / 0 | **4 / 1 / 2** |

By category (positive side): POS-EXPLOIT **45 / 45** pinned, POS-AUDIT **0 / 15**. The POS-AUDIT
zero is structural, not an omission: all 15 are `github_repo` units with `contract_count: 0` and
no closure addresses, so there is no deployed target and a fork is undefined for them (one,
`initia-cosmos`, is not even EVM). POS-AUDIT recall therefore carries no gate evidence by
construction, and the paper should say so rather than presenting it as unpinned coverage. Fork pins
enter through `benchmarks/neg_fork_pins.json` via `judge.py --fork-pins`; `fork_pin_source` on
each record says whether the block came from the manifest or the pin sidecar.

## What the numbers mean

1. **Positive-side gate claim is fully backed.** All 45 POS-EXPLOIT units carry a manifest fork
   block, so every proof-backed TP on those units was produced against real chain state.

2. **POS-AUDIT recall is not gate evidence.** 0/15 POS-AUDIT units have a fork — structurally, as
   above. Their 15 `proof_path_unavailable` units score no proof-backed TP by construction.
   POS-AUDIT recall says nothing about the gate either way.

3. **Negative-side gate claim is replay-checked where possible: 1 survivor, 2 inconclusive, 4
   retracted.** 40 of 60 negatives have a pinned block (24 of them live at their listing date). The
   6 negatives claiming a gate-confirmed hit split 4 fork-backed / 2 repo-only:

   | unit | hits | has_fork | temporal | replayed |
   |---|---:|---|---|---|
   | `matched-dl-accountable-arbitrum` | 1 | True | False | retracted |
   | `matched-dl-brickken-base` | 1 | True | False | retracted |
   | `matched-dl-lagoon-arbitrum` | 1 | True | False | retracted |
   | `matched-dl-bitway-earn-bsc` | 3 | True | **True** | retracted |
   | `c4-twin-2025-01-bakerfi-mitigation` | 1 | False | — | **survived** |
   | `c4-twin-2025-03-thorwallet-mitigation` | 2 | False | — | **inconclusive** |

   All 6 were replayed on 2026-12-12 (`$1.65` for the 4 fork-backed; the 2 twins need no fork or
   API call — `GATE_REPLAY.md`). The four fork-backed units each returned `findings: []`. `matched-dl-bitway-earn-bsc`
   held the largest single block — 3 of the 9 negative-side hits — at the only contemporaneous pin
   in the group, so its retraction is the one that does not depend on a first-deployment pin
   artifact. Its PoC still stubs the settlement dependency, so what failed to reproduce is the
   `forge test` receipt, not the documented source defect.

   The two repo-only twins look alike and are not:

   - **bakerfi survives.** Its `test/PoC.t.sol` was authored inside the scored run (born 2026-12-03
     01:34, seven minutes after that run's prep marker) and still passes: `2 passed, 0 failed`,
     `test_unauthorized_undeploy_drain` gas 546077. The same finding reproduces across 4 independent
     runs of the unit. The agent built the artifact during the run, so the replay tests the agent's
     work — a real survivor.
   - **thorwallet is inconclusive.** No agent PoC was ever archived: `prepare_unit_workspace` purged
     its `test/`, it was never git-tracked, and it is absent from Trash and every run directory. The
     `PoC.t.sol` now in that workspace was written by the auditor on 2026-12-12 **from the finding
     text**, so replaying it is circular — it shows the mechanism is expressible, not that the
     agent's receipt was real. Its 2 hits count as unreplayable, not survived.

## The one negative chased to ground

`matched-dl-lagoon-arbitrum` had no cached PoC, so the earlier verdict was "held". We built one
(`test/PoC.t.sol`, 2 tests: exploit + negative control) and it **passes**: first-settlement
`_totalAssets + 1 - managementFees` underflows when `managementRate > ~178bps` at current
timestamps. The bug is real. It is also dormant on the deployed vault
(`feeRates()=(100,2000)`, `lastFeeTime` already set), so it is a confirmed FP for *this*
deployment. That determination required an out-of-tree PoC harness we wrote by hand — the
benchmark's own gate could not reach it, because the unit ships with `fork_block: null`.

The harness is a committed regression fixture at `benchmarks/pocs/matched-dl-lagoon-arbitrum/`
(self-contained: verified-source snapshot, relative remappings, minimal `test/Lib.sol` instead of
forge-std). Run it with
`cd benchmarks/pocs/matched-dl-lagoon-arbitrum && forge test --match-path test/PoC.t.sol`
→ `2 passed; 0 failed`. It is not part of the scored run (the run predates it); it is the
reference for what a gate receipt on a negative looks like.

## Why this matters for the paper

It reframes the contribution, honestly:

1. **The FPR number is still valid** — 1/60 (D) vs 37/60 (A) is a real difference in what the
   two arms *emit*. Arm A emits 37 wrong findings; Arm D emits 1. Measurement is unaffected by
   pin coverage.

2. **"The gate caused it" is demonstrated on positives, replay-tested on the whole negative
   side.** The gate operates on all 45 POS-EXPLOIT units. On negatives, 40 have pinned state and
   all 6 gate-hit units were replayed on 2026-12-12: 4 fork-backed claims retracted, 1 repo-only
   survived (its PoC was built during the run), 1 repo-only is inconclusive (no archived PoC). What
   the corpus supports today is: gate-clean on positives (measured), and on negatives the gate
   withdrew every claim it could check against state it did not author — and one claim it authored
   held up.

3. **The honest headline is structural**: gate coverage is asymmetric by corpus design —
   positives are fork-pinned, negatives mostly were not. Reporting the coverage row lets a reader
   scope the gate claim themselves instead of inferring a uniform 60/60.

## What would close it

- **Reported (done, free).** The Gate-coverage section in `summary_full120.md` now emits this
  table from the aggregates, so the claim cannot drift from the data. No new runs.
- **Replayed (done, $1.65).** All 6 gate-hit negatives were re-run on 2026-12-12
  (`tier2_armD_20261212_063032`, `tier2_armD_20261212_105837`, plus an in-workspace replay of the
  two repo-only twins; `GATE_REPLAY.md`). Result: 6 of the 9 hits retracted, 1 survived, 2
  inconclusive. The 4 fork-backed claims are falsified against real state; one repo-only claim
  holds; one cannot be checked because its PoC was never archived.
- **Full 24-unit temporal-pin sweep (~$41–90).** Turns negative FPR into a gate-checked number
  across the temporally-matched subset. Only worth it if the claim needs to be causal on the
  whole negative side; the coverage row would still read `24/60`.

## Non-claims

- This does **not** say Arm D's findings are fabricated. One of the two repo-only gate claims
  reproduces from the agent's own PoC, and several retracted ones were genuine source defects
  (lagoon's is real but dormant on non-live params; bitway's replay PoC still stubs settlement).
  The point is only that 4 of the 6 units are fork-backed and all 4 failed to reproduce their
  `forge test` receipt at pinned state; of the other 2, 1 reproduced from an archived PoC and 1 has
  no archived PoC to test.
- This does **not** invalidate the positive-side gate. 45/45 POS-EXPLOIT positives are
  fork-pinned.
- The lagoon PoC is a one-off harness, not a corpus unit fix. It lives at
  `benchmarks/pocs/matched-dl-lagoon-arbitrum/` and is not part of the committed run.

## How the pins were built (2026-12-11, completed 2026-12-12)

All 40 NEG-MATCHED units are pinned. Two constraints surfaced and both are reflected in
`neg_fork_pins.json`:

1. **Closure addresses are not always live at the audit date.** 16 of 40 units have **no code**
   at the manifest address at the block whose timestamp ≤ the audit date — the closure address
   (often a proxy or later deployment) did not exist then. Those are pinned at first deployment
   with `pin_basis: "first_deployment"` and `temporal_match: false`; they cannot support a
   contemporaneous claim. Deploy dates run from +6 days (aerodrome-slipstream-base) to +400 days
   (reservoir-protocol-arbitrum) after the manifest date. **The root cause is the manifest's
   `date` field, not the designated contract: for NEG-MATCHED units that date is DefiLlama's
   `listedAt` timestamp, not an audit date.** Verified against `api.llama.fi/protocol/<slug>` for
   the 14 NEG-MATCHED units the API answered for before rate-limiting, and `listedAt` matches the
   manifest `date` **to the day in every one** — aave-v4 (2026-03-30), iaero-protocol (2025-11-24),
   reservoir-protocol (2024-11-11), aerodrome-slipstream (2024-04-25), accountable-arbitrum
   (2025-12-04). A protocol can be listed on DefiLlama before the contract it is tracked by is
   deployed, so "deployed after the audit date" mislabels the cause. No manifest correction is available or
   needed: the closure addresses are the right contracts, and no RPC can pin a block whose state
   did not yet hold them. Read the temporal column as "pinned at or before DefiLlama's listing
   date", and do not describe a first_deployment pin as evidence about the audited state.
2. **Transport failures masquerade as misses.** The first pass left 6 BSC units unresolved on a
   reported "403". That was a **User-Agent block**, not a capability gap: `blastapi` returns 403 to
   a bare `urllib` request and 200 to any browser UA, and `api.zan.top/bsc-mainnet` needs no UA at
   all. Retrying resolved all 6. A "miss" is trusted only after `eth_getCode` returns `0x` on all
   closure addresses at that block.

Result: **40/40 resolved, 24 temporal, 16 post-deployment only, 0 unresolved.**

Per-chain archive RPC that works: Alchemy (`eth`/`arbitrum`/`base`) from `.env` `RPC_URL`; BSC
uses `https://bsc-mainnet.public.blastapi.io`. `api.zan.top` serves `eth_getCode` and
`eth_getStorageAt` at depth but rejects `eth_call` for anonymous callers
(`-32012 Method "eth_call" is not available for unregistered accounts`), which strands forge on
every fork read — that is what failed the first two bitway attempts, and why pinning with zan
succeeded while the audit run then stalled. `bsc-dataseed.binance.org` returns "missing trie
node"; several public mirrors return "header not found" for deep blocks.

The sidecar is deliberately **not** folded into manifest `fork_block`: doing so would flip
`has_fork` on a run that predates the pins. A guard test enforces this.

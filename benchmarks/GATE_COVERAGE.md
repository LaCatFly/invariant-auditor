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
| Negatives with pinned fork | 0 / 60 | **34 / 60** |
| Negatives temporally matched to audit date | 0 | **23** |
| Negatives carrying `gate_confirmed_hits > 0` | 0 | **6** |
| …of those, fork-backed | 0 | **3** |

By category (positive side): POS-EXPLOIT **45 / 45** pinned, POS-AUDIT **0 / 15**. Fork pins
enter through `benchmarks/neg_fork_pins.json` via `judge.py --fork-pins`; `fork_pin_source` on
each record says whether the block came from the manifest or the pin sidecar.

## What the numbers mean

1. **Positive-side gate claim is fully backed.** All 45 POS-EXPLOIT units carry a manifest fork
   block, so every proof-backed TP on those units was produced against real chain state.

2. **POS-AUDIT recall is not gate evidence.** 0/15 POS-AUDIT units have a fork. Their 15
   `proof_path_unavailable` units score no proof-backed TP by construction. POS-AUDIT recall
   says nothing about the gate either way.

3. **Negative-side gate claim is replay-checked where possible, and nothing survived.** 34 of 60
   negatives have a pinned block (23 of them live at their audit date). The 6 negatives claiming a
   gate-confirmed hit split 3 fork-backed / 3 unpinned:

   | unit | hits | has_fork |
   |---|---:|---|
   | `matched-dl-accountable-arbitrum` | 1 | True |
   | `matched-dl-brickken-base` | 1 | True |
   | `matched-dl-lagoon-arbitrum` | 1 | True |
   | `c4-twin-2025-01-bakerfi-mitigation` | 1 | False |
   | `c4-twin-2025-03-thorwallet-mitigation` | 2 | False |
   | `matched-dl-bitway-earn-bsc` | 3 | False |

   The 3 unpinned ones remain the auditor's self-report. The 3 fork-backed ones were the only
   negative-side gate hits a reviewer could replay, and all 3 **were replayed on 2026-12-12 and
   all 3 gate claims were retracted** (`$0.38`; `GATE_REPLAY.md`). No negative-side gate hit now
   survives replay.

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

2. **"The gate caused it" is demonstrated on positives, replay-tested on part of the negative
   side.** The gate operates on all 45 POS-EXPLOIT units. On negatives, 34 have pinned state; the
   3 fork-backed gate-hit units were replayed on 2026-12-12 and all 3 claims were retracted. What
   the corpus supports today is: gate-clean on positives (measured), and on negatives the gate
   neither confirms nor contradicts — it withdrew every claim it could check.

3. **The honest headline is structural**: gate coverage is asymmetric by corpus design —
   positives are fork-pinned, negatives mostly were not. Reporting the coverage row lets a reader
   scope the gate claim themselves instead of inferring a uniform 60/60.

## What would close it

- **Reported (done, free).** The Gate-coverage section in `summary_full120.md` now emits this
  table from the aggregates, so the claim cannot drift from the data. No new runs.
- **Replayed (done, $0.38).** The 3 fork-backed gate-hit negatives were re-run against their pins
  on 2026-12-12 (`tier2_armD_20261212_063032`, `GATE_REPLAY.md`). All 3 gate claims were retracted,
  so the 3 fork-backed units (3 of the 9 hits) are now falsified against real state; the other
  3 units (6 hits) have no pin and remain unpinned self-reports. Cost was $0.38, not the ~$5 estimate, because these are small
  closures rather than a large audited repo.
- **Full 24-unit temporal-pin sweep (~$41–90).** Turns negative FPR into a gate-checked number
  across the temporally-matched subset. Only worth it if the claim needs to be causal on the
  whole negative side; the coverage row would still read `24/60`.

## Non-claims

- This does **not** say Arm D's findings are fabricated. Its 9 gate hits on negatives may be
  genuine defects (lagoon's was, as a latent bug on non-live params). The point is only that 3 of
  the 6 units were replayable and all 3 failed to reproduce at pinned state; the other 3 have no
  pin.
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
   (reservoir-protocol-arbitrum) after the audit date, so for the far end the manifest address may
   not even be the audited code. **This is a dataset defect in the manifest's designated contract,
   not a pin defect** — no RPC can pin a block whose state never held the contract.
2. **Transport failures masquerade as misses.** The first pass left 6 BSC units unresolved on a
   reported "403". That was a **User-Agent block**, not a capability gap: `blastapi` returns 403 to
   a bare `urllib` request and 200 to any browser UA, and `api.zan.top/bsc-mainnet` needs no UA at
   all. Retrying resolved all 6. A "miss" is trusted only after `eth_getCode` returns `0x` on all
   closure addresses at that block.

Result: **40/40 resolved, 24 temporal, 16 post-deployment only, 0 unresolved.**

Per-chain archive RPC that works: Alchemy (`eth`/`arbitrum`/`base`) from `.env` `RPC_URL`; BSC
uses `https://api.zan.top/bsc-mainnet` (primary) and `https://bsc-mainnet.public.blastapi.io`
(fallback, needs a browser UA). `bsc-dataseed.binance.org` returns "missing trie node"; several
public mirrors return "header not found" for deep blocks.

Replayable target now includes `matched-dl-bitway-earn-bsc`, the only gate-hit negative with a
**temporal** pin (3 of the 9 negative-side gate hits, vs 1 each for the three already replayed).

The sidecar is deliberately **not** folded into manifest `fork_block`: doing so would flip
`has_fork` on a run that predates the pins. A guard test enforces this.

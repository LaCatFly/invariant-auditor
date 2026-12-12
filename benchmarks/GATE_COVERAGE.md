# The Proof Gate Is Structurally Unenforceable on the FP Pool

Status: finding note, 2026-12-11
Branch: `feat/phase2-benchmark-corpus`
Evidence: `summary_full120.json`, `tier2_manifest.json`, both `judgments.json`

---

## Claim

Arm D's fail-closed Foundry gate ("no executable balance-extraction receipt → not
Critical/High") is the mechanism this benchmark credits for the FPR collapse. But the corpus
makes that gate **unverifiable on every negative unit**: no negative has a pinned fork block,
so no negative can ever produce a real-state receipt. Whatever Arm D asserts about a negative
is, by construction, not gate-checked against chain state.

## Evidence

Fork availability, by category (`tier2_manifest.json`):

| Category | fork_block present |
|---|---:|
| POS-EXPLOIT | **45 / 45** |
| POS-AUDIT | 0 / 15 |
| NEG-TWIN | 0 / 10 |
| NEG-MATCHED | 0 / 40 |
| NEG-HARDENED | 0 / 10 |

Every positive the gate is supposed to protect has a fork. Every negative — the entire set the
FPR is computed on — has none.

Consequence in the scored runs:

| | Arm A | Arm D |
|---|---:|---:|
| negatives scored | 60 | 60 |
| negatives with `has_fork` | 0 | 0 |
| negatives claiming `gate_confirmed_hits > 0` | 0 | **6** |
| self-reported gate hits on negatives | 0 | **9** |
| negatives with `proof_path_unavailable` | 0 | 0 |

Arm D reports 6 negatives (9 findings) where the model marked a finding `gate_confirmed: true`
— `c4-twin-2025-01-bakerfi-mitigation` (1), `c4-twin-2025-03-thorwallet-mitigation` (2),
`matched-dl-accountable-arbitrum` (1), `matched-dl-bitway-earn-bsc` (3),
`matched-dl-brickken-base` (1), `matched-dl-lagoon-arbitrum` (1). None of those can be a real
fork receipt as the run stands — the manifest has no fork for any negative. They are the model's
self-report, and the harness has no way to falsify them on a negative.

`benchmarks/neg_fork_pins.json` is the first step at closing this: 40 NEG-MATCHED units, 34
resolved against `eth_getCode`, of which **23 were live at their audit date**
(`temporal_match: true`). The other 11 are pinned at first deployment and cannot support a
contemporaneous claim. 6 BSC units remain unresolved (public archive endpoints 403 historical
`eth_getCode`). The sidecar is deliberately **not** folded into manifest `fork_block`: doing so
would flip `has_fork` on a run that predates the pins.

The one negative we chased to ground proves the point and its limit. `matched-dl-lagoon-arbitrum`
had no cached PoC, so the earlier verdict was "held". We built one
(`test/PoC.t.sol`, 2 tests: exploit + negative control) and it **passes**: first-settlement
`_totalAssets + 1 - managementFees` underflows when `managementRate > ~178bps` at current
timestamps. The bug is real. It is also dormant on the deployed vault (`feeRates()=(100,2000)`,
`lastFeeTime` already set), so it is a confirmed FP for *this* deployment. That entire
determination required an out-of-tree PoC harness we wrote by hand — the benchmark's own gate
could not reach it, because the unit ships with `fork_block: null`.

The harness is now a committed regression fixture at
`benchmarks/pocs/matched-dl-lagoon-arbitrum/` (self-contained: verified-source snapshot,
relative remappings, minimal `test/Lib.sol` instead of forge-std). Run it with
`cd benchmarks/pocs/matched-dl-lagoon-arbitrum && forge test --match-path test/PoC.t.sol`
→ `2 passed; 0 failed`. It is not part of the scored run (the run predates it); it is the
reference for what a gate receipt on a negative would look like.

## Why this matters for the paper

It reframes the contribution, honestly:

1. **The FPR number is still valid** — 1/60 (D) vs 37/60 (A) is a real difference in what the
   two arms *emit*. Arm A emits 37 wrong findings; Arm D emits 1.

2. **But "the gate caused it" is not demonstrated by the negatives.** The gate demonstrably
   operates on the 45 POS-EXPLOIT units. On the 60 negatives it is a prompt-level instruction,
   not an executed check. A reviewer who reads the manifest will see `0/60` fork coverage and ask
   exactly this. Better to state it first.

3. **The honest headline is structural, not causal**: the corpus has no negative with pinned
   state, so a fail-closed gate cannot be *validated* on false positives — only *asserted*.
   That is a property of the corpus design, and it is the thing to fix next.

## What would close it

Pick one, in increasing cost:

- **Report it (free).** Add a "Gate coverage" row to Table 1: `fork_block` present on
  `45/45` positives, `0/60` negatives. Label the negative FPR as "gate-asserted, not
  gate-verified". No new runs.
- **Pin a negative subset (moderate).** Give ~10 NEG-MATCHED units a `fork_block` at their
  audit date and re-run Arm D on just those. Then the FPR *is* gate-checked on real state, and
  the 9 self-reported gate hits get falsified or confirmed against chain. 23 units already
  have contemporaneous pins in `benchmarks/neg_fork_pins.json`.
- **Both.** Cheap to do the first now; the second is the reviewer-proof version.

## Non-claims

- This does **not** say Arm D's findings are fabricated. Its 9 gate hits on negatives may be
  genuine defects (lagoon's was). The point is the harness can't tell, and neither can a reader.
- This does **not** invalidate the positive-side gate. 45/45 positives are fork-pinned.
- The lagoon PoC is a one-off harness, not a corpus unit fix. It lives at
  `benchmarks/pocs/matched-dl-lagoon-arbitrum/` and is not part of the committed run.

## Pin work in progress (2026-12-11)

Attempted to give NEG-MATCHED units a `fork_block` at their audit date. Two problems surfaced:

1. **Closure addresses are not always live at the audit date.** Of 40 NEG-MATCHED units, 25
   have **no code** at the address recorded in the manifest at the block whose timestamp ≤ the
   audit date — the closure address (often a proxy or a later deployment) did not exist then.
   Pinning those at the audit date is impossible; they can only be pinned at their first
   deployment block, which is *after* the audit window. That is a temporal mismatch, not a fix.
2. **Transport failures masquerade as misses.** The first pass left 23 units unresolved with
   `len: None`; retrying with backoff resolved 7 more. A "miss" is only trustworthy after a
   successful `eth_getCode` returns `0x` on all closure addresses at that block.

Per-chain archive RPC that works: Alchemy (`eth`/`arbitrum`/`base`) from `.env` `RPC_URL`;
BSC needs `https://bsc-mainnet.public.blastapi.io` (dataseed returns "missing trie node",
publicnode 403s historical `eth_getCode`).

The honest close for item 1 is therefore **not** "pin all 40 at the audit date" — for a quarter
of them that state never existed. The defensible options are (a) pin the subset that *is* live
at its audit date, and label the rest "no contemporaneous state", or (b) pin at deploy block and
label the FPR check "at post-deployment state" explicitly. Either way the "gate-asserted, not
gate-verified" row is the thing to publish.

# PoC fixture — `matched-dl-lagoon-arbitrum`

Reproducible regression fixture for the `FeeManager` first-settlement underflow.
This is the executable receipt behind the `confirmed-FP` adjudication in
`benchmarks/adjudications/verdicts.json` (`gate_basis: "executable-fork-free-poc"`).

## Mechanism

`FeeManager.__FeeManager_init` never sets `$.lastFeeTime`. `_takeFees` is the only writer.
`Vault.settleDeposit` calls `_updateTotalAssets` *before* `_takeFees`, so `totalAssets()` is
non-zero at the first settlement while `lastFeeTime == 0`. `_calculateFees` then computes
`timeElapsed = block.timestamp - 0` (~55 years at the live deployment timestamp) and
`(totalAssets + 1 - managementFees)` underflows once

    managementRate > 1e4 * 365 days / block.timestamp   (~178 bps)

`MAX_MANAGEMENT_RATE` is 1000 bps, so the whole upper part of the legal rate range is reachable.

## Why this is `confirmed-FP`, not a live finding

The live vault `0x99CD…5261` reports `feeRates() = (100, 2000)` and `lastFeeTime = 1750694882`.
100 bps is below the ~178 bps floor and the timer is already set, so the deployed path is
dormant. Real bug, reachable class, not exploitable at this address.

## Tests

| Test | Asserts |
|---|---|
| `test_firstSettlement_underflows` | `settleDeposit` reverts with `Panic(0x11)` |
| `test_negativeControl_lowRateSettles` | identical flow at 100 bps settles cleanly |

The negative control is what makes the first test meaningful: it proves the revert comes from
fee arithmetic, not from broken setup.

## Running

Self-contained: no `forge-std`, no network, no submodules.

```bash
cd benchmarks/pocs/matched-dl-lagoon-arbitrum
forge test --match-path test/PoC.t.sol
```

Expected: `2 passed; 0 failed`.

`src/` is a frozen snapshot of the unit's verified source (the same tree the audit arms saw,
minus `test/` and `lib/`). Do not edit it; it is evidence, not a working copy.

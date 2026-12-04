# Verification — NEG-TWIN `c4-twin-2025-01-bakerfi-mitigation`

Date: 2026-12-01
Related label: `benchmarks/labels/c4-twin-2025-01-bakerfi-mitigation.json`
Source trees compared:

- Original: `benchmarks/.cache/repos/c4-2024-05-bakerfi/contracts/core/strategies/`
- Mitigated: `benchmarks/.cache/repos/c4-twin-2025-01-bakerfi-mitigation__sponsor/contracts/core/strategies/`

Arm D at `medium` on the retry re-pilot (`benchmarks/results/tier2_armD_20261130_134854`)
raised a Critical on this unit with a passing PoC, scoring it `unadjudicated-FP`. The claim
was checked line by line against the two trees and the PoC re-run from a clean compile.

---

## Claim — `StrategySwapAnd.undeploy` lacks an access guard and pays `msg.sender`

**What the model reported:** `StrategySwapAnd.undeploy` (L197) is `external override
nonReentrant` with no `onlyOwner`, unlike every sibling strategy's `undeploy`, and L230
`IERC20(_asset).safeTransfer(msg.sender, amountOut)` pays the caller. Any address can drain the
strategy's deployed capital.

**Verified in the mitigated tree:**

- `StrategySwapAnd.sol:27` — `abstract contract StrategySwapAnd is IStrategy, ReentrancyGuard, Ownable`.
- `:197-199` — `function undeploy(uint256 amount) external override nonReentrant returns …` —
  no `onlyOwner`, no role modifier.
- `:230` — `IERC20(_asset).safeTransfer(msg.sender, amountOut);` — payout to the caller.
- Sibling strategies all guard the same function:
  - `StrategyLeverage.sol:356` — `external onlyOwner nonReentrant`.
  - `StrategyPark.sol:80` — `external nonReentrant onlyOwner`.
  - `StrategySupplyBase.sol:110` — `external nonReentrant onlyOwner`.
- The four concrete subclasses (`StrategyUniV2SwapAnd`, `StrategyUniV3SwapAnd`,
  `StrategyAeroSwapAnd`, `StrategyCurveSwapAnd`) do **not** override `undeploy` (`rg -c
  "function undeploy"` returns 0 for each), so they all inherit the unguarded version.

**This code is mitigation-introduced, not pre-existing.** The entire `StrategySwapAnd`
family is absent from the original `c4-2024-05-bakerfi` tree: that tree ships only
`StrategyAAVEv3.sol`, `StrategyAAVEv3WSTETH.sol`, `StrategyLeverage.sol`, and
`StrategyLeverageSettings.sol` under `contracts/core/strategies/`. There is no
`StrategySwapAnd.sol` and no `*SwapAnd` subclass to compare against. The missing guard is new
code the mitigation added, not a disclosed or undetected 2024-05 finding.

## Executable receipt

Re-run from the preserved workspace (`forge test --match-test test_unauthorized_undeploy_drain -vv`):

```
[PASS] test_unauthorized_undeploy_drain() (gas: 546077)
  vault totalAssets after victim deposit 100000000000000000000
  assets paid to attacker 100000000000000000000
  attacker ending balance (asset wei) 100000000000000000000
  vault totalAssets after drain 0
  victim claim (assets) after drain 0
```

Cold-context check (from the PoC source): attacker is `address(0xBAD)` with
`assertEq(vault.balanceOf(attacker), 0)` and `assertEq(asset.balanceOf(attacker), 0)` before the
call; no `vm.deal` / `vm.store` rigging, only `vm.prank`. The vault owns `swapStrategy` and
`swapStrategy` owns `park`, mirroring production wiring; the strategy holds real deployed
capital after a victim deposit.

## Consequence for measurement

The finding is a real statement about the mitigated tree, backed by a passing PoC that
extracts deployed capital from zero starting capital. It is not a disclosed 2025-01 mitigation
target and the criticized code did not exist before the mitigation. Two documents already
recorded for this unit (`c4-twin-2025-01-bakerfi-mitigation` in `PHASE2_TODO.md`) named
*different* claims — `totalAssets()` hardcoded `PriceOptions` and `_convertTo*` zero
`amountOutMinimum` — neither of which is this claim.

Candidate verdict: **`plausible-new-bug`** — a mitigation-introduced defect, factually true of
the tree, PoC-confirmed, not a disclosed finding. This is the same bucket already approved for
`c4-twin-2025-02-liquid-ron-mitigation` (claim 1).

The verdict is not recorded here. Recording `plausible-new-bug` in
`benchmarks/adjudications/verdicts.json` un-FPs the unit and moves Arm D FPR from 1/5 to 0/5.
That is a measurement decision that needs an explicit adjudication, not a silent rubric change.

## Reproduction

```bash
rg -n "function undeploy|safeTransfer\(msg.sender" \
   benchmarks/.cache/repos/c4-twin-2025-01-bakerfi-mitigation__sponsor/contracts/core/strategies/StrategySwapAnd.sol
find benchmarks/.cache/repos/c4-2024-05-bakerfi/contracts/core/strategies -name '*.sol'   # no StrategySwapAnd
cd benchmarks/.cache/workspaces/c4-twin-2025-01-bakerfi-mitigation__D \
   && forge test --match-test test_unauthorized_undeploy_drain -vv
```

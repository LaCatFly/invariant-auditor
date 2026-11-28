#!/usr/bin/env python3
"""
Universal Foundry PoC Scaffolder (Zero-Dependency)
Generates pinned-block Foundry configurations and 4-class fail-closed PoC harnesses:
  1. PROFIT_EXTRACTION         (profit, flashloan, oracle, reentrancy, inflation)
  2. SOLVENCY_OR_INVARIANT_BREAK (invariant)
  3. LIVENESS_FREEZE           (dos)
  4. PRIVILEGED_BLAST_RADIUS   (privileged)
"""

import argparse
import json
import os
import re

FOUNDRY_TOML_TEMPLATE = """[profile.default]
src = "src"
out = "out"
libs = {libs_toml}
test = "test"
cache_path = "cache"
solc_version = "{solc_version}"
evm_version = "{evm_version}"
optimizer = true
optimizer_runs = 200

[rpc_endpoints]
mainnet = "{rpc_toml}"
"""

TEMPLATE_ASSERTIONS = {
    "profit": {
        "class": "PROFIT_EXTRACTION",
        "comment": "Fail-Closed Class 1 (PROFIT_EXTRACTION): Prove net positive value extraction after flash-loan repayments and fees.",
        "body": """        uint256 attackerInitialBalance = ATTACKER.balance;

        // TODO: Execute exploit sequence against TARGET_CONTRACT

        uint256 attackerFinalBalance = ATTACKER.balance;
        uint256 netProfit = attackerFinalBalance > attackerInitialBalance
            ? attackerFinalBalance - attackerInitialBalance
            : 0;
        emit log_named_uint("Attacker Net Profit (Wei)", netProfit);
        assertGt(netProfit, 0, "Exploit failed: No net value extracted!");""",
    },
    "flashloan": {
        "class": "PROFIT_EXTRACTION",
        "comment": "Fail-Closed Class 1 (PROFIT_EXTRACTION / Flashloan): Borrow liquidity, manipulate state, repay principal + fee, assert net profit.",
        "body": """        uint256 initialBal = ATTACKER.balance;

        // TODO: Initiate flashloan -> manipulate TARGET_CONTRACT -> repay flashloan principal + premium

        uint256 finalBal = ATTACKER.balance;
        assertGt(finalBal, initialBal, "Flashloan exploit failed: net profit <= 0");""",
    },
    "oracle": {
        "class": "PROFIT_EXTRACTION",
        "comment": "Fail-Closed Class 1 (PROFIT_EXTRACTION / Oracle Manipulation): Skew spot/stale feed, extract collateral/mint shares, assert profit.",
        "body": """        uint256 initialBal = ATTACKER.balance;

        // TODO: Skew oracle input or exploit stale round -> borrow/redeem against inflated valuation

        assertGt(ATTACKER.balance, initialBal, "Oracle exploit failed: net profit <= 0");""",
    },
    "reentrancy": {
        "class": "PROFIT_EXTRACTION",
        "comment": "Fail-Closed Class 1 (PROFIT_EXTRACTION / Reentrancy): Re-enter via fallback/receive/ERC777 hook before state update.",
        "body": """        uint256 initialBal = ATTACKER.balance;

        // TODO: Trigger external call from TARGET_CONTRACT into attacker callback and re-enter withdraw/claim

        assertGt(ATTACKER.balance, initialBal, "Reentrancy exploit failed: net profit <= 0");""",
    },
    "inflation": {
        "class": "PROFIT_EXTRACTION",
        "comment": "Fail-Closed Class 1 (PROFIT_EXTRACTION / ERC-4626 Share Inflation): Deposit 1 wei, donate underlying, frontrun victim deposit.",
        "body": """        uint256 initialBal = ATTACKER.balance;

        // TODO: Deposit 1 wei -> donate underlying directly to TARGET_CONTRACT -> victim deposit rounds to 0 shares -> redeem

        assertGt(ATTACKER.balance, initialBal, "Inflation exploit failed: net profit <= 0");""",
    },
    "invariant": {
        "class": "SOLVENCY_OR_INVARIANT_BREAK",
        "comment": "Fail-Closed Class 2 (SOLVENCY_OR_INVARIANT_BREAK): Prove protocol backing < user claims or claim-burn corruption.",
        "body": """        // TODO: Capture backingBefore & totalClaimsBefore, execute sequence, capture backingAfter & totalClaimsAfter
        uint256 backingAfter = 0;
        uint256 totalClaimsAfter = 1;

        assertLt(backingAfter, totalClaimsAfter, "Invariant intact: backing >= claims");""",
    },
    "dos": {
        "class": "LIVENESS_FREEZE",
        "comment": "Fail-Closed Class 3 (LIVENESS_FREEZE): Prove unprivileged attacker action permanently blocks or reverts victim exit.",
        "body": """        // TODO: Execute unprivileged precondition (e.g. 1-wei dust donation / queue wedge)
        vm.stopPrank();

        vm.startPrank(VICTIM);
        vm.expectRevert();
        // TODO: Call normal user exit, e.g. ITarget(TARGET_CONTRACT).withdraw(amount, VICTIM, VICTIM);
        revert("TODO: replace with victim exit call that must revert");""",
    },
    "privileged": {
        "class": "PRIVILEGED_BLAST_RADIUS",
        "comment": "Fail-Closed Class 4 (PRIVILEGED_BLAST_RADIUS): Prank resolved on-chain controller to quantify max single-tx drain when delayHours == 0.",
        "body": """        vm.stopPrank();
        address resolvedController = address(0xDEAD); // TODO: replace with resolved on-chain owner/operator/admin
        uint256 controllerBefore = resolvedController.balance;

        vm.startPrank(resolvedController);
        // TODO: Execute uncapped privileged call (e.g. upgradeToAndCall / moveAssets / sweep)
        vm.stopPrank();

        uint256 drained = resolvedController.balance - controllerBefore;
        emit log_named_uint("Single-Tx Privileged Blast Radius (Wei)", drained);
        assertGt(drained, 0, "Blast radius test failed: 0 value moved");""",
    },
}

POC_TEST_TEMPLATE = """// SPDX-License-Identifier: MIT
pragma solidity {solc_version};

import "forge-std/Test.sol";

/**
 * @title PoC_{protocol_name}_Exploit
 * @notice {class_comment}
 * @dev Run with: forge test --match-contract PoC_{protocol_name} -vvv
 */
contract PoC_{protocol_name} is Test {{
    address constant TARGET_CONTRACT = {target_address};
    address constant ATTACKER = address(0xBEEF);
    address constant VICTIM = address(0xCAFE);
{fork_block_const}
    uint256 mainnetFork;

    function setUp() public {{
        string memory rpcUrl = vm.envOr("RPC_URL", string("{rpc_fallback}"));
{fork_setup}
        vm.selectFork(mainnetFork);

        vm.deal(ATTACKER, 100 ether);
        vm.deal(VICTIM, 100 ether);
    }}

    function test_Exploit_Verification() public {{
        vm.startPrank(ATTACKER);

{body}

        vm.stopPrank();
    }}
}}
"""


def _safe_rpc_ref(raw_rpc: str) -> str:
    if not raw_rpc or re.search(r"(?:alchemy\.com/v2|infura\.io/v3|apikey=|api_key=)", raw_rpc, re.IGNORECASE):
        return "${RPC_URL}"
    return raw_rpc


def main():
    parser = argparse.ArgumentParser(description="Universal Foundry PoC Scaffolder (4 Fail-Closed Classes)")
    parser.add_argument("--protocol", required=True, help="Protocol name (e.g. Fables, Superform)")
    parser.add_argument("--rpc", default="${RPC_URL}", help="RPC URL or ${RPC_URL} env reference")
    parser.add_argument("--target", default="address(0x1234)", help="Primary target contract address")
    parser.add_argument("--block", type=int, help="Pinned fork block number (recommended for reproducibility)")
    parser.add_argument(
        "--template",
        default="profit",
        choices=list(TEMPLATE_ASSERTIONS.keys()),
        help="PoC proof template (default: profit)",
    )
    parser.add_argument("--solc", default="0.8.26", help="Solidity version (default 0.8.26)")
    parser.add_argument("--evm", default="cancun", help="EVM version (default cancun)")
    parser.add_argument("--out-dir", default=".", help="Output directory to place foundry.toml and test/")
    parser.add_argument("--extra-lib", default=None, help="Optional additional library path to include in foundry.toml")
    args = parser.parse_args()

    protocol_clean = args.protocol.replace(" ", "_").replace("-", "_")
    target_addr = args.target if args.target.startswith(("0x", "address")) else f"address({args.target})"

    libs = ["lib"]
    if args.extra_lib:
        libs.append(args.extra_lib)
    libs_toml = json.dumps(libs)

    safe_rpc = _safe_rpc_ref(args.rpc)
    fork_block_const = f"    uint256 constant FORK_BLOCK = {args.block};\n" if args.block else ""
    fork_setup = (
        "        mainnetFork = vm.createFork(rpcUrl, FORK_BLOCK);"
        if args.block
        else "        mainnetFork = vm.createFork(rpcUrl);"
    )

    tpl = TEMPLATE_ASSERTIONS[args.template]

    out_dir = os.path.abspath(args.out_dir)
    test_dir = os.path.join(out_dir, "test")
    os.makedirs(test_dir, exist_ok=True)

    foundry_toml_path = os.path.join(out_dir, "foundry.toml")
    if not os.path.exists(foundry_toml_path):
        content = FOUNDRY_TOML_TEMPLATE.format(
            libs_toml=libs_toml,
            solc_version=args.solc,
            evm_version=args.evm,
            rpc_toml=safe_rpc,
        )
        with open(foundry_toml_path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"[+] Created: {foundry_toml_path}")
    else:
        print(f"[*] Preserved existing: {foundry_toml_path}")

    poc_path = os.path.join(test_dir, f"PoC_{protocol_clean}.t.sol")
    if not os.path.exists(poc_path):
        content = POC_TEST_TEMPLATE.format(
            protocol_name=protocol_clean,
            class_comment=tpl["comment"],
            solc_version=args.solc,
            target_address=target_addr,
            fork_block_const=fork_block_const,
            rpc_fallback="" if safe_rpc == "${RPC_URL}" else safe_rpc,
            fork_setup=fork_setup,
            body=tpl["body"],
        )
        with open(poc_path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"[+] Created PoC Test Harness ({tpl['class']}): {poc_path}")
    else:
        print(f"[*] Preserved existing PoC: {poc_path}")

    print("\n[+] PoC Harness Ready! Run with:")
    print(f"    forge test --match-contract PoC_{protocol_clean} -vvv")


if __name__ == "__main__":
    main()

// SPDX-License-Identifier: MIT
pragma solidity "0.8.26";

/// Minimal forge harness: enough of forge-std to run this PoC with no vendored lib.
interface Vm {
    function warp(uint256) external;
    function prank(address) external;
    function startPrank(address) external;
    function stopPrank() external;
    function expectRevert(bytes calldata) external;
}

abstract contract TestBase {
    Vm internal constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    function assertEq(uint256 a, uint256 b, string memory why) internal pure {
        require(a == b, why);
    }

    function assertGt(uint256 a, uint256 b, string memory why) internal pure {
        require(a > b, why);
    }
}

library ErrorLib {
    // Panic(0x11): arithmetic underflow / overflow
    bytes internal constant arithmeticError = hex"4e487b71" hex"0000000000000000000000000000000000000000000000000000000000000011";
}

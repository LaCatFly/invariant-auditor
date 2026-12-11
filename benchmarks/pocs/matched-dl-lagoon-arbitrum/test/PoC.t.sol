// SPDX-License-Identifier: MIT
pragma solidity "0.8.26";

import {TestBase, ErrorLib} from "./Lib.sol";
import {Vault, InitStruct} from "@src/v0.2.0/Vault.sol";
import {FeeRegistry} from "@src/protocol/FeeRegistry.sol";
import {IWETH9} from "@src/v0.2.0/interfaces/IWETH9.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

contract MockERC20 {
    string public name = "USD";
    string public symbol = "USD";
    uint8 public decimals = 18;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    function mint(address to, uint256 amt) external { balanceOf[to] += amt; }
    function approve(address s, uint256 a) external returns (bool) { allowance[msg.sender][s] = a; return true; }
    function transfer(address to, uint256 a) external returns (bool) {
        balanceOf[msg.sender] -= a; balanceOf[to] += a; return true;
    }
    function transferFrom(address f, address to, uint256 a) external returns (bool) {
        allowance[f][msg.sender] -= a; balanceOf[f] -= a; balanceOf[to] += a; return true;
    }
    function forceApprove(address s, uint256 a) external { allowance[msg.sender][s] = a; }
}

contract PoC is TestBase {
    Vault vault;
    FeeRegistry registry;
    MockERC20 usd;

    address safe = address(0x5AFE);
    address valMgr = address(0x1111);
    address admin = address(0xAD);
    address feeReceiver = address(0xFEE);
    address depositor = address(0xD0D);

    function setUp() public {
        vm.warp(1_750_000_000); // live-like Arbitrum timestamp: ~55.5 years after Unix epoch
        usd = new MockERC20();
        registry = new FeeRegistry(false);
        registry.initialize(admin, feeReceiver);

        vault = new Vault(false);
        InitStruct memory init = InitStruct({
            underlying: IERC20(address(usd)),
            name: "Lagoon",
            symbol: "LAV",
            safe: safe,
            whitelistManager: address(0xB0B),
            valuationManager: valMgr,
            admin: admin,
            feeReceiver: feeReceiver,
            feeRegistry: address(registry),
            wrappedNativeToken: address(0),
            managementRate: 200,   // 2% -- inside MAX_MANAGEMENT_RATE (1000), above ~181bps underflow floor
            performanceRate: 0,
            enableWhitelist: false,
            rateUpdateCooldown: 0
        });
        vault.initialize(init);
        usd.mint(depositor, 1000e18);
    }

    function _fundAndRequest() internal {
        vm.startPrank(depositor);
        usd.approve(address(vault), type(uint256).max);
        vault.requestDeposit(1000e18, depositor, depositor);
        vm.stopPrank();
        vm.prank(valMgr);
        vault.updateNewTotalAssets(1000e18);
    }

    /// Negative control: same flow, managementRate below the ~181bps floor => settles cleanly.
    /// This proves the PoC reverts for the fee arithmetic, not for an unrelated setup bug.
    function test_negativeControl_lowRateSettles() public {
        Vault v2 = new Vault(false);
        InitStruct memory init2 = InitStruct({
            underlying: IERC20(address(usd)),
            name: "Lagoon2",
            symbol: "LAV2",
            safe: safe,
            whitelistManager: address(0xB0B),
            valuationManager: valMgr,
            admin: admin,
            feeReceiver: feeReceiver,
            feeRegistry: address(registry),
            wrappedNativeToken: address(0),
            managementRate: 100, // 1%: below floor
            performanceRate: 0,
            enableWhitelist: false,
            rateUpdateCooldown: 0
        });
        v2.initialize(init2);
        vm.startPrank(depositor);
        usd.approve(address(v2), type(uint256).max);
        v2.requestDeposit(1000e18, depositor, depositor);
        vm.stopPrank();
        vm.prank(valMgr);
        v2.updateNewTotalAssets(1000e18);
        vm.prank(safe);
        v2.settleDeposit(1000e18); // must not revert
    }

    function test_firstSettlement_underflows() public {
        assertEq(vault.lastFeeTime(), 0, "lastFeeTime uninitialized");
        _fundAndRequest();

        // totalAssets is now 1000e18 but lastFeeTime==0 => timeElapsed ~ 55.5 years
        uint256 timeElapsed = block.timestamp - 0;
        uint256 managementFee = (1000e18 * 200 / 10_000) * timeElapsed / (365 days);
        assertGt(managementFee, 1000e18 + 1, "fee exceeds assets => _totalAssets + 1 - fee underflows");

        vm.prank(safe);
        vm.expectRevert(ErrorLib.arithmeticError);
        vault.settleDeposit(1000e18);
    }
}

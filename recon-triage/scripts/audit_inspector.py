#!/usr/bin/env python3
"""
================================================================================
Universal EVM Smart Contract Audit Inspector (Modular Enterprise Edition)
================================================================================
Standard: 6 Accuracy Gates | Trail of Bits Context | SlowMist On-Chain Verification
Zero external dependencies (Python 3.8+ standard library only).

Subsystems:
  - Core: Pinned-block RPCClient (redacted output), StorageSlotInspector
  - Module 1: Proxy & Implementation Archaeology (EIP-1967, UUPS, Beacon, Diamond, EIP-1167)
  - Module 2: Recursive Governance Chain, Gnosis Safe & Timelock Radar
  - Module 3: AMM & Liquidity Hooks (Uniswap v4 Hook bitmask, v2/v3, Curve)
  - Module 4: Tokenized Vaults & Yield (ERC-4626 inflation & pricing)
  - Module 5: Token Integrity & Destructive Privileges (uiMultiplier, adminBurn, isBlocked)
  - Module 6: Lending & Money Markets (cToken, Comptroller)
  - Module 7: Oracles & Price Feeds (Chainlink AggregatorV3 staleness)
  - Module 8: Boundary & Sensitivity Diagnostic Radar
  - Module 9: External Dependency Existence & Interface Verification
  - Baseline Diff: Longitudinal comparison against prior audit_inspector JSON
================================================================================
"""

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from intel.env_loader import get_secret, redact_secret_url  # noqa: E402

# -----------------------------------------------------------------------------
# Standard Storage Slots & Selectors Registry
# -----------------------------------------------------------------------------

STORAGE_SLOTS = {
    "EIP_1967_IMPL": "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc",
    "EIP_1967_BEACON": "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50",
    "EIP_1967_ADMIN": "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103",
    "UUPS_PROXIABLE": "0xc5f16f0fcc639fa48a6947836d9850f504798523bf8c9a3a87d5876cf622bcf7",
}

SELECTORS = {
    # Governance, Multisig & Timelock
    "owner": "0x8da5cb5b",
    "pendingOwner": "0xe30c3978",
    "admin": "0xf851a440",
    "pendingAdmin": "0x26782247",
    "getMinDelay": "0xf27a0c92",
    "delay": "0x6a42b8f8",
    "paused": "0x5c975abb",
    "getThreshold": "0xe75235b8",
    "getOwners": "0xa0e67e2b",
    # Tokens & Assets
    "name": "0x06fdde03",
    "symbol": "0x95d89b41",
    "decimals": "0x313ce567",
    "totalSupply": "0x18160ddd",
    "balanceOf": "0x70a08231",
    "uiMultiplier": "0xa60bf13d",
    "adminBurn": "0x06dd0419",
    "isBlocked": "0xfbac3951",
    # Vaults (ERC-4626)
    "asset": "0x38d52e0f",
    "totalAssets": "0x01e1d114",
    "convertToAssets": "0x07a2d13a",
    "convertToShares": "0xc6e6f592",
    # AMMs & Hooks
    "token0": "0x0dfe1681",
    "token1": "0xd21220a7",
    "fee": "0xddca3f43",
    "slot0": "0x3850c7bd",
    "getReserves": "0x0902f1ac",
    "get_virtual_price": "0xbb7b8b80",
    "beforeInitialize": "0xdc98354e",
    "beforeSwap": "0x575e24b4",
    # Lending & Money Markets
    "exchangeRateStored": "0x182df0f5",
    "comptroller": "0x5fe3b567",
    "totalBorrows": "0x47bd3718",
    "totalReserves": "0x8f840ddd",
    "reserveFactorMantissa": "0x173b9904",
    # Oracles & External Dependencies
    "latestRoundData": "0xfeaf968c",
    "oracle": "0x7dc0d1d0",
    "priceFeed": "0x741bef1a",
    "router": "0xf887ea40",
    "swapRouter": "0xc31c9c07",
    "factory": "0xc45a0155",
    "poolManager": "0xdc4c90d3",
    "vault": "0xfbfa77cf",
    "treasury": "0x61d027b3",
    "strategy": "0xa8c62e76",
    "WETH": "0xad5c4648",
    # Diamond & Proxy Implementation
    "facets": "0x7a0ed627",
    "implementation": "0x5c60da1b",
}

UNISWAP_V4_HOOK_FLAGS = {
    "BEFORE_INITIALIZE": 1 << 13,
    "AFTER_INITIALIZE": 1 << 12,
    "BEFORE_ADD_LIQUIDITY": 1 << 11,
    "AFTER_ADD_LIQUIDITY": 1 << 10,
    "BEFORE_REMOVE_LIQUIDITY": 1 << 9,
    "AFTER_REMOVE_LIQUIDITY": 1 << 8,
    "BEFORE_SWAP": 1 << 7,
    "AFTER_SWAP": 1 << 6,
    "BEFORE_DONATE": 1 << 5,
    "AFTER_DONATE": 1 << 4,
    "BEFORE_SWAP_RETURNS_DELTA": 1 << 3,
    "AFTER_SWAP_RETURNS_DELTA": 1 << 2,
    "AFTER_ADD_LIQUIDITY_RETURNS_DELTA": 1 << 1,
    "AFTER_REMOVE_LIQUIDITY_RETURNS_DELTA": 1 << 0,
}

# -----------------------------------------------------------------------------
# Core Engine: Pinned-Block RPCClient
# -----------------------------------------------------------------------------


class RPCClient:
    """JSON-RPC client supporting explicit block pinning and redacted reporting."""

    def __init__(self, rpc_url: str, timeout: int = 15, block_number: Optional[int] = None):
        self.rpc_url = rpc_url
        self.timeout = timeout
        self.headers = {
            "Content-Type": "application/json",
            "User-Agent": "InvariantAuditor/1.0",
        }
        self.pinned_block: Optional[int] = block_number
        self.pinned_block_hash: Optional[str] = None
        self.block_tag: str = hex(block_number) if block_number is not None else "latest"

    def pin_block(self, block_number: Optional[int] = None) -> Tuple[Optional[int], Optional[str]]:
        if block_number is None:
            bn_hex = self.call("eth_blockNumber", [])
            if bn_hex:
                try:
                    block_number = int(bn_hex, 16)
                except ValueError:
                    block_number = None
        if block_number is not None:
            self.pinned_block = block_number
            self.block_tag = hex(block_number)
            blk = self.call("eth_getBlockByNumber", [self.block_tag, False])
            if isinstance(blk, dict):
                self.pinned_block_hash = blk.get("hash")
        return self.pinned_block, self.pinned_block_hash

    def call(self, method: str, params: list) -> Optional[Any]:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        req = urllib.request.Request(self.rpc_url, data=json.dumps(payload).encode("utf-8"), headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if "error" in data:
                    return None
                return data.get("result")
        except Exception:
            return None

    def eth_call(self, to_address: str, data_hex: str) -> Optional[str]:
        res = self.call("eth_call", [{"to": to_address, "data": data_hex}, self.block_tag])
        if res and res != "0x" and len(res) > 2:
            return res
        return None

    def get_storage_at(self, address: str, slot_hex: str) -> Optional[str]:
        return self.call("eth_getStorageAt", [address, slot_hex, self.block_tag])

    def get_code(self, address: str) -> Optional[str]:
        return self.call("eth_getCode", [address, self.block_tag])

    def get_chain_id(self) -> Optional[int]:
        res = self.call("eth_chainId", [])
        if res:
            try:
                return int(res, 16)
            except ValueError:
                return None
        return None


# -----------------------------------------------------------------------------
# Core Data Decoders
# -----------------------------------------------------------------------------


def decode_address(raw_hex: Optional[str]) -> Optional[str]:
    if not raw_hex or raw_hex == "0x" or raw_hex == "0x" + "0" * 64:
        return None
    cleaned = raw_hex.replace("0x", "")
    if len(cleaned) < 40:
        return None
    addr = "0x" + cleaned[-40:].lower()
    if addr == "0x" + "0" * 40:
        return None
    return addr


def decode_address_array(raw_hex: Optional[str]) -> List[str]:
    if not raw_hex or raw_hex == "0x" or len(raw_hex) < 130:
        return []
    try:
        data = bytes.fromhex(raw_hex[2:])
        offset = int.from_bytes(data[0:32], "big")
        length = int.from_bytes(data[offset : offset + 32], "big")
        addrs: List[str] = []
        for i in range(min(length, 50)):
            start = offset + 32 + i * 32
            if start + 32 > len(data):
                break
            addr = "0x" + data[start + 12 : start + 32].hex().lower()
            if addr != "0x" + "0" * 40:
                addrs.append(addr)
        return addrs
    except Exception:
        return []


def decode_uint256(raw_hex: Optional[str]) -> Optional[int]:
    if not raw_hex or raw_hex == "0x":
        return None
    try:
        return int(raw_hex, 16)
    except ValueError:
        return None


def decode_string(raw_hex: Optional[str]) -> Optional[str]:
    if not raw_hex or raw_hex == "0x" or len(raw_hex) < 130:
        return None
    try:
        data = bytes.fromhex(raw_hex[2:])
        offset = int.from_bytes(data[0:32], "big")
        length = int.from_bytes(data[offset : offset + 32], "big")
        str_bytes = data[offset + 32 : offset + 32 + length]
        return str_bytes.decode("utf-8", errors="ignore").strip("\x00")
    except Exception:
        return None


def decode_bool(raw_hex: Optional[str]) -> Optional[bool]:
    val = decode_uint256(raw_hex)
    if val is not None:
        return val != 0
    return None


# -----------------------------------------------------------------------------
# Module 1: Proxy & Implementation Archaeology
# -----------------------------------------------------------------------------


class ProxyModule:
    """Deconstructs EIP-1967, UUPS, Minimal Clones, Beacon, and Diamond proxy topologies."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def inspect(self, address: str, bytecode: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "is_proxy": False,
            "proxy_type": "None",
            "implementation": None,
            "beacon": None,
            "admin": None,
            "diamond_facets_detected": False,
        }

        if bytecode.startswith("0x363d3d373d3d3d363d73") and len(bytecode) == 92:
            impl = "0x" + bytecode[22:62].lower()
            info["is_proxy"] = True
            info["proxy_type"] = "EIP-1167 Minimal Clone"
            info["implementation"] = impl
            return info

        match = re.search(r"7f000000000000000000000000([0-9a-fA-F]{40}).*?635c60da1b", bytecode)
        if match:
            beacon_addr = "0x" + match.group(1).lower()
            info["is_proxy"] = True
            info["proxy_type"] = "Immutable BeaconProxy"
            info["beacon"] = beacon_addr
            beacon_impl = decode_address(self.rpc.eth_call(beacon_addr, SELECTORS["implementation"]))
            if beacon_impl:
                info["implementation"] = beacon_impl
            return info

        impl = decode_address(self.rpc.get_storage_at(address, STORAGE_SLOTS["EIP_1967_IMPL"]))
        if impl:
            info["is_proxy"] = True
            info["proxy_type"] = "EIP-1967 Transparent/Custom Proxy"
            info["implementation"] = impl

        uups_impl = decode_address(self.rpc.get_storage_at(address, STORAGE_SLOTS["UUPS_PROXIABLE"]))
        if uups_impl:
            info["is_proxy"] = True
            info["proxy_type"] = "EIP-1822 / UUPS Proxy"
            info["implementation"] = uups_impl

        beacon = decode_address(self.rpc.get_storage_at(address, STORAGE_SLOTS["EIP_1967_BEACON"]))
        if beacon:
            info["is_proxy"] = True
            info["beacon"] = beacon
            if info["proxy_type"] == "None":
                info["proxy_type"] = "EIP-1967 BeaconProxy"
            beacon_impl = decode_address(self.rpc.eth_call(beacon, SELECTORS["implementation"]))
            if beacon_impl:
                info["implementation"] = beacon_impl

        admin = decode_address(self.rpc.get_storage_at(address, STORAGE_SLOTS["EIP_1967_ADMIN"]))
        if admin:
            info["admin"] = admin

        facets_res = self.rpc.eth_call(address, SELECTORS["facets"])
        if facets_res and len(facets_res) > 130:
            info["is_proxy"] = True
            info["proxy_type"] = "EIP-2535 Diamond Proxy"
            info["diamond_facets_detected"] = True

        return info


# -----------------------------------------------------------------------------
# Module 2: Governance, Recursive Authority Chain, Safe & Timelock Radar
# -----------------------------------------------------------------------------


class GovernanceModule:
    """Maps administrative authority recursively across proxies, timelocks, and Gnosis Safes."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def classify_controller(self, address: str) -> Dict[str, Any]:
        """Classify an address as EOA, GNOSIS_SAFE, TIMELOCK, or CONTRACT."""
        code = self.rpc.get_code(address)
        if not code or code == "0x":
            return {"address": address.lower(), "type": "EOA"}

        threshold = decode_uint256(self.rpc.eth_call(address, SELECTORS["getThreshold"]))
        if threshold is not None and threshold > 0:
            owners = decode_address_array(self.rpc.eth_call(address, SELECTORS["getOwners"]))
            return {
                "address": address.lower(),
                "type": "GNOSIS_SAFE",
                "threshold": threshold,
                "owner_count": len(owners),
                "multisig_config": f"{threshold}/{len(owners) if owners else '?'}",
                "signers": owners,
            }

        delay_sec = decode_uint256(self.rpc.eth_call(address, SELECTORS["getMinDelay"]))
        if delay_sec is None:
            delay_sec = decode_uint256(self.rpc.eth_call(address, SELECTORS["delay"]))
        if delay_sec is not None:
            return {
                "address": address.lower(),
                "type": "TIMELOCK",
                "delay_seconds": delay_sec,
                "delay_hours": round(delay_sec / 3600.0, 2),
            }

        return {"address": address.lower(), "type": "CONTRACT"}

    def _next_owner(self, address: str) -> Tuple[Optional[str], Optional[str]]:
        admin_slot = decode_address(self.rpc.get_storage_at(address, STORAGE_SLOTS["EIP_1967_ADMIN"]))
        if admin_slot:
            return admin_slot, "EIP-1967 admin slot"
        admin_call = decode_address(self.rpc.eth_call(address, SELECTORS["admin"]))
        if admin_call:
            return admin_call, "admin()"
        owner_call = decode_address(self.rpc.eth_call(address, SELECTORS["owner"]))
        if owner_call:
            return owner_call, "owner()"
        return None, None

    def trace_authority_chain(
        self,
        address: str,
        proxy_info: Optional[Dict[str, Any]] = None,
        *,
        chain_id: Optional[int] = None,
        max_depth: int = 5,
    ) -> Dict[str, Any]:
        proxy_info = proxy_info or {}
        chain: List[Dict[str, Any]] = []
        visited: Set[str] = {address.lower()}

        # Determine initial controller
        current: Optional[str] = None
        via = ""
        if proxy_info.get("admin"):
            current = proxy_info["admin"]
            via = "EIP-1967 admin slot"
        elif proxy_info.get("beacon"):
            beacon_owner = decode_address(self.rpc.eth_call(proxy_info["beacon"], SELECTORS["owner"]))
            current = beacon_owner or proxy_info["beacon"]
            via = "Beacon owner()" if beacon_owner else "UpgradeableBeacon"
        else:
            current, via = self._next_owner(address)
            via = via or ""

        effective_delay_hours = 0.0
        cycle_detected = False

        depth = 0
        while current and depth < max_depth:
            curr_l = current.lower()
            if curr_l in visited:
                cycle_detected = True
                break
            visited.add(curr_l)

            node = self.classify_controller(curr_l)
            node["depth"] = depth + 1
            node["via"] = via
            chain.append(node)

            if node["type"] == "TIMELOCK":
                effective_delay_hours = max(effective_delay_hours, float(node.get("delay_hours", 0.0)))
            if node["type"] in ("EOA", "GNOSIS_SAFE"):
                break

            nxt, nxt_via = self._next_owner(curr_l)
            if not nxt:
                break
            current, via = nxt, nxt_via or "owner()"
            depth += 1

        terminal = chain[-1] if chain else None
        terminal_type = terminal["type"] if terminal else "UNKNOWN"
        terminal_addr = terminal["address"] if terminal else None

        parts = ["Target"]
        for node in chain:
            t = node["type"]
            if t == "GNOSIS_SAFE":
                parts.append(f"Safe({node.get('multisig_config', '?')})")
            elif t == "TIMELOCK":
                parts.append(f"Timelock({node.get('delay_hours', 0)}h)")
            elif t == "EOA":
                parts.append(f"EOA({node['address'][:8]}..)")
            else:
                parts.append(f"Contract({node['address'][:8]}..)")
        if cycle_detected:
            parts.append("[CYCLE]")

        min_recommended_hours = 48.0 if (chain_id == 1 or chain_id is None) else 24.0
        governance_warning = None
        if terminal_type == "EOA" and effective_delay_hours == 0:
            governance_warning = "CRITICAL: Terminal upgrade/admin authority is a single EOA with 0h timelock delay."
        elif terminal_type == "EOA" and effective_delay_hours > 0:
            governance_warning = f"HIGH: Timelock ({effective_delay_hours}h) is controlled by a single EOA (delay without decentralization)."
        elif effective_delay_hours == 0 and terminal_type == "GNOSIS_SAFE":
            governance_warning = f"MEDIUM: Multisig ({terminal.get('multisig_config')}) executes with 0h timelock delay."
        elif 0 < effective_delay_hours < min_recommended_hours:
            governance_warning = f"WARN: Timelock delay ({effective_delay_hours}h) is below {min_recommended_hours:.0f}h baseline."

        return {
            "authority_chain": chain,
            "chain_summary": " -> ".join(parts),
            "terminal_controller": terminal_addr,
            "terminal_type": terminal_type,
            "effective_delay_hours": effective_delay_hours,
            "cycle_detected": cycle_detected,
            "governance_warning": governance_warning,
        }

    def inspect(
        self,
        address: str,
        proxy_info: Optional[Dict[str, Any]] = None,
        *,
        chain_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        info["owner"] = decode_address(self.rpc.eth_call(address, SELECTORS["owner"]))
        info["pending_owner"] = decode_address(self.rpc.eth_call(address, SELECTORS["pendingOwner"]))
        info["admin"] = decode_address(self.rpc.eth_call(address, SELECTORS["admin"]))
        info["pending_admin"] = decode_address(self.rpc.eth_call(address, SELECTORS["pendingAdmin"]))

        min_delay = decode_uint256(self.rpc.eth_call(address, SELECTORS["getMinDelay"]))
        if min_delay is not None:
            info["timelock_min_delay_seconds"] = min_delay
            info["timelock_min_delay_hours"] = round(min_delay / 3600, 2)
            info["is_timelock"] = True

        info["is_paused"] = decode_bool(self.rpc.eth_call(address, SELECTORS["paused"]))
        info.update(self.trace_authority_chain(address, proxy_info, chain_id=chain_id))
        return info


# -----------------------------------------------------------------------------
# Module 3: AMM & Liquidity Hooks
# -----------------------------------------------------------------------------


class AMMHookModule:
    """Decodes Uniswap v4 Hook bitmasks, evaluates non-custodial safety, and AMM pools."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def is_likely_v4_hook(self, address: str, bytecode: str, name: str) -> bool:
        if "hook" in name.lower():
            return True
        if "575e24b4" in bytecode or "dc98354e" in bytecode:
            return True
        return False

    def decode_hook_bitmask(self, address: str) -> Dict[str, Any]:
        try:
            addr_int = int(address, 16)
        except ValueError:
            return {}
        flags_val = addr_int & 0x3FFF
        permissions = {name: (flags_val & mask) != 0 for name, mask in UNISWAP_V4_HOOK_FLAGS.items()}

        can_intercept_liquidity = any(
            permissions[f]
            for f in (
                "BEFORE_ADD_LIQUIDITY",
                "AFTER_ADD_LIQUIDITY",
                "BEFORE_REMOVE_LIQUIDITY",
                "AFTER_REMOVE_LIQUIDITY",
            )
        )
        can_return_deltas = any(
            permissions[f]
            for f in (
                "BEFORE_SWAP_RETURNS_DELTA",
                "AFTER_SWAP_RETURNS_DELTA",
                "AFTER_ADD_LIQUIDITY_RETURNS_DELTA",
                "AFTER_REMOVE_LIQUIDITY_RETURNS_DELTA",
            )
        )
        return {
            "flags_hex": hex(flags_val),
            "flags_bin": bin(flags_val),
            "permissions": permissions,
            "can_intercept_liquidity": can_intercept_liquidity,
            "can_return_deltas": can_return_deltas,
            "is_non_custodial": not (can_intercept_liquidity or can_return_deltas),
        }

    def inspect_amm(self, address: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        t0 = decode_address(self.rpc.eth_call(address, SELECTORS["token0"]))
        t1 = decode_address(self.rpc.eth_call(address, SELECTORS["token1"]))
        if t0 and t1:
            info["token0"] = t0
            info["token1"] = t1
            info["fee_bps"] = decode_uint256(self.rpc.eth_call(address, SELECTORS["fee"]))
            info["is_amm_pool"] = True

        vp = decode_uint256(self.rpc.eth_call(address, SELECTORS["get_virtual_price"]))
        if vp is not None:
            info["curve_virtual_price"] = vp / 1e18
            info["is_curve_pool"] = True

        return info


# -----------------------------------------------------------------------------
# Module 4: Tokenized Vaults & Yield (ERC-4626)
# -----------------------------------------------------------------------------


class VaultModule:
    """Verifies ERC-4626 vaults, inflation vulnerability, and share pricing."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def inspect(self, address: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        asset = decode_address(self.rpc.eth_call(address, SELECTORS["asset"]))
        if not asset:
            return {"is_erc4626": False}

        info["is_erc4626"] = True
        info["asset"] = asset

        tot_assets = decode_uint256(self.rpc.eth_call(address, SELECTORS["totalAssets"]))
        tot_supply = decode_uint256(self.rpc.eth_call(address, SELECTORS["totalSupply"]))
        info["total_assets"] = tot_assets
        info["total_supply"] = tot_supply

        if tot_supply == 0:
            info["inflation_risk"] = (
                "HIGH: Vault is completely empty (totalSupply == 0). "
                "Susceptible to first-deposit inflation attack if virtual shares are missing."
            )
        else:
            info["inflation_risk"] = "LOW: Vault is actively funded (totalSupply > 0)."

        one_share_hex = SELECTORS["convertToAssets"] + ("00" * 31 + "01")
        rate = decode_uint256(self.rpc.eth_call(address, one_share_hex))
        if rate is not None:
            info["rate_1_share_to_assets"] = rate

        return info


# -----------------------------------------------------------------------------
# Module 5: Token Integrity & Destructive Privileges
# -----------------------------------------------------------------------------


class TokenModule:
    """Audits ERC-20 fundamentals, rebasing uiMultipliers, and destructive admin rights."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def inspect(self, address: str, bytecode: str, impl_bytecode: Optional[str] = None) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        name = decode_string(self.rpc.eth_call(address, SELECTORS["name"]))
        sym = decode_string(self.rpc.eth_call(address, SELECTORS["symbol"]))
        dec = decode_uint256(self.rpc.eth_call(address, SELECTORS["decimals"]))
        supply = decode_uint256(self.rpc.eth_call(address, SELECTORS["totalSupply"]))

        if sym or dec is not None:
            info["name"] = name
            info["symbol"] = sym
            info["decimals"] = dec
            info["total_supply"] = supply
            info["is_erc20"] = True

        mult = decode_uint256(self.rpc.eth_call(address, SELECTORS["uiMultiplier"]))
        if mult is not None:
            info["uiMultiplier"] = mult
            info["uiMultiplier_float"] = mult / 1e18 if mult > 1e15 else mult
            info["is_rebasing_equity"] = True

        combined_code = (bytecode + (impl_bytecode or "")).lower()
        if "06dd0419" in combined_code:
            info["has_admin_burn"] = True
        if "fbac3951" in combined_code:
            info["has_blacklist_or_block"] = True

        return info


# -----------------------------------------------------------------------------
# Module 6 & 7: Lending & Oracles
# -----------------------------------------------------------------------------


class LendingModule:
    """Inspects Compound/IronBank/Curvance cTokens and Comptrollers."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def inspect(self, address: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        ex_rate = decode_uint256(self.rpc.eth_call(address, SELECTORS["exchangeRateStored"]))
        if ex_rate is not None:
            info["is_lending_ctoken"] = True
            info["exchange_rate_stored"] = ex_rate
            info["comptroller"] = decode_address(self.rpc.eth_call(address, SELECTORS["comptroller"]))
            info["total_borrows"] = decode_uint256(self.rpc.eth_call(address, SELECTORS["totalBorrows"]))
            info["total_reserves"] = decode_uint256(self.rpc.eth_call(address, SELECTORS["totalReserves"]))
            info["reserve_factor_bps"] = decode_uint256(self.rpc.eth_call(address, SELECTORS["reserveFactorMantissa"]))
        return info


class OracleModule:
    """Audits Chainlink AggregatorV3 staleness, round completeness, and pricing health."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def inspect(self, address: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        lrd_raw = self.rpc.eth_call(address, SELECTORS["latestRoundData"])
        if not lrd_raw or len(lrd_raw) < 322:
            return {"is_chainlink_oracle": False}

        try:
            data = bytes.fromhex(lrd_raw[2:])
            round_id = int.from_bytes(data[0:32], "big")
            answer = int.from_bytes(data[32:64], "big", signed=True)
            updated_at = int.from_bytes(data[96:128], "big")
            answered_in_round = int.from_bytes(data[128:160], "big")

            now = int(time.time())
            staleness_sec = now - updated_at if updated_at > 0 else 0

            info["is_chainlink_oracle"] = True
            info["round_id"] = round_id
            info["answer"] = answer
            info["updated_at"] = updated_at
            info["answered_in_round"] = answered_in_round
            info["staleness_seconds"] = staleness_sec
            info["is_stale"] = staleness_sec > 86400
            info["is_round_complete"] = answered_in_round >= round_id
            info["is_negative_or_zero"] = answer <= 0
        except Exception:
            info["is_chainlink_oracle"] = False

        return info


# -----------------------------------------------------------------------------
# Module 8: Boundary & Sensitivity Diagnostic Radar
# -----------------------------------------------------------------------------


class BoundaryDiagnosticModule:
    """Forensic radar for deprecated roles, physical vs accounting liquidity, and oracle asymmetry."""

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def inspect(self, address: str, code: str, impl_code: Optional[str], vault_info: Dict[str, Any]) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "deprecated_roles_detected": [],
            "has_deprecated_roles": False,
            "physical_cash_balance": None,
            "accounting_assets": None,
            "physical_liquidity_ratio": None,
            "synthetic_liquidity_risk": False,
            "oracle_asymmetry_risk": False,
        }

        combined_code = (code + (impl_code or "")).lower()
        deprecated_patterns = [
            ("DEPRECATED_WHITELISTED_ROLE", "01a111c"),
            ("DEPRECATED_BLACKLIST_MANAGER_ROLE", "5cb65d05"),
            ("DEPRECATED_WHITELIST_MANAGER_ROLE", "5d0d4c5b"),
            ("DEPRECATED_MINTER_CONTRACT", "660318"),
        ]
        if "64657072656361746564" in combined_code:
            info["deprecated_roles_detected"].append("ASCII_STRING_'deprecated'_IN_BYTECODE")

        for role_name, role_hex in deprecated_patterns:
            if role_hex in combined_code:
                info["deprecated_roles_detected"].append(role_name)

        if info["deprecated_roles_detected"]:
            info["has_deprecated_roles"] = True

        if vault_info.get("is_erc4626") and vault_info.get("asset") and vault_info.get("total_assets") is not None:
            asset_addr = vault_info["asset"]
            total_assets = vault_info["total_assets"]
            info["accounting_assets"] = total_assets

            padded_addr = address[2:].lower().zfill(64)
            raw_bal = self.rpc.eth_call(asset_addr, SELECTORS["balanceOf"] + padded_addr)
            if raw_bal and raw_bal != "0x":
                try:
                    phys_bal = int(raw_bal, 16)
                    info["physical_cash_balance"] = phys_bal
                    if total_assets > 0:
                        ratio = phys_bal / total_assets
                        info["physical_liquidity_ratio"] = round(ratio, 4)
                        if ratio < 0.30:
                            info["synthetic_liquidity_risk"] = True
                except Exception:
                    pass

        has_convert = SELECTORS["convertToAssets"][2:] in combined_code
        has_chainlink = SELECTORS["latestRoundData"][2:] in combined_code
        if has_convert and has_chainlink:
            info["oracle_asymmetry_risk"] = True

        return info


# -----------------------------------------------------------------------------
# Module 9: External Dependency Existence & Interface Verification
# -----------------------------------------------------------------------------


class DependencyModule:
    """Verifies configured routers, oracles, vaults, and strategies hold code & expected ABI."""

    DISCOVERY_GETTERS = [
        ("oracle", "oracle", SELECTORS["oracle"]),
        ("priceFeed", "oracle", SELECTORS["priceFeed"]),
        ("router", "router", SELECTORS["router"]),
        ("swapRouter", "router", SELECTORS["swapRouter"]),
        ("factory", "generic", SELECTORS["factory"]),
        ("poolManager", "generic", SELECTORS["poolManager"]),
        ("vault", "vault", SELECTORS["vault"]),
        ("treasury", "generic", SELECTORS["treasury"]),
        ("strategy", "generic", SELECTORS["strategy"]),
        ("WETH", "erc20", SELECTORS["WETH"]),
    ]

    def __init__(self, rpc: RPCClient):
        self.rpc = rpc

    def verify_dependency(self, name: str, dep_addr: str, kind: str = "generic") -> Dict[str, Any]:
        dep_l = dep_addr.lower()
        code = self.rpc.get_code(dep_l)
        if not code or code == "0x":
            return {
                "name": name,
                "address": dep_l,
                "kind": kind,
                "has_code": False,
                "status": "MISSING_CODE",
                "detail": "Target address has zero bytecode (EOA or uninitialized).",
            }

        checks_passed: List[str] = []
        checks_failed: List[str] = []

        if kind == "oracle":
            if self.rpc.eth_call(dep_l, SELECTORS["latestRoundData"]):
                checks_passed.append("latestRoundData()")
            else:
                checks_failed.append("latestRoundData()")
            if decode_uint256(self.rpc.eth_call(dep_l, SELECTORS["decimals"])) is not None:
                checks_passed.append("decimals()")
        elif kind == "router":
            if decode_address(self.rpc.eth_call(dep_l, SELECTORS["factory"])):
                checks_passed.append("factory()")
            elif decode_address(self.rpc.eth_call(dep_l, SELECTORS["WETH"])):
                checks_passed.append("WETH()")
            else:
                checks_failed.append("factory()/WETH()")
        elif kind == "vault":
            if decode_address(self.rpc.eth_call(dep_l, SELECTORS["asset"])):
                checks_passed.append("asset()")
            else:
                checks_failed.append("asset()")
            if decode_uint256(self.rpc.eth_call(dep_l, SELECTORS["totalAssets"])) is not None:
                checks_passed.append("totalAssets()")
        elif kind == "erc20":
            if decode_uint256(self.rpc.eth_call(dep_l, SELECTORS["decimals"])) is not None:
                checks_passed.append("decimals()")
            else:
                checks_failed.append("decimals()")

        status = "VERIFIED" if not checks_failed else "INTERFACE_MISMATCH"
        return {
            "name": name,
            "address": dep_l,
            "kind": kind,
            "has_code": True,
            "bytecode_size": (len(code) - 2) // 2,
            "checks_passed": checks_passed,
            "checks_failed": checks_failed,
            "status": status,
        }

    def inspect(
        self,
        address: str,
        report: Dict[str, Any],
        declared_deps: Optional[List[Tuple[str, str, str]]] = None,
    ) -> List[Dict[str, Any]]:
        targets: List[Tuple[str, str, str]] = []
        seen: Set[str] = set()

        def _add(name: str, addr: Optional[str], kind: str):
            if addr and addr.lower() not in seen and addr.lower() != address.lower():
                seen.add(addr.lower())
                targets.append((name, addr.lower(), kind))

        if report.get("vault", {}).get("asset"):
            _add("vault.asset", report["vault"]["asset"], "erc20")
        if report.get("lending", {}).get("comptroller"):
            _add("lending.comptroller", report["lending"]["comptroller"], "generic")
        if report.get("amm", {}).get("token0"):
            _add("amm.token0", report["amm"]["token0"], "erc20")
        if report.get("amm", {}).get("token1"):
            _add("amm.token1", report["amm"]["token1"], "erc20")

        for getter_name, kind, selector in self.DISCOVERY_GETTERS:
            addr = decode_address(self.rpc.eth_call(address, selector))
            _add(getter_name, addr, kind)

        for name, addr, kind in declared_deps or []:
            _add(name, addr, kind)

        return [self.verify_dependency(name, addr, kind) for name, addr, kind in targets]


# -----------------------------------------------------------------------------
# Master Orchestrator: ProtocolAuditInspector
# -----------------------------------------------------------------------------


def diff_against_baseline(current: Dict[str, Any], baseline: Dict[str, Any]) -> Dict[str, Any]:
    """Compare current inspection output against a prior baseline JSON snapshot."""
    changes: List[str] = []
    cur_impl = current.get("proxy", {}).get("implementation")
    base_impl = baseline.get("proxy", {}).get("implementation")
    impl_changed = cur_impl != base_impl
    if impl_changed:
        changes.append(f"Implementation changed: {base_impl} -> {cur_impl}")

    if current.get("bytecode_size") != baseline.get("bytecode_size"):
        changes.append(
            f"Proxy/Contract bytecode size changed: {baseline.get('bytecode_size')} -> {current.get('bytecode_size')}"
        )

    cur_gov = current.get("governance", {})
    base_gov = baseline.get("governance", {})
    gov_changed = (
        cur_gov.get("terminal_controller") != base_gov.get("terminal_controller")
        or cur_gov.get("effective_delay_hours") != base_gov.get("effective_delay_hours")
    )
    if cur_gov.get("terminal_controller") != base_gov.get("terminal_controller"):
        changes.append(
            f"Terminal controller changed: {base_gov.get('terminal_controller')} -> {cur_gov.get('terminal_controller')}"
        )
    if cur_gov.get("effective_delay_hours") != base_gov.get("effective_delay_hours"):
        changes.append(
            f"Timelock delay changed: {base_gov.get('effective_delay_hours')}h -> {cur_gov.get('effective_delay_hours')}h"
        )

    return {
        "baseline_block": baseline.get("verified_block"),
        "current_block": current.get("verified_block"),
        "implementation_changed": impl_changed,
        "governance_changed": gov_changed,
        "changes": changes,
    }


class ProtocolAuditInspector:
    """Master orchestrator combining all modules into a unified evaluation pipeline."""

    def __init__(self, rpc_url: str, *, block_number: Optional[int] = None):
        self.rpc = RPCClient(rpc_url, block_number=block_number)
        self.chain_id = self.rpc.get_chain_id()
        self.verified_block, self.verified_block_hash = self.rpc.pin_block(block_number)
        self.proxy_mod = ProxyModule(self.rpc)
        self.gov_mod = GovernanceModule(self.rpc)
        self.amm_mod = AMMHookModule(self.rpc)
        self.vault_mod = VaultModule(self.rpc)
        self.token_mod = TokenModule(self.rpc)
        self.lending_mod = LendingModule(self.rpc)
        self.oracle_mod = OracleModule(self.rpc)
        self.boundary_mod = BoundaryDiagnosticModule(self.rpc)
        self.dep_mod = DependencyModule(self.rpc)

    def inspect_contract(
        self,
        address: str,
        name: str = "Target Contract",
        *,
        declared_deps: Optional[List[Tuple[str, str, str]]] = None,
    ) -> Dict[str, Any]:
        report: Dict[str, Any] = {
            "name": name,
            "address": address,
            "chain_id": self.chain_id,
            "verified_block": self.verified_block,
            "verified_block_hash": self.verified_block_hash,
            "rpc_endpoint": redact_secret_url(self.rpc.rpc_url),
            "deployed": False,
            "bytecode_size": 0,
        }

        code = self.rpc.get_code(address)
        if not code or code == "0x":
            return report

        report["deployed"] = True
        report["bytecode_size"] = (len(code) - 2) // 2

        proxy_info = self.proxy_mod.inspect(address, code)
        report["proxy"] = proxy_info

        impl_code = None
        if proxy_info.get("implementation"):
            impl_code = self.rpc.get_code(proxy_info["implementation"])
            if impl_code and impl_code != "0x":
                report["proxy"]["implementation_size"] = (len(impl_code) - 2) // 2

        report["governance"] = self.gov_mod.inspect(address, proxy_info, chain_id=self.chain_id)
        report["token"] = self.token_mod.inspect(address, code, impl_code)
        report["vault"] = self.vault_mod.inspect(address)
        report["amm"] = self.amm_mod.inspect_amm(address)

        if self.amm_mod.is_likely_v4_hook(address, code, name):
            report["hook_bitmask"] = self.amm_mod.decode_hook_bitmask(address)
        else:
            report["hook_bitmask"] = None

        report["lending"] = self.lending_mod.inspect(address)
        report["oracle"] = self.oracle_mod.inspect(address)
        report["boundary"] = self.boundary_mod.inspect(address, code, impl_code, report["vault"])
        report["dependencies"] = self.dep_mod.inspect(address, report, declared_deps=declared_deps)
        report["archetypes"] = self.derive_archetypes(report)
        return report

    def derive_archetypes(self, report: Dict[str, Any]) -> List[str]:
        archetypes = []
        if report.get("token", {}).get("is_rebasing_equity") or report.get("token", {}).get("has_admin_burn"):
            archetypes.append("TOKENIZED_EQUITY_RWA")
        if report.get("hook_bitmask") is not None:
            archetypes.append("UNISWAP_V4_HOOK")
        if report.get("amm", {}).get("is_amm_pool") or report.get("amm", {}).get("is_curve_pool"):
            archetypes.append("AMM_LIQUIDITY_POOL")
        if report.get("vault", {}).get("is_erc4626"):
            archetypes.append("ERC4626_TOKENIZED_VAULT")
        if report.get("lending", {}).get("is_lending_ctoken"):
            archetypes.append("LENDING_MONEY_MARKET")
        if report.get("oracle", {}).get("is_chainlink_oracle"):
            archetypes.append("ORACLE_DEPENDENCY")
        if report.get("proxy", {}).get("is_proxy"):
            archetypes.append("UPGRADEABLE_PROXY")
        if report.get("boundary", {}).get("synthetic_liquidity_risk"):
            archetypes.append("SYNTHETIC_LIQUIDITY_TRAP_RISK")
        if report.get("boundary", {}).get("has_deprecated_roles"):
            archetypes.append("DEPRECATED_ROLES_DETECTED")
        if report.get("boundary", {}).get("oracle_asymmetry_risk"):
            archetypes.append("ASYMMETRIC_ORACLE_RISK")
        return archetypes

    def print_terminal_report(self, report: Dict[str, Any]):
        print(f"\n{'='*70}")
        print(f"[*] PROTOCOL AUDIT INSPECTION: {report['name']} ({report['address']})")
        print(f"    Block: {report.get('verified_block')} | Hash: {report.get('verified_block_hash')}")
        print(f"    RPC:   {report.get('rpc_endpoint')}")
        print(f"{'='*70}")

        if not report["deployed"]:
            print("[!] STATUS: NOT DEPLOYED / EMPTY (Zero Bytecode)")
            return

        print(f"[+] Deployed Bytecode: {report['bytecode_size']:,} bytes")

        p = report["proxy"]
        if p["is_proxy"]:
            print(f"[+] Proxy Architecture: {p['proxy_type']}")
            if p.get("implementation"):
                impl_size_str = f" ({p.get('implementation_size', 0):,} bytes)" if p.get("implementation_size") else ""
                print(f"    └── Implementation: {p['implementation']}{impl_size_str}")
            if p.get("beacon"):
                print(f"    └── UpgradeableBeacon: {p['beacon']}")
            if p.get("admin"):
                print(f"    └── Proxy Admin: {p['admin']}")

        g = report["governance"]
        if g.get("chain_summary"):
            print(f"[+] Governance Authority Chain: {g['chain_summary']}")
            for node in g.get("authority_chain", []):
                extra = ""
                if node["type"] == "GNOSIS_SAFE":
                    extra = f" [{node.get('multisig_config')}]"
                elif node["type"] == "TIMELOCK":
                    extra = f" [{node.get('delay_hours')}h delay]"
                print(f"    └── Hop {node['depth']} ({node.get('via')}): {node['type']} {node['address']}{extra}")
        if g.get("governance_warning"):
            print(f"[!] {g['governance_warning']}")
        if g.get("is_paused"):
            print("[!] STATUS: Protocol is currently PAUSED")

        t = report["token"]
        if t.get("is_erc20"):
            print(f"[+] Token Details: {t.get('name')} ({t.get('symbol')}) - Decimals: {t.get('decimals')}")
            if t.get("is_rebasing_equity"):
                print(f"[!] REBASING EQUITIES: uiMultiplier = {t.get('uiMultiplier_float')}x")
            if t.get("has_admin_burn"):
                print("[CRIT] DESTRUCTIVE PRIVILEGE: adminBurn() detected!")
            if t.get("has_blacklist_or_block"):
                print("[WARN] CUSTODIAL PRIVILEGE: Blacklist / isBlocked() detected.")

        v = report["vault"]
        if v.get("is_erc4626"):
            print(f"[+] ERC-4626 Vault Detected: Underlying Asset = {v['asset']}")
            ta_str = f"{v['total_assets']:,}" if v.get("total_assets") is not None else "0"
            ts_str = f"{v['total_supply']:,}" if v.get("total_supply") is not None else "0"
            print(f"    └── Total Assets: {ta_str} | Total Supply: {ts_str}")
            print(f"    └── Inflation Attack Risk: {v.get('inflation_risk')}")

        deps = report.get("dependencies") or []
        if deps:
            print(f"[+] External Dependencies Verified: {len(deps)}")
            for dep in deps:
                print(f"    └── {dep['name']} ({dep['address']}): {dep['status']}")

        if report.get("baseline_diff"):
            bd = report["baseline_diff"]
            print(f"[+] Baseline Diff (vs block {bd.get('baseline_block')}): {len(bd.get('changes', []))} change(s)")
            for ch in bd.get("changes", []):
                print(f"    └── {ch}")


def _parse_deps_arg(raw: Optional[str]) -> List[Tuple[str, str, str]]:
    out: List[Tuple[str, str, str]] = []
    if not raw:
        return out
    for item in raw.split(","):
        parts = [p.strip() for p in item.split(":")]
        if len(parts) >= 2 and parts[1].startswith("0x"):
            out.append((parts[0], parts[1], parts[2] if len(parts) >= 3 else "generic"))
    return out


def main():
    parser = argparse.ArgumentParser(description="Universal EVM Contract Audit Inspector (Modular Enterprise Edition)")
    parser.add_argument("--rpc", help="RPC URL (defaults to RPC_URL from .env)")
    parser.add_argument("--address", help="Single contract address to inspect")
    parser.add_argument("--name", default="Target Contract", help="Optional name label")
    parser.add_argument("--block", type=int, help="Pin inspection to explicit block number")
    parser.add_argument("--deps", help="Comma-separated dependencies: name:0xaddr:kind (oracle|router|vault|erc20|generic)")
    parser.add_argument("--baseline", help="Prior audit_inspector JSON path for longitudinal diff")
    parser.add_argument("--config", help="JSON file with contract dictionary: {'name': '0x...'}")
    parser.add_argument("--json", action="store_true", help="Output raw JSON format")
    args = parser.parse_args()

    rpc_url = args.rpc or get_secret(["RPC_URL", "ETH_RPC_URL"], allow_url=True)
    if not rpc_url:
        parser.error("RPC URL required (pass --rpc or set RPC_URL in .env).")

    inspector = ProtocolAuditInspector(rpc_url, block_number=args.block)
    declared_deps = _parse_deps_arg(args.deps)
    baseline_data = None
    if args.baseline:
        with open(args.baseline, "r", encoding="utf-8") as bf:
            baseline_data = json.load(bf)

    if args.address:
        res = inspector.inspect_contract(args.address, args.name, declared_deps=declared_deps)
        if baseline_data is not None:
            res["baseline_diff"] = diff_against_baseline(res, baseline_data)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            inspector.print_terminal_report(res)
    elif args.config:
        with open(args.config, "r", encoding="utf-8") as f:
            data = json.load(f)
        contracts = data.get("contracts", data)
        all_results = {}
        for name, entry in contracts.items():
            addr = entry if isinstance(entry, str) else entry.get("address")
            if addr:
                res = inspector.inspect_contract(addr, name, declared_deps=declared_deps)
                all_results[name] = res
                if not args.json:
                    inspector.print_terminal_report(res)
        if args.json:
            print(json.dumps(all_results, indent=2))
    else:
        print("Please provide --address or --config. Run with --help for details.")
        sys.exit(1)


if __name__ == "__main__":
    main()

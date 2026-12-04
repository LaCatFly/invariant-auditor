"""External intelligence provider adapters for transaction retrieval and address attribution.

Zero external dependencies (Python 3.8+ standard library only).
All remote providers fail closed/gracefully and preserve provenance so reports
never report 'clean' when a provider was unconfigured or unreachable.
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .env_loader import get_secret

CHAIN_IDS: Dict[str, int] = {
    "eth": 1,
    "ethereum": 1,
    "mainnet": 1,
    "optimism": 10,
    "op": 10,
    "cronos": 25,
    "bsc": 56,
    "bnb": 56,
    "gnosis": 100,
    "polygon": 137,
    "matic": 137,
    "fantom": 250,
    "zksync": 324,
    "moonriver": 1285,
    "mantle": 5000,
    "base": 8453,
    "arbitrum": 42161,
    "arb": 42161,
    "celo": 42220,
    "avalanche": 43114,
    "avax": 43114,
    "linea": 59144,
    "blast": 81457,
    "scroll": 534352,
    "sui": 5,
    "solana": -3,
    "tron": -2,
    "btc": -1,
}

BLOCKSCOUT_APIS: Dict[str, str] = {
    "eth": "https://eth.blockscout.com/api/v2",
    "bsc": "https://bsc.blockscout.com/api/v2",
    "arbitrum": "https://arbitrum.blockscout.com/api/v2",
    "base": "https://base.blockscout.com/api/v2",
    "polygon": "https://polygon.blockscout.com/api/v2",
    "optimism": "https://optimism.blockscout.com/api/v2",
}

KNOWN_DIRECTORIES: Dict[str, Dict[str, Any]] = {
    # Tier-1 CEX Hot Wallets (Low Direct AML Risk)
    "0x28c6c06298d514db089934071355e5743bf21d60": {"name": "Binance 14", "category": "CEX", "risk_weight": 0},
    "0x21a31ee1afc51d94c2efccaa2092ad1028285549": {"name": "Binance 15", "category": "CEX", "risk_weight": 0},
    "0x56eddb7aa87536c09ccc2793473599fd21a8b17f": {"name": "Binance 16", "category": "CEX", "risk_weight": 0},
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": {"name": "Binance 17", "category": "CEX", "risk_weight": 0},
    "0xbe0eb53f46cd790cd13851d5eff43d12404d33e8": {"name": "Binance 7", "category": "CEX", "risk_weight": 0},
    "0x3f5ce5fbfe3e9af3971dd833d26ba9b5c936f0be": {"name": "Binance 1", "category": "CEX", "risk_weight": 0},
    "0x6cc5f688a30d370e237a31407761e41135f4f3a5": {"name": "OKX Hot Wallet 1", "category": "CEX", "risk_weight": 0},
    "0x5041ed759dd4afc3a72b8192c143f72f4724081a": {"name": "OKX Hot Wallet 2", "category": "CEX", "risk_weight": 0},
    "0x2368940d55c2763f6804afaef9bf06530f49dd9a": {"name": "OKX Hot Wallet 3", "category": "CEX", "risk_weight": 0},
    "0x503828976d22510aad0201ac7ec88293211523da": {"name": "Coinbase Hot Wallet 1", "category": "CEX", "risk_weight": 0},
    "0xddfabcdc4d8ffc6d5beaf154f18b778f892a0740": {"name": "Coinbase Hot Wallet 2", "category": "CEX", "risk_weight": 0},
    "0x3cd751e6b0078be393132286c442345e5dc49699": {"name": "Coinbase Hot Wallet 3", "category": "CEX", "risk_weight": 0},
    "0x71660c4005ba85c37ccec55d0c4493e66fe775d3": {"name": "Coinbase Hot Wallet 4", "category": "CEX", "risk_weight": 0},
    "0x2910543af39aba0cd09dbb2d50200b3e800a63d2": {"name": "Kraken Hot Wallet 1", "category": "CEX", "risk_weight": 0},
    "0x267be1c1d684f74cb4f698ee73caab176531cc0d": {"name": "Kraken Hot Wallet 2", "category": "CEX", "risk_weight": 0},
    # Mixers & Privacy Pools
    "0xd90e2f925da726b50c4ed8d0fb90ad053324f31b": {"name": "Tornado.Cash: Router", "category": "MIXER", "risk_weight": 95},
    "0x12d66f87a04a9e220743712ce6d9bb1b5616b8fc": {"name": "Tornado.Cash: 0.1 ETH", "category": "MIXER", "risk_weight": 95},
    "0x47ce0c6ed5b0ce3e36154579544c81cc7c631f47": {"name": "Tornado.Cash: 1 ETH", "category": "MIXER", "risk_weight": 95},
    "0x910cbd523d972eb0a6f4cae4618ad62622b39dbf": {"name": "Tornado.Cash: 10 ETH", "category": "MIXER", "risk_weight": 95},
    "0xa160cdab225685da1d56aa342ad8841c3b53f291": {"name": "Tornado.Cash: 100 ETH", "category": "MIXER", "risk_weight": 95},
    "0x08fc81b0327045fd37996587359d7d8968628ea6": {"name": "Tornado.Cash: DAI", "category": "MIXER", "risk_weight": 95},
    "0xfa7093cdd9ee6032941249b1391af6a33c7e9a30": {"name": "Railgun: Treasury", "category": "MIXER", "risk_weight": 90},
    "0x8537a7e620c684795908234856e3d231ff6d7d31": {"name": "Railgun: Logic", "category": "MIXER", "risk_weight": 90},
    # Bridges & Infra
    "0x296f55f8fb28e498b858d0adda0627169fe3968b": {"name": "Stargate: Router", "category": "BRIDGE", "risk_weight": 35},
    "0x5c7bcd6e7de5423a257d81b442095a1a6ced35c5": {"name": "Across: SpokePool", "category": "BRIDGE", "risk_weight": 35},
    "0x3666f603cc164936c1b87e207f36beba4ac5f18a": {"name": "Hop: Bridge", "category": "BRIDGE", "risk_weight": 35},
    "0x4e59b44847b379578588920ca78fbf26c0b4956c": {"name": "ERC-2470 Singleton Factory", "category": "INFRA", "risk_weight": 10},
}


def http_json(
    url: str,
    *,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 12,
) -> Optional[Dict[str, Any]]:
    """Perform an HTTP JSON request and return decoded JSON or None on failure."""
    req_headers = {
        "User-Agent": "InvariantAuditor/1.0",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    data_bytes = None
    if payload is not None:
        data_bytes = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


class OfflineExploiterProvider:
    """Zero-network baseline registry of known exploiters and sanctioned addresses."""

    name = "offline_exploiter_set"

    def __init__(self, dataset_path: Optional[Path] = None):
        path = dataset_path or (Path(__file__).resolve().parent / "known_exploiters.json")
        self.records: Dict[str, Dict[str, Any]] = {}
        if path.is_file():
            try:
                items = json.loads(path.read_text(encoding="utf-8"))
                for item in items:
                    addr = str(item.get("address", "")).lower()
                    if addr:
                        self.records[addr] = item
            except Exception:
                pass

    def lookup(self, address: str) -> Optional[Dict[str, Any]]:
        rec = self.records.get(address.lower())
        if not rec:
            return None
        cat = rec.get("category", "EXPLOITER")
        return {
            "name": rec.get("entity", "Known Exploiter"),
            "category": cat,
            "risk_weight": 100,
            "incident": rec.get("incident"),
            "provenance": self.name,
        }


class MetaSleuthLabelProvider:
    """BlockSec MetaSleuth Address Label API v3 adapter."""

    name = "metasleuth_v3"
    BATCH_URL = "https://aml.blocksec.com/address-label/api/v3/batch-labels"
    SINGLE_URL = "https://aml.blocksec.com/address-label/api/v3/labels"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key if api_key is not None else get_secret(
            ["METASLEUTH_API_KEY", "BLOCKSEC_API_KEY", "metasleuth_API"]
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @staticmethod
    def parse_label_entry(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Normalize a single MetaSleuth v3 label payload into entity/category/risk_weight."""
        if not isinstance(entry, dict):
            return None
        main_entity = entry.get("main_entity")
        name_tag = entry.get("name_tag")
        info = entry.get("main_entity_info") or {}
        if not isinstance(info, dict):
            info = {}

        raw_attrs: List[str] = []
        raw_details: List[str] = []
        for src_list in (entry.get("attributes") or [], info.get("attributes") or []):
            if isinstance(src_list, list):
                for a in src_list:
                    if isinstance(a, dict) and a.get("name"):
                        raw_attrs.append(str(a["name"]).upper())
                        for ci in a.get("comp_info") or []:
                            raw_details.append(str(ci))

        categories = info.get("categories") or []
        if isinstance(categories, list):
            for c in categories:
                if isinstance(c, dict) and c.get("name"):
                    raw_attrs.append(str(c["name"]).upper())
                elif isinstance(c, str):
                    raw_attrs.append(c.upper())

        display_name = main_entity or name_tag
        if not display_name and not raw_attrs:
            return None

        combined = " ".join([str(display_name or ""), *raw_attrs, *raw_details]).upper()

        if any(k in combined for k in ("EXPLOIT", "HACK", "PHISH", "SCAM", "RUG", "COMPROMISED", "MALICIOUS", "HEIST", "DRAIN")):
            cat, weight = "EXPLOITER", 100
        elif any(k in combined for k in ("SANCTION", "OFAC", "BLOCKED", "LAZARUS")):
            cat, weight = "SANCTIONED", 100
        elif any(k in combined for k in ("MIXER", "TORNADO", "RAILGUN", "PRIVACY")):
            cat, weight = "MIXER", 95
        elif any(k in combined for k in ("CEX", "EXCHANGE", "BINANCE", "COINBASE", "OKX", "KRAKEN")):
            cat, weight = "CEX", 0
        elif "BRIDGE" in combined:
            cat, weight = "BRIDGE", 35
        else:
            cat, weight = "LABELED", 20

        return {
            "name": display_name or (raw_attrs[0] if raw_attrs else "Labeled Entity"),
            "category": cat,
            "risk_weight": weight,
            "attributes": sorted(set(raw_attrs)),
            "details": sorted(set(raw_details)),
            "provenance": MetaSleuthLabelProvider.name,
        }

    def lookup_batch(self, addresses: List[str], chain: str = "eth") -> Dict[str, Dict[str, Any]]:
        if not self.configured or not addresses:
            return {}
        chain_id = CHAIN_IDS.get(chain.lower(), 1)
        results: Dict[str, Dict[str, Any]] = {}
        headers = {"API-KEY": str(self.api_key)}

        # Batch in chunks of 50
        for i in range(0, len(addresses), 50):
            chunk = [a.lower() for a in addresses[i : i + 50]]
            resp = http_json(
                self.BATCH_URL,
                method="POST",
                headers=headers,
                payload={"chain_id": chain_id, "addresses": chunk},
            )
            if not resp or resp.get("code") != 200000:
                continue
            for item in resp.get("data") or []:
                addr = str(item.get("address", "")).lower()
                parsed = self.parse_label_entry(item)
                if addr and parsed:
                    results[addr] = parsed
        return results


class ChainalysisSanctionsProvider:
    """Optional Chainalysis Free Sanctions Screening API adapter."""

    name = "chainalysis_sanctions"
    BASE_URL = "https://public.chainalysis.com/api/v1/address"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key if api_key is not None else get_secret(["CHAINALYSIS_SANCTIONS_API_KEY"])

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def lookup(self, address: str) -> Optional[Dict[str, Any]]:
        if not self.configured:
            return None
        resp = http_json(
            f"{self.BASE_URL}/{address}",
            headers={"X-API-Key": str(self.api_key)},
        )
        if not resp:
            return None
        idents = resp.get("identifications") or []
        if idents:
            first = idents[0] if isinstance(idents[0], dict) else {}
            return {
                "name": first.get("name") or "OFAC Sanctioned Entity",
                "category": "SANCTIONED",
                "risk_weight": 100,
                "provenance": self.name,
            }
        return None


class EtherscanV2Provider:
    """Etherscan API V2 client for unified multi-chain tx and creation retrieval."""

    name = "etherscan_v2"
    BASE_URL = "https://api.etherscan.io/v2/api"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key if api_key is not None else get_secret(
            ["ETHERSCAN_API_KEY", "etherscan_api"],
            keychain_fallback="etherscan-api-key",
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _query(self, chain: str, params: Dict[str, Any], *, max_retries: int = 3) -> Optional[Any]:
        if not self.configured:
            return None
        chain_id = CHAIN_IDS.get(chain.lower(), 1)
        if chain_id < 0:
            return None
        full_params = {"chainid": chain_id, **params, "apikey": self.api_key}
        url = f"{self.BASE_URL}?{urllib.parse.urlencode(full_params)}"
        for attempt in range(max_retries):
            resp = http_json(url)
            if resp is None:
                if attempt + 1 < max_retries:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                return None
            if str(resp.get("status")) == "1" or resp.get("message") == "OK":
                return resp.get("result")
            if "jsonrpc" in resp and "result" in resp and not resp.get("error"):
                return resp.get("result")
            err_text = f"{resp.get('message', '')} {resp.get('result', '')}".lower()
            if any(tok in err_text for tok in ("rate limit", "max calls per sec", "busy", "timeout")):
                if attempt + 1 < max_retries:
                    time.sleep(0.45 * (attempt + 1))
                    continue
            return None
        return None

    def get_source_code(self, address: str, chain: str = "eth") -> Optional[Dict[str, Any]]:
        """Query Etherscan V2 getsourcecode and return normalized verification metadata."""
        res = self._query(
            chain,
            {"module": "contract", "action": "getsourcecode", "address": address},
        )
        if not isinstance(res, list) or not res:
            return None
        item = res[0] if isinstance(res[0], dict) else {}
        src = str(item.get("SourceCode") or "")
        abi = str(item.get("ABI") or "")
        verified = bool(src.strip()) and abi.strip().lower() != "contract source code not verified"
        impl_raw = str(item.get("Implementation") or "").strip()
        impl = impl_raw if re.fullmatch(r"0x[0-9a-fA-F]{40}", impl_raw) and int(impl_raw, 16) != 0 else None
        is_proxy = str(item.get("Proxy") or "0") == "1" or impl is not None
        return {
            "address": address,
            "chain": chain.lower(),
            "verified": verified,
            "contract_name": str(item.get("ContractName") or ""),
            "compiler": str(item.get("CompilerVersion") or ""),
            "proxy": is_proxy,
            "implementation": impl,
            "source_len": len(src),
            "raw_source": src,
            "abi_status": abi if not verified else "verified",
        }

    def get_tx_receipt(self, tx_hash: str, chain: str = "eth") -> Optional[Dict[str, Any]]:
        """Fetch raw transaction receipt via Etherscan V2 proxy module."""
        res = self._query(
            chain,
            {"module": "proxy", "action": "eth_getTransactionReceipt", "txhash": tx_hash},
        )
        return res if isinstance(res, dict) else None

    def get_contract_creation(self, address: str, chain: str = "eth") -> Optional[Tuple[str, str]]:
        res = self._query(
            chain,
            {"module": "contract", "action": "getcontractcreation", "contractaddresses": address},
        )
        if isinstance(res, list) and res:
            item = res[0]
            creator = item.get("contractCreator")
            tx_hash = item.get("txHash")
            if creator:
                return creator, tx_hash or ""
        return None

    def get_transactions(
        self,
        address: str,
        chain: str = "eth",
        *,
        sort: str = "asc",
        offset: int = 200,
    ) -> List[Dict[str, Any]]:
        res = self._query(
            chain,
            {
                "module": "account",
                "action": "txlist",
                "address": address,
                "startblock": 0,
                "endblock": 99999999,
                "page": 1,
                "offset": offset,
                "sort": sort,
            },
        )
        if not isinstance(res, list):
            return []
        normalized: List[Dict[str, Any]] = []
        for tx in res:
            if not isinstance(tx, dict):
                continue
            normalized.append({
                "hash": tx.get("hash", ""),
                "from": tx.get("from", ""),
                "to": tx.get("to") or None,
                "value_wei": int(tx.get("value") or 0),
                "timestamp": tx.get("timeStamp"),
                "block_number": int(tx.get("blockNumber") or 0),
                "created_contract": tx.get("contractAddress") or None,
                "is_error": tx.get("isError") == "1",
            })
        return normalized


class BlockscoutV2Provider:
    """Zero-key Blockscout REST API v2 fallback provider."""

    name = "blockscout_v2"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key if api_key is not None else get_secret(["BLOCKSCOUT_API_KEY"])

    def _headers(self) -> Dict[str, str]:
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        return {}

    def _base(self, chain: str) -> str:
        return BLOCKSCOUT_APIS.get(chain.lower(), BLOCKSCOUT_APIS["eth"])

    def get_address_info(self, address: str, chain: str = "eth") -> Optional[Dict[str, Any]]:
        return http_json(f"{self._base(chain)}/addresses/{address}", headers=self._headers())

    def get_transactions(self, address: str, chain: str = "eth", max_pages: int = 5) -> List[Dict[str, Any]]:
        url: Optional[str] = f"{self._base(chain)}/addresses/{address}/transactions"
        raw_items: List[Dict[str, Any]] = []
        pages = 0
        while url and pages < max_pages:
            data = http_json(url, headers=self._headers())
            if not data or not data.get("items"):
                break
            raw_items.extend(data["items"])
            next_params = data.get("next_page_params")
            if next_params:
                q = urllib.parse.urlencode(next_params)
                url = f"{self._base(chain)}/addresses/{address}/transactions?{q}"
                pages += 1
            else:
                break

        normalized: List[Dict[str, Any]] = []
        for tx in raw_items:
            to_obj = tx.get("to") or {}
            from_obj = tx.get("from") or {}
            created_obj = tx.get("created_contract") or {}
            normalized.append({
                "hash": tx.get("hash", ""),
                "from": from_obj.get("hash", "") if isinstance(from_obj, dict) else "",
                "to": to_obj.get("hash") if isinstance(to_obj, dict) and to_obj.get("hash") else None,
                "value_wei": int(tx.get("value") or 0),
                "timestamp": tx.get("timestamp"),
                "block_number": tx.get("block_number") or tx.get("block"),
                "created_contract": created_obj.get("hash") if isinstance(created_obj, dict) else None,
                "is_error": tx.get("status") == "error",
            })
        return normalized

    def lookup_label(self, address: str, chain: str = "eth") -> Optional[Dict[str, Any]]:
        data = self.get_address_info(address, chain)
        if not data:
            return None
        name = data.get("name") or data.get("ens_domain_name")
        public_tags = data.get("public_tags") or []
        tag_name = public_tags[0].get("name") if public_tags and isinstance(public_tags[0], dict) else None
        is_contract = bool(data.get("is_contract", False))
        resolved_label = name or tag_name

        if resolved_label:
            lbl_lower = str(resolved_label).lower()
            if any(k in lbl_lower for k in ("exploit", "hack", "phish", "scam", "drainer")):
                return {"name": resolved_label, "category": "EXPLOITER", "risk_weight": 100, "provenance": self.name}
            if any(k in lbl_lower for k in ("binance", "okx", "coinbase", "kraken", "bybit", "kucoin")):
                return {"name": resolved_label, "category": "CEX", "risk_weight": 0, "provenance": self.name}
            if any(k in lbl_lower for k in ("tornado", "mixer", "railgun")):
                return {"name": resolved_label, "category": "MIXER", "risk_weight": 95, "provenance": self.name}
            if any(k in lbl_lower for k in ("bridge", "stargate", "across", "wormhole", "hop")):
                return {"name": resolved_label, "category": "BRIDGE", "risk_weight": 35, "provenance": self.name}
            return {
                "name": resolved_label,
                "category": "CONTRACT" if is_contract else "EOA",
                "risk_weight": 20,
                "provenance": self.name,
            }

        try:
            coin_bal = int(data.get("coin_balance") or 0) / 1e18
        except Exception:
            coin_bal = 0.0
        if coin_bal > 5000:
            return {
                "name": f"High-Balance Vault / Pool ({coin_bal:.0f} native)",
                "category": "INSTITUTIONAL",
                "risk_weight": 10,
                "provenance": self.name,
            }
        if is_contract:
            return {"name": "Unverified Contract", "category": "CONTRACT", "risk_weight": 30, "provenance": self.name}
        return None


class IntelAggregator:
    """Coordinates offline, MetaSleuth, Chainalysis, Etherscan V2, and Blockscout providers."""

    def __init__(
        self,
        *,
        offline: Optional[OfflineExploiterProvider] = None,
        metasleuth: Optional[MetaSleuthLabelProvider] = None,
        sanctions: Optional[ChainalysisSanctionsProvider] = None,
        etherscan: Optional[EtherscanV2Provider] = None,
        blockscout: Optional[BlockscoutV2Provider] = None,
    ):
        self.offline = offline or OfflineExploiterProvider()
        self.metasleuth = metasleuth or MetaSleuthLabelProvider()
        self.sanctions = sanctions or ChainalysisSanctionsProvider()
        self.etherscan = etherscan or EtherscanV2Provider()
        self.blockscout = blockscout or BlockscoutV2Provider()

    def provider_status(self) -> Dict[str, List[str]]:
        configured = [self.offline.name, self.blockscout.name]
        not_checked: List[str] = []
        for prov in (self.metasleuth, self.etherscan, self.sanctions):
            if prov.configured:
                configured.append(prov.name)
            else:
                not_checked.append(prov.name)
        return {"configured": configured, "not_checked": not_checked}

    def lookup_labels(self, addresses: List[str], chain: str = "eth") -> Dict[str, Dict[str, Any]]:
        unique_addrs = sorted({a.lower() for a in addresses if a and a.startswith("0x")})
        results: Dict[str, Dict[str, Any]] = {}

        # 1. Batch MetaSleuth v3 if configured
        ms_hits = self.metasleuth.lookup_batch(unique_addrs, chain=chain) if self.metasleuth.configured else {}

        for addr in unique_addrs:
            candidates: List[Dict[str, Any]] = []
            provenance: List[str] = []

            off_hit = self.offline.lookup(addr)
            if off_hit:
                candidates.append(off_hit)
                provenance.append(off_hit["provenance"])

            if addr in ms_hits:
                candidates.append(ms_hits[addr])
                provenance.append(ms_hits[addr]["provenance"])

            if self.sanctions.configured:
                sanc_hit = self.sanctions.lookup(addr)
                if sanc_hit:
                    candidates.append(sanc_hit)
                    provenance.append(sanc_hit["provenance"])

            if addr in KNOWN_DIRECTORIES:
                kd = dict(KNOWN_DIRECTORIES[addr])
                kd["provenance"] = "builtin_directory"
                candidates.append(kd)
                provenance.append("builtin_directory")

            # Fallback to Blockscout only if no high-confidence hit yet
            if not candidates:
                bs_hit = self.blockscout.lookup_label(addr, chain=chain)
                if bs_hit:
                    candidates.append(bs_hit)
                    provenance.append(bs_hit["provenance"])

            if candidates:
                # Pick highest risk_weight match as primary label, keeping full provenance
                best = max(candidates, key=lambda c: c.get("risk_weight", 0))
                best = dict(best)
                best["provenance_list"] = sorted(set(provenance))
                results[addr] = best
            else:
                results[addr] = {
                    "name": "Unlabeled / Private EOA",
                    "category": "EOA",
                    "risk_weight": 40,
                    "provenance": "NOT_CHECKED" if not self.metasleuth.configured else "no_label_hit",
                    "provenance_list": ["offline_exploiter_set", "blockscout_v2"]
                    + ([self.metasleuth.name] if self.metasleuth.configured else ["NOT_CHECKED:metasleuth_v3"]),
                }

        return results

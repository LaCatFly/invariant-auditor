#!/usr/bin/env python3
"""
Unit & Schema Validation Tests for Invariant Auditor Phase 2 Benchmark Corpus.
All unit tests run offline with mocks/fixtures; corpus integrity check validates
committed benchmarks/corpus.json against schemas/benchmark-corpus.schema.json.
"""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "benchmarks"))

import build_corpus  # noqa: E402
from intel import providers  # noqa: E402


def validate_corpus_against_schema(corpus: dict, schema: dict) -> list[str]:
    """Lightweight pure-Python Draft-07 structure & invariant validator (zero pip deps)."""
    errors: list[str] = []
    for key in schema.get("required", []):
        if key not in corpus:
            errors.append(f"Missing required top-level key: {key}")

    funnel = corpus.get("funnel") or {}
    funnel_req = schema["properties"]["funnel"]["required"]
    for key in funnel_req:
        if key not in funnel:
            errors.append(f"Missing funnel key: {key}")

    # Funnel mathematical conservation check
    total_dhl = funnel.get("defihacklabs_2024_plus_total", -1)
    verified = funnel.get("verified_source_confirmed", -1)
    excluded_sum = sum((funnel.get("excluded_by_reason") or {}).values())
    if total_dhl >= 0 and verified + excluded_sum != total_dhl:
        errors.append(
            f"Funnel conservation mismatch: verified ({verified}) + excluded ({excluded_sum}) != total ({total_dhl})"
        )

    unit_schema = schema["properties"]["units"]["items"]
    unit_req = unit_schema["required"]
    valid_cats = set(unit_schema["properties"]["category"]["enum"])
    valid_tiers = set(unit_schema["properties"]["tier"]["enum"])
    valid_years = set(unit_schema["properties"]["year_stratum"]["enum"])
    valid_labels = set(unit_schema["properties"]["ground_truth"]["properties"]["label_status"]["enum"])

    units = corpus.get("units") or []
    seen_ids: set[str] = set()
    by_id: dict[str, dict] = {}
    for u in units:
        uid = u.get("unit_id", "")
        if not uid or uid in seen_ids:
            errors.append(f"Duplicate or empty unit_id: {uid!r}")
        seen_ids.add(uid)
        by_id[uid] = u
        for rk in unit_req:
            if rk not in u:
                errors.append(f"Unit {uid} missing key: {rk}")
        if u.get("category") not in valid_cats:
            errors.append(f"Unit {uid} invalid category: {u.get('category')}")
        if u.get("tier") not in valid_tiers:
            errors.append(f"Unit {uid} invalid tier: {u.get('tier')}")
        if u.get("year_stratum") not in valid_years:
            errors.append(f"Unit {uid} invalid year_stratum: {u.get('year_stratum')}")
        gt = u.get("ground_truth") or {}
        if gt.get("label_status") not in valid_labels:
            errors.append(f"Unit {uid} invalid label_status: {gt.get('label_status')}")
        if u.get("tier") == "tier3" and u.get("seen_by_authors") is not True:
            errors.append(f"Tier 3 unit {uid} must have seen_by_authors=true")

    # Validate NEG-TWIN pairing integrity
    for u in units:
        if u.get("category") == "NEG-TWIN":
            paired = (u.get("ground_truth") or {}).get("paired_unit_id")
            if not paired or paired not in by_id or by_id[paired].get("category") != "POS-AUDIT":
                errors.append(f"NEG-TWIN {u.get('unit_id')} has invalid paired_unit_id: {paired!r}")

    return errors


class TestEtherscanSourceProvider(unittest.TestCase):
    def test_verified_unverified_and_proxy_parsing(self):
        p = providers.EtherscanV2Provider(api_key="DUMMYKEY123456")

        # 1. Verified non-proxy
        with mock.patch.object(
            providers,
            "http_json",
            return_value={
                "status": "1",
                "message": "OK",
                "result": [
                    {
                        "SourceCode": "pragma solidity ^0.8.20; contract Foo {}",
                        "ABI": "[{}]",
                        "ContractName": "Foo",
                        "CompilerVersion": "v0.8.20+commit.a1b79de6",
                        "Proxy": "0",
                        "Implementation": "",
                    }
                ],
            },
        ):
            res = p.get_source_code("0x1111111111111111111111111111111111111111", chain="base")
            self.assertIsNotNone(res)
            self.assertTrue(res["verified"])
            self.assertFalse(res["proxy"])
            self.assertIsNone(res["implementation"])
            self.assertEqual(res["contract_name"], "Foo")

        # 2. Unverified contract where Etherscan still returns status="1"
        with mock.patch.object(
            providers,
            "http_json",
            return_value={
                "status": "1",
                "message": "OK",
                "result": [
                    {
                        "SourceCode": "",
                        "ABI": "Contract source code not verified",
                        "ContractName": "",
                        "CompilerVersion": "",
                        "Proxy": "0",
                        "Implementation": "",
                    }
                ],
            },
        ):
            res = p.get_source_code("0x2222222222222222222222222222222222222222", chain="bsc")
            self.assertIsNotNone(res)
            self.assertFalse(res["verified"])

        # 3. Verified proxy with implementation
        impl = "0x3333333333333333333333333333333333333333"
        with mock.patch.object(
            providers,
            "http_json",
            return_value={
                "status": "1",
                "message": "OK",
                "result": [
                    {
                        "SourceCode": "contract Proxy {}",
                        "ABI": "[{}]",
                        "ContractName": "Proxy",
                        "CompilerVersion": "v0.8.20",
                        "Proxy": "1",
                        "Implementation": impl,
                    }
                ],
            },
        ):
            res = p.get_source_code("0x4444444444444444444444444444444444444444", chain="eth")
            self.assertTrue(res["verified"])
            self.assertTrue(res["proxy"])
            self.assertEqual(res["implementation"], impl)

    def test_tx_receipt_jsonrpc(self):
        p = providers.EtherscanV2Provider(api_key="DUMMYKEY123456")
        with mock.patch.object(
            providers,
            "http_json",
            return_value={"jsonrpc": "2.0", "id": 1, "result": {"blockNumber": "0x12345"}},
        ):
            rec = p.get_tx_receipt("0x" + "ab" * 32, chain="eth")
            self.assertEqual(rec["blockNumber"], "0x12345")


class TestBuildCorpusParsers(unittest.TestCase):
    def test_parse_poc_file_block_arithmetic_and_victim_filtering(self):
        sample = """// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.23;
// Attacker : https://etherscan.io/address/0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
// Attack Contract : 0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
// Vuln Contract : 0xcccccccccccccccccccccccccccccccccccccccc
// Attack Tx : https://app.blocksec.com/explorer/tx/bsc/0x1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef
contract TestExp is Test {
    uint256 internal constant ATTACK_BLOCK = 74_937_080;
    uint256 internal constant FORK_BLOCK = ATTACK_BLOCK - 1;
    IERC20 constant USDC = IERC20(0x55d398326f99059fF775485246999027B3197955);
    address constant VICTIM = 0xcccccccccccccccccccccccccccccccccccccccc;
    CheatCodes cheats = CheatCodes(0x7109709ECfa91a80626fF3989D68f67F5b1DD12D);
    function setUp() public {
        vm.createSelectFork("bsc", FORK_BLOCK);
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "2026-01" / "FooProtocol_exp.sol"
            p.parent.mkdir(parents=True)
            p.write_text(sample, encoding="utf-8")
            parsed = build_corpus.parse_poc_file(p, "2026-01/FooProtocol_exp.sol")

        self.assertEqual(parsed["chain"], "bsc")
        self.assertEqual(parsed["date"], "2026-01")
        self.assertEqual(parsed["year_stratum"], "2026")
        self.assertEqual(parsed["fork_block"], 74937079)
        self.assertEqual(
            parsed["attack_tx"],
            "0x1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef",
        )
        self.assertEqual(
            [a.lower() for a in parsed["candidate_addresses"]],
            ["0xcccccccccccccccccccccccccccccccccccccccc"],
        )

    def test_seen_by_authors_word_boundary(self):
        texts = {
            "references/evm.md": "We studied ekubo and 0x50275e0b7261559ce1644014d4b78d4aa63be836 in detail.",
        }
        seen1, ev1 = build_corpus.check_seen_by_authors("Ekubo_exp", [], texts)
        self.assertTrue(seen1)
        self.assertEqual(ev1, ["references/evm.md"])

        seen2, ev2 = build_corpus.check_seen_by_authors("CompletelyNovelVault_exp", [], texts)
        self.assertFalse(seen2)
        self.assertEqual(ev2, [])

    def test_extract_adapter_chain_addresses(self):
        sample_js = """
        // bsc comment with ignored 0x1111111111111111111111111111111111111111
        const blacklistTokens = [
          '0x2222222222222222222222222222222222222222', // hacked
        ];
        const config = {
          ethereum: {
            vault: '0x3333333333333333333333333333333333333333',
          },
          bsc: {
            usdt: '0x55d398326f99059ff775485246999027b3197955', // base asset excluded
            vault: '0x4444444444444444444444444444444444444444',
            pool: '0x5555555555555555555555555555555555555555',
          }
        };
        """
        bsc_addrs = build_corpus.extract_adapter_chain_addresses(sample_js, ["bsc"])
        self.assertEqual(
            [a.lower() for a in bsc_addrs],
            [
                "0x4444444444444444444444444444444444444444",
                "0x5555555555555555555555555555555555555555",
            ],
        )

    def test_normalize_chain_rpc_urls(self):
        self.assertEqual(build_corpus.normalize_chain("https://eth.drpc.org"), "eth")
        self.assertEqual(build_corpus.normalize_chain("https://bsc-mainnet.public.blastapi.io"), "bsc")
        self.assertEqual(build_corpus.normalize_chain("https://polygon.drpc.org"), "polygon")
        self.assertEqual(build_corpus.normalize_chain("https://hyperliquid.drpc.org"), "hyperevm")


class TestCommittedCorpusIntegrity(unittest.TestCase):
    def test_schema_and_corpus_json_valid(self):
        schema_path = ROOT_DIR / "schemas" / "benchmark-corpus.schema.json"
        corpus_path = ROOT_DIR / "benchmarks" / "corpus.json"
        self.assertTrue(schema_path.is_file(), "Missing schemas/benchmark-corpus.schema.json")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))

        self.assertTrue(corpus_path.is_file(), "Missing benchmarks/corpus.json")
        raw_text = corpus_path.read_text(encoding="utf-8")
        # Ensure zero machine-local paths inside corpus.json
        self.assertIsNone(re.search(r"/(Users|home)/[a-zA-Z0-9_-]+", raw_text))
        corpus = json.loads(raw_text)

        errors = validate_corpus_against_schema(corpus, schema)
        self.assertEqual(errors, [], msg="\n".join(errors))
        self.assertGreater(len(corpus["units"]), 0)

        units = corpus["units"]
        neg_units = [u for u in units if u["category"] in ("NEG-TWIN", "NEG-MATCHED", "NEG-HARDENED")]
        self.assertGreaterEqual(len(neg_units), 60, "Negative pool must be >= 60 for balanced Tier 2")

        matched_chains = {u["chain"] for u in units if u["category"] == "NEG-MATCHED"}
        self.assertTrue({"eth", "bsc", "base", "arbitrum"}.issubset(matched_chains))

        pos_addrs = {
            c["address"].lower()
            for u in units
            if u["category"] == "POS-EXPLOIT"
            for c in (u.get("closure_addresses") or [])
        }
        neg_matched_addrs = {
            c["address"].lower()
            for u in units
            if u["category"] == "NEG-MATCHED"
            for c in (u.get("closure_addresses") or [])
        }
        self.assertEqual(pos_addrs & neg_matched_addrs, set())


if __name__ == "__main__":
    unittest.main()

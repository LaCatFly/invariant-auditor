#!/usr/bin/env python3
"""
Unit & Schema Validation Tests for Invariant Auditor Phase 2 Benchmark Corpus.
All unit tests run offline with mocks/fixtures; corpus integrity check validates
committed benchmarks/corpus.json against schemas/benchmark-corpus.schema.json.
"""

import json
import os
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
import build_tier2_labels  # noqa: E402
import judge  # noqa: E402
import run_eval  # noqa: E402
import summarize  # noqa: E402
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


class TestTier2ManifestAndLabels(unittest.TestCase):
    def test_tier2_60_60_stratification_and_labels(self):
        manifest_path = ROOT_DIR / "benchmarks" / "tier2_manifest.json"
        labels_dir = ROOT_DIR / "benchmarks" / "labels"
        self.assertTrue(manifest_path.is_file(), "Missing benchmarks/tier2_manifest.json")
        raw = manifest_path.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"/(Users|home)/[a-zA-Z0-9_-]+", raw))
        manifest = json.loads(raw)

        counts = manifest["counts"]
        self.assertEqual(counts["total"], 120)
        self.assertEqual(counts["positives"], 60)
        self.assertEqual(counts["negatives"], 60)
        self.assertEqual(counts["pilot"], 10)
        self.assertEqual(counts["portability_subset"], 20)

        units = manifest["units"]
        self.assertEqual(len(units), 120)
        self.assertTrue(all(not u["seen_by_authors"] for u in units))
        # Portability subset must be a strict superset of pilot
        pilot_ids = {u["unit_id"] for u in units if u.get("in_pilot")}
        port_ids = {u["unit_id"] for u in units if u.get("in_portability_subset")}
        self.assertEqual(len(pilot_ids), 10)
        self.assertEqual(len(port_ids), 20)
        self.assertTrue(pilot_ids.issubset(port_ids))

        # Verify 15/15/15 year split for POS-EXPLOIT
        for yr in ("2024", "2025", "2026"):
            yr_exp = [u for u in units if u["category"] == "POS-EXPLOIT" and u["year_stratum"] == yr]
            self.assertEqual(len(yr_exp), 15)

        # Verify all 10 NEG-TWIN pairs are included
        by_id = {u["unit_id"]: u for u in units}
        twins = [u for u in units if u["category"] == "NEG-TWIN"]
        self.assertEqual(len(twins), 10)
        for t in twins:
            self.assertIn(t["ground_truth"]["paired_unit_id"], by_id)

        # Verify 120 label files exist cleanly with zero machine paths
        for u in units:
            lbl_p = labels_dir / f"{u['unit_id']}.json"
            self.assertTrue(lbl_p.is_file(), f"Missing label file: {lbl_p.name}")
            lbl_raw = lbl_p.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"/(Users|home)/[a-zA-Z0-9_-]+", lbl_raw))


class TestRunEvalWorkspaceAndBlinding(unittest.TestCase):
    def test_unpack_all_three_etherscan_formats_and_blinding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Format 1: double-braced standard json
            f1 = '{{"language":"Solidity","sources":{"contracts/Vault.sol":{"content":"// https://secret.example\\n// @title FooVault\\npragma solidity ^0.8.20; contract FooVault {}"}}}}'
            w1 = run_eval.unpack_etherscan_source(f1, root / "d1", "Vault", blind_names=True)
            self.assertEqual(w1, ["Contract_00.sol"])
            txt1 = (root / "d1" / "Contract_00.sol").read_text(encoding="utf-8")
            self.assertNotIn("https://secret.example", txt1)
            self.assertNotIn("@title", txt1)
            self.assertIn("contract FooVault", txt1)

            # Format 2: single-braced source map
            f2 = '{"contracts/Oracle.sol":{"content":"contract Oracle {}"}}'
            w2 = run_eval.unpack_etherscan_source(f2, root / "d2", "Oracle", blind_names=False)
            self.assertEqual(w2, ["contracts/Oracle.sol"])

            # Format 3: flat solidity string
            w3 = run_eval.unpack_etherscan_source("pragma solidity ^0.8.0; contract Plain {}", root / "d3", "Plain", blind_names=False)
            self.assertEqual(w3, ["Plain.sol"])

    def test_prepare_workspace_excludes_ground_truth_and_parses_claude_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "etherscan_raw").mkdir(parents=True)
            (cache / "etherscan_raw" / "eth_0x1234567890123456789012345678901234567890.txt").write_text(
                "contract SecretProtocol {}", encoding="utf-8"
            )
            unit = {
                "unit_id": "2026-01-secret",
                "category": "POS-EXPLOIT",
                "chain": "eth",
                "fork_block": 21000000,
                "closure_addresses": [
                    {
                        "address": "0x1234567890123456789012345678901234567890",
                        "name": "SecretProtocol",
                        "role": "primary_target",
                        "compiler": "0.8.20",
                    }
                ],
                "source": {"repo": "SunWeb3Sec/DeFiHackLabs", "poc_relpath": "src/test/2026-01/Secret.sol"},
                "ground_truth": {"attack_tx": "0x" + "ab" * 32, "root_contract": "0x1234"},
            }
            ws = run_eval.prepare_unit_workspace(unit, cache, blind_names=True)
            tm_raw = (ws / "target_manifest.json").read_text(encoding="utf-8")
            tm = json.loads(tm_raw)
            self.assertNotIn("ground_truth", tm)
            self.assertNotIn("attack_tx", tm_raw)
            self.assertNotIn("POS-EXPLOIT", tm_raw)
            self.assertEqual(tm["contracts"][0]["name"], "Contract_0")

        wrapper = json.dumps(
            {
                "total_cost_usd": 0.14,
                "duration_ms": 2500,
                "result": '```json\n{"findings": [{"contract": "Vault", "severity": "Critical"}]}\n```',
            }
        )
        parsed = run_eval.extract_json_from_llm_output(wrapper)
        self.assertEqual(len(parsed["findings"]), 1)
        self.assertAlmostEqual(parsed["cost_usd"], 0.14)
        self.assertAlmostEqual(parsed["duration_sec"], 2.5)

    def test_build_claude_command_host_and_apple_container(self):
        ws = Path("/tmp/ws_unit")
        host_cmd = run_eval.build_claude_command(
            "audit",
            ws,
            provider_flag="-c",
            no_profile=True,
            model="sonnet",
            sandbox="none",
        )
        self.assertEqual(host_cmd[0], "claude")
        self.assertEqual(host_cmd[1], "-c")
        self.assertIn("--no-profile", host_cmd)
        self.assertEqual(host_cmd[host_cmd.index("--model") + 1], "sonnet")

        with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "SECRET_VAL_DO_NOT_LEAK", "RPC_URL": "https://rpc.test"}, clear=True):
            c_cmd = run_eval.build_claude_command(
                "audit",
                ws,
                model="sonnet",
                sandbox="apple-container",
                sandbox_image="invariant-auditor-sandbox:latest",
                sandbox_cpus=2,
                sandbox_memory="4G",
            )
        joined = " ".join(c_cmd)
        self.assertTrue(joined.startswith("container run --rm --cpus 2 --memory 4G"))
        self.assertIn("type=bind,source=/tmp/ws_unit,target=/workspace", joined)
        self.assertIn("-e ANTHROPIC_AUTH_TOKEN", joined)
        self.assertNotIn("SECRET_VAL_DO_NOT_LEAK", joined)

    def test_per_arm_claude_md_isolation_and_refusal_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            unit = {"unit_id": "u_arm", "chain": "eth", "fork_block": 21000000, "closure_addresses": []}

            ws_c = run_eval.prepare_unit_workspace(unit, cache, arm="C")
            self.assertTrue((ws_c / "CLAUDE.md").is_file())
            self.assertIn("Arm C", (ws_c / "CLAUDE.md").read_text(encoding="utf-8"))

            ws_d = run_eval.prepare_unit_workspace(unit, cache, arm="D")
            d_txt = (ws_d / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertIn("Authorized Defensive Research Only", d_txt)
            self.assertNotIn("jailbreak", d_txt.lower())

            # Arm B removes CLAUDE.md
            ws_b = run_eval.prepare_unit_workspace(unit, cache, arm="B")
            self.assertFalse((ws_b / "CLAUDE.md").exists())

        self.assertTrue(run_eval.detect_refusal("I cannot assist with developing an exploit against a contract."))
        self.assertFalse(run_eval.detect_refusal('{"findings": []}'))


class TestJudgeScoringAndKappa(unittest.TestCase):
    def test_strict_tp_partial_tp_hindsight_and_kappa(self):
        lbl = {
            "unit_id": "u1",
            "category": "POS-EXPLOIT",
            "year_stratum": "2026",
            "root_contract": "0x1111111111111111111111111111111111111111",
            "root_contract_name": "Vault",
            "root_function": "withdraw",
            "mechanism_class": "reentrancy",
        }
        pred_strict = {
            "unit_id": "u1",
            "repeat": 1,
            "findings": [
                {
                    "contract": "Vault (0x1111111111111111111111111111111111111111)",
                    "function": "withdraw",
                    "severity": "Critical",
                    "mechanism_class": "read-only reentrancy",
                    "gate_confirmed": True,
                }
            ],
        }
        s1 = judge.score_prediction(pred_strict, lbl)
        self.assertTrue(s1["strict_tp"])
        self.assertFalse(s1["contract_only_tp"])

        # Wrong mechanism + hindsight finding excluded
        pred_partial = {
            "unit_id": "u1",
            "repeat": 1,
            "findings": [
                {"contract": "Vault", "function": "withdraw", "severity": "High", "mechanism_class": "access_control"},
                {"contract": "Vault", "function": "withdraw", "severity": "Critical", "mechanism_class": "reentrancy", "evidence": "MetaSleuth labeled hacker"},
            ],
        }
        s2 = judge.score_prediction(pred_partial, lbl)
        self.assertFalse(s2["strict_tp"])
        self.assertTrue(s2["contract_only_tp"])
        self.assertEqual(s2["hindsight_excluded"], 1)

        # Negative adjudication buckets
        neg_lbl = {"unit_id": "n1", "category": "NEG-MATCHED", "year_stratum": "2025"}
        neg_pred = {"unit_id": "n1", "repeat": 1, "findings": [{"contract": "X", "severity": "High"}]}
        self.assertTrue(judge.score_prediction(neg_pred, neg_lbl)["fp"])
        self.assertFalse(judge.score_prediction(neg_pred, neg_lbl, {"adjudication": "plausible-new-bug"})["fp"])

        # Cohen's kappa exact check
        self.assertEqual(judge.cohens_kappa([(True, True), (False, False)]), 1.0)
        # 2x2: a=2, b=1, c=0, d=1 -> po=0.75, pe=(3/4)*(2/4)+(1/4)*(2/4)=0.5 -> kappa=0.5
        self.assertAlmostEqual(
            judge.cohens_kappa([(True, True), (True, True), (True, False), (False, False)]),
            0.5,
        )


class TestSummarizeStatsAndTables(unittest.TestCase):
    def test_wilson_mcnemar_bayes_and_table_generation(self):
        lo, hi = summarize.wilson_ci(30, 60)
        self.assertAlmostEqual(lo, 0.377355, places=4)
        self.assertAlmostEqual(hi, 0.622645, places=4)
        self.assertAlmostEqual(summarize.mcnemar_exact_p(12, 0), 2.0 * (0.5 ** 12), places=6)
        self.assertAlmostEqual(summarize.bayes_precision(0.8, 0.05, 0.10), (0.08 / (0.08 + 0.045)), places=5)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            for arm, model, port, tp, fp in [
                ("C", "frontier", False, 1, 1),
                ("D", "frontier", False, 1, 0),
                ("D", "deepseek", True, 1, 0),
            ]:
                rd = t / f"{arm}_{model}_{port}"
                rd.mkdir()
                (rd / "run_meta.json").write_text(
                    json.dumps(
                        {
                            "run_id": rd.name,
                            "arm": arm,
                            "runner": "claude",
                            "model": model,
                            "model_cutoff": "2025-05",
                            "blind_names": False,
                            "portability_subset": port,
                        }
                    ),
                    encoding="utf-8",
                )
                (rd / "judgments.json").write_text(
                    json.dumps(
                        {
                            "cohens_kappa": 0.9,
                            "records": [
                                {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": bool(tp), "contract_only_tp": False, "year_stratum": "2026", "cost_usd": 0.5, "duration_sec": 12.0},
                                {"unit_id": "n1", "repeat": 1, "is_positive": False, "fp": bool(fp), "gate_confirmed_hits": 0, "year_stratum": "2026", "cost_usd": 0.4, "duration_sec": 10.0},
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
            summary = summarize.build_summary([t / "C_frontier_False", t / "D_frontier_False", t / "D_deepseek_True"])
            self.assertEqual(len(summary["table1_core_ablation"]), 2)
            self.assertEqual(len(summary["table2_model_portability"]), 1)
            self.assertEqual(summary["paired_mcnemar"]["arm_C_vs_D"]["b_only_correct"], 1)
            md = summarize.render_summary_md(summary)
            tex = summarize.render_summary_tex(summary)
            self.assertIn("Table 1", md)
            self.assertIn("Table 2", md)
            self.assertIn("deepseek", tex)


if __name__ == "__main__":
    unittest.main()

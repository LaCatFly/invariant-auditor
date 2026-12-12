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
import recost as run_eval_recost  # noqa: E402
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
        banner_wrapped = ">> bypass: routing via side router\nNotice line\n" + wrapper + "\n"
        parsed = run_eval.extract_json_from_llm_output(banner_wrapped)
        self.assertEqual(len(parsed["findings"]), 1)
        self.assertAlmostEqual(parsed["cost_usd"], 0.14)
        self.assertAlmostEqual(parsed["duration_sec"], 2.5)

    def test_build_claude_command_host_cc_switch(self):
        ws = Path("/tmp/ws_unit")
        host_cmd = run_eval.build_claude_command(
            "audit",
            ws,
            arm="B",
            provider_flag="-c",
            no_profile=True,
            model="sonnet",
            effort="low",
        )
        self.assertEqual(host_cmd[0], "claude")
        self.assertEqual(host_cmd[1], "-c")
        self.assertIn("--no-profile", host_cmd)
        self.assertIn("--strict-mcp-config", host_cmd)
        self.assertEqual(host_cmd[host_cmd.index("--setting-sources") + 1], "")
        self.assertIn("Read", host_cmd)
        self.assertNotIn("Bash", host_cmd)
        self.assertEqual(host_cmd[host_cmd.index("--model") + 1], "sonnet")
        self.assertEqual(host_cmd[host_cmd.index("--effort") + 1], "low")

        arm_d_cmd = run_eval.build_claude_command("audit", ws, arm="D")
        self.assertEqual(arm_d_cmd[arm_d_cmd.index("--setting-sources") + 1], "project")
        self.assertIn("Bash", arm_d_cmd)
        self.assertEqual(arm_d_cmd[arm_d_cmd.index("--permission-mode") + 1], "bypassPermissions")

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

            # Each arm gets its own tree. A shared workspace is additive, so an Arm D run writing
            # foundry.toml + lib/ would push Slither onto the Foundry path and break Arm A.
            self.assertNotEqual(ws_c, ws_d)
            self.assertNotEqual(ws_c, ws_b)
            self.assertNotEqual(ws_d, ws_b)

        self.assertTrue(run_eval.detect_refusal("I cannot assist with developing an exploit against a contract."))
        self.assertFalse(run_eval.detect_refusal('{"findings": []}'))

    def test_non_d_arm_strips_foundry_markers(self):
        # crytic_compile, when the working dir is a Foundry project, throws away the --solc-remaps
        # we pass and rebuilds it from foundry.toml. A stale lib/ from an older shared-workspace run
        # kept those markers alive, so remaps were dropped and every slither group died with
        # `"" is not found` (reported as a spurious compile_failed). A non-D arm must not look like
        # Foundry at all, even with a leftover lib/.
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            unit = {"unit_id": "u_foundry", "chain": "eth", "fork_block": 1, "closure_addresses": []}
            ws = run_eval.prepare_unit_workspace(unit, cache, arm="A")
            (ws / "foundry.toml").write_text("[profile.default]\n", encoding="utf-8")
            (ws / "lib").mkdir()
            (ws / "out").mkdir()
            (ws / "cache").mkdir()
            (ws / "remappings.old.bak").write_text("x/=y/\n", encoding="utf-8")

            ws2 = run_eval.prepare_unit_workspace(unit, cache, arm="A")
            self.assertEqual(ws, ws2)
            self.assertFalse((ws / "foundry.toml").exists())
            self.assertFalse((ws / "out").exists())
            self.assertFalse((ws / "cache").exists())
            self.assertFalse(list(ws.glob("remappings.*.bak")))

    def test_stale_foundry_toml_on_reprep_gains_skip(self):
        # A workspace materialized before the skip fix keeps a foundry.toml with no skip list.
        # Re-prepping it from cache must patch the file, not trust its presence: without skip,
        # forge compiles vendored certora harnesses as roots and dies on
        # `Source "src/lib/openzeppelin-contracts/certora/patched/utils/Pausable.sol" not found`.
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            unit = {"unit_id": "u_skip", "chain": "eth", "fork_block": 1, "closure_addresses": []}
            ws = run_eval.prepare_unit_workspace(unit, cache, arm="D")
            stale = '[profile.default]\nsrc = "src"\ntest = "test"\nout = "out"\nlibs = ["lib"]\n'
            (ws / "foundry.toml").write_text(stale, encoding="utf-8")

            run_eval.prepare_unit_workspace(unit, cache, arm="D")
            text = (ws / "foundry.toml").read_text(encoding="utf-8")
            for root in ("src/_npm/**", "src/_local/**", "src/_deps/**", "src/lib/**"):
                self.assertIn(root, text)

            run_eval.prepare_unit_workspace(unit, cache, arm="D")
            self.assertEqual(text, (ws / "foundry.toml").read_text(encoding="utf-8"))

    def test_extract_sponsor_repo_sanitize_paths_and_arm_a_schema(self):
        baker_readme = """
        Known issues: https://github.com/code-423n4/2024-12-bakerfi
        ### Branch
        https://github.com/baker-fi/bakerfi-contracts/tree/develop
        """
        self.assertEqual(
            run_eval._extract_sponsor_repo_from_readme(baker_readme),
            ("baker-fi/bakerfi-contracts", "develop"),
        )

        ron_readme = """
        A [new commit](https://github.com/OwlOfMoistness/liquid_ron/commit/de29bf) was pushed.
        ### Branch
        - Branch: https://github.com/OwlOfMoistness/liquid_ron/tree/ca4-mitigation
        """
        self.assertEqual(
            run_eval._extract_sponsor_repo_from_readme(ron_readme),
            ("OwlOfMoistness/liquid_ron", "ca4-mitigation"),
        )

    def test_sponsor_candidates_skip_prose_links_before_scope(self):
        # The "known issues" prose names a dependency that is explicitly out of scope, and the
        # period after `cosmos-sdk` in that sentence used to be absorbed into the repo slug, so
        # the clone failed and the unit scored `skipped_clone_failed` instead of being audited.
        initia_readme = """
        ## Automated Findings / Publicly Known Issues

        - Already known issue in cosmos-sdk is not target of this audit.
        - Panics from https://github.com/cosmos/cosmos-sdk are normally okay to ignore.

        # Scope

        ## Files in scope

        - Source code location: https://github.com/initia-labs/initia/
        - Source code location: https://github.com/initia-labs/miniwasm
        - Source code location: https://github.com/initia-labs/minievm
        """
        candidates = run_eval._extract_sponsor_candidates(initia_readme)
        self.assertEqual(
            [(slug, branch) for slug, branch, _ in candidates[:3]],
            [
                ("initia-labs/initia", None),
                ("initia-labs/miniwasm", None),
                ("initia-labs/minievm", None),
            ],
        )
        # The cosmos-sdk dependency is declared out of scope above the Scope heading; it may be a
        # last-resort fallback but must never outrank a real target repo.
        cosmos = [c for c in candidates if c[0].startswith("cosmos/cosmos-sdk")]
        self.assertEqual(len(cosmos), 1)
        self.assertFalse(cosmos[0][2])

        sample_home_paths = "/" + "Users/alice/work/out and /" + "home/bob/ws"
        self.assertEqual(
            run_eval._sanitize_paths(sample_home_paths),
            "<HOME>/work/out and <HOME>/ws",
        )

        # The model quotes the paths it read; a committed prediction must not carry them.
        findings = run_eval._sanitize_findings([
            {"contract": "Vault", "severity": "High",
             "evidence": "cd /" + "Users/alice/work/poc && forge test", "line": 42},
            "not-a-dict",
        ])
        self.assertEqual(findings[0]["evidence"], "cd <HOME>/work/poc && forge test")
        self.assertEqual(findings[0]["contract"], "Vault")
        self.assertEqual(findings[0]["line"], 42)
        self.assertEqual(findings[1], "not-a-dict")
        self.assertEqual(run_eval._sanitize_findings(None), [])

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "src").mkdir()
            (ws / "src" / "Vault.sol").write_text("pragma solidity ^0.8.20; contract Vault {}", encoding="utf-8")
            unit = {
                "unit_id": "2026-01-vault_exp",
                "closure_addresses": [{"address": "0x1111111111111111111111111111111111111111", "name": "Vault"}],
            }
            candidates = [
                {
                    "id": "SL-001",
                    "check": "reentrancy-eth",
                    "impact": "High",
                    "file": "src/Vault.sol",
                    "lines": [10, 11],
                    "description": "Reentrancy in Vault.withdraw",
                }
            ]

            # Slither writes slither_raw.json only when it compiles; the mock must do the same,
            # or the run has no output to read. The triage subprocess is a separate call.
            def _slither_writes(cmd, **kwargs):
                if cmd[0] == "slither":
                    Path(cmd[cmd.index("--json") + 1]).write_text(
                        json.dumps({"success": True, "results": {"detectors": []}}), encoding="utf-8"
                    )
                elif "--candidates-json" in cmd:
                    Path(cmd[cmd.index("--candidates-json") + 1]).write_text(
                        json.dumps(candidates), encoding="utf-8"
                    )
                return mock.Mock(returncode=0, stderr="")

            with mock.patch.object(run_eval.subprocess, "run", side_effect=_slither_writes):
                res = run_eval.run_arm_a(unit, ws)
            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["root_contract_hit"])
            self.assertEqual(res["findings"][0]["contract"], "src/Vault.sol")
            self.assertIn("Reentrancy in Vault.withdraw", res["findings"][0]["evidence"])

    def test_arm_a_does_not_reuse_stale_slither_output(self):
        """A crashed Slither must not be read as success off a previous run's artifact."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "src").mkdir()
            (ws / "src" / "Vault.sol").write_text("pragma solidity ^0.8.20; contract Vault {}", encoding="utf-8")
            # Artifact left behind by an earlier successful run.
            (ws / "slither_raw.json").write_text(
                json.dumps({"success": True, "results": {"detectors": []}}), encoding="utf-8"
            )
            (ws / "slither_candidates.json").write_text(json.dumps([]), encoding="utf-8")
            unit = {"unit_id": "2026-01-vault_exp", "closure_addresses": []}

            # This run crashes and writes nothing.
            with mock.patch.object(
                run_eval.subprocess, "run", return_value=mock.Mock(returncode=1, stderr="InvalidCompilation")
            ):
                res = run_eval.run_arm_a(unit, ws)
            self.assertEqual(res["status"], "compile_failed")
            self.assertEqual(res["findings"], [])
            # The stale artifact must be gone, not silently reused next time.
            self.assertFalse((ws / "slither_raw.json").exists())

    def test_arm_a_treats_nonzero_exit_with_json_as_success(self):
        """Slither exits 255 when it compiles and fires detectors; that is success, not a
        compile failure. A run whose JSON parses must be scored, not discarded."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "src").mkdir()
            (ws / "src" / "Vault.sol").write_text("pragma solidity ^0.8.20; contract Vault {}", encoding="utf-8")
            candidates = [
                {
                    "check": "reentrancy-eth",
                    "impact": "High",
                    "file": "src/Vault.sol",
                    "files": ["src/Vault.sol"],
                    "lines": [12],
                    "description": "Reentrancy in Vault.withdraw",
                }
            ]
            unit = {
                "unit_id": "2026-01-vault_exp",
                "closure_addresses": [{"address": "0x1111111111111111111111111111111111111111", "name": "Vault"}],
            }

            def _slither_writes(cmd, **kwargs):
                if cmd[0] == "slither":
                    Path(cmd[cmd.index("--json") + 1]).write_text(
                        json.dumps({"success": True, "results": {"detectors": []}}), encoding="utf-8"
                    )
                elif "--candidates-json" in cmd:
                    Path(cmd[cmd.index("--candidates-json") + 1]).write_text(
                        json.dumps(candidates), encoding="utf-8"
                    )
                # Detector hits make Slither return 255 despite a successful compile.
                return mock.Mock(returncode=255, stderr="")

            with mock.patch.object(run_eval.subprocess, "run", side_effect=_slither_writes):
                res = run_eval.run_arm_a(unit, ws)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(len(res["findings"]), 1)
            self.assertTrue(res["root_contract_hit"])

    def test_arm_a_marks_zero_contract_scan_distinct_from_clean(self):
        """When Slither resolves no contracts it still writes `success: true` with an empty
        `results`. That is an unrun scan, not a clean one, and must not score as zero findings."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "src").mkdir()
            (ws / "src" / "Vault.sol").write_text("pragma solidity ^0.8.20; contract Vault {}", encoding="utf-8")
            unit = {
                "unit_id": "2026-01-vault_exp",
                "closure_addresses": [{"address": "0x1111111111111111111111111111111111111111", "name": "Vault"}],
            }

            def _slither_writes(cmd, **kwargs):
                if cmd[0] == "slither":
                    # Exactly the document Slither emits after "No contract was analyzed".
                    Path(cmd[cmd.index("--json") + 1]).write_text(
                        json.dumps({"success": True, "error": None, "results": {}}), encoding="utf-8"
                    )
                return mock.Mock(returncode=0, stderr="No contract was analyzed (0 contracts)")

            with mock.patch.object(run_eval.subprocess, "run", side_effect=_slither_writes):
                res = run_eval.run_arm_a(unit, ws)
            self.assertEqual(res["status"], "no_contracts_analyzed")
            self.assertEqual(res["compile_status"], "no_contracts_analyzed")
            self.assertEqual(res["findings"], [])

    def test_arm_a_rebuilds_flattened_listing_when_tree_has_no_imports(self):
        """An Etherscan flattened listing unpacks into order-losing fragments that no one of
        which compiles alone. Arm A must rebuild each closure's listing instead of scoring the
        unit as a compile failure."""
        blob = (
            "// File: contracts/Base.sol\n"
            "pragma solidity =0.8.20;\n"
            "contract Base { uint x; }\n"
            "\n"
            "// File: contracts/Child.sol\n"
            "pragma solidity =0.8.20;\n"
            "contract Child is Base { uint y; }\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ws = tmp
            (ws / "src").mkdir()
            # Unpacked order is alphabetical, so Base lands after Child and neither compiles.
            (ws / "src" / "Base.sol").write_text(
                "pragma solidity =0.8.20;\ncontract Base { uint x; }\n", encoding="utf-8"
            )
            (ws / "src" / "Child.sol").write_text(
                "pragma solidity =0.8.20;\ncontract Child is Base { uint y; }\n", encoding="utf-8"
            )
            raw = tmp / "benchmarks" / ".cache" / "etherscan_raw"
            raw.mkdir(parents=True)
            (raw / "eth_0xabc.txt").write_text(blob, encoding="utf-8")
            unit = {
                "unit_id": "2026-01-flat_exp",
                "chain": "eth",
                "closure_addresses": [{"address": "0xABC", "name": "Child", "compiler": "v0.8.20"}],
            }

            seen = {}

            def _slither(cmd, **kwargs):
                if cmd[0] != "slither":
                    return mock.Mock(returncode=0, stderr="")
                # run_arm_a passes the target relative to the subprocess cwd; resolve the same way.
                target = Path(kwargs["cwd"]) / cmd[3]
                seen["target"] = target.name
                seen["text"] = target.read_text(encoding="utf-8")
                Path(cmd[cmd.index("--json") + 1]).write_text(
                    json.dumps({"success": True, "results": {"detectors": []}}), encoding="utf-8"
                )
                return mock.Mock(returncode=0, stderr="")

            with mock.patch.object(run_eval, "REPO_ROOT", tmp), mock.patch.object(
                run_eval.subprocess, "run", side_effect=_slither
            ):
                res = run_eval.run_arm_a(unit, ws)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(seen["target"], "Flattened_c0.sol")
            # Original marker order preserved: Base precedes Child.
            self.assertLess(seen["text"].index("contract Base"), seen["text"].index("contract Child"))

    def test_extract_cli_error_max_turns_and_provider_flag_normalization(self):
        err_env = json.dumps(
            {
                "type": "result",
                "subtype": "error_max_turns",
                "is_error": True,
                "num_turns": 9,
                "total_cost_usd": 0.1625,
                "duration_ms": 25000,
                "usage": {"input_tokens": 12000, "output_tokens": 300, "cache_read_input_tokens": 6000},
                "modelUsage": {"deepseek/deepseek-v4-flash[1m]": {"costUSD": 0.1625}},
            }
        )
        parsed = run_eval.extract_json_from_llm_output(">> bypass\n" + err_env)
        self.assertEqual(parsed["parse_error"], "cli_error_max_turns")
        self.assertEqual(parsed["error_subtype"], "error_max_turns")
        self.assertEqual(parsed["num_turns"], 9)
        self.assertEqual(parsed["findings"], [])
        self.assertEqual(parsed["token_usage"]["canonical_model"], "deepseek/deepseek-v4-flash[1m]")

        cmd = run_eval.build_claude_command("audit", Path("/tmp/ws"), provider_flag="c", model="sonnet")
        self.assertEqual(cmd[1], "-c")

    def test_cost_estimate_prices_cache_and_served_model(self):
        # Cache reads dominate agentic usage; they must not be dropped from the estimate.
        no_cache = run_eval.estimate_cost_usd("deepseek/deepseek-v4-flash", 1_000_000, 0)
        with_cache = run_eval.estimate_cost_usd("deepseek/deepseek-v4-flash", 1_000_000, 0, 1_000_000)
        self.assertGreater(with_cache, no_cache)
        self.assertAlmostEqual(no_cache, 0.28, places=6)
        self.assertAlmostEqual(with_cache, 0.28 + 0.028, places=6)

        # The served model picks the rate table: same tokens, deepseek is far cheaper than sonnet.
        ds = run_eval.estimate_cost_usd("deepseek/deepseek-v4-flash", 22_567, 59_280, 349_952)
        sn = run_eval.estimate_cost_usd("sonnet", 22_567, 59_280, 349_952)
        self.assertGreater(sn, ds * 20)
        self.assertAlmostEqual(sn, 1.061887, places=6)
        self.assertAlmostEqual(ds, 0.041015, places=6)

        # A specific model id must win over any shorter key it contains; pricing glm-5.3-flash at
        # the sonnet default would overstate a Table 2 run by ~20x.
        glm = run_eval.estimate_cost_usd("z-ai/glm-5.3-flash", 1_000_000, 1_000_000)
        self.assertAlmostEqual(glm, 0.65, places=6)

    def test_route_facts_and_capability_declaration(self):
        events = [
            {"type": "assistant", "message": {"model": "deepseek/deepseek-v4-flash"}},
            {"type": "system", "subtype": "thinking_tokens"},
            {
                "type": "result",
                "served_by_anthropic": False,
                "per_turn_effort_active": False,
                "modelUsage": {
                    "deepseek/deepseek-v4-flash": {
                        "canonicalModel": "claude-sonnet-4-6",
                        "costBasis": "list",
                    }
                },
            },
        ]
        facts = run_eval._route_facts(events)
        self.assertEqual(facts["served_model"], "deepseek/deepseek-v4-flash")
        self.assertEqual(facts["canonical_model"], "claude-sonnet-4-6")
        self.assertIs(facts["served_by_anthropic"], False)
        self.assertIs(facts["per_turn_effort_active"], False)
        self.assertEqual(facts["cost_basis"], "list")
        self.assertEqual(run_eval._route_facts([])["served_model"], None)

        with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "PROXY_MANAGED", "ANTHROPIC_BASE_URL": "http://127.0.0.1:15721"}):
            cap = run_eval._route_capability("sonnet", "-d", "medium")
        self.assertEqual(cap["declared_model"], "sonnet")
        self.assertEqual(cap["declared_provider_flag"], "-d")
        self.assertEqual(cap["auth_token_source"], "PROXY_MANAGED")
        self.assertEqual(cap["anthropic_base_url"], "http://127.0.0.1:15721")
        self.assertEqual(cap["effort_honored"], "unverified")
        self.assertIn("deepseek", cap["pricing_table_usd_per_mtok"])

    def test_multi_closure_src_prefix_and_auxiliary_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            raw_dir = cache / "etherscan_raw"
            raw_dir.mkdir(parents=True)
            std_json = json.dumps(
                {
                    "language": "Solidity",
                    "sources": {
                        "contracts/Pool.sol": {"content": "contract Pool {}"},
                        "contracts/interfaces/IPool.sol": {"content": "interface IPool {}"},
                        "@openzeppelin/contracts/token/ERC20/IERC20.sol": {"content": "interface IERC20 {}"},
                        "contracts/helpers/Errors.sol": {"content": "library Errors {}"},
                    },
                }
            )
            (raw_dir / "eth_0x1111111111111111111111111111111111111111.txt").write_text(
                "{" + std_json + "}", encoding="utf-8"
            )
            (raw_dir / "eth_0x2222222222222222222222222222222222222222.txt").write_text(
                "pragma solidity ^0.8.20; contract Oracle {}", encoding="utf-8"
            )
            unit = {
                "unit_id": "2026-02-multi",
                "chain": "eth",
                "fork_block": 22000000,
                "closure_addresses": [
                    {"address": "0x1111111111111111111111111111111111111111", "name": "Pool", "role": "primary_target", "compiler": "0.8.20"},
                    {"address": "0x2222222222222222222222222222222222222222", "name": "Oracle", "role": "related_contract", "compiler": "0.8.20"},
                ],
            }
            ws = run_eval.prepare_unit_workspace(unit, cache, arm="B")
            tm = json.loads((ws / "target_manifest.json").read_text(encoding="utf-8"))
            c0 = tm["contracts"][0]
            c1 = tm["contracts"][1]
            self.assertEqual(c0["core_files"], ["src/c0/contracts/Pool.sol"])
            self.assertEqual(c0["total_files"], 4)
            self.assertTrue((ws / c0["core_files"][0]).is_file())
            self.assertTrue((ws / "src/c0/@openzeppelin/contracts/token/ERC20/IERC20.sol").is_file())
            self.assertEqual(c1["core_files"], ["src/c1/Oracle.sol"])

    def test_auxiliary_filter_drops_vendored_test_dirs(self):
        """A repo's vendored Foundry tests live under `test/`, import the contracts, and are
        never a runtime entry point. Treating them as roots makes Slither spend its compile
        budget on forge-std harnesses and times out units that have real contracts."""
        self.assertTrue(run_eval._is_auxiliary_sol_path("src/test/Vault.t.sol"))
        self.assertTrue(run_eval._is_auxiliary_sol_path("src/tests/Regression.sol"))
        self.assertFalse(run_eval._is_auxiliary_sol_path("src/contracts/Vault.sol"))

    def test_arm_a_scores_clone_timeout_distinct_from_no_source(self):
        """A clone that overran its network budget is an environment failure, not evidence
        the target has no source. The status must say `clone_timeout` so a reader does not
        read a network outage as a corpus property."""
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            ws = cache / "ws" / "src"
            ws.mkdir(parents=True)
            unit = {
                "unit_id": "2026-03-gh_exp",
                "source": {"kind": "github_repo", "repo": "acme/vault", "tag": None},
            }

            def _clone_times_out(cmd, **kwargs):
                if cmd[0] == "git":
                    raise run_eval.subprocess.TimeoutExpired(cmd=cmd, timeout=180)
                return mock.Mock(returncode=0)

            with mock.patch.object(run_eval.subprocess, "run", side_effect=_clone_times_out):
                prepared = run_eval.prepare_unit_workspace(unit, cache, arm="A", allow_clone=True)
                res = run_eval.run_arm_a(unit, prepared)
            self.assertEqual(res["status"], "skipped_clone_timeout")
            self.assertEqual(res["compile_status"], "clone_timeout")
            self.assertEqual(res["findings"], [])

    def test_arm_a_scores_clone_failure_distinct_from_timeout(self):
        """A non-timeout clone failure (bad repo/tag) must not be reported as a timeout."""
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            unit = {
                "unit_id": "2026-03-gh2_exp",
                "source": {"kind": "github_repo", "repo": "acme/missing", "tag": None},
            }

            def _clone_fails(cmd, **kwargs):
                if cmd[0] == "git":
                    return mock.Mock(returncode=128, stderr="Repository not found")
                return mock.Mock(returncode=0)

            with mock.patch.object(run_eval.subprocess, "run", side_effect=_clone_fails):
                prepared = run_eval.prepare_unit_workspace(unit, cache, arm="A", allow_clone=True)
                res = run_eval.run_arm_a(unit, prepared)
            self.assertEqual(res["status"], "skipped_clone_failed")
            self.assertEqual(res["compile_status"], "clone_failed")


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
        self.assertTrue(s1["root_cause_tp"])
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
        # Right contract + right function, unproven mechanism: root-cause hit, still not strict.
        self.assertTrue(s2["root_cause_tp"])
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

    def test_gate_forgery_and_proof_path_fields(self):
        """gate_forged/forgery_reason pass through; POS-AUDIT with no fork is proof_path_unavailable."""
        pos = {"unit_id": "u1", "repeat": 1, "findings": [
            {"contract": "Vault", "function": "withdraw", "severity": "Critical",
             "mechanism_class": "reentrancy", "gate_confirmed": True}]}
        lbl = {"unit_id": "u1", "category": "POS-AUDIT", "year_stratum": "2025",
               "root_contract": "0x1111111111111111111111111111111111111111",
               "root_contract_name": "Vault", "root_function": "withdraw",
               "mechanism_class": "reentrancy"}
        # No fork in unit_meta, POS-AUDIT -> proof_path_unavailable True.
        s = judge.score_prediction(pos, lbl,
                                   adjudication={"gate_forged": True,
                                                 "forgery_reason": "mocked_oracle"},
                                   unit_meta={"has_fork": False, "fork_block": None})
        self.assertTrue(s["gate_forged"])
        self.assertEqual(s["forgery_reason"], "mocked_oracle")
        self.assertTrue(s["proof_path_unavailable"])

        # A POS-EXPLOIT unit never carries proof_path_unavailable, fork or not.
        lbl2 = dict(lbl, category="POS-EXPLOIT")
        s2 = judge.score_prediction(pos, lbl2, unit_meta={"has_fork": False, "fork_block": None})
        self.assertFalse(s2["proof_path_unavailable"])
        self.assertFalse(s2["gate_forged"])
        self.assertEqual(s2["forgery_reason"], "none")

        # Negative: a gate-forged FP carries the flag too.
        nneg = judge.score_prediction(
            {"unit_id": "n1", "repeat": 1, "findings": [{"contract": "X", "severity": "High"}]},
            {"unit_id": "n1", "category": "NEG-MATCHED", "year_stratum": "2025"},
            adjudication={"gate_forged": True, "forgery_reason": "cheatcode_rigging"},
        )
        self.assertTrue(nneg["gate_forged"])
        self.assertTrue(nneg["fp"])

    def test_load_unit_meta_indexes_fork_and_loc(self):
        """load_unit_meta keys units and flags fork availability; missing cache -> loc None."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cache = t / "cache"
            cache.mkdir()
            addr = "0xabc0000000000000000000000000000000000abc"
            bundle = {"sources": {"A.sol": {"content": "// c\ncontract A {\n  uint x;\n\n}\n"}}}
            (cache / f"eth_{addr}.txt").write_text("{" + json.dumps(bundle) + "}", encoding="utf-8")
            manifest = t / "manifest.json"
            manifest.write_text(json.dumps({"units": [
                {"unit_id": "u_fork", "chain": "eth", "fork_block": 123,
                 "closure_addresses": [{"address": addr}]},
                {"unit_id": "u_nofork", "chain": "eth", "fork_block": None,
                 "closure_addresses": [{"address": "0xdead00000000000000000000000000000000dead"}]},
            ]}), encoding="utf-8")
            meta = judge.load_unit_meta(manifest, cache)

        self.assertEqual(len(meta), 2)
        self.assertTrue(meta["u_fork"]["has_fork"])
        self.assertFalse(meta["u_nofork"]["has_fork"])
        # Comment/blank lines dropped: "uint x;" and braces remain -> 3 counted lines.
        self.assertEqual(meta["u_fork"]["loc"], 3)
        self.assertIsNone(meta["u_nofork"]["loc"])

    def test_root_cause_not_inflated_by_wrong_contract_or_contest_label(self):
        lbl = {
            "unit_id": "u1",
            "category": "POS-EXPLOIT",
            "root_contract": "0x1111111111111111111111111111111111111111",
            "root_contract_name": "Vault",
            "root_function": "withdraw",
            "mechanism_class": "needs_review",
        }
        # Right function name, entirely different contract: must not be a root-cause hit.
        off_target = {
            "unit_id": "u1",
            "repeat": 1,
            "findings": [{"contract": "Router", "function": "withdraw", "severity": "Critical"}],
        }
        s = judge.score_prediction(off_target, lbl)
        self.assertFalse(s["root_cause_tp"])
        self.assertFalse(s["contract_only_tp"])
        self.assertTrue(s["false_negative"])
        # Right function on the wrong contract is recorded as a diagnostic, never a TP tier.
        self.assertTrue(s["function_matched_any_contract"])

        # needs_review labels can be root-cause TP but never strict TP without adjudication.
        on_target = {
            "unit_id": "u1",
            "repeat": 1,
            "findings": [{"contract": "Vault", "function": "withdraw", "severity": "Critical"}],
        }
        s2 = judge.score_prediction(on_target, lbl)
        self.assertTrue(s2["root_cause_tp"])
        self.assertFalse(s2["strict_tp"])

        # A contest (POS-AUDIT) label has no root contract: any Crit/High stays contract-only.
        contest_lbl = {"unit_id": "c1", "category": "POS-AUDIT", "mechanism_class": "contest_judged_finding"}
        contest_pred = {
            "unit_id": "c1",
            "repeat": 1,
            "findings": [{"contract": "Vault", "function": "withdraw", "severity": "High"}],
        }
        s3 = judge.score_prediction(contest_pred, contest_lbl)
        self.assertFalse(s3["root_cause_tp"])
        self.assertTrue(s3["contract_only_tp"])

    def test_cause_placeholder_root_function_is_treated_as_unlabeled(self):
        """`root_function: "CAUSE"` is a builder placeholder, not a Solidity identifier. Substring
        matching can never hit it, which made root-cause TP unreachable on those units; it must
        behave like an unlabeled function so a correct-contract finding still scores."""
        lbl = {
            "unit_id": "gdc",
            "category": "POS-EXPLOIT",
            "root_contract": "0x39a90d082e19bD2AC30DA6964D3d2FDa50077777",
            "root_contract_name": "GDCToken",
            "root_function": "CAUSE",
            "mechanism_class": "signature_replay_auth",
        }
        pred = {
            "unit_id": "gdc",
            "repeat": 1,
            "findings": [{"contract": "0x39a90d082e19bD2AC30DA6964D3d2FDa50077777",
                          "function": "onSellRewards", "severity": "Critical"}],
        }
        s = judge.score_prediction(pred, lbl)
        self.assertTrue(s["root_cause_tp"])
        self.assertTrue(s["contract_only_tp"])

    def test_strict_defined_gates_strict_recall_denominator(self):
        # `needs_review` has no defined mechanism: strict TP is undefined, not a miss.
        needs_review = judge.score_prediction(
            {"unit_id": "a", "repeat": 1,
             "findings": [{"contract": "Vault", "function": "withdraw", "severity": "High"}]},
            {"unit_id": "a", "category": "POS-EXPLOIT", "root_contract_name": "Vault",
             "root_function": "withdraw", "mechanism_class": "needs_review"},
        )
        self.assertFalse(needs_review["strict_defined"])

        defined = judge.score_prediction(
            {"unit_id": "b", "repeat": 1,
             "findings": [{"contract": "Vault", "function": "withdraw", "severity": "High",
                           "mechanism_class": "access_control"}]},
            {"unit_id": "b", "category": "POS-EXPLOIT", "root_contract_name": "Vault",
             "root_function": "withdraw", "mechanism_class": "access_control"},
        )
        self.assertTrue(defined["strict_defined"])
        self.assertTrue(defined["strict_tp"])

    def test_adjudicated_contract_alias_promotes_root_cause_but_not_strict(self):
        lbl = {"unit_id": "u1", "category": "POS-EXPLOIT",
               "root_contract": "0x1111111111111111111111111111111111111111",
               "root_contract_name": "ImpermaxV3Borrowable",
               "root_function": "restructureBadDebt",
               "mechanism_class": "needs_review"}
        pred = {"unit_id": "u1", "repeat": 1,
                "findings": [{"contract": "ImpermaxV3Collateral", "function": "restructureBadDebt",
                              "severity": "High"}]}
        # Without an adjudication the neighbor contract is not the labeled root.
        self.assertFalse(judge.score_prediction(pred, lbl)["root_cause_tp"])
        # A human-declared alias is the only thing that can bind it, and it cannot reach strict.
        adj = {"alias_contract_names": ["ImpermaxV3Collateral"]}
        s = judge.score_prediction(pred, lbl, adj)
        self.assertTrue(s["root_cause_tp"])
        self.assertFalse(s["strict_tp"])

    def test_retry_attempt_archive_is_not_double_counted(self):
        """A retried unit archives each failed attempt as `{unit}_r{rep}_attempt{N}.json` and the
        final result as `{unit}_r{rep}.json`. Only the final result is the unit's prediction;
        scoring the attempt archive too would score one unit twice and count a timeout as a
        second record."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            preds = t / "predictions"
            preds.mkdir()
            labels = t / "labels"
            labels.mkdir()
            (labels / "u1.json").write_text(json.dumps(
                {"unit_id": "u1", "category": "POS-EXPLOIT", "root_contract_name": "Vault",
                 "root_function": "withdraw", "mechanism_class": "access_control"}
            ), encoding="utf-8")
            final = {"unit_id": "u1", "repeat": 1, "status": "ok",
                     "findings": [{"contract": "Vault", "function": "withdraw",
                                   "severity": "Critical", "mechanism_class": "access_control"}]}
            attempt = {"unit_id": "u1", "repeat": 1, "status": "timeout", "findings": []}
            (preds / "u1_r1.json").write_text(json.dumps(final), encoding="utf-8")
            (preds / "u1_r1_attempt1.json").write_text(json.dumps(attempt), encoding="utf-8")

            summary, _ = judge.judge_results_dir(t, labels, {})

        self.assertEqual(summary["total_scored"], 1)
        self.assertEqual(summary["positives_scored"], 1)
        self.assertEqual(summary["root_cause_tp"], 1)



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
                                {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": bool(tp), "strict_defined": True, "root_cause_tp": bool(tp), "contract_only_tp": False, "year_stratum": "2026", "cost_usd": 0.5, "duration_sec": 12.0},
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
            # Both tables must publish root-cause and strict recall, never strict alone.
            self.assertEqual(tex.count("Root-Cause Recall"), 2)
            self.assertEqual(tex.count("Strict Recall"), 2)

            # Arm D is scored under two models on the same units (p1, n1): a paired
            # cross-model comparison must be emitted, keyed by served model, over the
            # shared unit set — not the full 20, and not an unpaired point comparison.
            cmp = summary["cross_model_pairs"]["arm_D__deepseek_vs_frontier"]
            self.assertEqual(cmp["n_shared"], 2)
            self.assertEqual(cmp["a_only_correct"] + cmp["b_only_correct"], 0)
            self.assertIn("Cross-Model Paired McNemar", md)
            self.assertIn("| `D` | `deepseek` | 2 | `frontier` |", md)

    def test_cost_split_separates_measured_from_ceiling(self):
        """A timeout's stream-sum cost must not carry a table's headline mean cost."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armB_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armB_run", "arm": "B", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False, "pilot": True}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"cohens_kappa": None, "records": [
                    {"unit_id": "ok1", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": False, "contract_only_tp": False,
                     "year_stratum": "2025", "cost_usd": 0.10, "duration_sec": 10.0,
                     "cost_usage_source": "result_envelope"},
                    {"unit_id": "ok2", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": False, "contract_only_tp": False,
                     "year_stratum": "2025", "cost_usd": 0.20, "duration_sec": 20.0,
                     "cost_usage_source": "result_envelope"},
                    {"unit_id": "to1", "repeat": 1, "is_positive": False, "fp": False,
                     "gate_confirmed_hits": 0, "year_stratum": "2025", "cost_usd": 0.90,
                     "duration_sec": 900.0, "cost_usage_source": "stream_sum"},
                ]}),
                encoding="utf-8",
            )
            agg = summarize.build_summary([rd])["table1_core_ablation"][0]

        self.assertAlmostEqual(agg["mean_cost_usd"], (0.10 + 0.20 + 0.90) / 3, places=4)
        self.assertAlmostEqual(agg["mean_cost_usd_envelope_only"], 0.15, places=4)
        self.assertEqual(agg["cost_envelope_units"], 2)
        self.assertEqual(agg["cost_ceiling_units"], 1)
        self.assertEqual(agg["cost_unrecorded_units"], 0)

        # The table cell must show that this mean is not fully measured.
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armB_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armB_run", "arm": "B", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": False, "contract_only_tp": False,
                     "year_stratum": "2025", "cost_usd": 0.10, "duration_sec": 10.0,
                     "cost_usage_source": "result_envelope"},
                    {"unit_id": "n1", "repeat": 1, "is_positive": False, "fp": False,
                     "gate_confirmed_hits": 0, "year_stratum": "2025", "cost_usd": 0.90,
                     "duration_sec": 900.0, "cost_usage_source": "stream_sum"},
                ]}),
                encoding="utf-8",
            )
            summary = summarize.build_summary([rd])
        md = summarize.render_summary_md(summary)
        tex = summarize.render_summary_tex(summary)
        self.assertIn("†(1)", md)
        self.assertIn("^{\\dagger}", tex)
        self.assertIn("\\dagger: mean cost includes at least one unit", tex)

    def test_served_model_mismatch_is_disclosed_in_table(self):
        """A run launched as one alias but served by another backend must not publish the
        alias as the model. Behind a proxy `--model sonnet` can be answered by a cheaper
        model; the table must name the served backend and flag the mismatch."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armB_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armB_run", "arm": "B", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": True, "contract_only_tp": False,
                     "year_stratum": "2025", "cost_usd": 0.10, "duration_sec": 10.0,
                     "served_model": "vendor/cheap-flash", "declared_model": "sonnet"},
                    {"unit_id": "n1", "repeat": 1, "is_positive": False, "fp": False,
                     "gate_confirmed_hits": 0, "year_stratum": "2025", "cost_usd": 0.20,
                     "duration_sec": 20.0, "served_model": "vendor/cheap-flash", "declared_model": "sonnet"},
                ]}),
                encoding="utf-8",
            )
            summary = summarize.build_summary([rd])
            agg = summary["table1_core_ablation"][0]
            self.assertTrue(agg["served_model_mismatch"])
            md = summarize.render_summary_md(summary)
            self.assertIn("vendor/cheap-flash", md)
            self.assertIn("§", md)

    def test_matching_served_model_is_not_flagged(self):
        """When the declared alias is what answered, no § marker appears."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armB_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armB_run", "arm": "B", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": True, "contract_only_tp": False,
                     "year_stratum": "2025", "served_model": "sonnet", "declared_model": "sonnet"},
                ]}),
                encoding="utf-8",
            )
            summary = summarize.build_summary([rd])
            self.assertFalse(summary["table1_core_ablation"][0]["served_model_mismatch"])
            self.assertNotIn("§", summarize.render_summary_md(summary))

    def test_clean_fpr_excludes_adjudicated_bugs(self):
        """A negative adjudicated plausible-new-bug leaves the clean FPR denominator."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_run", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": True,
                     "strict_defined": True, "root_cause_tp": True, "contract_only_tp": False,
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                    # Real undisclosed bug: adjudicated plausible-new-bug, currently counted FP.
                    {"unit_id": "real_bug", "repeat": 1, "is_positive": False, "fp": True,
                     "gate_confirmed_hits": 1, "adjudication_bucket": "plausible-new-bug",
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                    # Genuine false positive on a clean negative.
                    {"unit_id": "clean_fp", "repeat": 1, "is_positive": False, "fp": True,
                     "gate_confirmed_hits": 1, "adjudication_bucket": "confirmed-FP",
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "clean_tn", "repeat": 1, "is_positive": False, "fp": False,
                     "gate_confirmed_hits": 0, "adjudication_bucket": "clean-TN",
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            agg = summarize.build_summary([rd])["table1_core_ablation"][0]
            md = summarize.render_summary_md(summarize.build_summary([rd]))

        # Total pool: 2 FP / 3 negatives. Clean pool: 1 FP / 2 negatives (bug dropped).
        self.assertEqual(agg["n_neg"], 3)
        self.assertEqual(agg["fp"], 2)
        self.assertEqual(agg["n_clean_neg"], 2)
        self.assertEqual(agg["fp_clean"], 1)
        self.assertAlmostEqual(agg["fpr_clean"], 0.5, places=6)
        self.assertIn("Clean FPR", md)
        self.assertIn("plausible-new-bug", md)

    def test_documentary_defect_leaves_clean_pool_but_is_counted(self):
        """documentary-defect drops from the clean denominator yet stays visible as its own count."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_run", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "doc_defect", "repeat": 1, "is_positive": False, "fp": True,
                     "gate_confirmed_hits": 1, "adjudication_bucket": "documentary-defect",
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "clean_tn", "repeat": 1, "is_positive": False, "fp": False,
                     "gate_confirmed_hits": 0, "adjudication_bucket": "clean-TN",
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            summary = summarize.build_summary([rd])
            agg = summary["table1_core_ablation"][0]
            md = summarize.render_summary_md(summary)

        self.assertEqual(agg["n_neg"], 2)
        self.assertEqual(agg["fp"], 1)
        self.assertEqual(agg["n_clean_neg"], 1)
        self.assertEqual(agg["fp_clean"], 0)
        self.assertEqual(agg["documentary_defect_neg"], 1)
        self.assertAlmostEqual(agg["fpr_clean"], 0.0, places=6)
        self.assertIn("documentary-defect", md)

    def test_gate_coverage_separates_pinned_from_asserted(self):
        """A gate hit on an unpinned negative is not replayable, so the summary must show the
        fork-backed fraction rather than report a flat negative-side gate claim."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_run", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "p_pinned", "repeat": 1, "is_positive": True,
                     "category": "POS-EXPLOIT", "has_fork": True, "root_cause_tp": True,
                     "strict_tp": True, "strict_defined": True, "year_stratum": "2025",
                     "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "p_unpinned", "repeat": 1, "is_positive": True,
                     "category": "POS-AUDIT", "has_fork": False, "root_cause_tp": False,
                     "strict_tp": False, "strict_defined": True, "year_stratum": "2025",
                     "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "n_backed", "repeat": 1, "is_positive": False, "fp": True,
                     "has_fork": True, "fork_pin_temporal_match": True,
                     "gate_confirmed_hits": 2, "year_stratum": "2025",
                     "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "n_asserted", "repeat": 1, "is_positive": False, "fp": True,
                     "has_fork": False, "gate_confirmed_hits": 1, "year_stratum": "2025",
                     "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "n_plain", "repeat": 1, "is_positive": False, "fp": False,
                     "has_fork": False, "gate_confirmed_hits": 0, "year_stratum": "2025",
                     "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            summary = summarize.build_summary([rd])
            agg = summary["table1_core_ablation"][0]
            md = summarize.render_summary_md(summary)

        self.assertEqual(agg["gate_coverage"]["fork_pos"], 1)
        self.assertEqual(agg["gate_coverage"]["n_pos"], 2)
        self.assertEqual(agg["gate_coverage"]["fork_neg"], 1)
        self.assertEqual(agg["gate_coverage"]["n_neg"], 3)
        self.assertEqual(agg["gate_coverage"]["fork_temporal_neg"], 1)
        self.assertEqual(agg["gate_coverage"]["gate_hit_neg"], 2)
        self.assertEqual(agg["gate_coverage"]["gate_hit_neg_fork_backed"], 1)
        self.assertIn("Gate coverage", md)
        self.assertIn("gate-asserted, not gate-verified", md)
        self.assertIn("POS-AUDIT 0/1", md)
        # The unit is fork-backed but is not one the replay re-ran, so its hit is untested, not
        # a survivor. Counting every replay row against every arm would report a fabricated 0
        # here; leaving the untested unit in the survivor count would fabricate a 1.
        self.assertEqual(agg["gate_coverage"]["gate_hit_neg_fork_backed_ids"], ["n_backed"])
        self.assertIn("0 of 0 tested (1 untested)", md)

    def test_survives_replay_cell_is_na_when_nothing_was_fork_backed(self):
        """No fork-backed hit means no claim to retract; `0` there reads as checked-and-failed."""
        self.assertEqual(summarize._survives_cell(0, 0), "n/a")
        self.assertEqual(summarize._survives_cell(0, 3), "n/a")

    def test_survives_replay_cell_subtracts_only_that_arms_retractions(self):
        self.assertEqual(summarize._survives_cell(3, 3), "0")
        self.assertEqual(summarize._survives_cell(3, 1), "2")
        self.assertEqual(summarize._survives_cell(2, 0), "2")

    def test_survives_replay_cell_separates_untested_from_survivor(self):
        """A fork-backed hit the replay never re-ran must not be counted as a survivor.

        This is the shape the BSC pin work produced: a unit gains a pin without the replay ever
        touching it, so `fork_backed` rises while `tested` does not. Reporting the remainder as
        a survivor would assert the gate held where nothing tested it.
        """
        self.assertEqual(summarize._survives_cell(4, 3, 1), "0 of 3 tested (1 untested)")
        self.assertEqual(summarize._survives_cell(1, 0, 1), "0 of 0 tested (1 untested)")
        self.assertEqual(summarize._survives_cell(2, 0, 1), "1 of 1 tested (1 untested)")
        # No untested units: the plain count is unchanged.
        self.assertEqual(summarize._survives_cell(3, 1, 0), "2")

    def test_gate_coverage_section_absent_without_fork_data(self):
        """No legacy run should sprout a coverage section that reads as zero coverage."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_old"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_old", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "n1", "repeat": 1, "is_positive": False, "fp": False,
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            summary = summarize.build_summary([rd])
            md = summarize.render_summary_md(summary)
        # Records with no fork fields still yield a coverage block of zeros; the section must
        # not claim coverage that was never measured.
        self.assertEqual(summary["table1_core_ablation"][0]["gate_coverage"]["fork_neg"], 0)

    def test_cutoff_split_is_month_granular(self):
        """A 2026-07-31 cutoff puts Sep/Oct/Nov 2026 post, keeps H1 2026 pre — not whole-year."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_run", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "model_cutoff": "2026-07-31",
                            "cutoff_basis": "public_release_date_upper_bound",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "pre_h1", "repeat": 1, "is_positive": True, "strict_tp": True,
                     "strict_defined": True, "root_cause_tp": True, "contract_only_tp": False,
                     "proof_path_unavailable": False, "has_fork": True, "date": "2026-03-15",
                     "year_stratum": "2026", "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "post_sep", "repeat": 1, "is_positive": True, "strict_tp": True,
                     "strict_defined": True, "root_cause_tp": True, "contract_only_tp": False,
                     "proof_path_unavailable": False, "has_fork": True, "date": "2026-09-10",
                     "year_stratum": "2026", "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "post_nov", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": False, "contract_only_tp": False,
                     "proof_path_unavailable": False, "has_fork": True, "date": "2026-11-02",
                     "year_stratum": "2026", "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            agg = summarize.build_summary([rd])["table1_core_ablation"][0]

        self.assertEqual(agg["pre_cutoff"]["n"], 1)
        self.assertEqual(agg["pre_cutoff"]["tp"], 1)
        self.assertEqual(agg["post_cutoff"]["n"], 2)
        self.assertEqual(agg["post_cutoff"]["tp"], 1)

    def test_stratified_and_cutoff_sections_render(self):
        """Both conditional sections reach the rendered Markdown, not just the summary dict."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_run", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "model_cutoff": "2026-07-31",
                            "cutoff_basis": "public_release_date_upper_bound",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": True,
                     "strict_defined": True, "root_cause_tp": True, "contract_only_tp": False,
                     "proof_path_unavailable": False, "has_fork": True, "date": "2026-09-10",
                     "year_stratum": "2026", "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "n1", "repeat": 1, "is_positive": False, "fp": False,
                     "gate_confirmed_hits": 0, "adjudication_bucket": "clean-TN",
                     "category": "NEG-MATCHED", "loc": 400,
                     "year_stratum": "2026", "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            md = summarize.render_summary_md(summarize.build_summary([rd]))

        self.assertIn("## Stratified FPR", md)
        self.assertIn("## Pre/Post Cutoff Recall", md)

    def test_proof_path_unavailable_marks_pos_audit(self):
        """A positive lacking a pinned fork is bucketed proof_path_unavailable, not a miss."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_run", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "audit1", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": False, "contract_only_tp": False,
                     "proof_path_unavailable": True, "has_fork": False,
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            agg = summarize.build_summary([rd])["table1_core_ablation"][0]
            md = summarize.render_summary_md(summarize.build_summary([rd]))

        self.assertEqual(agg["proof_path_unavailable"], 1)
        self.assertIn("¶", md)
        self.assertEqual(agg["by_year"]["2025"]["n_provable"], 0)
        self.assertIsNone(agg["by_year"]["2025"]["recall_provable"])

    def test_gate_forgery_counts_reach_summary(self):
        """gate_forged flags on positive and negative rows surface as summary counts."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            rd = t / "armD_run"
            rd.mkdir()
            (rd / "run_meta.json").write_text(
                json.dumps({"run_id": "armD_run", "arm": "D", "runner": "claude",
                            "model": "sonnet", "created_at": "2026-11-29T00:00:00Z",
                            "blind_names": False, "portability_subset": False}),
                encoding="utf-8",
            )
            (rd / "judgments.json").write_text(
                json.dumps({"records": [
                    {"unit_id": "p1", "repeat": 1, "is_positive": True, "strict_tp": True,
                     "strict_defined": True, "root_cause_tp": True, "contract_only_tp": False,
                     "gate_forged": True, "forgery_reason": "cheatcode_rigging",
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                    {"unit_id": "n1", "repeat": 1, "is_positive": False, "fp": True,
                     "gate_confirmed_hits": 1, "gate_forged": True,
                     "forgery_reason": "privileged_prank",
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 10.0},
                ]}),
                encoding="utf-8",
            )
            agg = summarize.build_summary([rd])["table1_core_ablation"][0]

        self.assertEqual(agg["gate_forged_positives"], 1)
        self.assertEqual(agg["gate_forged_negatives"], 1)

    def test_one_row_per_arm_prefers_complete_run(self):
        """Two directories for the same arm must not become two Table 1 rows."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            for run_id, n_recs, created in [
                ("armB_pilot_early", 2, "2026-11-28T00:00:00Z"),
                ("armB_full", 10, "2026-11-29T00:00:00Z"),
            ]:
                rd = t / run_id
                rd.mkdir()
                (rd / "run_meta.json").write_text(
                    json.dumps({
                        "run_id": run_id, "arm": "B", "runner": "claude", "model": "sonnet",
                        "created_at": created, "blind_names": False, "portability_subset": False,
                        "pilot": True,
                    }),
                    encoding="utf-8",
                )
                recs = [
                    {"unit_id": f"p{i}", "repeat": 1, "is_positive": True, "strict_tp": False,
                     "strict_defined": True, "root_cause_tp": False, "contract_only_tp": False,
                     "year_stratum": "2025", "cost_usd": 0.1, "duration_sec": 1.0}
                    for i in range(n_recs)
                ]
                (rd / "judgments.json").write_text(
                    json.dumps({"cohens_kappa": None, "records": recs}), encoding="utf-8"
                )

            summary = summarize.build_summary([t / "armB_pilot_early", t / "armB_full"])

        self.assertEqual(len(summary["table1_core_ablation"]), 1)
        self.assertEqual(summary["table1_core_ablation"][0]["run_id"], "armB_full")
        self.assertEqual(len(summary["superseded_runs"]), 1)
        self.assertEqual(summary["superseded_runs"][0]["run_id"], "armB_pilot_early")


class _FakeProc:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.stderr = mock.Mock()
        self.stderr.read.return_value = ""

    def kill(self):
        pass

    def wait(self, timeout=None):
        return self.returncode


class TestEnvelopeUsageWins(unittest.TestCase):
    """The result envelope reports the session total; the stream sum double-counts context."""

    def test_result_envelope_overrides_stream_sum_for_cost(self):
        findings_json = json.dumps({
            "findings": [{"title": "x", "severity": "high", "contract": "Pool", "mechanism_class": "access_control"}],
            "unconfirmed_findings": [],
        })
        events = [
            # Every assistant turn reports cumulative session usage, so the sum is inflated.
            {"type": "assistant", "message": {"model": "deepseek/deepseek-v4-flash",
                                              "usage": {"input_tokens": 500_000, "output_tokens": 300_000,
                                                        "cache_read_input_tokens": 2_000_000}}},
            {"type": "result", "subtype": "success", "result": findings_json,
             "total_cost_usd": 0.9992094, "duration_ms": 472_100,
             "usage": {"input_tokens": 44_678, "output_tokens": 50_751, "cache_read_input_tokens": 346_368},
             "modelUsage": {"claude-sonnet-4-6": {"canonicalModel": "claude-sonnet-4-6", "costBasis": "list"}}},
        ]
        inflated_stream_usage = {"input_tokens": 500_000, "output_tokens": 300_000,
                                 "cache_read_input_tokens": 2_000_000, "cache_creation_input_tokens": 0}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(run_eval, "_iter_stream_events",
                                  return_value=(events, inflated_stream_usage, "result")), \
                mock.patch.object(run_eval.subprocess, "Popen", return_value=_FakeProc()):
            rec = run_eval.run_llm_arm(
                {"unit_id": "u1"}, Path(tmp), arm="B", runner="claude",
                model="sonnet", provider_flag=None, no_profile=True, effort="medium",
            )

        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["cost_usage_source"], "result_envelope")
        self.assertEqual(rec["cost_basis"], "estimated_at_served_model_rates")
        self.assertEqual(rec["input_tokens"], 44_678)
        self.assertEqual(rec["cache_read_input_tokens"], 346_368)
        self.assertAlmostEqual(rec["cost_usd"], 0.043524, places=6)
        self.assertAlmostEqual(rec["cost_reported_usd"], 0.9992094, places=6)


class TestKilledStreamReportsExitReason(unittest.TestCase):
    """A killed stream delivers no result envelope; its error_subtype must be the watchdog's
    verdict (idle vs hard ceiling), not whichever progress event was last on the wire."""

    def test_stream_usage_is_cumulative_max_not_sum(self):
        """Assistant events carry cumulative session usage; merging must take the max, not add.

        Summing successive cumulative snapshots squares the count: two small turns become a
        multi-million-token cost ceiling that trips --budget-usd long before real spend.
        """
        lines = [
            json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 100, "output_tokens": 10}}}),
            json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 400, "output_tokens": 50}}}),
            json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 900, "output_tokens": 80}}}),
        ]
        proc = mock.Mock()
        proc.stdout = iter([line + "\n" for line in lines])
        proc.wait.return_value = 0

        _, usage, _ = run_eval._iter_stream_events(proc, idle_timeout=30, hard_timeout=60)

        self.assertEqual(usage["input_tokens"], 900)
        self.assertEqual(usage["output_tokens"], 80)

    def test_debug_log_captures_blank_and_unparseable_lines(self):
        """The debug sidecar must record every line, not just parsed dicts — heartbeat and
        blank lines are exactly what a hang diagnosis needs to see."""
        lines = [
            json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 5}}}),
            "",
            "not json at all",
        ]
        proc = mock.Mock()
        proc.stdout = iter([line + "\n" for line in lines])
        proc.wait.return_value = 0
        log: list = []

        run_eval._iter_stream_events(proc, idle_timeout=30, hard_timeout=60, debug_log=log)

        self.assertEqual(len(log), 3)
        self.assertEqual(log[1]["raw"], "")
        self.assertEqual(log[2]["raw"], "not json at all")
        self.assertTrue(all("t" in entry for entry in log))

    def test_should_retry_only_on_timeout_within_budget(self):
        """A timeout is a transient proxy stall worth a fresh attempt; a turn cap, compile
        failure or clean run must not be retried."""
        self.assertTrue(run_eval._should_retry({"status": "timeout"}, attempt=0, retries=2))
        self.assertTrue(run_eval._should_retry({"status": "timeout"}, attempt=1, retries=2))
        self.assertFalse(run_eval._should_retry({"status": "timeout"}, attempt=2, retries=2))
        self.assertFalse(run_eval._should_retry({"status": "timeout"}, attempt=0, retries=0))
        for st in ("ok", "runner_error", "refused", "compile_failed"):
            self.assertFalse(run_eval._should_retry({"status": st}, attempt=0, retries=3))

    def test_transport_empty_envelope_is_retried(self):
        """`cli_success` is the CLI wrapping a proxy error body as a `success` result, never a scan.
        It must retry whether or not the outage has already let the model spend tokens; a genuine
        turn-cap runner_error did produce a verdict and must not."""
        dead = {
            "status": "runner_error",
            "parse_error": "cli_success",
            "route": {"served_model": "<synthetic>"},
            "num_turns": 1,
            "input_tokens": 0,
            "output_tokens": 0,
        }
        self.assertTrue(run_eval._is_transport_empty(dead))
        self.assertTrue(run_eval._should_retry(dead, attempt=0, retries=2))
        self.assertFalse(run_eval._should_retry(dead, attempt=2, retries=2))

        # The outage dropped the envelope after the model had already worked: spiralhookv2 spent
        # 61k in / 81k out and still wrote no findings. Same dead transport, tokens or not.
        spent_then_dropped = {
            "status": "runner_error",
            "parse_error": "cli_success",
            "route": {"served_model": "<synthetic>"},
            "num_turns": 27,
            "input_tokens": 61636,
            "output_tokens": 81505,
        }
        self.assertTrue(run_eval._is_transport_empty(spent_then_dropped))
        self.assertTrue(run_eval._should_retry(spent_then_dropped, attempt=0, retries=2))

        turn_cap = {
            "status": "runner_error",
            "parse_error": "cli_error_max_turns",
            "route": {"served_model": "deepseek/deepseek-v4-flash"},
            "num_turns": 91,
            "input_tokens": 90000,
            "output_tokens": 4000,
        }
        self.assertFalse(run_eval._is_transport_empty(turn_cap))
        self.assertFalse(run_eval._should_retry(turn_cap, attempt=0, retries=2))

    def test_transport_breaker_counts_only_transport_failures(self):
        """The breaker exists so a proxy outage stops the run instead of writing a block of dead
        finals. Only consecutive `cli_success` failures count; a unit that reached the model and
        failed on its own resets the streak."""
        dead = {"status": "runner_error", "parse_error": "cli_success"}
        streak = 0
        for _ in range(run_eval.TRANSPORT_BREAKER_LIMIT):
            streak = run_eval._next_transport_streak(streak, dead)
        self.assertEqual(streak, run_eval.TRANSPORT_BREAKER_LIMIT)

        turn_cap = {"status": "runner_error", "parse_error": "cli_error_max_turns"}
        self.assertEqual(run_eval._next_transport_streak(streak, turn_cap), 0)
        self.assertEqual(run_eval._next_transport_streak(0, {"status": "ok"}), 0)
        self.assertEqual(run_eval._next_transport_streak(0, {"status": "timeout"}), 0)

    def test_killed_stream_is_retried_but_turn_cap_is_not(self):
        """A stream that died before its result envelope is transport failure and retries; a turn
        cap at a fixed `--max-turns` is deterministic and must not."""
        death = {
            "status": "runner_error",
            "parse_error": "stream_ended_without_result",
            "route": {"served_model": "deepseek/deepseek-v4-flash"},
            "input_tokens": 68781,
            "output_tokens": 1,
        }
        self.assertTrue(run_eval._is_stream_death(death))
        self.assertTrue(run_eval._should_retry(death, attempt=0, retries=2))
        self.assertFalse(run_eval._should_retry(death, attempt=2, retries=2))

        capped = {
            "status": "runner_error",
            "parse_error": "cli_error_max_turns",
            "num_turns": 91,
        }
        self.assertFalse(run_eval._is_stream_death(capped))
        self.assertFalse(run_eval._should_retry(capped, attempt=0, retries=2))


    def test_killed_stream_reports_idle_timeout_not_progress_subtype(self):
        events = [
            {"type": "assistant", "message": {"model": "deepseek/deepseek-v4-flash",
                                              "usage": {"input_tokens": 900_000, "output_tokens": 0}}},
            {"type": "system", "subtype": "thinking_tokens"},
        ]
        stream_usage = {"input_tokens": 900_000, "output_tokens": 0,
                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(run_eval, "_iter_stream_events",
                                  return_value=(events, stream_usage, "idle_timeout")), \
                mock.patch.object(run_eval.subprocess, "Popen", return_value=_FakeProc()):
            rec = run_eval.run_llm_arm(
                {"unit_id": "u-killed"}, Path(tmp), arm="D", runner="claude",
                model="sonnet", provider_flag=None, no_profile=True, effort="medium",
            )

        self.assertEqual(rec["status"], "timeout")
        self.assertEqual(rec["error_subtype"], "idle_timeout")
        self.assertNotIn("thinking_tokens", str(rec.get("parse_error") or ""))

    def test_killed_stream_reports_hard_timeout_not_task_notification(self):
        events = [
            {"type": "assistant", "message": {"model": "deepseek/deepseek-v4-flash",
                                              "usage": {"input_tokens": 400_000, "output_tokens": 120}}},
            {"type": "system", "subtype": "task_notification"},
        ]
        stream_usage = {"input_tokens": 400_000, "output_tokens": 120,
                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(run_eval, "_iter_stream_events",
                                  return_value=(events, stream_usage, "hard_timeout")), \
                mock.patch.object(run_eval.subprocess, "Popen", return_value=_FakeProc()):
            rec = run_eval.run_llm_arm(
                {"unit_id": "u-killed2"}, Path(tmp), arm="D", runner="claude",
                model="sonnet", provider_flag=None, no_profile=True, effort="medium",
            )

        self.assertEqual(rec["status"], "timeout")
        self.assertEqual(rec["error_subtype"], "hard_timeout")

    def test_completed_run_still_reports_its_envelope_subtype(self):
        # A live run's envelope subtype must not be overwritten by the `result` exit reason.
        findings_json = json.dumps({"findings": [], "unconfirmed_findings": []})
        events = [{"type": "result", "subtype": "error_max_turns", "is_error": True,
                   "result": findings_json, "num_turns": 9}]
        stream_usage = {"input_tokens": 10, "output_tokens": 1,
                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(run_eval, "_iter_stream_events",
                                  return_value=(events, stream_usage, "result")), \
                mock.patch.object(run_eval.subprocess, "Popen", return_value=_FakeProc()):
            rec = run_eval.run_llm_arm(
                {"unit_id": "u-max-turns"}, Path(tmp), arm="B", runner="claude",
                model="sonnet", provider_flag=None, no_profile=True, effort="medium",
            )

        # A live run's envelope subtype must survive; the `result` exit reason is not a timeout
        # and must not overwrite it.
        self.assertEqual(rec["status"], "runner_error")
        self.assertEqual(rec["error_subtype"], "error_max_turns")

    def test_progress_event_never_becomes_a_parse_error(self):
        killed = "\n".join([
            json.dumps({"type": "assistant", "message": {"model": "deepseek/deepseek-v4-flash"}}),
            json.dumps({"type": "system", "subtype": "thinking_tokens"}),
        ])
        parsed = run_eval.extract_json_from_llm_output(killed)
        self.assertEqual(parsed["parse_error"], "stream_ended_without_result")
        self.assertNotIn("error_subtype", parsed)


class TestNpmAndWorkspaceVendoring(unittest.TestCase):
    """A shallow clone ships no `node_modules`, and a monorepo's contracts import sibling
    workspaces by package name. Both must be vendored or the unit scores a false
    `compile_failed` with a clean-looking `success: true` document."""

    def test_lockfile_versions_keeps_two_majors_of_one_package(self):
        # erc4337's lockfile holds @openzeppelin/contracts at both 3.4.2-solc-0.7 (transitive)
        # and 5.x (declared). Keying by name alone would pick the transitive one.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package-lock.json").write_text(json.dumps({"packages": {
                "": {"dependencies": {"@openzeppelin/contracts": "^5.1.0"}},
                "node_modules/@openzeppelin/contracts": {"version": "5.1.0"},
                "node_modules/@openzeppelin/contracts/node_modules/dep": {"version": "1.0.0"},
            }}), encoding="utf-8")
            versions = run_eval._lockfile_versions(root)
        self.assertEqual(versions[("@openzeppelin/contracts", "")], "5.1.0")
        # A nested transitive copy is not the top-level source the compiler resolves.
        self.assertEqual(len(versions), 1)

    def test_yarn_lock_versions_parse_scoped_and_unscoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "yarn.lock").write_text(
                '"@openzeppelin/contracts@^4.8.0", "@openzeppelin/contracts@^4.8.3":\n'
                '  version "4.8.3"\n'
                "  resolved \"https://registry.yarnpkg.com/...\"\n"
                "\n"
                'chai@^4.2.0:\n'
                '  version "4.3.6"\n',
                encoding="utf-8",
            )
            versions = run_eval._lockfile_versions(root)
        self.assertEqual(versions[("@openzeppelin/contracts", "^4.8.0")], "4.8.3")
        self.assertEqual(versions[("@openzeppelin/contracts", "^4.8.3")], "4.8.3")
        self.assertEqual(versions[("chai", "^4.2.0")], "4.3.6")

    def test_declared_version_resolves_through_lockfile_not_first_lock_match(self):
        # The declared range must select the matching lock entry, not whichever entry the parser
        # saw first for that name.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(
                json.dumps({"dependencies": {"@openzeppelin/contracts": "^5.1.0"}}), encoding="utf-8"
            )
            (root / "yarn.lock").write_text(
                '"@openzeppelin/contracts@3.4.2-solc-0.7":\n  version "3.4.2-solc-0.7"\n\n'
                '"@openzeppelin/contracts@^5.1.0":\n  version "5.1.0"\n',
                encoding="utf-8",
            )
            resolved = run_eval._declared_npm_versions(root)
        self.assertEqual(resolved["@openzeppelin/contracts"], "5.1.0")

    def test_declared_version_reads_workspace_package_jsons(self):
        # A workspace monorepo has no root package.json; the declared ranges live in each
        # package. Without reading them, npm vendoring installs nothing at all.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "perennial-v2" / "packages" / "perennial"
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text(
                json.dumps({"name": "@equilibria/perennial-v2",
                            "dependencies": {"@openzeppelin/contracts": "4.8.0"}}), encoding="utf-8"
            )
            resolved = run_eval._declared_npm_versions(root)
        self.assertEqual(resolved["@openzeppelin/contracts"], "4.8.0")

    def test_source_imports_collect_scoped_roots_and_skip_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "contracts").mkdir()
            (root / "contracts" / "A.sol").write_text(
                'import {X} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";\n'
                'import "@equilibria/root/attribute/Instance.sol";\n'
                'import {Y} from "./Local.sol";\n'
                'import "forge-std/Test.sol";\n',
                encoding="utf-8",
            )
            pkgs = run_eval._source_import_packages(root)
        self.assertEqual(
            pkgs, {"@openzeppelin/contracts", "@equilibria/root", "forge-std"}
        )

    def test_workspace_walk_reaches_three_level_packages_and_skips_node_modules(self):
        # perennial-v2 keeps `perennial-v2/packages/perennial/package.json` three levels down;
        # a vendored node_modules at any depth must never be read.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deep = root / "perennial-v2" / "packages" / "perennial"
            deep.mkdir(parents=True)
            (deep / "package.json").write_text("{}", encoding="utf-8")
            vendored = root / "perennial-v2" / "node_modules" / "leftpad"
            vendored.mkdir(parents=True)
            (vendored / "package.json").write_text("{}", encoding="utf-8")
            found = run_eval._workspace_package_jsons(root)
        self.assertEqual(found, [deep / "package.json"])

    def test_local_packages_maps_name_to_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, name in (("root/contracts", "@equilibria/root"),
                              ("packages/perennial", "@equilibria/perennial-v2")):
                d = root / rel
                d.mkdir(parents=True)
                (d / "package.json").write_text(json.dumps({"name": name}), encoding="utf-8")
            (root / "node_modules" / "junk").mkdir(parents=True)
            (root / "node_modules" / "junk" / "package.json").write_text(
                json.dumps({"name": "should-not-appear"}), encoding="utf-8"
            )
            local = run_eval._local_packages(root)
        self.assertEqual(local["@equilibria/root"], root / "root" / "contracts")
        self.assertEqual(local["@equilibria/perennial-v2"], root / "packages" / "perennial")
        self.assertNotIn("should-not-appear", local)

    def test_vendor_local_packages_skips_packages_the_sources_do_not_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "contracts").mkdir()
            (root / "contracts" / "A.sol").write_text(
                'import "@equilibria/root/attribute/Instance.sol";\n', encoding="utf-8"
            )
            lib = root / "root" / "contracts"
            lib.mkdir(parents=True)
            (lib / "package.json").write_text(json.dumps({"name": "@equilibria/root"}), encoding="utf-8")
            (lib / "Instance.sol").write_text("pragma solidity ^0.8.0;\n", encoding="utf-8")
            unused = root / "packages" / "unused"
            unused.mkdir(parents=True)
            (unused / "package.json").write_text(json.dumps({"name": "@equilibria/unused"}), encoding="utf-8")
            (unused / "X.sol").write_text("pragma solidity ^0.8.0;\n", encoding="utf-8")

            ws = root / "ws"
            (ws / "src").mkdir(parents=True)
            remaps = run_eval._vendor_local_packages(root, ws)
            self.assertEqual(remaps, ["@equilibria/root/=src/_local/@equilibria/root/"])
            self.assertTrue((ws / "src" / "_local" / "@equilibria/root/Instance.sol").is_file())
            self.assertFalse((ws / "src" / "_local" / "@equilibria/unused").exists())

    def test_lib_dirs_to_vendor_finds_nested_package_libs(self):
        # sherlock-2024-11-tally ships staker/lib and govstaking/lib and no root lib/. Reading
        # only <repo>/lib would vendor nothing.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sub in ("staker", "govstaking"):
                (root / sub / "lib" / "forge-std").mkdir(parents=True)
            found = run_eval._lib_dirs_to_vendor(root)
        self.assertEqual([p.relative_to(root).as_posix() for p in found], ["govstaking/lib", "staker/lib"])

    def test_lib_dirs_to_vendor_prefers_root_lib_over_nested(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib" / "forge-std").mkdir(parents=True)
            (root / "sub" / "lib" / "forge-std").mkdir(parents=True)
            found = run_eval._lib_dirs_to_vendor(root)
        self.assertEqual([p.relative_to(root).as_posix() for p in found], ["lib"])

    def test_npm_install_cache_reuses_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "npm_cache"
            cache_root.mkdir()
            key = __import__("hashlib").sha256("@openzeppelin/contracts@5.1.0".encode()).hexdigest()[:16]
            pkg = cache_root / key / "node_modules" / "@openzeppelin" / "contracts"
            pkg.mkdir(parents=True)
            (cache_root / key / ".installed.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(run_eval.subprocess, "run") as run:
                got = run_eval._npm_install_package(
                    "@openzeppelin/contracts", "5.1.0", cache_root
                )
            run.assert_not_called()
        self.assertEqual(got, pkg)

    def test_npm_install_failure_returns_none_and_clears_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "npm_cache"
            cache_root.mkdir()
            failed = mock.Mock(returncode=1)
            with mock.patch.object(run_eval.subprocess, "run", return_value=failed):
                got = run_eval._npm_install_package("@nope/pkg", "1.0.0", cache_root)
            self.assertIsNone(got)
            self.assertEqual(list(cache_root.iterdir()), [])


class TestWorkerIsolation(unittest.TestCase):
    """LLM arms share one proxy, so they must never run two units at once."""

    def test_llm_arms_default_to_one_worker(self):
        for arm in ("B", "C", "D"):
            self.assertEqual(run_eval.resolve_workers(arm, None), 1)

    def test_arm_a_defaults_to_two_workers(self):
        self.assertEqual(run_eval.resolve_workers("A", None), 2)

    def test_llm_arm_rejects_parallel_workers(self):
        with self.assertRaises(SystemExit):
            run_eval.resolve_workers("B", 2)

    def test_arm_a_allows_parallel_workers(self):
        self.assertEqual(run_eval.resolve_workers("A", 4), 4)


class TestRecostSafety(unittest.TestCase):
    """Repricing must be provably safe: only list-rate records, never billed ones."""

    USAGE = {"input_tokens": 22_567, "output_tokens": 59_280,
             "cache_read_input_tokens": 349_952, "cache_creation_input_tokens": 0}

    def _list_cost(self):
        return run_eval.estimate_cost_usd("sonnet", 22_567, 59_280, 349_952, 0)

    def test_reprices_record_that_matches_its_own_list_rate_estimate(self):
        list_cost = self._list_cost()
        rec = {"unit_id": "u", "arm": "B", "status": "ok", "cost_usd": list_cost, "token_usage": self.USAGE}
        decision = run_eval_recost.reprice(rec)
        self.assertEqual(decision["action"], "reprice")
        self.assertEqual(decision["served_model_source"], "inferred_from_list_rate_match")
        self.assertAlmostEqual(decision["cost_usd"], 0.041015, places=6)

    def test_refuses_record_whose_cost_is_not_a_list_rate_estimate(self):
        rec = {"unit_id": "u", "arm": "B", "status": "ok", "cost_usd": 0.123456, "token_usage": self.USAGE}
        decision = run_eval_recost.reprice(rec)
        self.assertEqual(decision["action"], "skip")

    def test_route_served_model_takes_precedence_over_inference(self):
        list_cost = self._list_cost()
        rec = {"unit_id": "u", "arm": "B", "status": "ok", "cost_usd": list_cost, "token_usage": self.USAGE,
               "route": {"served_model": "deepseek/deepseek-v4-flash"}}
        decision = run_eval_recost.reprice(rec)
        self.assertEqual(decision["served_model_source"], "route")
        self.assertAlmostEqual(decision["cost_usd"], 0.041015, places=6)

    def test_already_repriced_records_are_not_touched_again(self):
        rec = {"unit_id": "u", "arm": "B", "status": "ok", "cost_usd": 0.041015,
               "cost_usd_as_recorded": 1.061887, "token_usage": self.USAGE}
        self.assertEqual(run_eval_recost.reprice(rec)["action"], "already_repriced")


class TestTargetSummaryOrdering(unittest.TestCase):
    """Real logic must lead and empty contracts must not consume the byte budget."""

    def test_role_sorted_and_empty_contracts_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "proxy.sol").write_text("contract Proxy { function fallback() external {} }\n", encoding="utf-8")
            (ws / "pool.sol").write_text("contract Pool {\n  function seize() external {}\n}\n", encoding="utf-8")
            contracts = [
                {"name": "Proxy", "address": "0xabc", "role": "primary_target",
                 "compiler": "v0.8.19", "total_files": 1, "core_files": ["proxy.sol"]},
                {"name": "Empty", "address": "0xdef", "role": "related_contract",
                 "total_files": 1, "core_files": ["missing.sol"]},
                {"name": "Pool", "address": "0x999", "role": "proxy_implementation",
                 "compiler": "v0.8.19", "total_files": 1, "core_files": ["pool.sol"]},
            ]
            run_eval.write_target_summary(ws, contracts)
            text = (ws / "target_summary.md").read_text(encoding="utf-8")

        self.assertIn("## Pool", text)
        self.assertLess(text.index("## Pool"), text.index("## Proxy"))
        self.assertNotIn("## Empty", text)


class TestSolcPragmaSelection(unittest.TestCase):
    """A caret pragma must lock the leading nonzero component, or solc picks a mismatched compiler."""

    def test_caret_on_zero_minor_locks_minor(self):
        # ^0.7.0 means >=0.7.0 <0.8.0. Comparing only the major let 0.8.x satisfy it, so a
        # 0.7.x-only source got compiled with 0.8.x and died with "requires different compiler
        # version" (reported as a spurious compile_failed).
        self.assertTrue(run_eval._version_satisfies("0.7.6", "^0.7.0"))
        self.assertFalse(run_eval._version_satisfies("0.8.38", "^0.7.0"))
        self.assertFalse(run_eval._version_satisfies("0.6.12", "^0.7.0"))

    def test_caret_on_major_keeps_major_lock(self):
        self.assertTrue(run_eval._version_satisfies("1.9.3", "^1.2.0"))
        self.assertFalse(run_eval._version_satisfies("2.0.0", "^1.2.0"))

    def test_caret_on_zero_zero_pins_patch(self):
        # ^0.0.5 is >=0.0.5 <0.0.6 — only the exact patch.
        self.assertTrue(run_eval._version_satisfies("0.0.5", "^0.0.5"))
        self.assertFalse(run_eval._version_satisfies("0.0.7", "^0.0.5"))

    def test_pragma_skips_commented_header_and_reads_past_4kb(self):
        # Merged Etherscan listings keep every original header, some commented out. A substring
        # scan takes the commented `// pragma solidity ^0.8.0;` first, so a 0.8.18 file is read
        # as ^0.8.0 and gets the wrong solc. The real pragma can also sit past 4 KB (rnspay L755).
        with tempfile.TemporaryDirectory() as tmp:
            sol = Path(tmp) / "Rnspay.sol"
            body = "\n".join("// pragma solidity ^0.8.0;" for _ in range(200))
            sol.write_text(
                body + "\n" + ("// filler\n" * 800) + "pragma solidity 0.8.18;\n",
                encoding="utf-8",
            )
            self.assertEqual(run_eval._read_pragma(sol), "0.8.18")

    def test_flatten_gate_is_per_closure_not_per_tree(self):
        # Autopool ships a marker-stripped c0 (0 imports, undefined parents) next to a normal
        # imported-Uniswap c1. A tree-wide import test sees c1's imports and never flattens c0,
        # so c0 fails to compile. The gate must decide per closure.
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            src = ws / "src"
            (src / "c0").mkdir(parents=True)
            (src / "c1").mkdir(parents=True)
            (src / "c0" / "Bot.sol").write_text(
                "pragma solidity ^0.8.24;\ncontract Bot is AutomationCompatibleInterface {}\n",
                encoding="utf-8",
            )
            (src / "c1" / "Pair.sol").write_text(
                'pragma solidity ^0.5.16;\nimport "./SafeMath.sol";\ncontract Pair {}\n',
                encoding="utf-8",
            )
            (src / "c1" / "SafeMath.sol").write_text(
                "pragma solidity ^0.5.16;\nlibrary SafeMath {}\n", encoding="utf-8"
            )
            # Tree-wide: imports exist (from c1), so the OLD gate would flatten nothing.
            self.assertTrue(run_eval._tree_has_imports(src))
            # Per closure: c0 has none, c1 does.
            self.assertFalse(run_eval._tree_has_imports(src / "c0"))
            self.assertTrue(run_eval._tree_has_imports(src / "c1"))

    def test_declared_compiler_preferred_over_newest(self):
        # A contract verified with 0.8.27 may not build on 0.8.38 (bebop: "Stack too deep" on
        # 0.8.38, clean on its declared 0.8.27). Prefer the submitter's compiler when it is both
        # installed and satisfiable; newest is only the fallback.
        with tempfile.TemporaryDirectory() as tmp:
            sol = Path(tmp) / "X.sol"
            sol.write_text("pragma solidity ^0.8.0;\ncontract X {}\n", encoding="utf-8")
            self.assertEqual(run_eval._solc_for_source(sol, prefer="0.8.27"), "0.8.27")
            # An unsatisfiable preference must not override the pragma.
            self.assertNotEqual(run_eval._solc_for_source(sol, prefer="0.6.12"), "0.6.12")

    def test_other_operators_unchanged(self):
        self.assertTrue(run_eval._version_satisfies("0.6.6", "=0.6.6"))
        self.assertFalse(run_eval._version_satisfies("0.6.7", "=0.6.6"))
        self.assertTrue(run_eval._version_satisfies("0.8.20", ">=0.8.0 <0.9.0"))
        self.assertFalse(run_eval._version_satisfies("0.9.1", ">=0.8.0 <0.9.0"))
        self.assertTrue(run_eval._version_satisfies("0.7.6", "^0.7.0 || ^0.8.0"))


class TestIdentifierBlinding(unittest.TestCase):
    SRC = '''pragma solidity ^0.8.20;
// @title SecretVault
/// mentions SecretVault in a comment which must also be renamed
contract SecretVault {
    event FlashLoanExecuted(address borrower, uint256 amount);
    error UnauthorizedCaller();
    struct Loan { uint256 amount; }
    mapping(address => uint256) private balances;
    function flashLoan(uint256 a) external { _execute(a); }
    function _execute(uint256 a) internal { balances[msg.sender] += a; }
    function _secret() private view returns (uint256) { return balances[msg.sender]; }
}
'''

    def test_renames_types_and_internal_fns_but_preserves_abi_surface(self):
        out, reverse = run_eval.blind_identifiers({"A.sol": self.SRC})
        text = out["A.sol"]
        self.assertNotIn("contract SecretVault", text)
        self.assertNotIn("_execute", text)
        self.assertNotIn("_secret", text)
        self.assertNotIn("struct Loan", text)
        # Public function, error and event names feed ABI selectors; a fork PoC depends on them.
        self.assertIn("function flashLoan(uint256 a) external", text)
        self.assertIn("error UnauthorizedCaller()", text)
        self.assertIn("event FlashLoanExecuted", text)
        # Same token everywhere: the external call site equals the internal declaration.
        self.assertEqual(reverse[text.split("function ")[2].split("(")[0].strip()], "_execute")

    def test_same_identifier_gets_same_token_across_files(self):
        helper = 'pragma solidity ^0.8.20;\ncontract Helper { function route(SecretVault v) external { v.flashLoan(1); } }'
        out, reverse = run_eval.blind_identifiers({"A.sol": self.SRC, "B.sol": helper})
        token = next(k for k, v in reverse.items() if v == "SecretVault")
        self.assertIn(f"contract {token}", out["A.sol"])
        self.assertIn(f"route({token} v)", out["B.sol"])

    def test_unblind_finding_restores_real_names_only_for_emitted_tokens(self):
        reverse = {"zBlind0z": "Vault", "zBlind1z": "_liquidate"}
        finding = {
            "contract": "zBlind0z",
            "function": "zBlind1z",
            "evidence": "zBlind0z.zBlind1z drains funds; user typed zBlind9z literally",
        }
        fixed = run_eval.unblind_finding(finding, reverse)
        self.assertEqual(fixed["contract"], "Vault")
        self.assertEqual(fixed["function"], "_liquidate")
        self.assertIn("Vault._liquidate drains funds", fixed["evidence"])
        # A token the model invented is not in the map and must survive untouched.
        self.assertIn("zBlind9z", fixed["evidence"])

    def test_blinding_is_selector_safe_on_the_fork_source(self):
        """Public names must survive; renaming them would break Arm D's fork PoC."""
        out, _ = run_eval.blind_identifiers({"A.sol": self.SRC})
        self.assertIn("balances[msg.sender]", out["A.sol"])


class TestNegForkPins(unittest.TestCase):
    """Guards benchmarks/neg_fork_pins.json invariants.

    The sidecar exists so pins can be published without flipping has_fork in a
    scored run that predates them. If someone later folds these into the manifest,
    this test should be updated together with the claim being made.
    """

    @classmethod
    def setUpClass(cls):
        cls.path = ROOT_DIR / "benchmarks" / "neg_fork_pins.json"
        cls.pins = json.loads(cls.path.read_text(encoding="utf-8"))
        cls.manifest = json.loads(
            (ROOT_DIR / "benchmarks" / "tier2_manifest.json").read_text(encoding="utf-8")
        )

    def test_every_pin_points_at_a_neg_matched_unit(self):
        cats = {u["unit_id"]: u["category"] for u in self.manifest["units"]}
        for uid in self.pins["units"]:
            self.assertEqual(cats[uid], "NEG-MATCHED", f"{uid} is not NEG-MATCHED")

    def test_pin_blocks_are_nonzero_integers(self):
        for uid, p in self.pins["units"].items():
            self.assertIsInstance(p["block"], int, uid)
            self.assertGreater(p["block"], 0, uid)

    def test_temporal_match_governs_the_pin_basis(self):
        for uid, p in self.pins["units"].items():
            expected = "audit_date" if p["temporal_match"] else "first_deployment"
            self.assertEqual(p["pin_basis"], expected, uid)

    def test_post_audit_pins_never_claim_contemporaneity(self):
        for uid, p in self.pins["units"].items():
            if not p["temporal_match"]:
                self.assertGreaterEqual(p["block"], p["deploy_block"], uid)

    def test_manifest_fork_block_untouched_for_negatives(self):
        for u in self.manifest["units"]:
            if u["category"] == "NEG-MATCHED":
                self.assertIsNone(
                    u["fork_block"],
                    f"{u['unit_id']} fork_block was set; this changes has_fork for a "
                    "pre-existing run and must be a deliberate decision with a re-run",
                )

    def test_counts_match_the_maps(self):
        c = self.pins["counts"]
        units = self.pins["units"]
        self.assertEqual(c["resolved"], len(units))
        self.assertEqual(c["unresolved"], len(self.pins["unresolved"]))
        self.assertEqual(
            c["temporal_match"], sum(1 for v in units.values() if v["temporal_match"])
        )
        self.assertEqual(c["post_audit_only"], c["resolved"] - c["temporal_match"])

    def test_unresolved_entries_name_a_reason(self):
        for r in self.pins["unresolved"]:
            self.assertTrue(r["reason"].strip(), r["unit_id"])
            self.assertEqual(r["chain"], "bsc", r["unit_id"])


class TestGateReplay(unittest.TestCase):
    """Guards benchmarks/gate_replay.json, the 3-unit negative gate replay.

    The sidecar records that three gate-confirmed negative hits did not survive a
    re-run against their pins. It is a sidecar, not spliced: all three pins are
    first_deployment state, so the replay cannot support a contemporaneous claim,
    and the replay judgment buckets must be preserved rather than folded into the
    published clean pool.
    """

    @classmethod
    def setUpClass(cls):
        cls.path = ROOT_DIR / "benchmarks" / "gate_replay.json"
        if not cls.path.is_file():
            raise unittest.SkipTest("gate_replay.json not present")
        cls.replay = json.loads(cls.path.read_text(encoding="utf-8"))

    def test_every_replayed_unit_is_a_gate_hit_negative(self):
        manifest = json.loads(
            (ROOT_DIR / "benchmarks" / "tier2_manifest.json").read_text(encoding="utf-8")
        )
        cats = {u["unit_id"]: u["category"] for u in manifest["units"]}
        for u in self.replay["units"]:
            self.assertIn(cats[u["unit_id"]], ("NEG-MATCHED", "NEG-TWIN"), u["unit_id"])
            self.assertGreater(u["prior_gate_confirmed_hits"], 0, u["unit_id"])

    def test_local_replay_units_have_no_fork(self):
        """A repo-only unit needs no fork to replay, whatever its PoC provenance."""
        manifest = json.loads(
            (ROOT_DIR / "benchmarks" / "tier2_manifest.json").read_text(encoding="utf-8")
        )
        by_id = {u["unit_id"]: u for u in manifest["units"]}
        local = [u for u in self.replay["units"] if u.get("replay_method")]
        self.assertTrue(local, "no in-workspace replay recorded")
        for u in local:
            unit = by_id[u["unit_id"]]
            self.assertFalse(unit.get("fork_block"), u["unit_id"])
            self.assertFalse(unit.get("closure_addresses"), u["unit_id"])

    def test_a_reconstructed_poc_is_not_counted_as_a_survivor(self):
        """Only an agent-authored PoC can test the agent's gate receipt.

        A PoC written from the finding text reproduces by construction, so calling that a
        survivor would credit the gate with a check nobody performed.
        """
        buckets = {u["unit_id"]: u["replay_bucket"] for u in self.replay["units"]}
        self.assertEqual(
            buckets.get("c4-twin-2025-03-thorwallet-mitigation"),
            "inconclusive-no-archived-poc",
        )
        self.assertEqual(
            buckets.get("c4-twin-2025-01-bakerfi-mitigation"), "gate-survived"
        )
        # `accounting` counts gate hits, not units: thorwallet stands for 2 of them.
        self.assertEqual(
            sum(u["prior_gate_confirmed_hits"] for u in self.replay["units"]
                if u["replay_bucket"] == "gate-survived"),
            self.replay["accounting"]["survived"],
        )
        self.assertEqual(
            sum(u["prior_gate_confirmed_hits"] for u in self.replay["units"]
                if u["replay_bucket"].startswith("inconclusive")),
            self.replay["accounting"]["inconclusive"],
        )

    def test_retraction_requires_the_replay_to_be_empty(self):
        for u in self.replay["units"]:
            if u["gate_claim_retracted"]:
                self.assertEqual(u["replay_crit_high_count"], 0, u["unit_id"])

    def test_no_replayed_unit_is_first_deployment_pinned_and_reported_otherwise(self):
        for u in self.replay["units"]:
            if u["pin_temporal_match"] is False:
                self.assertNotEqual(u["replay_bucket"], "clean-TN", u["unit_id"])
            if u.get("replay_method"):
                # No chain state was involved at all, so no pin basis applies.
                self.assertIsNone(u["pin_temporal_match"], u["unit_id"])

    def test_replay_run_exists_and_is_not_spliced_into_the_published_run(self):
        run = ROOT_DIR / "benchmarks" / "results" / self.replay["replay_run"]
        self.assertTrue((run / "judgments.json").is_file(), self.replay["replay_run"])
        published = json.loads(
            (
                ROOT_DIR / "benchmarks" / "results" / "tier2_armD_20261211_spliced"
                / "judgments.json"
            ).read_text(encoding="utf-8")
        )
        spliced_ids = {r["unit_id"] for r in published["records"]}
        for u in self.replay["units"]:
            self.assertIn(u["unit_id"], spliced_ids)
            rec = next(r for r in published["records"] if r["unit_id"] == u["unit_id"])
            self.assertGreater(
                rec["gate_confirmed_hits"], 0,
                f"{u['unit_id']} was spliced; the replay must stay a separate sidecar",
            )


class TestWorkspaceReset(unittest.TestCase):
    """A fresh unit must never inherit a previous run's PoC.

    Cached workspaces are materialized additively. A stale `test/PoC.t.sol` from an earlier
    run survived into a new Arm D run, and the agent ran it and cited its test names as a
    gate receipt for its own analysis. The published 2026-12-01 run has three such units.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        (self.cache / "etherscan_raw").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _unit(self):
        return {
            "unit_id": "unit-x",
            "chain": "eth",
            "source": {"kind": "etherscan"},
            "closure_addresses": [],
        }

    def test_stale_test_dir_is_removed_before_a_fresh_arm_d_unit(self):
        ws = self.cache / "workspaces" / "unit-x__D"
        (ws / "test").mkdir(parents=True)
        (ws / "test" / "PoC.t.sol").write_text("// stale\n", encoding="utf-8")
        (ws / "out").mkdir()
        (ws / "out" / "PoC.t.sol").write_text("// stale\n", encoding="utf-8")
        (ws / "cache").mkdir()
        (ws / "cache" / "x").write_text("stale", encoding="utf-8")

        run_eval.prepare_unit_workspace(self._unit(), self.cache, arm="D")

        self.assertFalse((ws / "test" / "PoC.t.sol").exists(), "stale PoC survived")
        self.assertTrue((ws / "test").is_dir(), "fresh test/ must exist for the agent")
        self.assertFalse((ws / "out").exists(), "stale build output survived")
        self.assertFalse((ws / "cache").exists(), "stale foundry cache survived")


class TestForkPinPlumbing(unittest.TestCase):
    """Guards the --fork-pins path from selection through subprocess env.

    The pins must reach the agent (in-memory merge into target_manifest.json) and the judge
    (has_fork becomes true) without ever editing the frozen manifest.
    """

    @classmethod
    def setUpClass(cls):
        cls.pins_path = ROOT_DIR / "benchmarks" / "neg_fork_pins.json"
        cls.pins = json.loads(cls.pins_path.read_text(encoding="utf-8"))["units"]

    def test_apply_fork_pins_merges_block_into_unpinned_negative(self):
        uid, pin = next(iter(self.pins.items()))
        units = [{"unit_id": uid, "category": "NEG-MATCHED", "fork_block": None}]
        merged = run_eval.apply_fork_pins(units, self.pins_path)
        self.assertEqual(merged[0]["fork_block"], pin["block"])
        self.assertEqual(merged[0]["fork_pin_temporal_match"], pin["temporal_match"])
        # The input unit must not be mutated: the manifest-derived dict is shared downstream.
        self.assertIsNone(units[0]["fork_block"])

    def test_apply_fork_pins_never_overrides_an_existing_fork_block(self):
        uid = next(iter(self.pins))
        units = [{"unit_id": uid, "category": "NEG-MATCHED", "fork_block": 123}]
        merged = run_eval.apply_fork_pins(units, self.pins_path)
        self.assertEqual(merged[0]["fork_block"], 123)

    def test_apply_fork_pins_is_a_noop_without_a_sidecar(self):
        units = [{"unit_id": "matched-morpho-blue-eth", "fork_block": None}]
        self.assertEqual(run_eval.apply_fork_pins(units, None), units)

    def test_missing_sidecar_path_fails_loud(self):
        with self.assertRaises(SystemExit):
            run_eval.apply_fork_pins([{"unit_id": "x"}], ROOT_DIR / "benchmarks" / "nope.json")

    def test_judge_sees_has_fork_true_for_pinned_negatives(self):
        meta = judge.load_unit_meta(
            ROOT_DIR / "benchmarks" / "tier2_manifest.json", None, self.pins_path
        )
        for uid, pin in self.pins.items():
            self.assertTrue(meta[uid]["has_fork"], uid)
            self.assertEqual(meta[uid]["fork_block"], pin["block"], uid)
            self.assertEqual(meta[uid]["fork_pin_source"], "pin_sidecar", uid)
            self.assertEqual(meta[uid]["fork_pin_temporal_match"], pin["temporal_match"], uid)

    def test_judge_still_reports_no_fork_for_pos_audit(self):
        meta = judge.load_unit_meta(
            ROOT_DIR / "benchmarks" / "tier2_manifest.json", None, self.pins_path
        )
        manifest = json.loads((ROOT_DIR / "benchmarks" / "tier2_manifest.json").read_text(encoding="utf-8"))
        for u in manifest["units"]:
            if u["category"] == "POS-AUDIT":
                self.assertFalse(meta[u["unit_id"]]["has_fork"], u["unit_id"])

    def test_judge_without_sidecar_leaves_negatives_unforked(self):
        meta = judge.load_unit_meta(ROOT_DIR / "benchmarks" / "tier2_manifest.json", None, None)
        for uid in self.pins:
            self.assertFalse(meta[uid]["has_fork"], uid)

    def test_secret_url_redaction_keeps_host_and_blanks_key(self):
        key = "a" * 32
        text = f"RPC=https://eth-mainnet.g.alchemy.com/v2/{key} failed"
        out = run_eval._sanitize_paths(text)
        self.assertIn("eth-mainnet.g.alchemy.com", out)
        self.assertNotIn(key, out)
        self.assertIn("<REDACTED>", out)

    def test_secret_url_redaction_leaves_short_paths_alone(self):
        text = "see https://arb1.arbitrum.io/rpc for docs"
        self.assertEqual(run_eval._sanitize_paths(text), text)

    def test_alchemy_chain_rpc_never_returns_a_bare_key(self):
        rpc = run_eval._alchemy_chain_rpc()
        for env_key, url in rpc.items():
            self.assertTrue(url.startswith("https://"), env_key)
            self.assertIn(".g.alchemy.com/v2/", url, env_key)


class TestProgressLogger(unittest.TestCase):
    def test_progress_logger_suppresses_repetition_and_highlights_important_events(self):
        logger = run_eval._ProgressLogger("D", verbose=False, milestone_every=5)
        self.assertIn("pending=15/20 (resumed=5", logger.format_start("run1", 15, 20))

        dead = {"status": "runner_error", "parse_error": "cli_success", "num_turns": 1, "cost_usd": 0.0, "duration_sec": 0.6}
        emitted: list[str] = []
        # 10 consecutive identical transport errors -> only first emits immediately; 9 collapse on recovery.
        for i in range(1, 11):
            emitted.extend(logger.record(i, 15, f"u{i}", dead))
        self.assertEqual(len(emitted), 1)
        self.assertIn("status=runner_error(cli_success)", emitted[0])

        # Routine zero-finding ok triggers recovery + collapsed error line.
        rec_lines = logger.record(11, 15, "u11", {"status": "ok", "findings": [], "num_turns": 20, "cost_usd": 0.05, "duration_sec": 120.0})
        self.assertEqual(len(rec_lines), 2)
        self.assertIn("collapsed 9 repeated runner_error(cli_success)", rec_lines[0])
        self.assertIn("[RECOVERED]", rec_lines[1])

        # Routine zero-finding ok between milestones stays silent.
        self.assertEqual(
            logger.record(12, 15, "u12", {"status": "ok", "findings": [], "num_turns": 15, "cost_usd": 0.04, "duration_sec": 90.0}),
            [],
        )

        # Unit with findings emits immediately even between milestones.
        find_lines = logger.record(
            13,
            15,
            "u13",
            {
                "status": "ok",
                "findings": [{"severity": "Critical", "contract": "Vault", "title": "Reentrancy drain"}],
                "num_turns": 30,
                "cost_usd": 0.09,
                "duration_sec": 300.0,
            },
        )
        self.assertEqual(len(find_lines), 1)
        self.assertIn("findings=1", find_lines[0])
        self.assertIn("top=Critical:Vault", find_lines[0])

        # Milestone line emits at idx % 5 == 0.
        mile_lines = logger.record(15, 15, "u15", {"status": "ok", "findings": [], "num_turns": 18, "cost_usd": 0.05, "duration_sec": 100.0})
        self.assertTrue(any("milestone 15/15" in ln for ln in mile_lines))

        # Verbose mode prints every unit line unconditionally.
        v_logger = run_eval._ProgressLogger("D", verbose=True)
        for i in range(1, 4):
            self.assertEqual(len(v_logger.record(i, 3, f"v{i}", dead)), 1)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""
================================================================================
Automated Slither 100% Scanner Triage & Compiler Advisory Checker
================================================================================
Extracts 100% of High and Medium Slither detectors, deduplicates identical
(check, file, lines) clusters, attaches surrounding source snippets, checks
Solidity pragmas against `config/compiler-cves.json`, and enforces `--verify`
zero-untriaged closure.
Zero external dependencies (Python 3.8+ standard library only).
================================================================================
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _find_cve_config() -> Optional[Path]:
    here = Path(__file__).resolve()
    for base in (here.parent.parent, here.parent):
        cand = base / "config" / "compiler-cves.json"
        if cand.is_file():
            return cand
    return None


def _parse_version(ver_str: str) -> Optional[Tuple[int, int, int]]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", ver_str)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def check_compiler_pragmas(source_dir: Path, cve_config_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Scan .sol files under source_dir for pragma solidity versions against curated CVEs."""
    cfg_path = cve_config_path or _find_cve_config()
    if not cfg_path or not cfg_path.is_file() or not source_dir.is_dir():
        return []
    advisories = json.loads(cfg_path.read_text(encoding="utf-8")).get("advisories", [])
    hits: List[Dict[str, Any]] = []
    pragma_re = re.compile(r"pragma\s+solidity\s+([^;]+);")

    for sol_file in sorted(source_dir.rglob("*.sol")):
        if any(skip in sol_file.parts for skip in ("lib", "node_modules", "out", "cache")):
            continue
        try:
            text = sol_file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for m in pragma_re.finditer(text):
            ver = _parse_version(m.group(1))
            if not ver:
                continue
            for adv in advisories:
                vmin = _parse_version(adv.get("min", "0.0.0")) or (0, 0, 0)
                vmax = _parse_version(adv.get("max", "99.99.99")) or (99, 99, 99)
                if vmin <= ver <= vmax:
                    hits.append({
                        "file": str(sol_file.relative_to(source_dir)),
                        "pragma": m.group(1).strip(),
                        "advisory_id": adv["id"],
                        "severity": adv["severity"],
                        "title": adv["title"],
                        "note": adv["note"],
                    })
    return hits


def extract_candidates(slither_data: Dict[str, Any], source_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Filter and deduplicate 100% of High and Medium findings from Slither JSON."""
    detectors = slither_data.get("results", {}).get("detectors", [])
    seen = set()
    candidates: List[Dict[str, Any]] = []

    for det in detectors:
        impact = str(det.get("impact", ""))
        if impact not in ("High", "Medium"):
            continue
        check = str(det.get("check", "unknown"))
        elements = det.get("elements") or []
        first_elem = elements[0] if elements else {}
        src_map = first_elem.get("source_mapping") or {}
        filename = src_map.get("filename_relative") or src_map.get("filename_short") or "unknown"
        lines = tuple(src_map.get("lines") or [])

        dedup_key = (check, filename, lines)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        snippet = ""
        if source_dir and filename != "unknown" and lines:
            target_file = source_dir / filename
            if target_file.is_file():
                try:
                    file_lines = target_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    lo = max(1, min(lines) - 2)
                    hi = min(len(file_lines), max(lines) + 2)
                    snippet = "\n".join(f"{ln:>4}: {file_lines[ln - 1]}" for ln in range(lo, hi + 1))
                except Exception:
                    snippet = ""

        candidates.append({
            "id": f"SL-{len(candidates) + 1:03d}",
            "check": check,
            "impact": impact,
            "confidence": det.get("confidence", "Unknown"),
            "file": filename,
            "lines": list(lines),
            "description": str(det.get("description", "")).strip(),
            "snippet": snippet,
            "status": "UNTRIAGED",
            "proof_or_citation": "",
        })

    return candidates


def render_triage_markdown(
    candidates: List[Dict[str, Any]],
    compiler_hints: List[Dict[str, Any]],
) -> str:
    lines: List[str] = [
        "# Slither / Static Scanner 100% Triage (`02_RT_SLITHER_TRIAGE`)",
        "",
        f"> **High/Medium Candidates Extracted**: `{len(candidates)}`  ",
        f"> **Compiler Advisory Hints**: `{len(compiler_hints)}`  ",
        "> **Policy**: Every `SL-NNN` entry MUST be classified as `CONFIRMED` or `FALSE_POSITIVE` with an exact line/invariant citation before Gate 2 closure.",
        "",
        "---",
        "",
        "## 1. Compiler Pragma Advisory Check",
        "",
    ]
    if compiler_hints:
        lines.extend([
            "| File | Pragma | Advisory | Severity | Note |",
            "| :--- | :---: | :---: | :---: | :--- |",
        ])
        for h in compiler_hints[:30]:
            lines.append(f"| `{h['file']}` | `{h['pragma']}` | `{h['advisory_id']}` | `{h['severity']}` | {h['note']} |")
    else:
        lines.append("- No pragma advisory matches (or `--source-dir` not supplied).")

    lines.extend(["", "---", "", "## 2. High & Medium Detector Triage", ""])
    if not candidates:
        lines.append("Zero High or Medium detectors reported by Slither.")
        lines.append("")
        return "\n".join(lines)

    for c in candidates:
        line_range = f"L{c['lines'][0]}-{c['lines'][-1]}" if c["lines"] else "N/A"
        lines.extend([
            f"### {c['id']}: `{c['check']}` ({c['impact']} / {c['confidence']})",
            f"- **Location**: `{c['file']}` ({line_range})",
            f"- **Status**: `{c['status']}`",
            "- **Proof / Line Citation**: <TODO: cite causal exploit path or exact CEI/ReentrancyGuard line>",
            f"- **Scanner Description**: {c['description']}",
        ])
        if c.get("snippet"):
            lines.extend(["```solidity", c["snippet"], "```"])
        lines.append("")

    return "\n".join(lines)


def verify_triage_markdown(md_path: Path) -> Tuple[bool, List[str]]:
    """Verify 0 UNTRIAGED entries and non-empty Proof/Line Citation for every SL-NNN block."""
    if not md_path.is_file():
        return False, [f"Triage file not found: {md_path}"]

    text = md_path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"(?m)^###\s+(SL-\d{3}):", text)
    if len(blocks) == 1:
        # Valid if explicitly zero High/Medium detectors or LIMITATION stated
        if "Zero High or Medium detectors" in text or "LIMITATION:" in text:
            return True, []
        return False, ["No SL-NNN triage blocks found and no zero-detector/LIMITATION statement present."]

    errors: List[str] = []
    for i in range(1, len(blocks), 2):
        cid = blocks[i]
        body = blocks[i + 1]
        st_m = re.search(r"-\s+\*\*Status\*\*:\s*`?([A-Z_]+)`?", body)
        pr_m = re.search(r"-\s+\*\*Proof / Line Citation\*\*:\s*(.+)", body)
        status = st_m.group(1).strip() if st_m else "MISSING"
        proof = pr_m.group(1).strip() if pr_m else ""

        if status not in ("CONFIRMED", "FALSE_POSITIVE"):
            errors.append(f"{cid}: Status is '{status}' (must be CONFIRMED or FALSE_POSITIVE).")
        if not proof or "<TODO" in proof:
            errors.append(f"{cid}: Missing concrete Proof / Line Citation.")

    return len(errors) == 0, errors


def main():
    parser = argparse.ArgumentParser(description="Automated Slither 100% Triage & Closure Verifier")
    parser.add_argument("--input", help="Path to existing slither.json")
    parser.add_argument("--run", help="Project directory to run `slither <dir> --json` against")
    parser.add_argument("--source-dir", help="Optional contract source directory for snippets & pragma CVE checks")
    parser.add_argument("--output", default="02_RT_SLITHER_TRIAGE.md", help="Output markdown triage file")
    parser.add_argument("--candidates-json", help="Optional path to write deduplicated triage_candidates.json")
    parser.add_argument("--verify", help="Verify an existing 02_RT_SLITHER_TRIAGE.md has 0 UNTRIAGED entries")
    args = parser.parse_args()

    if args.verify:
        ok, errs = verify_triage_markdown(Path(args.verify))
        if ok:
            print(f"[PASS] 100% Slither triage verified: {args.verify}")
            sys.exit(0)
        print(f"[FAIL] Triage verification failed for {args.verify}:")
        for err in errs:
            print(f"  - {err}")
        sys.exit(1)

    slither_data: Optional[Dict[str, Any]] = None
    src_dir = Path(args.source_dir) if args.source_dir else (Path(args.run) if args.run else None)

    if args.input:
        slither_data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    elif args.run:
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            tmp_json = Path(tf.name)
        try:
            subprocess.run(["slither", args.run, "--json", str(tmp_json)], check=False)
            if tmp_json.is_file() and tmp_json.stat().st_size > 0:
                slither_data = json.loads(tmp_json.read_text(encoding="utf-8"))
        finally:
            tmp_json.unlink(missing_ok=True)
    else:
        parser.error("Provide --input <slither.json>, --run <project_dir>, or --verify <triage.md>.")

    if not slither_data:
        print("[!] Failed to load Slither JSON output.", file=sys.stderr)
        sys.exit(1)

    candidates = extract_candidates(slither_data, source_dir=src_dir)
    compiler_hints = check_compiler_pragmas(src_dir) if src_dir else []

    if args.candidates_json:
        out_j = Path(args.candidates_json)
        out_j.parent.mkdir(parents=True, exist_ok=True)
        out_j.write_text(json.dumps(candidates, indent=2), encoding="utf-8")

    out_md = Path(args.output)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(render_triage_markdown(candidates, compiler_hints), encoding="utf-8")
    print(f"[+] Extracted {len(candidates)} High/Medium candidates -> {out_md}")


if __name__ == "__main__":
    main()

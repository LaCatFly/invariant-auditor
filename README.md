# Invariant Auditor (`invariant-auditor`)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python: 3.8+](https://img.shields.io/badge/Python-3.8%2B-brightgreen.svg)](#prerequisites)
[![Agent Skills Standard](https://img.shields.io/badge/Skills-OpenAgentFormat-purple.svg)](https://skills.sh)
[![Supported Agents](https://img.shields.io/badge/Agents-Antigravity%20%7C%20Claude%20Code%20%7C%20Cursor%20%7C%20Windsurf-orange.svg)](#-installation-guide)

An institutional-grade, multi-chain security audit framework decomposing end-to-end security verification into **5 sharp, composable, and autonomous agent skills**.

Built for security auditors, risk officers, protocol engineers, and autonomous AI agents (Antigravity IDE, Claude Code, Cursor, Windsurf, Codex).

<p align="center">
  <img src="./assets/hero-banner.jpg" alt="Invariant Auditor - Wiring the Invariant" width="100%" />
</p>

---

## 📑 Table of Contents
1. [Overview & Philosophy](#-overview--philosophy)
2. [Skill Discovery Matrix](#-skill-discovery-matrix)
3. [Empirical Benchmark Corpus](#-empirical-benchmark-corpus)
4. [Installation Guide](#-installation-guide)
5. [Agent Execution & Delegation Guide](#-agent-execution--delegation-guide)
6. [Satellite Standalone Repositories](#-satellite-standalone-repositories)
7. [License](#-license)

---

## 🛡️ Overview & Philosophy

Modern smart contract security audits fail when agents attempt to review entire codebases in a single monolithic prompt context. Monolithic reviews suffer from context degradation, hallucinated findings, skipped static analysis alerts, and lack of reproducible execution proofs.

**Invariant Auditor solves this through 4 core principles:**
1. **Vertical Decomposition**: Security verification is split into 5 distinct specialized capabilities (Reconnaissance, Transaction Forensics, Boundary Mathematics, Exploit Weaponization, and Master Orchestration).
2. **Autonomous Tool Bundling**: Every skill is 100% self-contained with zero reliance on external paths. Python analysis engines are bundled directly inside each skill's `scripts/` folder.
3. **Fail-Closed Verification Standard**: No vulnerability is reported without executable proof. Theoretical claims without a passing fork test harness (`assertGt(extractedProfit, 0)`) are systematically demoted.
4. **Dual Human-Agent Ergonomics**: Usable directly by human auditors via standard CLI commands, or autonomously by LLM agents via progressive skill discovery.

---

## 🧭 Skill Discovery Matrix

Use this matrix to immediately identify the exact skill for your operational task:

| If your objective is... | Skill Name | Directory & Entrypoint | Core Bundled Tool | Key Deliverables Produced |
|:---|:---|:---|:---|:---|
| **End-to-end multi-chain audit** (EVM, Solana, Sui, BTC) across all 8 sessions & milestones | [`invariant-auditor`](./SKILL.md) | `./` (Root) | Master Pipeline Orchestrator | `00_IA_AUDIT_REPORT.md`, `00_IA_EXECUTIVE_CONVICTION.md`, `00_IA_PRESENTATION.html` |
| **Fast RPC slot inspection**, 4-tier proxy resolution, v4 hook bitmask, or 100% Slither triage | [`recon-triage`](./recon-triage/SKILL.md) | `recon-triage/` | `scripts/audit_inspector.py` | `CONTRACTS.md`, `ON_CHAIN_VERIFICATION.md`, `SLITHER_TRIAGE.md` |
| **Milestone 1.5 & 4.5 Forensics**: Deployer genesis funding trace, AML risk score, peel chains, & exploit call traces | [`transaction-tracer`](./transaction-tracer/SKILL.md) | `transaction-tracer/` | `scripts/audit_tracer.py` | `FORENSIC_REPORT.md`, `EXPLOIT_TRACE.md` |
| **Milestone 2.5 Boundary Engine**: $\mu$ cash ratio, 24h bank run shock, or SymPy $\nabla f$ sensitivity | [`boundary-sensitivity`](./boundary-sensitivity/SKILL.md) | `boundary-sensitivity/` | `scripts/liquidity_run_sim.py`<br/>`scripts/symbolic_sensitivity.py` | `BOUNDARY_SENSITIVITY_ANALYSIS.md`, `ALLOCATOR_CAPACITY_SHEET.md` |
| **Executable fork exploit PoC** (`assertGt(extractedProfit, 0)`) or surgical 5-line unified patch | [`poc-engine`](./poc-engine/SKILL.md) | `poc-engine/` | `scripts/generate_poc_scaffold.py` | `test/PoC_*.t.sol`, `patch.diff`, `VERIFICATION_RECEIPT.md` |

---

## 📊 Empirical Benchmark Corpus

Detection figures are produced by the benchmark harness in `benchmarks/` and are regenerated
from committed run artifacts. This section reports **corpus construction** only; measured
precision/recall tables land here once the Tier 2 runs complete.

- **Corpus window**: `2024-01-01` → `2026-11-28`
- **DeFiHackLabs 2024+ Solidity PoCs parsed**: `526`
- **Verified victim source confirmed (POS-EXPLOIT eligible)**: `468`
- **POS-AUDIT (contest repo) units**: `197`
- **Negative pool (twin + matched + hardened)**: `61`
- **Tier 2 benchmark manifest**: `120` units (`45` POS-EXPLOIT, `15` POS-AUDIT, `60` NEG)
- **Year strata**: `2024: 174`, `2025: 145`, `2026: 149`

Survival funnel (raw PoC → eligible unit) and per-chain breakdown:
[`benchmarks/FUNNEL.md`](benchmarks/FUNNEL.md). Source of truth: `benchmarks/corpus.json`.

> Earlier revisions of this section listed a 1,260-incident aggregate with a per-class
> detection matrix and a 100% "PoC Invariant" figure. Those numbers were hand-entered, are not
> reproducible from this repository, and have been removed. Any detection number published
> here will name the run directory under `benchmarks/results/` that produced it.

---

### 🔬 Evaluation arms

| Arm | Description | Reproducible artifact |
|:---|:---|:---|
| A | Deterministic static analysis (Slither) | `benchmarks/results/tier2_armA_*/` |
| B | Monolithic single-prompt LLM | `benchmarks/results/tier2_armB_*/` |
| C | PAI decomposition, no PoC gate | `benchmarks/results/tier2_armC_*/` |
| D | Full Invariant Auditor, fail-closed Foundry PoC | `benchmarks/results/tier2_armD_*/` |

Scoring, confidence intervals, and paired tests are computed by `benchmarks/judge.py` and
`benchmarks/summarize.py`; see [`benchmarks/PHASE2_TODO.md`](benchmarks/PHASE2_TODO.md) for
run status.

---

## 💻 Installation Guide

Install via modern package manager, one-line curl, or direct git clone:

```bash
# 1. Package Manager (Compatible with skills.sh, Claude Code, Cursor, Antigravity)
npx skills add LaCatFly/invariant-auditor --all

# 2. One-Line Bash Installer
curl -fsSL https://raw.githubusercontent.com/LaCatFly/invariant-auditor/main/install.sh | bash

# 3. Direct Git Clone (Global or Workspace)
git clone https://github.com/LaCatFly/invariant-auditor.git ~/.gemini/config/skills/invariant-auditor
# or for Claude Code:
git clone https://github.com/LaCatFly/invariant-auditor.git ~/.claude/skills/invariant-auditor
```

> **Prerequisites**: Python 3.8+ (standard library for 4/5 skills; `sympy>=1.12` for `boundary-sensitivity`). Optional: [Foundry](https://foundry.paradigm.xyz) (`cast`/`forge`) for EVM fork PoC execution.

---

## 🤖 Agent Execution & Delegation Guide

This section provides operational rules and execution lifecycles for autonomous LLM agents.

### Inter-Skill Delegation Flow

When an audit begins, skills execute in a coordinated, sequential pipeline:

```mermaid
graph TD
    User(["Auditor / Risk Officer / Core Dev"]) --> Router{"Task Objective"}

    Router -->|"Full Security Engagement"| S1["1. invariant-auditor<br/>(Master 8-Session Orchestrator)"]
    Router -->|"Pre-Audit Recon & Scanner Triage"| S2["2. recon-triage<br/>(Slot Archaeology & 100% Slither Triage)"]
    Router -->|"Deployer Origin & Counterparty Risk"| S5["5. transaction-tracer<br/>(Milestone 1.5: Rug Radar)"]
    Router -->|"Pre-Deposit Due Diligence & Math Shock"| S3["3. boundary-sensitivity<br/>(Milestone 2.5: 5 Boundary Lenses)"]
    Router -->|"Weaponization & Invariant Patch"| S4["4. poc-engine<br/>(Fail-Closed Fork Harness & Diff)"]

    S1 -->|"1. Delegates Recon"| S2
    S2 -->|"Resolved Deployer / Admin"| S5
    S5 -->|"Milestone 1.5: FORENSIC_REPORT.md"| S1
    S1 -->|"2. Delegates Scanner"| S2
    S1 -->|"3. Delegates Sensitivity Math"| S3
    S3 -->|"Milestone 2.5: BOUNDARY_SENSITIVITY.md"| S1
    S1 -->|"4. Delegates Fork PoC"| S4
    S4 -->|"Verified Exploit Trace"| S5
    S5 -->|"Milestone 4.5: EXPLOIT_TRACE.md"| S1
```

### Agent Operational Rules:
1. **Never guess proxy implementations**: If evaluating an on-chain proxy, invoke `recon-triage` to probe storage slots `0x3608...` (EIP-1967), `0xc5f1...` (UUPS), or disassembly `DELEGATECALL` traces before reviewing code.
2. **Enforce Milestone 1.5 Pre-Audit Kill Switch**: If deployer genesis tracing in `transaction-tracer` discovers Tornado Cash / privacy pool funding with AML Risk $\ge 80$, the agent must pause and emit a **High Counterparty Alert** before proceeding to code review.
3. **Mathematical Stress Testing**: If protocol contains custom pricing, exchange rates, or liquidation curves, invoke `boundary-sensitivity` to test zero-crossings, cubic power traps ($p_o^3$), and weekend settlement latency runs.
4. **Mandatory Fail-Closed PoC**: When proposing a High/Critical finding, invoke `poc-engine` to scaffold a real Foundry fork test (`assertGt(extractedProfit, 0)`). If an exploit cannot be scaffolded, demote the finding severity.

---

## 🛰️ Modular Satellite Skills

For users who require only an individual capability without installing the entire suite, each satellite skill is packaged as a standalone module in this repository and can be installed individually:

- 🔍 **Recon & Scanner Triage**: [`recon-triage`](./recon-triage) — `npx skills add LaCatFly/invariant-auditor --skill recon-triage`
- 🕵️ **Transaction & Deployer Tracer**: [`transaction-tracer`](./transaction-tracer) — `npx skills add LaCatFly/invariant-auditor --skill transaction-tracer`
- 📐 **Boundary & Sensitivity Math**: [`boundary-sensitivity`](./boundary-sensitivity) — `npx skills add LaCatFly/invariant-auditor --skill boundary-sensitivity`
- 💥 **PoC Engine & Diff Patcher**: [`poc-engine`](./poc-engine) — `npx skills add LaCatFly/invariant-auditor --skill poc-engine`
- 🏛️ **Master Audit Orchestrator**: [`invariant-auditor`](https://github.com/LaCatFly/invariant-auditor) — `npx skills add LaCatFly/invariant-auditor --all`

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).

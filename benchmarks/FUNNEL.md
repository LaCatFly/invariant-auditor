# Benchmark Corpus Survival Funnel (2024-01-01 to Freeze)

- **Window:** `2024-01-01` → `2026-11-28`
- **DeFiHackLabs Commit:** `a2c51fdbcaa7c684f01c13353b61f3501470b363`
- **Generated At:** `2026-11-28T09:05:12Z`

## POS-EXPLOIT (DeFiHackLabs 2024+) Survival Funnel

| Stage | Count | Share of Total |
|---|---:|---:|
| Raw 2024+ Solidity PoC files | 526 | 100.0% |
| Parsed fork block & normalized chain | 516 | 98.1% |
| Supported Etherscan V2 EVM chain | 497 | 94.5% |
| Non-infra target address extracted | 497 | 94.5% |
| Verified victim source confirmed (Eligible) | 456 | 86.7% |

### Excluded by Reason

| Reason | Count |
|---|---:|
| `missing_fork_or_chain` | 10 |
| `unsupported_etherscan_v2_chain` | 19 |
| `unverified_source_or_lookup_failed` | 41 |

## Corpus Summary by Category

| Category | Eligible Units |
|---|---:|
| `POS-EXPLOIT` | 456 |
| `POS-AUDIT` | 197 |
| `NEG-TWIN` | 10 |
| `NEG-MATCHED` | 41 |
| `NEG-HARDENED` | 10 |
| `CASE` | 7 |

- **Total Negative Pool (`NEG-TWIN + NEG-MATCHED + NEG-HARDENED`):** **61**

### NEG-MATCHED by Chain

| Chain | Units |
|---|---:|
| `eth` | 18 |
| `arbitrum` | 10 |
| `base` | 7 |
| `bsc` | 6 |

## Eligible POS-EXPLOIT Breakdown

- `seen_by_authors == false`: **453**
- `seen_by_authors == true`: **3**

### By Year

| Year | Eligible POS-EXPLOIT |
|---|---:|
| 2024 | 174 |
| 2025 | 145 |
| 2026 | 137 |

### By Chain

| Chain | Eligible POS-EXPLOIT |
|---|---:|
| `eth` | 185 |
| `bsc` | 184 |
| `base` | 32 |
| `arbitrum` | 27 |
| `polygon` | 14 |
| `optimism` | 6 |
| `avalanche` | 5 |
| `linea` | 2 |
| `mantle` | 1 |

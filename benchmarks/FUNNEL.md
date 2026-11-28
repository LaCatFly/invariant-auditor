# Benchmark Corpus Survival Funnel (2024-01-01 to Freeze)

- **Window:** `2024-01-01` → `2026-11-28`
- **DeFiHackLabs Commit:** `a2c51fdbcaa7c684f01c13353b61f3501470b363`
- **Generated At:** `2026-11-28T09:12:17Z`

## POS-EXPLOIT (DeFiHackLabs 2024+) Survival Funnel

| Stage | Count | Share of Total |
|---|---:|---:|
| Raw 2024+ Solidity PoC files | 526 | 100.0% |
| Parsed fork block & normalized chain | 516 | 98.1% |
| Supported Etherscan V2 EVM chain | 513 | 97.5% |
| Non-infra target address extracted | 513 | 97.5% |
| Verified victim source confirmed (Eligible) | 468 | 89.0% |

### Excluded by Reason

| Reason | Count |
|---|---:|
| `missing_fork_or_chain` | 10 |
| `unsupported_etherscan_v2_chain` | 3 |
| `unverified_source_or_lookup_failed` | 45 |

## Corpus Summary by Category

| Category | Eligible Units |
|---|---:|
| `POS-EXPLOIT` | 468 |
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

- `seen_by_authors == false`: **464**
- `seen_by_authors == true`: **4**

### By Year

| Year | Eligible POS-EXPLOIT |
|---|---:|
| 2024 | 174 |
| 2025 | 145 |
| 2026 | 149 |

### By Chain

| Chain | Eligible POS-EXPLOIT |
|---|---:|
| `bsc` | 190 |
| `eth` | 188 |
| `base` | 32 |
| `arbitrum` | 27 |
| `polygon` | 16 |
| `optimism` | 7 |
| `avalanche` | 5 |
| `linea` | 2 |
| `mantle` | 1 |

# 100-PDF Production Benchmark Report (3-Layer Hybrid Pipeline)
**Updated:** 2026-12-02T18:06:08Z | **Completed:** 95/100 | **Failed:** 5

## Bracket-Wise Cost, Latency & Accuracy
| Bracket | Done | Avg Pages | Avg Cost (₹) | Max Cost (₹) | Client Rate | Actual Margin | Avg Latency | P90 Latency | Slot Agreement (vs Baseline) | Non-Null Recall |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Small** | 37 | 128 | **₹5.85** | ₹9.96 | ₹20 | **70.7%** | 97.6s | 149.7s | 1824/1850 (98.59%) | 105/120 (87.5%) |
| **Medium** | 49 | 271 | **₹11.64** | ₹20.59 | ₹40 | **70.9%** | 180.5s | 231.5s | 3368/3478 (96.84%) | 251/330 (76.1%) |
| **Large** | 9 | 501 | **₹22.27** | ₹33.02 | ₹75 | **70.3%** | 301.3s | 410.5s | 430/444 (96.85%) | 32/44 (72.7%) |

## Overall Totals & 4,412-PDF Projection
- **100-PDF Actual Spend:** ₹987.26 (Avg **₹10.39/PDF**)
- **Avg Layer 0 Shortlist:** **9.8 / 37 metrics** (pruned **73.5%** of Layer 1 calls)
- **Avg Latency:** **159.6s / PDF**
- **Overall Slot Agreement (82 audited PDFs):** **5622/5772 (97.40%)**
- **Overall Non-Null Metric Match:** **388/494 (78.5%)**
- **Projected Real API Cost for all 4,412 PDFs:** **₹44,597** vs. **₹1,52,570** client extraction billing (**70.8% gross margin**)

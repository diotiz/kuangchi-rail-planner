# China Railway Data Pipeline & Fare Calibration Reference

## 1. Dataset Schema (`data/`)

| File | Size | Contents |
| :--- | :---: | :--- |
| `data/china-stations.js` | ~0.23 MB | `window.CHINA_STATIONS`: `[code, name, pinyin, city, prov, lat, lng, outTotal, outHsr, outConv]` (3,307 active GCJ-02 passenger stations) |
| `data/china-routes.js` | ~14.53 MB | `window.CHINA_ROUTES`: adjacency list indexed by `fromIdx` (239,063 direct ODs) |
| `data/china-rail-network.js` | ~0.19 MB | `window.CHINA_RAIL_NET`: 474 unified rail lines + station adjacency graph |
| `data/china-map.js` | ~0.88 MB | `window.CHINA_PROVINCES`: offline China provinces + South China Sea ten-dash line |

### `CHINA_ROUTES[fromIdx]` Tuple Fields
Each entry `r` has 19 elements:
- `r[0]`: `toIdx` (index into `CHINA_STATIONS`)
- `r[1]`: `km` (fare distance in km)
- `r[2]`: `fareSrc` (`1` = 12306 real fare calibration, `0` = distance-tier formula estimate)
- `r[3..7]`: **HSR / Intercity (`hsr`)** — `[minTimeMin, minPrice, maxPrice, trainCount, fastestTrainNo]`
- `r[8..12]`: **EMU / Suburban (`emu`)** — `[minTimeMin, minPrice, maxPrice, trainCount, fastestTrainNo]`
- `r[13..17]`: **Conventional (`conv`)** — `[minTimeMin, hardSeatMinPrice, hardSleeperPrice, trainCount, fastestTrainNo]`
- `r[18]`: `tiers` (compact train tier tag)
- `r[19]` *(optional)*: **Pareto Frontier Tiers** — compact object `{"h"?: [[timeMin, price, trainNo], ...], "e"?: [...], "c"?: [...]}` present only on 12306 per-train calibrated multi-train buckets where cheapest and fastest trains differ (or explicitly verified). Ordered by ascending price / descending time; adjacent tiers are strictly non-dominated. When absent, multi-train buckets (`cnt > 1`) represent bucket aggregates (`same_train_verified: null`).

---

## 2. 2026 Train Prefix Classification

- **HSR / Intercity (`hsr`, 2nd-class seat)**: `X`, `G` (350 km/h), `T` (300 km/h HSR), `K` (200–250 km/h HSR), `C` (Intercity)
- **EMU / Suburban (`emu`, 2nd-class seat)**: `D` (160 km/h CR200J), `S` (Suburban)
- **Conventional (`conv`, Hard Seat / Hard Sleeper)**: `Z`, `N` (former T), `V` (former K / 4-digit), `Y`

---

## 3. Systematic Regional Special-Fare Rules

For non-calibrated ODs (`fareSrc == 0`), the bundle builder applies 5 regional adjustments to eliminate systematic pricing distortion:
1. **Hong Kong West Kowloon (`XJA`)**: +¥55 min / +¥65 max cross-border surcharge, floor ¥68.
2. **China-Laos Railway (`D` CR200J)**: 0.45–0.53 RMB/km instead of mainland low-fare `0.205 * dim`.
3. **Qiongzhou Strait Ferry (Hainan ↔ Mainland conventional)**: +¥43 ferry fee added to hard seat and hard sleeper.
4. **Xinjiang Lanxin HSR (within Xinjiang)**: `× 0.80` (~0.31 RMB/km).
5. **Guang-Zhu Intercity (`广州` ↔ `珠海 / 中山 / 江门`)**: `× 1.25`.
6. **Guangdong HSR (calibrated from 963 live 12306 samples, 2026-12)**: intra-province uncalibrated HSR `× 1.30` (excluding already-scaled Guang-Zhu), Guangdong ↔ other mainland provinces uncalibrated HSR `× 1.09`.

---

## 4. Appending New 12306 Real Fare Calibrations

12306 public fare endpoint (returns prices in 0.1 RMB units):
```text
https://kyfw.12306.cn/otn/leftTicketPrice/query?leftTicketDTO.train_date=YYYY-MM-DD&leftTicketDTO.from_station=CODE&leftTicketDTO.to_station=CODE&leftTicketDTO.ticket_type=1
```

When updating `calibration_12306.json` in the upstream build pipeline:
- Avoid PowerShell `@(ConvertFrom-Json)` array wrapping when appending (flatten and deduplicate via C# `JavaScriptSerializer` or Python `json`).
- After rebuilding `data/china-routes.js` and `data/china-rail-network.js`, verify zero coordinate spike flylines (`> 800 km` single-station spike guard) and copy updated `data/*.js` into this skill's `data/` folder.

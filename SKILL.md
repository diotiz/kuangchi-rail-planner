---
name: china-railway-fare-map
description: >-
  Offline China national railway fare, travel-time reachability, multi-transfer
  route planning engine (3,297 active 12306 passenger stations, 239,233 direct ODs,
  10,000+ real 12306 fare calibrations, 479 unified HSR & conventional lines), plus
  optional on-demand live 12306 ticket/schedule verification.
  Use whenever the user asks where they can go by train within a budget and/or time
  limit (e.g., "上海出发100元2小时内能去哪"), asks for recommended or cheapest
  multi-transfer train routes between Chinese cities/stations (e.g., "哈尔滨到贵阳
  有什么推荐路线/怎么坐最便宜"), asks to check live 12306 tickets, departure times,
  or transfer waiting times for a specific date, wants to open the interactive offline
  China Railway Fare Map, or wants to calibrate/update 12306 segment fares.
---

# 哐当哐当 · China Railway Fare & Reachability Skill (`kuangchi-rail-planner`)

This skill answers China railway **budget/time reachability** and **multi-transfer route planning** questions using a 100% offline national dataset (updated 2026-12: **3,297 passenger stations**, **239,233 direct OD pairs**, **479 rail lines**, **10,000+ real 12306 fare calibrations**).

## Strict Rules

1. **Never guess fares or durations from memory.** Always execute the bundled query script first and ground every price, duration, station name, and transfer hub in the script's JSON output.
2. **Never read `data/china-routes.js` (~15 MB) directly into context.** Always query it through `scripts/query_rail.py` (or `scripts/query_rail.ps1`).
3. **City vs. Station precision**:
   - When the user names a specific station (e.g., "上海虹桥", "北京南", "蒙自站", "MZM"), keep the trailing `站` or pass the exact station name/telecode so the script matches that exact station rather than expanding to the whole prefecture/city.
   - When the user clearly means a city (e.g., "去上海市玩", "上海出发"), pass the city name directly (`上海`) to aggregate all stations in that city.
   - If the user's phrasing is ambiguous (especially for large prefectures where city name = station name, e.g., 喀什/蒙自/赤峰), briefly ask whether they mean the exact station or the whole city.
4. **Pure in-vehicle time disclosure**: Multi-transfer durations in this dataset are **pure in-vehicle riding time** (excluding station waiting time and cross-station transit). Always state this clearly when presenting transfer plans.
5. **Same-train & floating-fare honesty**:
   - Check `same_train_verified` and `unverified_combo` in script JSON. When `same_train_verified` is `null` on a multi-train HSR/EMU bucket (`cnt > 1`), `price` is the bucket's lowest reference fare (which may be an off-peak/early-morning or slower train) and `time_min` is the fastest riding time — **do not claim one single train satisfies both**.
   - Whenever the user enforces both a budget cap AND a time cap and `unverified_combo` is `true`, explicitly label it as unverified or verify via `scripts/live_rail.py`.
6. **Non-online stations**: Both scripts default to excluding the 331 non-online-ticketed rural/commuter stations (matching `web/index.html`). Only pass `--include-non-online` / `-IncludeNonOnline` if the user explicitly asks for non-online stations.

---

## Step 1: Run the Offline Query Script

Resolve `<SKILL_DIR>` to the directory containing this `SKILL.md`.
- **Cross-platform (macOS / Linux / Windows with Python 3)**: run `python3 <SKILL_DIR>/scripts/query_rail.py ...`
- **Windows fallback (no Python 3)**: run `powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\query_rail.ps1" ...`

### Mode A — Reachability (`reach`: "从 X 出发，预算 Y 元，Z 小时内能去哪？")

**Python 3:**
```bash
python3 "<SKILL_DIR>/scripts/query_rail.py" reach \
  --from "上海" --max-price 100 --max-hours 2 --max-transfers 0 --type all
```

**Windows PowerShell fallback:**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\query_rail.ps1" `
  -Mode reach -From "上海" -MaxPrice 100 -MaxHours 2 -MaxTransfers 0 -TrainType all
```

Key flags:
- `--max-price` / `-MaxPrice`: RMB ceiling (`0` = no limit)
- `--max-hours` / `-MaxHours`: duration ceiling in hours (`0` = no limit)
- `--max-transfers` / `-MaxTransfers`: `0` (direct only, default; still auto-probes 1-transfer hidden gems) up to `10`
- `--type` / `-TrainType`: `all` | `hsr_emu` (高铁动车 G/T/K/C/D/S) | `hsr` (G/T/K/C) | `emu` (D/S) | `conv` (Z/N/V/Y)
- `--allow-city-hop` / `-AllowCityHop`: allow cross-station transfer within the same transfer city
- `--include-non-online` / `-IncludeNonOnline`: include 331 non-online-ticketed stations (excluded by default)

### Mode B — Route Planning (`plan`: "从 A 到 B 有什么推荐路线 / 怎么坐最便宜？")

**Python 3:**
```bash
python3 "<SKILL_DIR>/scripts/query_rail.py" plan \
  --from "哈尔滨" --to "贵阳" --max-transfers 2 --type all --allow-city-hop
```

**Windows PowerShell fallback:**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\query_rail.ps1" `
  -Mode plan -From "哈尔滨" -To "贵阳" -MaxTransfers 2 -TrainType all -AllowCityHop
```

---

## Step 2: Present the Answer Clearly

### Answering a `reach` Query
Structure the response for human scannability (never dump a raw 100-row list):
1. **Scope Overview**: Total reachable stations & cities (`summary.reachable_stations`, `summary.reachable_cities`), plus geographic reach by province (`summary.provinces`).
2. **Tiered Recommendations (`by_time_band`)**: Group into natural travel circles (e.g., `1小时内快闪圈`, `1~2小时延伸圈`, `2~3小时周边圈`). For each highlighted city, state:
   - Destination city/station, departure station (`from_station`), lowest fare (`min_price`), fastest duration (`min_time`), and HSR vs. conventional price contrast when both exist in `options`.
3. **1-Transfer Hidden Gems (`transfer_gems`)**: If present, highlight 2–4 notable cities unlocked (or made noticeably cheaper) via 1 transfer, showing the exact transfer hub, combined fare, and pure riding time.
4. **Data Note (No Unsolicited Map Links)**: Note the data baseline (2026-12 offline fare library, lowest 2nd-class/hard-seat reference). **Do NOT attach map file links by default** (keeps replies clean and mobile-friendly). Only provide the offline map link when the user explicitly asks to open or view the map (see Step 3).

### Answering a `plan` Query
Long-distance travelers care about trade-offs (price vs. time vs. hassle), not just one extreme route:
1. **Comparison Table (`recommended_plans` + `direct_options`)**: Present a concise markdown table comparing the returned archetypes:
   - **推荐路线** (balanced time, transfers, and cost — synced with web default)
   - **直达参考** (if direct trains exist: show hard-seat / hard-sleeper `yw_price` / HSR 2nd-class fare & duration)
   - **价格最低** (show total price, savings vs. direct if applicable, transfers, and pure riding time)
   - **耗时最短** (typically fastest HSR or 1-transfer HSR via major hub)
2. **Leg-by-Leg Breakdown**: Expand the top 2–3 most useful plans segment by segment (`出发站 → 到达站 · 车类 · 区间参考价 · 耗时`, marking `同城换站` when `city_hop: true`).
3. **Practical Disclaimer (No Unsolicited Map Links)**: Explicitly remind the user that transfer times are pure in-vehicle riding time (excluding waiting/city transit), and suggest checking live schedules/tickets on 12306 for the recommended hubs. **Do NOT attach map file links by default** unless the user asks for a visual map (see Step 3).

---

## Step 3: On-Demand Offline Map (Only When User Requests It)

Normal `reach` and `plan` queries are **100% read-only** (zero files written, no map links emitted). Only when the user asks to open the interactive offline map, choose the matching mode:

1. **User wants the general offline map page (to browse freely)**:
   - Run `reset-map` so `data/last-query.js` is reset to `null`, then share `[哐当哐当](file:///<SKILL_DIR>/web/index.html)`:
     - Python: `python3 "<SKILL_DIR>/scripts/query_rail.py" reset-map`
     - PowerShell: `powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\query_rail.ps1" -Mode reset-map`
2. **User wants to view a specific route or reachability query on the map** (e.g., "把刚才恩施到兰州的路线在地图上画给我看"):
   - Re-run that single specific query with `--save-map` (Python) or `-SaveMap` (PowerShell). This overwrites the single ~200-byte `data/last-query.js` (zero extra `.html` files created) and returns `map_url` pointing directly to `web/index.html`.
   - Share the returned `map_url` — opening `web/index.html` automatically loads that exact route/range.

---

## Step 4: Live 12306 Verification & Silent Route Sanity Check (`scripts/live_rail.py`)

### 4A. Silent 12306 Sanity Check on Route Queries (Default for `plan`)
Whenever the user asks for a point-to-point route (`plan`, e.g., "从 A 到 B 怎么走 / 有什么推荐路线"), **do NOT rely solely on the offline dataset** — silently run a single lightweight `live_rail.py direct` check against 12306 on the first query for that OD (use the user's requested date, or default to tomorrow with `--city` when city-level stations are involved):
- **When offline is already equal or better** (common for multi-transfer / complex routing where the offline engine excels): **do NOT clutter the reply with 12306 data** — present the offline plan cleanly as usual.
- **When 12306 reveals a clearly better or more reasonable option** (e.g., a cheaper direct conventional/EMU train missing from the offline snapshot, or a significantly better fare/duration): **surface and prioritize the live 12306 findings** in the answer (noting the real train number, departure/arrival time, and fare).
- **Rate-limit fallback**: If 12306 returns a rate-limit error during a silent sanity check (and the user did not explicitly ask for live tickets), silently fall back to the offline result without alarming the user.

### 4B. Explicit On-Demand Live Ticket & Transfer Verification
When the user explicitly asks to check **live 12306 tickets, exact train numbers, departure/arrival times, sale times, or actual transfer waiting times on specific date(s)**, invoke `scripts/live_rail.py` (Python 3, zero third-party dependencies, built-in `1.0–1.8s` randomized polite throttle):

### Direct Live Ticket Check (`direct`)
```bash
python3 "<SKILL_DIR>/scripts/live_rail.py" direct "上海" "嘉兴" --date 2027-01-02 --sort price --limit 10
```
- Default is **exact station matching** (discards noisy same-city stations returned by 12306). Pass `--city` only when the user wants all stations in the same city.

### Multi-Leg Transfer Verification (`verify`)
```bash
python3 "<SKILL_DIR>/scripts/live_rail.py" verify "一面坡" "长春" "昆明" "蒙自" \
  --date 2027-01-02 --earliest-dep 06:00 --min-transfer 20 --sort wait --limit 5
```
Key flags:
- `--date`: first-leg departure date (`YYYY-MM-DD`)
- `--earliest-dep`: optional earliest first-leg departure time (`HH:MM`, e.g., `06:00`)
- `--min-transfer` / `--max-wait`: transfer wait window in minutes (default `30` to `1440`)
- `--sort`: `price` (default) | `wait` (shortest total wait) | `time` (shortest door-to-door time)
- `--only-avail`: keep only combinations currently on sale with available tickets
- `--city`: include same-city stations returned by 12306 (default off = exact station codes only)

**Smart Top-2/3 Verification & Rate-limit safety**:
- Never blindly verify only the #1 offline route and stop when its real-world schedule is awkward. When verifying multi-transfer routes on a specific date, check **up to 2 distinct candidate hubs** first (e.g., #1 推荐路线 + #2 价格最低/耗时最短 or alternative hub).
- **Auto-fallback to #3**: If the top 2 verified routes suffer from **excessive wait (>3 hours)**, **awkward overnight departures (00:00–05:30)**, or **sold-out tickets**, verify the **#3 alternative candidate** as well (cap at 3 candidate routes / ~4–7 lightweight requests total), and rank the final recommendation by real door-to-door schedule quality and ticket availability.
- Never loop over dozens of routes or dates, and if 12306 returns a rate-limit error, stop immediately and inform the user.

- **12306 Fare Calibration & Pipeline**: See [data-pipeline.md](references/data-pipeline.md) for the 2026 train prefix system, special regional fare rules (HK West Kowloon, China-Laos Railway, Qiongzhou Strait ferry, Xinjiang Lanxin HSR, Guang-Zhu Intercity), and how to append new 12306 calibrations.

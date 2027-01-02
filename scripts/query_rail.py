#!/usr/bin/env python3
"""
China Railway Fare & Reachability Offline Query Engine (Zero-dependency Python 3)
Reads ../data/china-stations.js and ../data/china-routes.js directly.

Usage:
  python3 query_rail.py reach --from "上海" --max-price 100 --max-hours 2 [--max-transfers 0] [--type all] [--allow-city-hop]
  python3 query_rail.py plan  --from "哈尔滨" --to "贵阳" [--max-transfers 2] [--type all] [--allow-city-hop]
"""

import argparse
import json
import math
import os
import re
import sys
from collections import defaultdict

BUCKET_LABEL = {"hsr": "高铁/城际", "emu": "动集/市郊", "conv": "普速"}
EXTRA_NON_ONLINE_CODES = {"CIJ"}  # 崇信（12306 官网未收录）


def load_js_var(path):
    with open(path, "r", encoding="utf-8") as f:
        text = f.read().strip()
    eq = text.find("=")
    if eq != -1:
        text = text[eq + 1 :].strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    return json.loads(text)


def load_dataset():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data_dir = os.path.join(base_dir, "data")
    raw_stations = load_js_var(os.path.join(data_dir, "china-stations.js"))
    routes = load_js_var(os.path.join(data_dir, "china-routes.js"))

    stations = []
    code_to_idx = {}
    name_to_idx = {}
    city_groups = defaultdict(list)

    for idx, s in enumerate(raw_stations):
        st = {
            "idx": idx,
            "code": s[0],
            "name": s[1],
            "pinyin": (s[2] or "").lower(),
            "city": s[3] or s[1],
            "prov": s[4] or "",
            "lat": s[5],
            "lng": s[6],
            "outTotal": s[7],
            "non_online": (not (s[2] or "").strip()) or (str(s[0]).upper() in EXTRA_NON_ONLINE_CODES),
        }
        stations.append(st)
        code_to_idx[st["code"].upper()] = idx
        name_to_idx[st["name"]] = idx
        city_groups[st["city"]].append(idx)

    return base_dir, stations, routes, code_to_idx, name_to_idx, city_groups


def is_station_enabled(st, include_non_online=False):
    return include_non_online or (not st.get("non_online", False))


def resolve_endpoint(raw_query, stations, code_to_idx, name_to_idx, city_groups, include_non_online=False):
    if not raw_query:
        return None
    raw = raw_query.strip()
    force_city = ("全市" in raw) or raw.endswith("市")
    q = re.sub(r"（全市）|\(全市\)|全市$", "", raw).strip()
    q_no_city = q[:-1] if q.endswith("市") and len(q) > 1 else q
    q_no_station = q[:-1] if q.endswith("站") and len(q) > 1 else q

    def filter_city_idxs(idxs):
        if include_non_online:
            return list(idxs)
        online = [i for i in idxs if is_station_enabled(stations[i], False)]
        return online if online else list(idxs)

    if not force_city:
        if q.upper() in code_to_idx:
            idx = code_to_idx[q.upper()]
            st = stations[idx]
            return {"type": "station", "label": st["name"], "city": st["city"], "indices": [idx]}
        if q in name_to_idx:
            idx = name_to_idx[q]
            st = stations[idx]
            if q not in city_groups or q.endswith(("北", "南", "东", "西")):
                return {"type": "station", "label": st["name"], "city": st["city"], "indices": [idx]}
        if q_no_station in name_to_idx and raw.endswith("站"):
            idx = name_to_idx[q_no_station]
            st = stations[idx]
            return {"type": "station", "label": st["name"], "city": st["city"], "indices": [idx]}

    if q_no_city in city_groups:
        return {
            "type": "city",
            "label": f"{q_no_city}（全市）",
            "city": q_no_city,
            "indices": filter_city_idxs(city_groups[q_no_city]),
        }

    if q_no_station in name_to_idx:
        idx = name_to_idx[q_no_station]
        st = stations[idx]
        return {"type": "station", "label": st["name"], "city": st["city"], "indices": [idx]}

    # Fuzzy fallback: city prefix or station prefix
    for c, idxs in city_groups.items():
        if q_no_city in c:
            return {"type": "city", "label": f"{c}（全市）", "city": c, "indices": filter_city_idxs(idxs)}
    for st in stations:
        if not is_station_enabled(st, include_non_online):
            continue
        if q_no_station in st["name"] or (st["pinyin"] and q.lower() == st["pinyin"]):
            return {"type": "station", "label": st["name"], "city": st["city"], "indices": [st["idx"]]}

    return None


def _append_bucket_opts(opts, r, bucket, time_min, min_p, max_p, yw_p, cnt, fastest):
    p_dict = r[19] if len(r) > 19 and isinstance(r[19], dict) else None
    key = "h" if bucket == "hsr" else ("e" if bucket == "emu" else "c")
    pareto = p_dict.get(key) if p_dict else None
    if pareto and isinstance(pareto, list):
        for pt in pareto:
            if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                continue
            item = {
                "bucket": bucket,
                "label": BUCKET_LABEL[bucket],
                "time_min": int(pt[0]),
                "price": float(pt[1]),
                "cnt": cnt,
                "fastest": (pt[2] if len(pt) > 2 and pt[2] else fastest),
                "km": r[1],
                "calibrated": r[2] == 1,
                "same_train_verified": True,
            }
            if bucket in ("hsr", "emu"):
                item["max_price"] = max_p if max_p else float(pt[1])
            else:
                item["yw_price"] = yw_p
            opts.append(item)
    else:
        item = {
            "bucket": bucket,
            "label": BUCKET_LABEL[bucket],
            "time_min": time_min,
            "price": min_p,
            "cnt": cnt,
            "fastest": fastest,
            "km": r[1],
            "calibrated": r[2] == 1,
            "same_train_verified": True if cnt <= 1 else None,
        }
        if bucket in ("hsr", "emu"):
            item["max_price"] = max_p
        else:
            item["yw_price"] = yw_p
        opts.append(item)


def extract_options(r, train_type):
    opts = []
    if (train_type in ("all", "hsr", "hsr_emu")) and r[6] > 0 and r[3] > 0 and r[4] > 0:
        _append_bucket_opts(opts, r, "hsr", r[3], r[4], r[5], 0, r[6], r[7])
    if (train_type in ("all", "emu", "hsr_emu")) and r[11] > 0 and r[8] > 0 and r[9] > 0:
        _append_bucket_opts(opts, r, "emu", r[8], r[9], r[10], 0, r[11], r[12])
    if (train_type in ("all", "conv")) and r[16] > 0 and r[13] > 0 and r[14] > 0:
        _append_bucket_opts(opts, r, "conv", r[13], r[14], 0, r[15], r[16], r[17])
    return opts


def eval_plan_score(price, time_min, transfers, city_hops, conv_time, objective="price"):
    if objective == "time":
        return time_min + transfers * 60 + city_hops * 50 + price * 0.08
    if objective == "balanced":
        eff_hours = (time_min + transfers * 55 + city_hops * 55) / 60.0
        conv_fatigue = max(0.0, (conv_time - 600) / 60.0) * 18.0
        return price + 30.0 * eff_hours + transfers * 45 + city_hops * 35 + conv_fatigue
    return price + time_min * 1e-5 + transfers * 1e-3


def best_edge(r, train_type, objective="price"):
    opts = extract_options(r, train_type)
    if not opts:
        return None
    if objective == "time":
        return min(opts, key=lambda o: (eval_plan_score(o["price"], o["time_min"], 0, 0, 0, "time"), o["price"]))
    if objective == "balanced":
        return min(opts, key=lambda o: (eval_plan_score(o["price"], o["time_min"], 0, 0, o["time_min"] if o["bucket"] == "conv" else 0, "balanced"), o["price"]))
    return min(opts, key=lambda o: (o["price"], o["time_min"]))


MUNICIPALITIES = {"北京", "上海", "天津", "重庆"}
MAX_CITY_HOP_KM = 20.0
SAME_STATION_TRANSFER_PENALTY_MIN = 35
CITY_HOP_TRANSFER_PENALTY_MIN = 60


def haversine_km(lat1, lng1, lat2, lng2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def is_same_origin_area(origin, st):
    if origin["type"] != "city":
        return False
    if st["city"] == origin["city"]:
        return True
    if origin["city"] in MUNICIPALITIES and st["prov"] == origin["city"]:
        return True
    return False


def nearby_city_stations(u, stations, city_groups, max_km=MAX_CITY_HOP_KM, include_non_online=False):
    st_u = stations[u]
    res = [u]
    for v in city_groups[st_u["city"]]:
        if v == u:
            continue
        st_v = stations[v]
        if not is_station_enabled(st_v, include_non_online):
            continue
        if haversine_km(st_u["lat"], st_u["lng"], st_v["lat"], st_v["lng"]) <= max_km:
            res.append(v)
    return res
def write_last_query(base_dir, payload):
    out_path = os.path.join(base_dir, "data", "last-query.js")
    content = f"window.RAIL_LAST_QUERY = {json.dumps(payload, ensure_ascii=False)};\n"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(content)
    return f"file:///{os.path.join(base_dir, 'web', 'index.html').replace(os.sep, '/')}"


def fmt_time(minutes):
    m = int(round(minutes))
    if m < 60:
        return f"{m}分"
    h, rem = divmod(m, 60)
    return f"{h}小时" if rem == 0 else f"{h}h{rem:02d}m"


def run_reach(args, base_dir, stations, routes, code_to_idx, name_to_idx, city_groups):
    inc_non = getattr(args, "include_non_online", False)
    origin = resolve_endpoint(args.from_loc, stations, code_to_idx, name_to_idx, city_groups, include_non_online=inc_non)
    if not origin:
        return {"error": f"未找到出发地: {args.from_loc}"}

    origin_set = set(origin["indices"])
    max_time = int(round(args.max_hours * 60)) if args.max_hours and args.max_hours > 0 else None
    max_price = float(args.max_price) if args.max_price and args.max_price > 0 else None
    max_t = max(0, min(10, args.max_transfers))

    # 1. Direct reachability
    direct_best = {}
    for f_idx in origin["indices"]:
        for r in routes[f_idx]:
            to_idx = r[0]
            if to_idx in origin_set:
                continue
            if not is_station_enabled(stations[to_idx], inc_non):
                continue
            if is_same_origin_area(origin, stations[to_idx]):
                continue
            opts = extract_options(r, args.type)
            matched = [
                o for o in opts
                if (max_time is None or o["time_min"] <= max_time)
                and (max_price is None or o["price"] <= max_price)
            ]
            if not matched:
                continue
            for o in matched:
                o_copy = dict(o)
                o_copy["from_station"] = stations[f_idx]["name"]
                is_combo = max_time is not None and max_price is not None
                unverified_combo = bool(is_combo and o.get("same_train_verified") is not True)
                cur = direct_best.get(to_idx)
                if cur is None:
                    direct_best[to_idx] = {
                        "to_idx": to_idx,
                        "station": stations[to_idx]["name"],
                        "city": stations[to_idx]["city"],
                        "prov": stations[to_idx]["prov"],
                        "km": r[1],
                        "calibrated": r[2] == 1,
                        "min_price": o["price"],
                        "min_time_min": o["time_min"],
                        "from_station": stations[f_idx]["name"],
                        "same_train_verified": o.get("same_train_verified"),
                        "unverified_combo": unverified_combo,
                        "by_bucket": {o["bucket"]: o_copy},
                    }
                else:
                    if o["price"] < cur["min_price"] or (o["price"] == cur["min_price"] and o["time_min"] < cur["min_time_min"]):
                        cur["min_price"] = o["price"]
                        cur["from_station"] = stations[f_idx]["name"]
                    if o["time_min"] < cur["min_time_min"]:
                        cur["min_time_min"] = o["time_min"]
                    if r[2] == 1:
                        cur["calibrated"] = True
                    if o.get("same_train_verified") is True:
                        cur["same_train_verified"] = True
                    if not unverified_combo:
                        cur["unverified_combo"] = False
                    ex = cur["by_bucket"].get(o["bucket"])
                    if ex is None or o["price"] < ex["price"] or (o["price"] == ex["price"] and o["time_min"] < ex["time_min"]):
                        cur["by_bucket"][o["bucket"]] = o_copy

    # 2. Optional 1-transfer probe (or full multi-transfer up to max_t)
    probe_t = max(max_t, 1) if args.probe_transfer else max_t
    transfer_best = {}  # to_idx -> best plan within constraints
    if probe_t > 0:
        # Layered DP: layer[u] = (price, eff_time_min, pure_time_min, legs)
        # Keep cheapest state and fastest state per node
        cheap_layer = {idx: (0.0, 0, 0, []) for idx in origin["indices"]}
        fast_layer = {idx: (0.0, 0, 0, []) for idx in origin["indices"]}

        for hop in range(1, probe_t + 1):
            next_cheap = {}
            next_fast = {}
            sources = set(cheap_layer.keys()) | set(fast_layer.keys())

            for u in sources:
                states_u = []
                if u in cheap_layer:
                    states_u.append(cheap_layer[u])
                if u in fast_layer and fast_layer[u] != cheap_layer.get(u):
                    states_u.append(fast_layer[u])

                # Expand same-city hub if allowed (for hop >= 2)
                expand_nodes = [u]
                if hop >= 2 and args.allow_city_hop:
                    expand_nodes = nearby_city_stations(u, stations, city_groups, include_non_online=inc_non)

                for eu in expand_nodes:
                    is_city_hop = eu != u
                    for r in routes[eu]:
                        v = r[0]
                        if v in origin_set:
                            continue
                        if not is_station_enabled(stations[v], inc_non):
                            continue
                        if is_same_origin_area(origin, stations[v]):
                            continue
                        opts = extract_options(r, args.type)
                        if not opts:
                            continue
                        e_cheap = min(opts, key=lambda o: (o["price"], o["time_min"]))
                        e_fast = min(opts, key=lambda o: (o["time_min"], o["price"]))
                        cand_edges = [e_cheap] if e_cheap == e_fast else [e_cheap, e_fast]

                        for p0, eff0, t0, legs0 in states_u:
                            if any(lg["to_idx"] == v or lg["from_idx"] == v for lg in legs0):
                                continue
                            step_penalty = (CITY_HOP_TRANSFER_PENALTY_MIN if is_city_hop else SAME_STATION_TRANSFER_PENALTY_MIN) if hop >= 2 else 0
                            for e in cand_edges:
                                np = round(p0 + e["price"], 1)
                                nt = t0 + e["time_min"]
                                neff = eff0 + e["time_min"] + step_penalty
                                if max_price is not None and np > max_price:
                                    continue
                                if max_time is not None and neff > max_time:
                                    continue
                                leg = {
                                    "from_idx": eu,
                                    "from": stations[eu]["name"],
                                    "to_idx": v,
                                    "to": stations[v]["name"],
                                    "bucket": e["bucket"],
                                    "label": e["label"],
                                    "price": e["price"],
                                    "time_min": e["time_min"],
                                    "fastest": e["fastest"],
                                    "city_hop": is_city_hop,
                                }
                                new_legs = legs0 + [leg]
                                prev_c = next_cheap.get(v)
                                if prev_c is None or (np, neff) < (prev_c[0], prev_c[1]):
                                    next_cheap[v] = (np, neff, nt, new_legs)
                                prev_f = next_fast.get(v)
                                if prev_f is None or (neff, np) < (prev_f[1], prev_f[0]):
                                    next_fast[v] = (np, neff, nt, new_legs)

            if hop >= 2:
                for v, st_val in next_cheap.items():
                    np, neff, nt, legs = st_val
                    ex = transfer_best.get(v)
                    if ex is None or (np, neff) < (ex["total_price"], ex["effective_time_min"]):
                        transfer_best[v] = {
                            "to_idx": v,
                            "station": stations[v]["name"],
                            "city": stations[v]["city"],
                            "prov": stations[v]["prov"],
                            "transfers": hop - 1,
                            "total_price": np,
                            "total_time_min": nt,
                            "total_time": fmt_time(nt),
                            "transfer_penalty_min": neff - nt,
                            "effective_time_min": neff,
                            "effective_time": fmt_time(neff),
                            "legs": [
                                {k: lg[k] for k in ("from", "to", "label", "price", "time_min", "fastest", "city_hop")}
                                for lg in legs
                            ],
                        }
            cheap_layer = next_cheap
            fast_layer = next_fast

    # Merge results if max_t > 0
    combined = {}
    for to_idx, item in direct_best.items():
        combined[to_idx] = {
            "station": item["station"],
            "city": item["city"],
            "prov": item["prov"],
            "km": item["km"],
            "calibrated": item["calibrated"],
            "from_station": item["from_station"],
            "min_price": item["min_price"],
            "min_time_min": item["min_time_min"],
            "min_time": fmt_time(item["min_time_min"]),
            "mode": "direct",
            "same_train_verified": item.get("same_train_verified"),
            "unverified_combo": item.get("unverified_combo", False),
            "options": [
                {
                    "bucket": o["bucket"],
                    "label": o["label"],
                    "price": o["price"],
                    "time_min": o["time_min"],
                    "time": fmt_time(o["time_min"]),
                    "from_station": o["from_station"],
                    "fastest": o["fastest"],
                    "same_train_verified": o.get("same_train_verified"),
                }
                for o in sorted(item["by_bucket"].values(), key=lambda x: x["price"])
            ],
        }

    if max_t > 0:
        for to_idx, tp in transfer_best.items():
            if tp["transfers"] <= max_t and to_idx not in combined:
                combined[to_idx] = {
                    "station": tp["station"],
                    "city": tp["city"],
                    "prov": tp["prov"],
                    "from_station": tp["legs"][0]["from"],
                    "min_price": tp["total_price"],
                    "min_time_min": tp["total_time_min"],
                    "min_time": tp["total_time"],
                    "mode": f"{tp['transfers']}次中转",
                    "transfer_plan": tp,
                }

    # Aggregate best per city for concise human summary
    best_by_city = {}
    for item in combined.values():
        c = item["city"]
        ex = best_by_city.get(c)
        if ex is None or (item["min_price"], item["min_time_min"]) < (ex["min_price"], ex["min_time_min"]):
            best_by_city[c] = item

    provs = defaultdict(set)
    for item in combined.values():
        provs[item["prov"] or "其他"].add(item["city"])

    prov_summary = [
        {"prov": p, "city_count": len(cs), "cities": sorted(cs)[:12]}
        for p, cs in sorted(provs.items(), key=lambda kv: -len(kv[1]))
    ]

    city_list = sorted(best_by_city.values(), key=lambda x: (x["min_time_min"], x["min_price"]))
    bands = {"within_1h": [], "1h_to_2h": [], "2h_to_3h": [], "over_3h": []}
    for it in city_list:
        t = it["min_time_min"]
        if t <= 60:
            bands["within_1h"].append(it)
        elif t <= 120:
            bands["1h_to_2h"].append(it)
        elif t <= 180:
            bands["2h_to_3h"].append(it)
        else:
            bands["over_3h"].append(it)

    for k in bands:
        bands[k] = sorted(bands[k], key=lambda x: (x["min_price"], x["min_time_min"]))[:15]

    # Hidden 1-transfer gems (cities not reachable directly, or saved >= ¥10 via 1-transfer)
    gems = []
    if max_t == 0 and transfer_best:
        seen_cities = set()
        cand_gems = []
        for to_idx, tp in transfer_best.items():
            if tp["transfers"] != 1:
                continue
            d_item = direct_best.get(to_idx)
            if d_item is None and tp["city"] not in best_by_city:
                cand_gems.append((0, tp["total_price"], tp["total_time_min"], tp, "直达未入围，1转解锁"))
            elif d_item is not None and tp["total_price"] <= d_item["min_price"] - 10:
                save = round(d_item["min_price"] - tp["total_price"], 1)
                cand_gems.append((1, -save, tp["total_time_min"], tp, f"比直达省¥{save}"))
        cand_gems.sort(key=lambda x: (x[0], x[1], x[2]))
        for _, _, _, tp, reason in cand_gems:
            if tp["city"] in seen_cities:
                continue
            seen_cities.add(tp["city"])
            gems.append({
                "city": tp["city"],
                "station": tp["station"],
                "prov": tp["prov"],
                "reason": reason,
                "total_price": tp["total_price"],
                "total_time": tp["total_time"],
                "legs": tp["legs"],
            })
            if len(gems) >= 6:
                break

    result = {
        "mode": "reach",
        "query": {
            "from": origin["label"],
            "origin_station_count": len(origin["indices"]),
            "max_price": max_price,
            "max_hours": args.max_hours,
            "max_transfers": max_t,
            "train_type": args.type,
            "allow_city_hop": args.allow_city_hop,
        },
        "summary": {
            "reachable_stations": len(combined),
            "reachable_cities": len(best_by_city),
            "provinces": prov_summary,
        },
        "by_time_band": {k: v for k, v in bands.items() if v},
        "transfer_gems": gems,
    }
    if args.save_map:
        params = {
            "mode": "reach",
            "from": origin["label"],
            "maxH": args.max_hours if args.max_hours else 0,
            "maxP": args.max_price if args.max_price else 0,
            "maxT": max_t,
            "type": args.type,
            "cityHop": 1 if args.allow_city_hop else 0,
        }
        result["map_url"] = write_last_query(base_dir, params)
    return result


def run_layered_plan(origin_idxs, dest_set, routes, stations, city_groups, max_transfers, train_type, allow_city_hop, objective, include_non_online=False):
    # Returns best plan per hop count (hop = 1..max_transfers+1)
    # State: node -> (score, total_price, total_time, penalty_min, conv_time, city_hops, legs)
    def score_of(p, t, tr, hops, conv_t):
        sc = eval_plan_score(p, t, tr, hops, conv_t, objective)
        return (sc, p, t)

    layer = {idx: (score_of(0.0, 0, 0, 0, 0), 0.0, 0, 0, 0, 0, []) for idx in origin_idxs}
    best_by_hop = {}

    for hop in range(1, max_transfers + 2):
        next_layer = {}
        for u, (_, p0, t0, pen0, ct0, hops0, legs0) in layer.items():
            expand_nodes = [u]
            if hop >= 2 and allow_city_hop:
                expand_nodes = nearby_city_stations(u, stations, city_groups, include_non_online=include_non_online)

            for eu in expand_nodes:
                is_city_hop = eu != u
                step_penalty = (CITY_HOP_TRANSFER_PENALTY_MIN if is_city_hop else SAME_STATION_TRANSFER_PENALTY_MIN) if hop >= 2 else 0
                nhops = hops0 + (1 if is_city_hop else 0)
                for r in routes[eu]:
                    v = r[0]
                    if v in origin_idxs:
                        continue
                    if (v not in dest_set) and (not is_station_enabled(stations[v], include_non_online)):
                        continue
                    if any(lg["from_idx"] == v or lg["to_idx"] == v for lg in legs0):
                        continue
                    opts = [best_edge(r, train_type, "price")] if objective == "price" else extract_options(r, train_type)
                    for e in opts:
                        if not e:
                            continue
                        np = round(p0 + e["price"], 1)
                        nt = t0 + e["time_min"]
                        npen = pen0 + step_penalty
                        nct = ct0 + (e["time_min"] if e["bucket"] == "conv" else 0)
                        sc = score_of(np, nt, hop - 1, nhops, nct)
                        prev = next_layer.get(v)
                        if prev is None or sc < prev[0]:
                            leg = {
                                "from_idx": eu,
                                "from": stations[eu]["name"],
                                "from_city": stations[eu]["city"],
                                "to_idx": v,
                                "to": stations[v]["name"],
                                "to_city": stations[v]["city"],
                                "bucket": e["bucket"],
                                "label": e["label"],
                                "price": e["price"],
                                "max_price": e.get("max_price", 0),
                                "yw_price": e.get("yw_price", 0),
                                "time_min": e["time_min"],
                                "time": fmt_time(e["time_min"]),
                                "km": e["km"],
                                "fastest": e["fastest"],
                                "calibrated": e["calibrated"],
                                "same_train_verified": e.get("same_train_verified"),
                                "city_hop": is_city_hop,
                            }
                            next_layer[v] = (sc, np, nt, npen, nct, nhops, legs0 + [leg])

        # Record best arrival at dest_set for this hop
        best_dest = None
        for d in dest_set:
            cand = next_layer.get(d)
            if cand and (best_dest is None or cand[0] < best_dest[0]):
                best_dest = cand
        if best_dest:
            _, np, nt, npen, nct, nhops, legs = best_dest
            eff_t = nt + npen
            best_by_hop[hop] = {
                "transfers": hop - 1,
                "total_price": np,
                "total_time_min": nt,
                "total_time": fmt_time(nt),
                "transfer_penalty_min": npen,
                "effective_time_min": eff_t,
                "effective_time": fmt_time(eff_t),
                "total_km": sum(lg["km"] for lg in legs),
                "conv_time_min": nct,
                "city_hops": nhops,
                "same_train_verified": True if all(lg.get("same_train_verified") is True for lg in legs) else None,
                "legs": [
                    {k: lg[k] for k in ("from", "to", "label", "price", "max_price", "yw_price", "time_min", "time", "km", "fastest", "calibrated", "same_train_verified", "city_hop")}
                    for lg in legs
                ],
            }
        # Prune destination nodes from continuing further
        for d in dest_set:
            next_layer.pop(d, None)
        layer = next_layer

    return best_by_hop


def run_plan(args, base_dir, stations, routes, code_to_idx, name_to_idx, city_groups):
    inc_non = getattr(args, "include_non_online", False)
    origin = resolve_endpoint(args.from_loc, stations, code_to_idx, name_to_idx, city_groups, include_non_online=inc_non)
    dest = resolve_endpoint(args.to_loc, stations, code_to_idx, name_to_idx, city_groups, include_non_online=inc_non)
    if not origin:
        return {"error": f"未找到出发地: {args.from_loc}"}
    if not dest:
        return {"error": f"未找到目的地: {args.to_loc}"}

    origin_set = set(origin["indices"])
    dest_set = set(dest["indices"])
    max_t = max(0, min(10, args.max_transfers))

    # 1. Direct options by bucket
    direct_by_bucket = {}
    for f_idx in origin["indices"]:
        for r in routes[f_idx]:
            if r[0] not in dest_set:
                continue
            for o in extract_options(r, args.type):
                b = o["bucket"]
                ex = direct_by_bucket.get(b)
                if ex is None or (o["price"], o["time_min"]) < (ex["price"], ex["time_min"]):
                    direct_by_bucket[b] = {
                        "from": stations[f_idx]["name"],
                        "to": stations[r[0]]["name"],
                        "bucket": b,
                        "label": o["label"],
                        "price": o["price"],
                        "max_price": o.get("max_price", 0),
                        "yw_price": o.get("yw_price", 0),
                        "time_min": o["time_min"],
                        "time": fmt_time(o["time_min"]),
                        "km": o["km"],
                        "fastest": o["fastest"],
                        "cnt": o["cnt"],
                        "calibrated": o["calibrated"],
                        "same_train_verified": o.get("same_train_verified"),
                    }

    direct_min_price = min((d["price"] for d in direct_by_bucket.values()), default=None)

    # 2. Multi-objective layered DP (synced with web 3-strategy formulas)
    cheap_hops = run_layered_plan(origin_set, dest_set, routes, stations, city_groups, max_t, args.type, args.allow_city_hop, "price", include_non_online=inc_non)
    fast_hops = run_layered_plan(origin_set, dest_set, routes, stations, city_groups, max_t, args.type, args.allow_city_hop, "time", include_non_online=inc_non)
    bal_hops = run_layered_plan(origin_set, dest_set, routes, stations, city_groups, max_t, args.type, args.allow_city_hop, "balanced", include_non_online=inc_non)

    def plan_sig(p):
        return tuple((lg["from"], lg["to"], lg["label"], lg["price"], lg["time_min"]) for lg in p["legs"])

    recommended = []
    seen = set()

    def add_plan(tag, p):
        if not p:
            return
        sig = plan_sig(p)
        if sig in seen:
            return
        seen.add(sig)
        item = dict(p)
        item["tag"] = tag
        if direct_min_price is not None and p["transfers"] > 0 and p["total_price"] < direct_min_price:
            item["savings_vs_direct"] = round(direct_min_price - p["total_price"], 1)
        recommended.append(item)

    all_bal = sorted(bal_hops.values(), key=lambda x: eval_plan_score(x["total_price"], x["total_time_min"], x["transfers"], x.get("city_hops", 0), x.get("conv_time_min", 0), "balanced"))
    if all_bal:
        add_plan("推荐路线", all_bal[0])

    if 1 in cheap_hops:
        add_plan("直达最便宜", cheap_hops[1])
    if 1 in fast_hops:
        add_plan("直达最快", fast_hops[1])

    all_cheap = sorted(cheap_hops.values(), key=lambda x: (x["total_price"], x["effective_time_min"]))
    if all_cheap:
        add_plan("价格最低", all_cheap[0])

    all_fast = sorted(fast_hops.values(), key=lambda x: eval_plan_score(x["total_price"], x["total_time_min"], x["transfers"], x.get("city_hops", 0), x.get("conv_time_min", 0), "time"))
    if all_fast:
        add_plan("耗时最短", all_fast[0])

    for hop in sorted(cheap_hops.keys()):
        if len(recommended) >= args.top:
            break
        add_plan(f"{hop - 1}次中转最低价" if hop > 1 else "直达方案", cheap_hops[hop])

    result = {
        "mode": "plan",
        "query": {
            "from": origin["label"],
            "to": dest["label"],
            "max_transfers": max_t,
            "train_type": args.type,
            "allow_city_hop": args.allow_city_hop,
        },
        "direct_options": list(direct_by_bucket.values()),
        "recommended_plans": recommended,
    }
    if args.save_map:
        params = {
            "mode": "plan",
            "from": origin["label"],
            "to": dest["label"],
            "maxT": max_t,
            "type": args.type,
            "cityHop": 1 if args.allow_city_hop else 0,
        }
        result["map_url"] = write_last_query(base_dir, params)
    return result


def main():
    parser = argparse.ArgumentParser(description="China Railway Offline Fare & Route Query Engine")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_reach = sub.add_parser("reach", help="Query reachable destinations from an origin within price/time budget")
    p_reach.add_argument("--from", dest="from_loc", required=True, help="Origin city or station name/telecode")
    p_reach.add_argument("--max-price", type=float, default=0, help="Max fare in RMB (0 = unlimited)")
    p_reach.add_argument("--max-hours", type=float, default=0, help="Max travel duration in hours (0 = unlimited)")
    p_reach.add_argument("--max-transfers", type=int, default=0, help="Max transfers (0..10)")
    p_reach.add_argument("--type", choices=["all", "hsr", "emu", "hsr_emu", "conv"], default="all")
    p_reach.add_argument("--allow-city-hop", action="store_true")
    p_reach.add_argument("--include-non-online", action="store_true", help="Include 331 non-online-ticketed rural/commuter stations")
    p_reach.add_argument("--no-probe-transfer", dest="probe_transfer", action="store_false", default=True)
    p_reach.add_argument("--save-map", action="store_true", help="Save this query into data/last-query.js for web/index.html")

    p_plan = sub.add_parser("plan", help="Find cheapest, fastest, and balanced multi-transfer routes between two places")
    p_plan.add_argument("--from", dest="from_loc", required=True, help="Origin city or station")
    p_plan.add_argument("--to", dest="to_loc", required=True, help="Destination city or station")
    p_plan.add_argument("--max-transfers", type=int, default=2, help="Max transfers (0..10)")
    p_plan.add_argument("--type", choices=["all", "hsr", "emu", "hsr_emu", "conv"], default="all")
    p_plan.add_argument("--allow-city-hop", action="store_true")
    p_plan.add_argument("--include-non-online", action="store_true", help="Include 331 non-online-ticketed rural/commuter stations")
    p_plan.add_argument("--top", type=int, default=6)
    p_plan.add_argument("--save-map", action="store_true", help="Save this query into data/last-query.js for web/index.html")

    sub.add_parser("reset-map", help="Reset data/last-query.js to null so web/index.html opens cleanly")

    args = parser.parse_args()
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if args.mode == "reset-map":
        url = write_last_query(base_dir, None)
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps({"mode": "reset-map", "map_url": url}, ensure_ascii=False))
        return

    base_dir, stations, routes, code_to_idx, name_to_idx, city_groups = load_dataset()

    if args.mode == "reach":
        result = run_reach(args, base_dir, stations, routes, code_to_idx, name_to_idx, city_groups)
    else:
        result = run_plan(args, base_dir, stations, routes, code_to_idx, name_to_idx, city_groups)

    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

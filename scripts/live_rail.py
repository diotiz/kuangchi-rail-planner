#!/usr/bin/env python3
"""
scripts/live_rail.py — 12306 按需实时查票 & 多段换乘衔接验票工具
- 100% 零第三方依赖（仅用 Python 3 标准库）
- 只读引用同 Skill 下的 data/china-stations.js 车站电报码表
- 内置防风控护栏：单线程串行、1.0–1.8s 随机礼貌间隔、会话缓存、遇限流/302 立刻停止不硬怼
- 支持两种模式：
  1. direct: 查询两站之间指定日期的 12306 实时车次、余票、起售时间与真实票价
  2. verify: 验证一条多段换乘路径（如 一面坡 长春 昆明 蒙自）的真实车次衔接、候车时长、余票与总价
"""

import argparse
import datetime
import http.cookiejar
import json
import os
import random
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# 强制 Windows 终端 UTF-8 输出
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_STATIONS_JS = os.path.normpath(
    os.path.join(SCRIPT_DIR, "..", "data", "china-stations.js")
)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

PRICE_CHUNK_RE = re.compile(r"^[0-9A-Z]\d{4}\d[03]\d{3}$")

SEAT_CODE_MAP = {
    "9": ("business", "商务座"),
    "S": ("business", "商务座"),
    "P": ("special", "特等座"),
    "M": ("first", "一等座"),
    "O": ("second", "二等座"),
    "6": ("highSoft", "高级软卧"),
    "4": ("softSleep", "软卧"),
    "D": ("dongwo", "动卧"),
    "J": ("dongwo", "动卧"),
    "I": ("dongwo", "动卧"),
    "3": ("hardSleep", "硬卧"),
    "1": ("hardSeat", "硬座"),
}

SEAT_AVAIL_FIELDS = [
    ("hardSeat", "硬座", 29),
    ("second", "二等座", 30),
    ("hardSleep", "硬卧", 28),
    ("first", "一等座", 31),
    ("softSleep", "软卧", 23),
    ("business", "商务座", 32),
    ("noSeat", "无座", 26),
]


def load_stations(path: str):
    """只读加载 data/china-stations.js，构建 站名/电报码 索引。"""
    if not os.path.exists(path):
        raise FileNotFoundError(f"找不到车站表: {path}")
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    eq = raw.find("=")
    if eq != -1:
        raw = raw[eq + 1 :].strip()
    if raw.endswith(";"):
        raw = raw[:-1]
    rows = json.loads(raw)
    by_name = {}
    by_code = {}
    for r in rows:
        code, name, pinyin, city, prov = r[0], r[1], r[2], r[3], r[4]
        info = {"code": code, "name": name, "pinyin": pinyin, "city": city, "prov": prov}
        by_name[name] = info
        by_code[code.upper()] = info
    return by_name, by_code


def resolve_station(query: str, by_name: dict, by_code: dict):
    q = query.strip()
    q = re.sub(r"（全市）|\(全市\)|全市$", "", q).strip()
    if q.endswith("站") and q[:-1] in by_name:
        q = q[:-1]
    if q in by_name:
        return by_name[q]
    if q.upper() in by_code:
        return by_code[q.upper()]
    for name, info in by_name.items():
        if name.startswith(q):
            return info
    raise ValueError(f"未找到车站「{query}」，请检查站名或电报码")


def parse_duration_mins(dur_str: str) -> int:
    try:
        h, m = dur_str.split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return 0


def fmt_mins(mins: int) -> str:
    h, m = divmod(int(mins), 60)
    if h == 0:
        return f"{m}分"
    if m == 0:
        return f"{h}h"
    return f"{h}h{m:02d}m"


def fmt_avail(val: str) -> str:
    if not val or val == "无":
        return "无"
    if val == "有":
        return "有"
    if val in ("***", "--"):
        return "--"
    if val == "*":
        return "未开售"
    if val.isdigit():
        return val if int(val) > 0 else "无"
    return val


def clean_btn_text(raw: str) -> str:
    """清理 12306 按钮字段，如 '1月1日<br/>15点起售' -> '1月1日 15点起售'。"""
    if not raw:
        return ""
    text = re.sub(r"<br\s*/?>", " ", raw, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_yp_ex_str(fields):
    """从 12306 返回的 fields 数组中解析各席别真实票价（yp_ex_str）。"""
    price_str = None
    candidates = []
    if len(fields) > 39:
        candidates.append(fields[39])
    for idx in range(35, len(fields)):
        if idx != 39:
            candidates.append(fields[idx])
    for s in candidates:
        if not s or len(s) < 10 or len(s) % 10 != 0:
            continue
        ok = True
        for i in range(0, len(s), 10):
            if not PRICE_CHUNK_RE.match(s[i : i + 10]):
                ok = False
                break
        if ok:
            price_str = s
            break

    prices = {}
    if not price_str:
        return prices

    for i in range(0, len(price_str), 10):
        chunk = price_str[i : i + 10]
        seat_ch = chunk[0]
        yuan = int(chunk[1:5])
        jiao = int(chunk[5])
        flag = chunk[6]
        price = round(yuan + jiao / 10.0, 1)
        if price <= 0:
            continue
        if flag == "3":
            if "noSeat" not in prices or price < prices["noSeat"]:
                prices["noSeat"] = price
        elif seat_ch in SEAT_CODE_MAP:
            key = SEAT_CODE_MAP[seat_ch][0]
            if key not in prices or price < prices[key]:
                prices[key] = price

    if "dongwo" in prices and "softSleep" not in prices:
        prices["softSleep"] = prices["dongwo"]
    return prices


class Rail12306Client:
    """轻量 12306 免登录查票客户端（单线程串行、礼貌限速、遇风控立刻停止）。"""

    def __init__(self, delay_sec: float = 1.0, delay_max: float = 1.8):
        self.cj = http.cookiejar.CookieJar()
        ctx = ssl.create_default_context()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj),
            urllib.request.HTTPSHandler(context=ctx),
        )
        self.query_path = "leftTicket/queryG"
        self.initialized = False
        self.delay_sec = max(0.6, delay_sec)
        self.delay_max = max(self.delay_sec, delay_max)
        self.last_req_ts = 0.0
        self.cache = {}

    def _throttle(self):
        now = time.time()
        target = random.uniform(self.delay_sec, self.delay_max) if self.delay_max > self.delay_sec else self.delay_sec
        wait = target - (now - self.last_req_ts)
        if wait > 0:
            time.sleep(wait)
        self.last_req_ts = time.time()

    def init_session(self, force: bool = False):
        if self.initialized and not force:
            return
        self._throttle()
        req = urllib.request.Request(
            "https://kyfw.12306.cn/otn/leftTicket/init?linktypeid=dc",
            headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*"},
        )
        with self.opener.open(req, timeout=12) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        m = re.search(r"var\s+CLeftTicketUrl\s*=\s*['\"]([^'\"]+)['\"]", html)
        if m:
            self.query_path = m.group(1).lstrip("/")
        self.initialized = True

    def query_trains(self, from_code: str, to_code: str, date_str: str, exact_station: bool = True):
        cache_key = (from_code, to_code, date_str)
        if cache_key in self.cache:
            raw_list = self.cache[cache_key]
            if exact_station:
                return [t for t in raw_list if t["fromCode"] == from_code and t["toCode"] == to_code]
            return raw_list

        self.init_session()
        params = urllib.parse.urlencode(
            {
                "leftTicketDTO.train_date": date_str,
                "leftTicketDTO.from_station": from_code,
                "leftTicketDTO.to_station": to_code,
                "purpose_codes": "ADULT",
            }
        )
        url = f"https://kyfw.12306.cn/otn/{self.query_path}?{params}"

        data = None
        # 最多尝试 2 次（仅用于 Cookie 初次过期刷新），绝不死循环硬怼
        for attempt in range(2):
            self._throttle()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": UA,
                    "Referer": "https://kyfw.12306.cn/otn/leftTicket/init",
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json, text/javascript, */*; q=0.01",
                },
            )
            try:
                with self.opener.open(req, timeout=12) as resp:
                    body = resp.read().decode("utf-8", errors="ignore")
                if body.startswith("{"):
                    data = json.loads(body)
                    break
                if attempt == 0:
                    self.init_session(force=True)
                    url = f"https://kyfw.12306.cn/otn/{self.query_path}?{params}"
                else:
                    raise RuntimeError("12306 返回非 JSON（可能触发临时限流），已停止请求，请稍后再试。")
            except urllib.error.HTTPError as e:
                if e.code in (302, 403, 429):
                    raise RuntimeError(f"12306 触发限流 (HTTP {e.code})，已立即停止请求，请几分钟后再试。")
                raise RuntimeError(f"12306 请求失败 (HTTP {e.code})")
            except RuntimeError:
                raise
            except Exception as e:
                if attempt == 1:
                    raise RuntimeError(f"12306 网络请求失败: {e}")
                self.init_session(force=True)

        if not data or not isinstance(data.get("data"), dict):
            self.cache[cache_key] = []
            return []

        smap = data["data"].get("map") or {}
        results = []
        base_date = datetime.datetime.strptime(date_str, "%Y-%m-%d")

        for row in data["data"].get("result") or []:
            f = row.split("|")
            if len(f) < 35:
                continue
            btn_text = clean_btn_text(f[1])
            train_no = f[3]
            f_code = f[6]
            t_code = f[7]
            start_t = f[8]
            arrive_t = f[9]
            dur_str = f[10]
            can_buy_flag = f[11]
            can_buy = can_buy_flag == "Y"
            not_on_sale = (can_buy_flag == "IS_TIME_NOT_BUY") or ("起售" in btn_text) or ("暂停" in btn_text)

            if start_t == "24:00" or ":" not in start_t:
                continue

            dur_mins = parse_duration_mins(dur_str)
            sh, sm = map(int, start_t.split(":"))
            dep_dt = base_date.replace(hour=sh, minute=sm)
            arr_dt = dep_dt + datetime.timedelta(minutes=dur_mins)

            prices = parse_yp_ex_str(f)
            seats = {}
            cheapest_avail = None
            cheapest_any = None

            for key, label, idx in SEAT_AVAIL_FIELDS:
                avail = fmt_avail(f[idx] if idx < len(f) else "")
                price = prices.get(key)
                if avail != "--" or price is not None:
                    seats[key] = {"label": label, "avail": avail, "price": price}
                if price is not None:
                    if cheapest_any is None or price < cheapest_any[0]:
                        cheapest_any = (price, label, avail)
                    if can_buy and avail not in ("无", "--", "", "未开售"):
                        if cheapest_avail is None or price < cheapest_avail[0]:
                            cheapest_avail = (price, label, avail)

            results.append(
                {
                    "trainNo": train_no,
                    "fromCode": f_code,
                    "fromName": smap.get(f_code, f_code),
                    "toCode": t_code,
                    "toName": smap.get(t_code, t_code),
                    "date": date_str,
                    "startTime": start_t,
                    "arriveTime": arrive_t,
                    "depDt": dep_dt,
                    "arrDt": arr_dt,
                    "durMins": dur_mins,
                    "durStr": dur_str,
                    "canBuy": can_buy,
                    "notOnSale": not_on_sale,
                    "btnText": btn_text,
                    "seats": seats,
                    "cheapestAvail": cheapest_avail,
                    "cheapestAny": cheapest_any,
                }
            )

        self.cache[cache_key] = results
        if exact_station:
            return [t for t in results if t["fromCode"] == from_code and t["toCode"] == to_code]
        return results


def format_price(p):
    if p is None:
        return "?"
    return f"¥{int(p)}" if p == int(p) else f"¥{p:.1f}"


def cmd_direct(args, by_name, by_code):
    o = resolve_station(args.origin, by_name, by_code)
    d = resolve_station(args.dest, by_name, by_code)
    client = Rail12306Client(delay_sec=0.8)
    trains = client.query_trains(o["code"], d["code"], args.date, exact_station=not args.city)

    if args.only_avail:
        trains = [t for t in trains if t["cheapestAvail"] is not None]

    if args.sort == "price":
        trains.sort(
            key=lambda t: (
                0 if t["cheapestAvail"] else (1 if t["notOnSale"] else 2),
                t["cheapestAvail"][0]
                if t["cheapestAvail"]
                else (t["cheapestAny"][0] if t["cheapestAny"] else 99999),
                t["durMins"],
            )
        )
    elif args.sort == "time":
        trains.sort(key=lambda t: (t["durMins"], t["depDt"]))
    else:
        trains.sort(key=lambda t: t["depDt"])

    scope = "同城全部站" if args.city else "精确单站"
    print(
        f"【12306 实时查票 · {scope}】{o['name']}({o['code']}) → {d['name']}({d['code']}) | "
        f"日期: {args.date} | 共 {len(trains)} 趟"
    )
    if not trains:
        print("  暂无符合条件的直达车次。")
        return

    for t in trains[: args.limit]:
        day_diff = (t["arrDt"].date() - t["depDt"].date()).days
        day_tag = f"+{day_diff}" if day_diff > 0 else ""
        seat_parts = []
        for key, label, _ in SEAT_AVAIL_FIELDS:
            s = t["seats"].get(key)
            if not s:
                continue
            if s["price"] is None and s["avail"] in ("无", "--"):
                continue
            p_str = format_price(s["price"]) if s["price"] is not None else ""
            seat_parts.append(f"{label}{p_str}({s['avail']})")
        seats_str = " | ".join(seat_parts) if seat_parts else "暂无席别信息"
        status_tag = f" [{t['btnText']}]" if (t["notOnSale"] and t["btnText"] and t["btnText"] != "预订") else ""
        print(
            f"  {t['trainNo']:<6} {t['fromName']} {t['startTime']} → {t['toName']} {t['arriveTime']}{day_tag:<2} "
            f"({fmt_mins(t['durMins']):<6}) | {seats_str}{status_tag}"
        )


def cmd_verify(args, by_name, by_code):
    stations = [resolve_station(s, by_name, by_code) for s in args.stops]
    if len(stations) < 2:
        raise ValueError("至少需要提供 2 个车站（起点和终点）")

    client = Rail12306Client(delay_sec=0.8)
    min_wait = args.min_transfer
    max_wait = args.max_wait
    exact = not args.city

    s0, s1 = stations[0], stations[1]
    leg0_trains = client.query_trains(s0["code"], s1["code"], args.date, exact_station=exact)
    if args.earliest_dep:
        leg0_trains = [t for t in leg0_trains if t["startTime"] >= args.earliest_dep]
    if args.only_avail:
        leg0_trains = [t for t in leg0_trains if t["cheapestAvail"] is not None]

    chain_str = " → ".join(s["name"] for s in stations)
    scope = "同城全部站" if args.city else "精确单站"
    print(
        f"【12306 实时多段衔接验票 · {scope}】{chain_str} | 出发日: {args.date} | "
        f"换乘要求: {min_wait}分 ~ {fmt_mins(max_wait)}"
    )

    if not leg0_trains:
        print(f"  第 1 段 {s0['name']} → {s1['name']} ({args.date}) 无符合条件的实时车次。")
        return

    def prune_trains(tlist, cap=14):
        if len(tlist) <= cap:
            return tlist
        by_p = sorted(
            tlist,
            key=lambda t: (
                0 if t["cheapestAvail"] else (1 if t["notOnSale"] else 2),
                t["cheapestAvail"][0]
                if t["cheapestAvail"]
                else (t["cheapestAny"][0] if t["cheapestAny"] else 99999),
                t["durMins"],
            ),
        )
        by_t = sorted(tlist, key=lambda t: (t["durMins"], t["depDt"]))
        picked = []
        seen = set()
        for t in by_p[: cap // 2 + 2] + by_t[: cap // 2 + 2]:
            k = (t["trainNo"], t["date"], t["fromCode"], t["toCode"])
            if k not in seen:
                seen.add(k)
                picked.append(t)
        return picked[:cap]

    paths = []
    for t in prune_trains(leg0_trains, cap=15):
        best = t["cheapestAvail"] or t["cheapestAny"]
        p = best[0] if best else 99999
        paths.append(
            {
                "legs": [t],
                "waits": [],
                "totalPrice": p,
                "allAvail": t["cheapestAvail"] is not None,
                "hasNotOnSale": t["notOnSale"],
            }
        )

    for leg_idx in range(1, len(stations) - 1):
        u = stations[leg_idx]
        v = stations[leg_idx + 1]

        needed_dates = set()
        for p in paths:
            arr_dt = p["legs"][-1]["arrDt"]
            earliest_dep = arr_dt + datetime.timedelta(minutes=min_wait)
            latest_dep = arr_dt + datetime.timedelta(minutes=max_wait)
            d = earliest_dep.date()
            while d <= latest_dep.date():
                needed_dates.add(d.strftime("%Y-%m-%d"))
                d += datetime.timedelta(days=1)

        date_trains = {}
        for d_str in sorted(needed_dates):
            tlist = client.query_trains(u["code"], v["code"], d_str, exact_station=exact)
            if args.only_avail:
                tlist = [t for t in tlist if t["cheapestAvail"] is not None]
            date_trains[d_str] = prune_trains(tlist, cap=15)

        next_paths = []
        for p in paths:
            arr_dt = p["legs"][-1]["arrDt"]
            earliest_dep = arr_dt + datetime.timedelta(minutes=min_wait)
            latest_dep = arr_dt + datetime.timedelta(minutes=max_wait)
            d = earliest_dep.date()
            while d <= latest_dep.date():
                d_str = d.strftime("%Y-%m-%d")
                for t2 in date_trains.get(d_str, []):
                    wait_m = int((t2["depDt"] - arr_dt).total_seconds() // 60)
                    if min_wait <= wait_m <= max_wait:
                        best2 = t2["cheapestAvail"] or t2["cheapestAny"]
                        price2 = best2[0] if best2 else 99999
                        next_paths.append(
                            {
                                "legs": p["legs"] + [t2],
                                "waits": p["waits"] + [wait_m],
                                "totalPrice": round(p["totalPrice"] + price2, 1),
                                "allAvail": p["allAvail"] and (t2["cheapestAvail"] is not None),
                                "hasNotOnSale": p["hasNotOnSale"] or t2["notOnSale"],
                            }
                        )
                d += datetime.timedelta(days=1)

        if not next_paths:
            print(f"  第 {leg_idx + 1} 段 {u['name']} → {v['name']} 在换乘窗口内无法衔接到车次。")
            return

        next_paths.sort(
            key=lambda x: (
                0 if x["allAvail"] else (1 if x["hasNotOnSale"] else 2),
                x["totalPrice"],
                int((x["legs"][-1]["arrDt"] - x["legs"][0]["depDt"]).total_seconds() // 60),
            )
        )
        by_fast = sorted(
            next_paths,
            key=lambda x: (
                0 if x["allAvail"] else (1 if x["hasNotOnSale"] else 2),
                int((x["legs"][-1]["arrDt"] - x["legs"][0]["depDt"]).total_seconds() // 60),
                x["totalPrice"],
            ),
        )
        merged = []
        seen_sig = set()
        for item in next_paths[:20] + by_fast[:10]:
            sig = tuple((l["trainNo"], l["date"], l["fromCode"], l["toCode"]) for l in item["legs"])
            if sig not in seen_sig:
                seen_sig.add(sig)
                merged.append(item)
        paths = merged

    for p in paths:
        p["totalMins"] = int((p["legs"][-1]["arrDt"] - p["legs"][0]["depDt"]).total_seconds() // 60)
        p["rideMins"] = sum(l["durMins"] for l in p["legs"])
        p["waitMins"] = sum(p["waits"])

    def status_rank(x):
        if x["allAvail"]:
            return 0
        if x["hasNotOnSale"]:
            return 1
        return 2

    if args.sort == "wait":
        paths.sort(key=lambda x: (status_rank(x), x["waitMins"], x["totalPrice"]))
    elif args.sort == "time":
        paths.sort(key=lambda x: (status_rank(x), x["totalMins"], x["totalPrice"]))
    else:
        paths.sort(key=lambda x: (status_rank(x), x["totalPrice"], x["waitMins"]))

    print(f"共找到 {len(paths)} 套可实际衔接的实时组合（本次仅向 12306 发起了 {len(client.cache)} 次轻量请求）：\n")

    for idx, p in enumerate(paths[: args.limit], 1):
        if p["allAvail"]:
            status = "全程有票"
        elif p["hasNotOnSale"]:
            status = "含待起售段"
        else:
            status = "含无票段(可候补)"
        dep_s = p["legs"][0]["depDt"].strftime("%m-%d %H:%M")
        arr_s = p["legs"][-1]["arrDt"].strftime("%m-%d %H:%M")
        print(
            f"方案 {idx} | 总价 {format_price(p['totalPrice'])} | {status} | "
            f"全程 {fmt_mins(p['totalMins'])}（乘车 {fmt_mins(p['rideMins'])} + 候车 {fmt_mins(p['waitMins'])}）| "
            f"{dep_s} → {arr_s}"
        )
        for i, leg in enumerate(p["legs"]):
            best = leg["cheapestAvail"] or leg["cheapestAny"]
            if best:
                if leg["notOnSale"] and leg["btnText"]:
                    seat_desc = f"{best[1]} {format_price(best[0])} ({leg['btnText']})"
                else:
                    seat_desc = f"{best[1]} {format_price(best[0])} (余票:{best[2]})"
            else:
                seat_desc = leg["btnText"] or "暂无票价"
            print(
                f"  第{i+1}程 {leg['trainNo']:<6} | {leg['fromName']}({leg['depDt'].strftime('%m-%d %H:%M')}) → "
                f"{leg['toName']}({leg['arrDt'].strftime('%m-%d %H:%M')}) [{fmt_mins(leg['durMins'])}] | {seat_desc}"
            )
            if i < len(p["waits"]):
                next_leg = p["legs"][i + 1]
                if leg["toCode"] != next_leg["fromCode"]:
                    print(f"      ↳ ⚠️ 需同城跨站：{leg['toName']} → {next_leg['fromName']}（间隔 {fmt_mins(p['waits'][i])}）")
                else:
                    print(f"      ↳ 在 {leg['toName']} 站同站换乘等候 {fmt_mins(p['waits'][i])}")
        print()


def main():
    tomorrow = (datetime.date.today() + datetime.timedelta(days=2)).strftime("%Y-%m-%d")
    parser = argparse.ArgumentParser(description="12306 按需实时查票与多段衔接验票")
    parser.add_argument("--stations", default=DEFAULT_STATIONS_JS, help="china-stations.js 路径")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_dir = sub.add_parser("direct", help="查两站直达实时车次、余票与票价")
    p_dir.add_argument("origin", help="出发站名或电报码")
    p_dir.add_argument("dest", help="到达站名或电报码")
    p_dir.add_argument("--date", default=tomorrow, help=f"出发日期 YYYY-MM-DD (默认 {tomorrow})")
    p_dir.add_argument("--sort", choices=["price", "time", "depart"], default="price")
    p_dir.add_argument("--only-avail", action="store_true", help="仅显示当前可买且有票车次")
    p_dir.add_argument("--city", action="store_true", help="保留同城其他车站车次（默认严格精确匹配所选站）")
    p_dir.add_argument("--limit", type=int, default=12)

    p_ver = sub.add_parser("verify", help="验证多段中转路径的实时车次衔接、候车与余票")
    p_ver.add_argument("stops", nargs="+", help="依次列出沿途车站，如: 一面坡 长春 昆明 蒙自")
    p_ver.add_argument("--date", default=tomorrow, help=f"首段出发日期 YYYY-MM-DD (默认 {tomorrow})")
    p_ver.add_argument("--earliest-dep", default="", help="首段最早出发时刻 HH:MM，如 06:00")
    p_ver.add_argument("--min-transfer", type=int, default=30, help="最短换乘时间（分钟，默认 30）")
    p_ver.add_argument("--max-wait", type=int, default=1440, help="最长候车时间（分钟，默认 1440 即 24 小时）")
    p_ver.add_argument("--sort", choices=["price", "wait", "time"], default="price", help="排序优先级")
    p_ver.add_argument("--city", action="store_true", help="保留同城其他车站车次（默认严格精确匹配所选站）")
    p_ver.add_argument("--only-avail", action="store_true", help="仅保留全程当前可买有票的组合")
    p_ver.add_argument("--limit", type=int, default=5)

    args = parser.parse_args()
    by_name, by_code = load_stations(args.stations)
    if args.cmd == "direct":
        cmd_direct(args, by_name, by_code)
    elif args.cmd == "verify":
        cmd_verify(args, by_name, by_code)


if __name__ == "__main__":
    main()

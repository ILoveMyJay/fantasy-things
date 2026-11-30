#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_news_ddx.py - 消息剧本 × Level-2 主力大单 (DDX) 秒级验毒 CLI & 弱市干柴池引擎
专为 7x24 AI Agent (如 Muse) 与本地盘中决策协同设计（纯 Python 标准库，零外部依赖）：
1. 输入股票/ETF 代码或中文名称 + 新闻剧本等级 (S/A/B/C)，1~3 秒内实时拉取：
   - 现价、涨跌幅、成交额、流通市值（腾讯秒级接口）
   - 东财官方中台 Level-2 主力净额、超大单净额、DDX (%)（ETF 严格遵守 DDX 防火墙不伪造大单）
   - 5日/10日/20日均线与 BIAS5 / BIAS20 乖离率（识别超买与回踩舒适区）
   - 当前双创拥挤度 TCR_DoubleTech 快照
2. 输出红/橙/绿/蓝/黄五色“验毒结论”，杜绝看利好追高接主力派发飞刀。
3. 支持 `--save-dry-powder` 自动归档弱市利好钝化催化至 `references/dry_powder_pool.json`，
   并在 S 级政策点火或大盘放量拐点时通过 `--check-dry-powder` 一键唤醒扫描。
"""

from __future__ import annotations

import os
import sys
import json
import argparse
import datetime
import urllib.request
import urllib.parse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = Path(__file__).resolve().parent.parent
REFS_DIR = BASE_DIR / "references"
DRY_POWDER_PATH = REFS_DIR / "dry_powder_pool.json"


def infer_market(code: str) -> str:
    code = str(code).strip().zfill(6)
    return "sh" if code.startswith(("6", "9", "5")) else "sz"


def is_etf_code(code: str) -> bool:
    code = str(code).strip().zfill(6)
    return code.startswith(("51", "56", "58", "15", "16"))


def resolve_name_to_stock(name: str) -> dict | None:
    """通过腾讯 smartbox 将股票/ETF 名称实时解析为代码与市场"""
    try:
        url = f"https://smartbox.gtimg.cn/s3/?v=2&q={urllib.parse.quote(name)}&t=gp"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        if 'v_hint="' in raw:
            body = raw.split('v_hint="')[1].split('"')[0]
            for cand in body.split("^"):
                parts = cand.split("~")
                if len(parts) >= 3 and parts[0] in ("sh", "sz"):
                    cname = parts[2].encode("utf-8").decode("unicode_escape") if "\\u" in parts[2] else parts[2]
                    return {"code": parts[1], "market": parts[0], "name": cname}
    except Exception:
        pass
    return None


def fetch_tencent_quotes(targets: list[dict]) -> dict[str, dict]:
    """批量拉取腾讯财经实时行情（含自动重试与 http 容灾，防偶发 SSL EOF）"""
    if not targets:
        return {}
    symbols = ",".join(f"{t['market']}{t['code']}" for t in targets)
    urls = [f"https://qt.gtimg.cn/q={symbols}", f"http://qt.gtimg.cn/q={symbols}"]
    out: dict[str, dict] = {}
    last_err = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                text = resp.read().decode("gbk", errors="ignore")
            for line in text.strip().split("\n"):
                if "~" not in line:
                    continue
                p = line.split("~")
                if len(p) < 46:
                    continue
                code = p[2]
                price = float(p[3]) if p[3] else 0.0
                pct_chg = float(p[32]) if p[32] else 0.0
                turnover_yi = round(float(p[37]) / 10000.0, 2) if p[37] else 0.0
                circ_cap_yi = float(p[44]) if p[44] else 0.0
                out[code] = {
                    "name": p[1],
                    "price": price,
                    "pct_chg": pct_chg,
                    "turnover_yi": turnover_yi,
                    "circ_cap_yi": circ_cap_yi,
                }
            if out:
                return out
        except Exception as e:
            last_err = e
    if last_err:
        print(f"[WARN] 腾讯批量行情拉取异常: {last_err}", file=sys.stderr)
    return out


def fetch_emh5_fund_flow(secid: str) -> dict | None:
    """直连东财官方中台 emdatah5 获取当日 Level-2 超大单(f137)+大单(f140)=主力净流入（亿元）"""
    url = f"https://emdatah5.eastmoney.com/dc/ZJLX/getZJLXData?secid={secid}&fields=f57,f58,f137,f140,f143,f146"
    for _ in range(2):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://emdatah5.eastmoney.com/"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                res = json.loads(resp.read().decode("utf-8", errors="ignore"))
            d = res.get("data") if isinstance(res, dict) else None
            if isinstance(d, dict) and d.get("f137") is not None:
                def _to_yi(val):
                    return float(val) / 1e8 if val not in (None, "-", "") else 0.0
                super_flow = _to_yi(d.get("f137"))
                large_flow = _to_yi(d.get("f140"))
                return {
                    "main_flow_yi": round(super_flow + large_flow, 2),
                    "super_flow_yi": round(super_flow, 2),
                    "large_flow_yi": round(large_flow, 2),
                }
        except Exception:
            pass
    return None


def fetch_ma_bias(code: str, market: str, current_price: float) -> dict:
    """拉取近 25 日前复权 K 线，计算 MA5 / MA10 / MA20 及 BIAS5 / BIAS20"""
    symbol = f"{market}{code}"
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,25,qfq"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        knode = data.get("data", {}).get(symbol, {})
        klines = knode.get("qfqday") or knode.get("day") or []
        if len(klines) >= 5:
            closes = [float(x[2]) for x in klines]
            today_str = datetime.date.today().strftime("%Y-%m-%d")
            if klines[-1][0] == today_str and current_price > 0:
                closes[-1] = current_price
            elif current_price > 0:
                closes.append(current_price)
            ma5 = round(sum(closes[-5:]) / 5.0, 3)
            ma10 = round(sum(closes[-10:]) / min(10, len(closes)), 3)
            ma20 = round(sum(closes[-20:]) / min(20, len(closes)), 3)
            p = current_price if current_price > 0 else closes[-1]
            bias5 = round((p - ma5) / ma5 * 100.0, 2) if ma5 > 0 else 0.0
            bias20 = round((p - ma20) / ma20 * 100.0, 2) if ma20 > 0 else 0.0
            return {"ma5": ma5, "ma10": ma10, "ma20": ma20, "bias5": bias5, "bias20": bias20}
    except Exception:
        pass
    return {"ma5": None, "ma10": None, "ma20": None, "bias5": None, "bias20": None}


def fetch_quick_tcr() -> dict:
    """快速拉取双创拥挤度 TCR_DoubleTech 快照"""
    try:
        url = "https://qt.gtimg.cn/q=sh000001,sz399001,sz399102,sh000680"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            lines = resp.read().decode("gbk", errors="ignore").strip().split("\n")
        amts = {}
        for l in lines:
            if "~" in l:
                p = l.split("~")
                amts[p[2]] = float(p[37]) / 10000.0 if len(p) > 37 and p[37] else 0.0
        tot = amts.get("000001", 0.0) + amts.get("399001", 0.0)
        tech = amts.get("399102", 0.0) + amts.get("000680", 0.0)
        tcr = round(tech / tot * 100.0, 2) if tot > 0 else None
        return {"total_yi": round(tot, 2), "tcr_double_tech": tcr}
    except Exception:
        return {"total_yi": None, "tcr_double_tech": None}


def evaluate_poison_verdict(item: dict, script_type: str, tcr_double_tech: float | None):
    """消息剧本 × 主力资金 (DDX) × 乖离率 (BIAS5) 五色验毒决策树"""
    pct = item["pct_chg"]
    ddx = item["ddx"]
    mf = item["main_flow_yi"]
    sf = item["super_flow_yi"]
    bias5 = item["bias5"] if item["bias5"] is not None else 0.0
    ma5 = item["ma5"]
    is_etf = item["is_etf"]

    if script_type == "C":
        if pct >= 1.0:
            return ("🚨 黄牌-澄清拉高兑现", "传闻已被公司澄清，切忌借势追高过夜", False)
        return ("⚖️ 灰牌-澄清消化期", "等待量能萎缩与跌势钝化后再评估", False)

    if not is_etf and ddx is not None and mf is not None:
        if (pct >= 1.5 and ddx <= -0.03 and mf <= -0.3) or (ddx <= -0.15 and mf <= -1.0):
            return (
                "☠️ 红牌-借利好出货(毒药)",
                f"警惕！表面有利好但主力大额净流出({mf:+.2f}亿, DDX {ddx:+.3f}%)，坚决不追高接盘",
                False,
            )
        if pct >= 5.0 and sf is not None and sf <= -0.8:
            return (
                "⚠️ 红橙牌-超大单借大涨兑现",
                f"涨幅已大(+{pct:.2f}%)且百万元超大单净流出({sf:+.2f}亿)，严禁追高",
                False,
            )

    if pct >= 8.8 or bias5 >= 8.5:
        return (
            "🛑 橙牌-情绪高潮/追高禁区",
            f"涨幅({pct:+.2f}%)或5日乖离({bias5:+.2f}%)过高，盈亏比失衡，坚决等回踩MA5({ma5})",
            False,
        )

    if script_type == "A" and tcr_double_tech is not None and tcr_double_tech >= 40.0 and pct >= 2.0:
        return (
            "🚨 黄牌-事件落地+双创过热",
            f"双创拥挤度({tcr_double_tech}%)>40%且属A级事件脉冲，防10:00前后兑现回落，不追高",
            False,
        )

    if script_type in ("B", "S") and pct <= 1.2 and (is_etf or ddx is None or ddx >= -0.03):
        if bias5 <= 1.5:
            return (
                "🧊 蓝牌-利好钝化(优质干柴)",
                "硬核基本面利好但股价尚未暴涨、筹码未出逃，适合收入干柴池/等待拐点布局",
                True,
            )

    if not is_etf:
        if ddx is not None and mf is not None and ddx >= 0.05 and mf >= 0.5 and -2.0 <= pct < 6.0 and bias5 < 6.5:
            return (
                "🔥 绿牌-真主线资金共振",
                f"利好获机构真金白银确认(主力{mf:+.2f}亿, DDX {ddx:+.3f}%)且未极端超买，回踩分时均线可跟踪",
                False,
            )
    else:
        if -3.0 <= pct <= 2.5 and -3.0 <= bias5 <= 3.5:
            return (
                "🟢 绿牌-ETF回踩舒适区",
                f"处于均线舒适区(BIAS5 {bias5:+.2f}%, MA5={ma5})，适合分批低吸布局",
                False,
            )

    if bias5 >= 4.5:
        return (
            "🟡 黄牌-短线偏高待回踩",
            f"距MA5({ma5})已偏离{bias5:+.2f}%，建议耐心等回踩5日线附近再观察",
            False,
        )
    return ("⚖️ 灰牌-常态换手观察", "资金与价格处于正常博弈区间，结合大盘量能与分时承接择机观察", False)


def inspect_single_target(target: dict, script_type: str, tcr: float | None, quote_map: dict) -> dict:
    code = target["code"]
    market = target["market"]
    is_etf = is_etf_code(code)
    q = quote_map.get(code, {})
    name = q.get("name") or target.get("name") or code
    price = round(q.get("price", 0.0), 3)
    pct_chg = round(q.get("pct_chg", 0.0), 2)
    turnover_yi = round(q.get("turnover_yi", 0.0), 2)
    circ_cap_yi = round(q.get("circ_cap_yi", 0.0), 2)

    main_flow_yi = None
    super_flow_yi = None
    ddx = None

    if not is_etf:
        m_num = "1" if market == "sh" else "0"
        ff = fetch_emh5_fund_flow(f"{m_num}.{code}")
        if ff:
            main_flow_yi = ff["main_flow_yi"]
            super_flow_yi = ff["super_flow_yi"]
            ddx = round((main_flow_yi / circ_cap_yi * 100.0), 3) if circ_cap_yi > 0 else None

    ma_info = fetch_ma_bias(code, market, price)
    item = {
        "code": code,
        "market": market,
        "name": name,
        "is_etf": is_etf,
        "price": price,
        "pct_chg": pct_chg,
        "turnover_yi": turnover_yi,
        "main_flow_yi": main_flow_yi,
        "super_flow_yi": super_flow_yi,
        "ddx": ddx,
        **ma_info,
    }
    verdict, advice, is_dry = evaluate_poison_verdict(item, script_type, tcr)
    item["verdict"] = verdict
    item["advice"] = advice
    item["is_dry_powder"] = is_dry
    return item


def load_dry_powder_pool() -> dict:
    if DRY_POWDER_PATH.exists():
        try:
            with open(DRY_POWDER_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"description": "弱市利好钝化干柴观察池（大盘放量拐点时一键激活扫描）", "items": []}


def save_to_dry_powder(title: str, script_type: str, targets: list[dict]) -> bool:
    pool = load_dry_powder_pool()
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    existing_keys = {(x.get("title"), x.get("date")) for x in pool["items"]}
    if (title, today_str) not in existing_keys:
        pool["items"].insert(0, {
            "date": today_str,
            "script": script_type,
            "title": title,
            "codes": [f"{t['code']}.{t['market'].upper()}" for t in targets],
            "names": [t["name"] for t in targets],
            "status": "watching",
        })
        pool["items"] = pool["items"][:30]
        REFS_DIR.mkdir(parents=True, exist_ok=True)
        with open(DRY_POWDER_PATH, "w", encoding="utf-8") as f:
            json.dump(pool, f, ensure_ascii=False, indent=2)
        return True
    return False


def verify_targets(codes_str=None, names_str=None, script_type="B", title="", save_dry=False) -> dict:
    targets: list[dict] = []
    seen: set[str] = set()

    if codes_str:
        for raw in codes_str.split(","):
            c = raw.strip().split(".")[0].zfill(6)
            if c.isdigit() and c not in seen:
                seen.add(c)
                targets.append({"code": c, "market": infer_market(c), "name": c})

    if names_str:
        for raw in names_str.split(","):
            n = raw.strip()
            if not n:
                continue
            resolved = resolve_name_to_stock(n)
            if resolved and resolved["code"] not in seen:
                seen.add(resolved["code"])
                targets.append(resolved)

    if not targets:
        return {"status": "error", "message": "未提供有效的股票/ETF代码或名称", "results": []}

    tcr_info = fetch_quick_tcr()
    quotes = fetch_tencent_quotes(targets)

    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as ex:
        futs = [ex.submit(inspect_single_target, t, script_type, tcr_info["tcr_double_tech"], quotes) for t in targets]
        results = [f.result() for f in futs]

    saved = False
    if save_dry and title:
        dry_hits = [r for r in results if r["is_dry_powder"]]
        if dry_hits:
            saved = save_to_dry_powder(title, script_type, dry_hits)

    return {
        "status": "ok",
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "title": title,
        "script_type": script_type,
        "market_tcr_double_tech": tcr_info["tcr_double_tech"],
        "market_total_yi": tcr_info["total_yi"],
        "saved_to_dry_powder": saved,
        "results": results,
    }


def render_markdown(res: dict) -> str:
    if res.get("status") != "ok":
        return f"⚠️ 验毒失败：{res.get('message')}"
    lines = []
    title_part = f" — {res['title']}" if res.get("title") else ""
    tcr_s = f"{res['market_tcr_double_tech']}%" if res.get("market_tcr_double_tech") is not None else "N/A"
    tot_s = f"{res['market_total_yi']} 亿" if res.get("market_total_yi") is not None else "N/A"
    lines.append(f"### 🧪 消息 × 主力资金 (DDX) 实时验毒报告{title_part}")
    lines.append(f"> **验毒时间**：`{res['timestamp']}` ｜ **剧本等级**：`{res['script_type']}类` ｜ **双创拥挤度 TCR**：`{tcr_s}`（两市成交 `{tot_s}`）\n")
    lines.append("| 标的 (代码) | 最新价 | 涨跌幅 | 主力净额 / 超大单 | DDX | 5日乖离 BIAS5 (MA5) | 验毒红绿灯与实操结论 |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :--- |")
    for r in res["results"]:
        if r["is_etf"]:
            flow_str = "ETF(遵守DDX防火墙)"
            ddx_str = "-"
        elif r["main_flow_yi"] is not None:
            sf_s = f"`{r['super_flow_yi']:+.2f}亿`" if r["super_flow_yi"] is not None else "`N/A`"
            flow_str = f"`{r['main_flow_yi']:+.2f}亿` / {sf_s}"
            ddx_str = f"**`{r['ddx']:+.3f}%`**" if r["ddx"] is not None else "`N/A`"
        else:
            flow_str = "`N/A(接口降级)`"
            ddx_str = "`N/A`"
        bias_str = f"`{r['bias5']:+.2f}%` (`{r['ma5']}`)" if (r["bias5"] is not None and r["ma5"] is not None) else "`N/A`"
        lines.append(
            f"| **{r['name']}** (`{r['code']}`) | `{r['price']}` | `{r['pct_chg']:+.2f}%` | {flow_str} | {ddx_str} | {bias_str} | **{r['verdict']}**<br><sub>{r['advice']}</sub> |"
        )
    if res.get("saved_to_dry_powder"):
        lines.append("\n> 🧊 **已自动归档至弱市干柴池** (`references/dry_powder_pool.json`)，大盘拐点触发时将一键唤醒。")
    return "\n".join(lines)


def check_dry_powder_pool(fmt: str = "markdown") -> str:
    pool = load_dry_powder_pool()
    items = pool.get("items", [])
    if not items:
        return "🧊 当前弱市干柴池为空。"
    all_codes = []
    seen = set()
    for it in items:
        for c in it.get("codes", []):
            c6 = c.split(".")[0].zfill(6)
            if c6 not in seen:
                seen.add(c6)
                all_codes.append(c6)
    scan = verify_targets(codes_str=",".join(all_codes), script_type="B", title="弱市干柴池全量实时激活扫描")
    if fmt == "json":
        return json.dumps({"pool_meta": items, "live_scan": scan}, ensure_ascii=False, indent=2)
    md = ["### 🧊 弱市“干柴池”存量催化清单与实时异动扫描\n"]
    for idx, it in enumerate(items, 1):
        md.append(f"{idx}. `[{it.get('date')} | {it.get('script')}级]` **{it.get('title')}** → 标的：`{', '.join(it.get('names', it.get('codes', [])))}`")
    md.append("")
    md.append(render_markdown(scan))
    return "\n".join(md)


def main():
    parser = argparse.ArgumentParser(description="消息剧本 × 主力大单 (DDX) 实时验毒 CLI")
    parser.add_argument("--codes", type=str, default=None, help="逗号分隔6位股票或ETF代码，如 300308,002156,159516")
    parser.add_argument("--names", type=str, default=None, help="逗号分隔股票或ETF名称，如 中际旭创,通富微电,半导体设备ETF")
    parser.add_argument("--script", type=str, choices=["S", "A", "B", "C"], default="B", help="新闻剧本等级: S宏观政策 / A事件脉冲 / B实质基本面 / C传闻澄清")
    parser.add_argument("--title", type=str, default="", help="新闻标题摘要")
    parser.add_argument("--save-dry-powder", action="store_true", help="若触发弱市利好钝化，自动写入干柴池")
    parser.add_argument("--check-dry-powder", action="store_true", help="一键扫描干柴池全部标的实时状态")
    parser.add_argument("--format", type=str, choices=["markdown", "json"], default="markdown", help="输出格式")
    args = parser.parse_args()

    if args.check_dry_powder:
        print(check_dry_powder_pool(args.format))
        return

    res = verify_targets(args.codes, args.names, args.script, args.title, args.save_dry_powder)
    if args.format == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(res))


if __name__ == "__main__":
    main()

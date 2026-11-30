#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
policy_calendar.py - ashare-alpha-cockpit L2 政策/事件窗口日历 & 冰点拐点预警引擎。

设计铁律（严格遵守 5 年 Walk-Forward 实证边界）：
  1. 零污染 L1：仅作为 L2 战术日历预警与定时任务推送开关（should_notify），绝不介入 L1 3.5 权重打分与状态机；
  2. 剔除已证伪 Em：情绪极度冰点完全基于 ashare-alpha-cockpit 实证有效因子：
     - 双创拥挤度 TCR <= 22%（或 120D 分位 <= 15%）；
     - 全A真中位数 <= -1.5% / 5日累计 <= -4.5% / 涨家占比 <= 25%；
     - 缩量地量 (vol_ratio_prev <= 0.80 且偏弱) 或 IC 年化贴水 <= -18%；
     - ERP 估值偏便宜 (Z >= +0.8σ) 或 期权 PCR 恐慌对冲 (BEAR)。
  3. 轻量 CLI 支持随时维护日历：
     - 查看倒计时：python scripts/policy_calendar.py --list
     - 新增日程：  python scripts/policy_calendar.py --add --date 2026-12-15 --title "央行降准生效" --tier S
"""

from __future__ import annotations

import argparse
import bisect
import datetime
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
POLICY_CALENDAR_PATH = CONFIG_DIR / "policy_calendar.json"
TRADING_CALENDAR_PATH = CONFIG_DIR / "trading_calendar_2026.json"


def load_trading_days(path: Path = TRADING_CALENDAR_PATH) -> List[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        days = data.get("trading_days") or []
        return sorted(str(d)[:10] for d in days if d)
    except Exception:
        return []


def load_policy_calendar(path: Path = POLICY_CALENDAR_PATH) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"events": [], "window_rule": {}}
    except Exception as e:
        sys.stderr.write(f"[policy_calendar] parse error: {e}\n")
        return {"events": [], "window_rule": {}}


def compute_trading_days_between(
    ref_date_str: str,
    target_date_str: str,
    trading_days: Optional[List[str]] = None,
) -> int:
    """计算 ref_date 到 target_date 之间的精确 A 股剩余交易日数（跨周末/法定假日精确对齐）。"""
    ref_d = datetime.date.fromisoformat(ref_date_str[:10])
    tgt_d = datetime.date.fromisoformat(target_date_str[:10])
    if tgt_d == ref_d:
        return 0

    tdays = trading_days if trading_days is not None else load_trading_days()
    if (
        tdays
        and tdays[0] <= min(ref_date_str[:10], target_date_str[:10])
        and max(ref_date_str[:10], target_date_str[:10]) <= tdays[-1]
    ):
        if tgt_d > ref_d:
            left = bisect.bisect_right(tdays, ref_date_str[:10])
            right = bisect.bisect_right(tdays, target_date_str[:10])
            diff = right - left
            return max(1, diff) if diff == 0 else diff
        left = bisect.bisect_right(tdays, target_date_str[:10])
        right = bisect.bisect_right(tdays, ref_date_str[:10])
        return -(right - left)

    step = 1 if tgt_d > ref_d else -1
    cur = ref_d
    cnt = 0
    while cur != tgt_d:
        cur += datetime.timedelta(days=step)
        if cur.weekday() < 5:
            cnt += step
    return step if cnt == 0 else cnt


def evaluate_policy_window_alert(
    breadth: Optional[Dict[str, Any]] = None,
    confirm: Optional[Dict[str, Any]] = None,
    ref_date: Optional[str] = None,
    calendar_override: Optional[Dict[str, Any]] = None,
    trading_days_override: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    评估重要政策/事件窗口倒计时，并联动 cockpit 实证冰点指标（零 Em）判定
    「窗口前 1~3 交易日 × 情绪极度冰点」右侧拐点预警。
    """
    b = breadth or {}
    cf = confirm or {}
    ref_str = (ref_date or b.get("trade_date") or datetime.date.today().strftime("%Y-%m-%d"))[:10]
    cal = calendar_override if calendar_override is not None else load_policy_calendar()
    tdays = trading_days_override if trading_days_override is not None else load_trading_days()

    rule = cal.get("window_rule") or {}
    window_days = int(rule.get("alert_trading_days_before", 3))
    qualifying_tiers = set(rule.get("qualifying_tiers") or ["S", "A"])
    qualifying_cats = set(
        rule.get("qualifying_categories")
        or ["policy_effective", "policy_meeting", "macro_liquidity"]
    )

    upcoming: List[Dict[str, Any]] = []
    active_policy_windows: List[Dict[str, Any]] = []
    near_any_events: List[Dict[str, Any]] = []

    ref_d = datetime.date.fromisoformat(ref_str)
    for ev in cal.get("events") or []:
        ev_date = str(ev.get("date", ""))[:10]
        if not ev_date:
            continue
        try:
            tgt_d = datetime.date.fromisoformat(ev_date)
        except ValueError:
            continue
        cal_days_left = (tgt_d - ref_d).days
        if cal_days_left < 0 or cal_days_left > 14:
            continue

        td_left = compute_trading_days_between(ref_str, ev_date, trading_days=tdays)
        item = {
            "id": ev.get("id", ""),
            "date": ev_date,
            "title": ev.get("title", ""),
            "tier": ev.get("tier", "B"),
            "category": ev.get("category", "market_catalyst"),
            "impact": ev.get("impact", ""),
            "watch_sectors": ev.get("watch_sectors") or [],
            "calendar_days_left": cal_days_left,
            "trading_days_left": td_left,
            "in_policy_window": (
                0 <= td_left <= window_days
                and ev.get("tier", "B") in qualifying_tiers
                and ev.get("category", "") in qualifying_cats
            ),
        }
        upcoming.append(item)
        if item["in_policy_window"]:
            active_policy_windows.append(item)
        if 0 <= td_left <= window_days:
            near_any_events.append(item)

    upcoming.sort(key=lambda x: (x["trading_days_left"], x["date"]))
    active_policy_windows.sort(key=lambda x: (x["trading_days_left"], x["date"]))

    # 4 项实证情绪极度冰点指标（彻底剔除已证伪的 Em）
    tcr = b.get("tcr_double_tech")
    tcr_pct120 = b.get("tcr_pct120")
    med1 = b.get("median_pct")
    med5 = b.get("median_cum_5d")
    adv_ratio = b.get("adv_ratio")
    vol_r = b.get("vol_ratio_prev")
    ic_ann = (cf.get("cffex_basis") or {}).get("ic_ann_roll")
    erp_z = (cf.get("erp") or {}).get("zscore")
    pcr_sig = (cf.get("option_pcr") or {}).get("signal")

    freezing_checks: List[Dict[str, Any]] = []

    c_tcr_ice = (tcr is not None and tcr <= 22.0) or (tcr_pct120 is not None and tcr_pct120 <= 15.0)
    freezing_checks.append({
        "name": "双创交投冰点(TCR<=22%或120D分位<=15%)",
        "hit": c_tcr_ice,
        "detail": f"TCR={tcr}% / 120D分位={tcr_pct120}%",
    })

    c_breadth_ice = (
        (med1 is not None and med1 <= -1.5)
        or (med5 is not None and med5 <= -4.5)
        or (adv_ratio is not None and adv_ratio <= 25.0)
    )
    freezing_checks.append({
        "name": "全A赚钱效应冰点(中位数<=-1.5%/5日<=-4.5%/涨家<=25%)",
        "hit": c_breadth_ice,
        "detail": f"中位数={med1}% / 5日={med5}% / 涨家={adv_ratio}%",
    })

    c_vol_basis_ice = (
        (vol_r is not None and vol_r <= 0.80 and (med1 is None or med1 <= -0.3))
        or (ic_ann is not None and ic_ann <= -18.0)
    )
    freezing_checks.append({
        "name": "极度缩量地量(量比<=0.80)或IC深贴水(<=-18%)",
        "hit": c_vol_basis_ice,
        "detail": f"量比={vol_r} / IC年化={ic_ann}%",
    })

    c_val_panic = (erp_z is not None and erp_z >= 0.8) or (pcr_sig == "BEAR")
    freezing_checks.append({
        "name": "估值安全垫(ERP>=+0.8σ)或期权PCR双高恐慌",
        "hit": c_val_panic,
        "detail": f"ERP_Z={erp_z} / PCR={pcr_sig}",
    })

    freezing_hits = sum(1 for x in freezing_checks if x["hit"])
    # 严防暴涨日误报冰点
    is_rally_veto = (med1 is not None and med1 >= 1.0) or (tcr is not None and tcr > 35.0)
    extreme_freezing = (not is_rally_veto) and (
        freezing_hits >= 2
        or (tcr is not None and tcr < 20.0)
        or (med5 is not None and med5 <= -6.0)
    )

    if active_policy_windows and extreme_freezing:
        lead = active_policy_windows[0]
        td_txt = "今日生效" if lead["trading_days_left"] == 0 else f"仅剩 {lead['trading_days_left']} 个交易日"
        status = "CRITICAL_INFLECTION_WATCH"
        banner = (
            f"⚡ 政策窗口 × 情绪极度冰点共振预警！距【{lead['title']}】（{lead['date']}）{td_txt}，"
            f"且命中 {freezing_hits}/4 项实证情绪冰点指标——高度警惕政策组合拳触发右侧拐点！"
        )
        action_hint = (
            "① 严禁在冰点窗口期情绪化割肉清仓；② 重点盯紧 12:45 午间 S 级新闻快扫（--midday-alert）；"
            "③ 梳理弱市干柴池与地量观察池，待右侧放量阳线站稳 5日线/大阳线中轨后按 stock_gate 闸门分批上车。"
        )
        should_notify = True
    elif active_policy_windows:
        lead = active_policy_windows[0]
        td_txt = "今日生效" if lead["trading_days_left"] == 0 else f"还有 {lead['trading_days_left']} 个交易日"
        status = "WINDOW_APPROACHING"
        banner = (
            f"📅 政策窗口临近：距【{lead['title']}】（{lead['date']}）{td_txt}，"
            "当前情绪未处冰点（无需触发冰点反转预警，防范落地前后波动或兑现分歧）。"
        )
        action_hint = "严守 L1/L3 仓位与红绿灯纪律，不因事件临近盲目追高。"
        should_notify = False
    elif near_any_events:
        lead = near_any_events[0]
        td_txt = "今日" if lead["trading_days_left"] == 0 else f"还有 {lead['trading_days_left']} 个交易日"
        status = "CATALYST_NEAR"
        banner = f"🗓️ 催化事件临近：【{lead['title']}】（{lead['date']}，{td_txt}），留意关联板块波动。"
        action_hint = "不提前赌财报/事件方向，以落地后的真实量价与 stock_gate 裁决为准。"
        should_notify = False
    else:
        status = "NORMAL"
        banner = "🗓️ 未来 3 个交易日内无 S/A 级政策窗口。"
        action_hint = "按常规 L1 战略罗盘与 3/4 蓝灯纪律执行即可。"
        should_notify = False

    return {
        "ref_date": ref_str,
        "status": status,
        "is_critical_alert": status == "CRITICAL_INFLECTION_WATCH",
        "should_notify": should_notify,
        "banner": banner,
        "action_hint": action_hint,
        "extreme_freezing": extreme_freezing,
        "freezing_hits": freezing_hits,
        "freezing_checks": freezing_checks,
        "active_policy_windows": active_policy_windows,
        "upcoming_events_14d": upcoming,
    }


def add_calendar_event(
    date_str: str,
    title: str,
    tier: str = "S",
    category: str = "policy_effective",
    impact: str = "",
    watch_sectors: Optional[List[str]] = None,
    path: Path = POLICY_CALENDAR_PATH,
) -> Dict[str, Any]:
    datetime.date.fromisoformat(date_str[:10])
    cal = load_policy_calendar(path)
    events = cal.setdefault("events", [])
    ev_id = f"{category}_{date_str.replace('-', '')}_{len(events) + 1}"
    new_ev = {
        "id": ev_id,
        "date": date_str[:10],
        "title": title.strip(),
        "tier": tier.upper(),
        "category": category,
        "impact": impact.strip() or "用户自定义政策/催化事件窗口",
        "watch_sectors": watch_sectors or [],
    }
    events.append(new_ev)
    events.sort(key=lambda x: x.get("date", ""))
    cal["updated_at"] = datetime.date.today().strftime("%Y-%m-%d")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cal, ensure_ascii=False, indent=2), encoding="utf-8")
    return new_ev


def main() -> None:
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="ashare-alpha-cockpit 政策/事件窗口日历工具")
    parser.add_argument("--list", action="store_true", help="查看未来 14 天交易日倒计时")
    parser.add_argument("--add", action="store_true", help="添加一条新日历事件")
    parser.add_argument("--date", type=str, help="事件日期 (YYYY-MM-DD)")
    parser.add_argument("--title", type=str, help="事件标题")
    parser.add_argument("--tier", type=str, default="S", choices=["S", "A", "B"])
    parser.add_argument(
        "--category",
        type=str,
        default="policy_effective",
        choices=["policy_effective", "policy_meeting", "macro_liquidity", "market_catalyst"],
    )
    parser.add_argument("--impact", type=str, default="")
    parser.add_argument("--sectors", type=str, default="")
    parser.add_argument("--ref-date", type=str, default=None)
    args = parser.parse_args()

    if args.add:
        if not args.date or not args.title:
            parser.error("--add 必须同时提供 --date 和 --title")
        sectors = [s.strip() for s in args.sectors.split(",") if s.strip()]
        ev = add_calendar_event(
            date_str=args.date, title=args.title, tier=args.tier,
            category=args.category, impact=args.impact, watch_sectors=sectors,
        )
        print(f"已写入日历事件: {json.dumps(ev, ensure_ascii=False)}")
        return

    res = evaluate_policy_window_alert(ref_date=args.ref_date)
    print(f"参考日期: {res['ref_date']} | 状态: {res['status']}")
    print(res["banner"])
    print("\n未来 14 天重要日程:")
    for ev in res["upcoming_events_14d"]:
        flag = "⚡窗口期" if ev["in_policy_window"] else "  "
        print(f"  {flag} [{ev['tier']}] {ev['date']} (T-{ev['trading_days_left']}交易日) {ev['title']}")


if __name__ == "__main__":
    main()

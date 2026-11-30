#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
policy_calendar.py - 重要政策/事件日历管理器 & 窗口前 1~3 日 × 情绪极度冰点拐点预警引擎

核心能力：
1. 读取 `references/policy_calendar.json` 与 `references/trading_calendar_2026.json`，
   按真实 A 股交易日计算距离重要政策生效日/会议窗口的精确剩余交易日数 (`trading_days_left`)；
2. 当 S/A 级政策/流动性窗口进入 **窗口前 1~3 个交易日（0 <= trading_days_left <= 3）**，
   且实时盘面命中 **情绪极度冰点**（双创 TCR 极低 / 全市场真中位数恐慌 / 两融充分出清 / 期指深贴水 / VR20 超卖），
   立即触发高优推送预警 `CRITICAL_INFLECTION_WATCH`，提醒高度警惕政策组合拳触发右侧拐点；
3. 提供轻量命令行工具，方便用户或 7x24 Agent 一键新增/查看日历事件：
   - 查看日历与倒计时：python scripts/policy_calendar.py --list
   - 添加新政策事件：  python scripts/policy_calendar.py --add --date 2026-12-15 --title "央行降准正式生效" --tier S --category policy_effective
"""

from __future__ import annotations

import argparse
import bisect
import datetime
import json
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
REFS_DIR = BASE_DIR / "references"
POLICY_CALENDAR_PATH = REFS_DIR / "policy_calendar.json"
TRADING_CALENDAR_PATH = REFS_DIR / "trading_calendar_2026.json"


def load_trading_days(path: Path = TRADING_CALENDAR_PATH) -> list[str]:
    """加载静态 A 股交易日历（YYYY-MM-DD 有序列表）。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        days = data.get("trading_days") or []
        return sorted(str(d)[:10] for d in days if d)
    except Exception:
        return []


def load_policy_calendar(path: Path = POLICY_CALENDAR_PATH) -> dict[str, Any]:
    """加载重要政策与催化事件日历配置。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"events": [], "window_rule": {}}
    except Exception as e:
        sys.stderr.write(f"[WARN] 政策日历解析失败: {e}\n")
        return {"events": [], "window_rule": {}}


def compute_trading_days_between(
    ref_date_str: str,
    target_date_str: str,
    trading_days: list[str] | None = None,
) -> int:
    """
    计算 ref_date 到 target_date 之间的剩余交易日数：
      - target == ref -> 0
      - target 在未来：统计 (ref, target] 区间内包含的交易日数；
        若 target 恰好落在周末/节假日，则按其之前/之后最近交易日计，若超出日历年份则优雅降级按工作日估算。
      - target 已过去：返回负值。
    """
    ref_d = datetime.date.fromisoformat(ref_date_str[:10])
    tgt_d = datetime.date.fromisoformat(target_date_str[:10])
    if tgt_d == ref_d:
        return 0

    tdays = trading_days if trading_days is not None else load_trading_days()
    if tdays and tdays[0] <= min(ref_date_str[:10], target_date_str[:10]) and max(ref_date_str[:10], target_date_str[:10]) <= tdays[-1]:
        if tgt_d > ref_d:
            left = bisect.bisect_right(tdays, ref_date_str[:10])
            right = bisect.bisect_right(tdays, target_date_str[:10])
            diff = right - left
            return max(1, diff) if diff == 0 else diff
        else:
            left = bisect.bisect_right(tdays, target_date_str[:10])
            right = bisect.bisect_right(tdays, ref_date_str[:10])
            return -(right - left)

    # 超出静态日历年份时的优雅降级：按自然工作日(周一~周五)估算
    step = 1 if tgt_d > ref_d else -1
    cur = ref_d
    cnt = 0
    while cur != tgt_d:
        cur += datetime.timedelta(days=step)
        if cur.weekday() < 5:
            cnt += step
    if cnt == 0:
        return step
    return cnt


def evaluate_policy_window_alert(
    data: dict[str, Any],
    ref_date: str | None = None,
    calendar_override: dict[str, Any] | None = None,
    trading_days_override: list[str] | None = None,
) -> dict[str, Any]:
    """
    评估重要政策/事件窗口倒计时，并联动盘面情绪冰点指标判定是否触发
    「窗口前 1~3 交易日 × 情绪极度冰点」右侧拐点预警。
    """
    ref_str = (ref_date or datetime.date.today().strftime("%Y-%m-%d"))[:10]
    cal = calendar_override if calendar_override is not None else load_policy_calendar()
    tdays = trading_days_override if trading_days_override is not None else load_trading_days()

    rule = cal.get("window_rule") or {}
    window_days = int(rule.get("alert_trading_days_before", 3))
    qualifying_tiers = set(rule.get("qualifying_tiers") or ["S", "A"])
    qualifying_cats = set(
        rule.get("qualifying_categories")
        or ["policy_effective", "policy_meeting", "macro_liquidity"]
    )

    # 1. 计算未来 14 个自然日内（含当日）的所有事件倒计时
    upcoming: list[dict[str, Any]] = []
    active_policy_windows: list[dict[str, Any]] = []
    near_any_events: list[dict[str, Any]] = []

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

    # 2. 客观量化“情绪极度冰点”四维核验
    tech = data.get("tech_volume") or {}
    sent = data.get("market_sentiment") or {}
    mb = sent.get("market_breadth") or {}
    sent_label = data.get("sentiment_label") or {}
    margin_data = data.get("leverage_margin") or {}
    cffex = data.get("cffex") or {}

    tcr = tech.get("tcr_double_tech")
    vr20 = tech.get("vr_20")
    vol_trend = tech.get("volume_trend", "UNKNOWN")
    med_pct = mb.get("median_change_pct")
    adv_pct = mb.get("advance_pct")
    sent_score = sent_label.get("score")
    em_obj = margin_data.get("em_elasticity") or {}
    em_val = em_obj.get("em")
    em_idx_5d = em_obj.get("index_pct_5d")

    basis_tbl = cffex.get("basis_table") or {}
    ic_ann = (basis_tbl.get("IC") or {}).get("annualized_discount_rate")
    im_ann = (basis_tbl.get("IM") or {}).get("annualized_discount_rate")
    min_ann = min([x for x in (ic_ann, im_ann) if x is not None], default=None)

    freezing_checks: list[dict[str, Any]] = []

    c_tcr_ice = (tcr is not None and tcr <= 22.0) or (tech.get("crowding_level") == "FREEZING_OPPORTUNITY")
    freezing_checks.append({
        "name": "双创交投冰点(TCR<=22%)",
        "hit": c_tcr_ice,
        "detail": f"当前 TCR={tcr}%" if tcr is not None else "暂缺",
    })

    c_breadth_ice = (
        (sent_score is not None and sent_score <= 30)
        or (med_pct is not None and med_pct <= -1.5)
        or (adv_pct is not None and adv_pct <= 25.0)
    )
    freezing_checks.append({
        "name": "全市场赚钱效应冰点(中位数<=-1.5%/上涨<=25%/情绪分<=30)",
        "hit": c_breadth_ice,
        "detail": f"中位数={med_pct}% / 上涨占比={adv_pct}% / 情绪分={sent_score}",
    })

    c_clear_ice = (
        (em_val is not None and em_idx_5d is not None and em_idx_5d < 0 and em_val > 1.2)
        or (min_ann is not None and min_ann <= -18.0)
        or (vol_trend == "SHRINKING" and med_pct is not None and med_pct <= -0.5)
    )
    freezing_checks.append({
        "name": "筹码出清/缩量地量或期指深贴水",
        "hit": c_clear_ice,
        "detail": f"量能={vol_trend} / Em={em_val} / 期指最深贴水={min_ann}%",
    })

    c_vr_ice = vr20 is not None and vr20 < 75.0
    freezing_checks.append({
        "name": "中线量能深度超卖(VR20<75)",
        "hit": c_vr_ice,
        "detail": f"VR20={vr20}" if vr20 is not None else "暂缺",
    })

    freezing_hits = sum(1 for x in freezing_checks if x["hit"])
    # 严防暴涨高潮误报：若当日中位数 >= +1.0% 或 TCR > 35%，直接否决“冰点”
    is_rally_veto = (med_pct is not None and med_pct >= 1.0) or (tcr is not None and tcr > 35.0)
    extreme_freezing = (not is_rally_veto) and (
        freezing_hits >= 2
        or (sent_score is not None and sent_score <= 22)
        or (tcr is not None and tcr < 20.0)
    )

    # 3. 综合裁决
    if active_policy_windows and extreme_freezing:
        lead = active_policy_windows[0]
        td_txt = "今日生效" if lead["trading_days_left"] == 0 else f"仅剩 {lead['trading_days_left']} 个交易日"
        status = "CRITICAL_INFLECTION_WATCH"
        banner = (
            f"⚡ 政策窗口 × 情绪极度冰点共振预警！距【{lead['title']}】（{lead['date']}）{td_txt}，"
            f"且当前命中 {freezing_hits}/4 项情绪极度冰点指标——高度警惕政策组合拳触发右侧拐点！"
        )
        action_hint = (
            "① 严禁在冰点窗口期情绪化割肉清仓；② 重点启用 12:45 午间 S 级新闻快扫（--midday-alert）"
            "盯防“朝会午发”稳市通稿；③ 提前梳理弱市干柴池，一旦出现放量阳线站上 5 日线/大阳线中轨即启动右侧确认计划。"
        )
        should_notify = True
    elif active_policy_windows:
        lead = active_policy_windows[0]
        td_txt = "今日生效" if lead["trading_days_left"] == 0 else f"还有 {lead['trading_days_left']} 个交易日"
        status = "WINDOW_APPROACHING"
        banner = (
            f"📅 政策窗口临近：距【{lead['title']}】（{lead['date']}）{td_txt}，"
            "当前情绪未处冰点（无需触发冰点反转预警，注意事件落地前后的波动或兑现风险）。"
        )
        action_hint = "结合主信号灯与个股 DDX 验毒执行纪律，不因事件临近盲目追高。"
        should_notify = False
    elif near_any_events:
        lead = near_any_events[0]
        td_txt = "今日" if lead["trading_days_left"] == 0 else f"还有 {lead['trading_days_left']} 个交易日"
        status = "CATALYST_NEAR"
        banner = f"🗓️ 催化事件临近：【{lead['title']}】（{lead['date']}，{td_txt}），留意关联板块波动。"
        action_hint = "不提前赌财报/事件方向，等待落地后的盘面真实资金承接确认。"
        should_notify = False
    else:
        status = "NORMAL"
        banner = "🗓️ 未来 3 个交易日内无 S/A 级政策窗口。"
        action_hint = "按常规红绿灯与大阳线中轨纪律跟踪即可。"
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
    watch_sectors: list[str] | None = None,
    path: Path = POLICY_CALENDAR_PATH,
) -> dict[str, Any]:
    """向 references/policy_calendar.json 新增一条重要日历事件。"""
    # 校验日期格式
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


def main():
    parser = argparse.ArgumentParser(description="A股政策/事件窗口日历管理工具")
    parser.add_argument("--list", action="store_true", help="查看未来 14 天日程倒计时")
    parser.add_argument("--add", action="store_true", help="添加一条新日历事件")
    parser.add_argument("--date", type=str, help="事件日期 (YYYY-MM-DD)")
    parser.add_argument("--title", type=str, help="事件标题")
    parser.add_argument("--tier", type=str, default="S", choices=["S", "A", "B"], help="重要等级 (S/A/B)")
    parser.add_argument(
        "--category",
        type=str,
        default="policy_effective",
        choices=["policy_effective", "policy_meeting", "macro_liquidity", "market_catalyst"],
        help="事件类型",
    )
    parser.add_argument("--impact", type=str, default="", help="潜在市场影响说明")
    parser.add_argument("--sectors", type=str, default="", help="关注板块，逗号分隔")
    parser.add_argument("--ref-date", type=str, default=None, help="指定参考日期 (YYYY-MM-DD)")
    args = parser.parse_args()

    if args.add:
        if not args.date or not args.title:
            parser.error("--add 必须同时提供 --date 和 --title")
        sectors = [s.strip() for s in args.sectors.split(",") if s.strip()]
        ev = add_calendar_event(
            date_str=args.date,
            title=args.title,
            tier=args.tier,
            category=args.category,
            impact=args.impact,
            watch_sectors=sectors,
        )
        print(f"已写入日历事件: {json.dumps(ev, ensure_ascii=False)}")
        return

    res = evaluate_policy_window_alert({}, ref_date=args.ref_date)
    print(f"参考日期: {res['ref_date']} | 状态: {res['status']}")
    print(res["banner"])
    print("\n未来 14 天重要日程:")
    for ev in res["upcoming_events_14d"]:
        flag = "⚡窗口期" if ev["in_policy_window"] else "  "
        print(f"  {flag} [{ev['tier']}] {ev['date']} (T-{ev['trading_days_left']}交易日) {ev['title']}")


if __name__ == "__main__":
    main()

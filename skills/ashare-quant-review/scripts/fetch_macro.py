#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_macro.py — 看板 1：外围宏观流动性指标与中美利差雷达

修复要点（融合版）：
  1. 彻底删除全部硬编码伪造兜底值（5.01/1.63/6.66/102.2）
  2. 新浪主选 + 东财备选双源轮询
  3. 任何数据源失败时返回 None，打印 [WARN] 日志，严禁伪造数字
  4. FOMC 日历改为读取 references/fomc_calendar.json 配置文件
"""

import urllib.request
import json
import datetime
import sys
from pathlib import Path

# 项目根目录定位（scripts/ 上一级即 ashare-quant-review/）
BASE_DIR = Path(__file__).resolve().parent.parent
REFERENCES_DIR = BASE_DIR / "references"


# ---------------------------------------------------------------------------
#  利率获取：新浪主选 + 东财备选
# ---------------------------------------------------------------------------

def _fetch_sina_yield(symbol_key):
    """
    通过新浪财经外围接口获取利率数据

    参数:
        symbol_key: 'US10Y' 或 'CN10Y'
    返回:
        float 或 None
    """
    # 新浪外围债券接口映射
    sina_map = {
        'US10Y': 'hf_USDTB10Y',   # 新浪美债10年
        'CN10Y': 'hf_CNTB10Y',    # 新浪中债10年（备注：实际符号可能因新浪接口调整而变化）
    }
    sina_symbol = sina_map.get(symbol_key)
    if not sina_symbol:
        return None

    try:
        url = f'https://hq.sinajs.cn/list={sina_symbol}'
        req = urllib.request.Request(url, headers={
            'Referer': 'https://finance.sina.com.cn',
            'User-Agent': 'Mozilla/5.0'
        })
        with urllib.request.urlopen(req, timeout=5) as resp:
            text = resp.read().decode('gbk')
            for line in text.strip().split('\n'):
                if sina_symbol in line:
                    val_str = line.split('="')[1].split('";')[0]
                    parts = val_str.split(',')
                    if parts and len(parts) > 0:
                        # 新浪债券利率直接返回百分比值
                        raw = float(parts[0])
                        if raw > 0:
                            return raw
    except Exception:
        pass
    return None


def _fetch_eastmoney_yield(symbol_key):
    """
    通过东财 push2 接口获取利率数据（备选源）

    参数:
        symbol_key: 'US10Y' 或 'CN10Y'
    返回:
        float 或 None
    """
    secid_map = {
        'US10Y': '171.US10Y',
        'CN10Y': '171.CN10Y',
    }
    secid = secid_map.get(symbol_key)
    if not secid:
        return None

    try:
        url = f'https://push2.eastmoney.com/api/qt/stock/get?secid={secid}&fields=f43'
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=5) as resp:
            res = json.loads(resp.read().decode())
            raw_val = res.get('data', {}).get('f43')
            if raw_val is not None:
                val = float(raw_val)
                # 东财利率有时扩大 10000 倍存储（如 50072 → 5.0072%）
                if val > 100:
                    val = val / 10000.0
                if val > 0:
                    return val
    except Exception:
        pass
    return None


def _fetch_eastmoney_datacenter_yields():
    """
    通过东财数据中心国债收益率曲线接口 (RPTA_WEB_TREASURYYIELD) 获取中美 10Y 国债收益率
    EMM00166466 = 中国10年期国债收益率 (%)
    EMG00001310 = 美国10年期国债收益率 (%)

    返回:
        (us_10y, cn_10y, yield_date) 元组，失败项返回 None
    """
    url = (
        'https://datacenter-web.eastmoney.com/api/data/v1/get'
        '?reportName=RPTA_WEB_TREASURYYIELD'
        '&columns=SOLAR_DATE,EMM00166466,EMG00001310'
        '&sortColumns=SOLAR_DATE&sortTypes=-1&pageSize=5'
    )
    us_10y = None
    cn_10y = None
    yield_date = None
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0',
            'Referer': 'https://data.eastmoney.com/'
        })
        with urllib.request.urlopen(req, timeout=6) as resp:
            res = json.loads(resp.read().decode('utf-8'))
            rows = (res.get('result') or {}).get('data') or []
            for row in rows:
                if cn_10y is None and row.get('EMM00166466') is not None:
                    val = float(row['EMM00166466'])
                    if val > 0:
                        cn_10y = val
                        if not yield_date and row.get('SOLAR_DATE'):
                            yield_date = str(row['SOLAR_DATE'])[:10]
                if us_10y is None and row.get('EMG00001310') is not None:
                    val = float(row['EMG00001310'])
                    if val > 0:
                        us_10y = val
                if cn_10y is not None and us_10y is not None:
                    break
    except Exception:
        pass
    return us_10y, cn_10y, yield_date


def get_macro_yields():
    """
    获取中美10年期国债收益率与利差

    轮询策略：
      - 美债10Y：新浪实时主选 → 东财数据中心备选 → 东财 push2 兜底
      - 中债10Y：东财数据中心(RPTA_WEB_TREASURYYIELD)主选 → 新浪备选 → 东财 push2 兜底
    失败策略：返回 None，打印 [WARN]，严禁伪造数字
    """
    us_10y = _fetch_sina_yield('US10Y')
    dc_us, dc_cn, yield_date = _fetch_eastmoney_datacenter_yields()

    if us_10y is None:
        us_10y = dc_us
    if us_10y is None:
        us_10y = _fetch_eastmoney_yield('US10Y')
    if us_10y is None:
        print("[WARN] 美债10Y收益率接口不可用（新浪+东财均失败），当前值置空，严禁使用假数据！", file=sys.stderr)

    cn_10y = dc_cn
    if cn_10y is None:
        cn_10y = _fetch_sina_yield('CN10Y')
    if cn_10y is None:
        cn_10y = _fetch_eastmoney_yield('CN10Y')
    if cn_10y is None:
        print("[WARN] 中债10Y收益率接口不可用（东财数据中心+新浪均失败），当前值置空，严禁使用假数据！", file=sys.stderr)

    # 利差计算：任一为 None 则利差也为 None
    spread_bp = None
    if us_10y is not None and cn_10y is not None:
        spread_bp = round((cn_10y - us_10y) * 100, 2)

    return {
        'us_10y': round(us_10y, 4) if us_10y is not None else None,
        'cn_10y': round(cn_10y, 4) if cn_10y is not None else None,
        'spread_bp': spread_bp,
        'yield_date': yield_date,
    }


# ---------------------------------------------------------------------------
#  汇率与美元指数：新浪主选 + 东财备选
# ---------------------------------------------------------------------------

def _fetch_sina_fx():
    """
    通过新浪财经获取离岸人民币汇率与美元指数（主选源）

    返回:
        (usd_cnh, dxy) 元组，失败项返回 None
    """
    usd_cnh = None
    dxy = None
    try:
        url = 'https://hq.sinajs.cn/list=fx_susdcnh,DINIW'
        req = urllib.request.Request(url, headers={
            'Referer': 'https://finance.sina.com.cn',
            'User-Agent': 'Mozilla/5.0'
        })
        with urllib.request.urlopen(req, timeout=5) as resp:
            text = resp.read().decode('gbk')
            for line in text.strip().split('\n'):
                if 'fx_susdcnh' in line:
                    val_str = line.split('="')[1].split('";')[0]
                    parts = val_str.split(',')
                    if len(parts) > 1:
                        v = float(parts[1])
                        if v > 0:
                            usd_cnh = v
                elif 'DINIW' in line:
                    val_str = line.split('="')[1].split('";')[0]
                    parts = val_str.split(',')
                    if len(parts) > 1:
                        v = float(parts[1])
                        if v > 0:
                            dxy = v
    except Exception:
        pass
    return usd_cnh, dxy


def _fetch_eastmoney_fx():
    """
    通过东财 push2 接口获取离岸人民币汇率与美元指数（备选源）

    返回:
        (usd_cnh, dxy) 元组，失败项返回 None
    """
    usd_cnh = None
    dxy = None
    fx_configs = [
        # (secid, 字段, 目标变量名, 除数)
        ('133.USDCNH', 'f43', 'usd_cnh', 10000),
        ('100.UDI', 'f43', 'dxy', 100),
    ]
    for secid, field, target, divisor in fx_configs:
        try:
            url = f'https://push2.eastmoney.com/api/qt/stock/get?secid={secid}&fields={field}'
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=5) as resp:
                res = json.loads(resp.read().decode())
                raw = res.get('data', {}).get(field)
                if raw is not None:
                    val = float(raw) / divisor
                    if val > 0:
                        if target == 'usd_cnh':
                            usd_cnh = val
                        else:
                            dxy = val
        except Exception:
            pass
    return usd_cnh, dxy


def get_fx_and_dxy():
    """
    获取离岸人民币汇率与美元指数

    轮询策略：新浪主选 → 东财备选
    失败策略：返回 None，打印 [WARN]
    """
    usd_cnh, dxy = _fetch_sina_fx()

    # 新浪失败的项尝试东财
    if usd_cnh is None or dxy is None:
        em_cnh, em_dxy = _fetch_eastmoney_fx()
        if usd_cnh is None:
            usd_cnh = em_cnh
        if dxy is None:
            dxy = em_dxy

    if usd_cnh is None:
        print("[WARN] 离岸人民币汇率接口不可用，当前值置空，严禁使用假数据！", file=sys.stderr)
    if dxy is None:
        print("[WARN] 美元指数接口不可用，当前值置空，严禁使用假数据！", file=sys.stderr)

    return {
        'usd_cnh': round(usd_cnh, 4) if usd_cnh is not None else None,
        'dxy': round(dxy, 2) if dxy is not None else None,
    }


# ---------------------------------------------------------------------------
#  FOMC 日程：从 JSON 配置文件读取
# ---------------------------------------------------------------------------

def get_fomc_info():
    """
    从 references/fomc_calendar.json 读取 FOMC 议息日程，计算距离下次会议倒计时

    返回:
        dict 包含 next_meeting_date, days_remaining, has_dot_plot
    """
    calendar_path = REFERENCES_DIR / "fomc_calendar.json"

    meetings = []
    try:
        with open(calendar_path, 'r', encoding='utf-8') as f:
            cal = json.load(f)
        for m in cal.get('meetings', []):
            start = datetime.date.fromisoformat(m['start_date'])
            meetings.append({
                'date': start,
                'has_dot_plot': m.get('has_dot_plot', False),
                'note': m.get('note', ''),
            })
    except FileNotFoundError:
        print(f"[WARN] FOMC日历文件不存在: {calendar_path}", file=sys.stderr)
    except Exception as e:
        print(f"[WARN] FOMC日历解析失败: {e}", file=sys.stderr)

    today = datetime.date.today()
    next_meeting = None
    days_left = 0
    is_dot_plot = False

    for m in sorted(meetings, key=lambda x: x['date']):
        if m['date'] >= today:
            next_meeting = m
            days_left = (m['date'] - today).days
            is_dot_plot = m['has_dot_plot']
            break

    if next_meeting is None:
        # 当前年份所有会议已结束，提示次年
        next_meeting_str = f"{today.year + 1}年1月常规会议（待更新日历）"
        days_left = 60
        is_dot_plot = False
    else:
        d = next_meeting['date']
        next_meeting_str = f"{d.year}年{d.month}月{d.day}日"

    return {
        'next_meeting_date': next_meeting_str,
        'days_remaining': days_left,
        'has_dot_plot': is_dot_plot,
    }


# ---------------------------------------------------------------------------
#  全球科技与亚太联动共振 + 双轴宏观状态机（严禁伪造默认值）
# ---------------------------------------------------------------------------

def get_global_tech_apac():
    """拉取隔夜美股科技/半导体(IXIC/SOX/SPX)与亚太实时指数(日经225/韩国KOSPI/恒指)"""
    global_map = {}

    try:
        url = 'https://hq.sinajs.cn/list=gb_ixic,gb_sox,gb_inx'
        req = urllib.request.Request(url, headers={
            'Referer': 'https://finance.sina.com.cn',
            'User-Agent': 'Mozilla/5.0'
        })
        with urllib.request.urlopen(req, timeout=4) as resp:
            txt = resp.read().decode('gbk', errors='ignore')
        key_names = {'gb_ixic': ('IXIC', '纳斯达克'), 'gb_sox': ('SOX', '费城半导体'), 'gb_inx': ('SPX', '标普500')}
        for line in txt.strip().split('\n'):
            for sk, (code, cname) in key_names.items():
                if sk in line and '="' in line:
                    p = line.split('="')[1].split('";')[0].split(',')
                    if len(p) > 2 and p[1]:
                        global_map[code] = {
                            'name': cname,
                            'price': round(float(p[1]), 2),
                            'pct_chg': round(float(p[2]), 2),
                        }
    except Exception as e:
        print(f"[WARN] 新浪美股科技指数拉取失败: {e}", file=sys.stderr)

    apac_secids = {
        'N225': ('100.N225', '日经225'),
        'KS11': ('100.KS11', '韩国KOSPI'),
        'HSI': ('100.HSI', '恒生指数'),
    }
    for code, (secid, cname) in apac_secids.items():
        try:
            url = f'https://push2.eastmoney.com/api/qt/stock/get?secid={secid}&fields=f58,f43,f170'
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=4) as resp:
                d = json.loads(resp.read().decode()).get('data') or {}
            if d.get('f43') is not None and d.get('f170') is not None:
                global_map[code] = {
                    'name': cname,
                    'price': round(float(d['f43']) / 100.0, 2),
                    'pct_chg': round(float(d['f170']) / 100.0, 2),
                }
        except Exception:
            pass

    sox_pct = global_map.get('SOX', {}).get('pct_chg')
    ks_pct = global_map.get('KS11', {}).get('pct_chg')
    n225_pct = global_map.get('N225', {}).get('pct_chg')

    if sox_pct is None and ks_pct is None and n225_pct is None:
        resonance = "N/A（全球联动接口暂不可用）"
    elif (sox_pct or 0.0) >= 2.0 and ((ks_pct or 0.0) >= 1.5 or (n225_pct or 0.0) >= 1.2):
        resonance = "🔥 全球芯片与亚太强势共振（强风险偏好支撑）"
    elif (sox_pct or 0.0) <= -2.0 and ((ks_pct or 0.0) <= -1.5 or (n225_pct or 0.0) <= -1.2):
        resonance = "❄️ 全球科技同步杀跌（外围风险偏好承压）"
    else:
        resonance = "⚖️ 全球与亚太温和分化"

    return {'indices': global_map, 'resonance_label': resonance}


def evaluate_dual_axis_regime(us_10y, global_tech, policy_level=0):
    """
    双轴宏观状态机：打破单一美债利率偏见
    policy_level: 0=常规静默, 1=产业扶持, 2=降准降息/两融松绑, 3=国常会/平准基金级稳市
    """
    sox_pct = (global_tech.get('indices') or {}).get('SOX', {}).get('pct_chg')
    ks_pct = (global_tech.get('indices') or {}).get('KS11', {}).get('pct_chg')

    if us_10y is None:
        ext_pressure = "未知"
    elif us_10y >= 4.5:
        ext_pressure = "高压"
    elif us_10y >= 3.8:
        ext_pressure = "中性"
    else:
        ext_pressure = "宽松"

    policy_desc_map = {
        0: "常规静默期",
        1: "局部产业扶持",
        2: "货币/两融流动性松绑",
        3: "最高层级稳市（类平准基金级别）",
    }
    p_desc = policy_desc_map.get(policy_level, "常规静默期")

    if policy_level >= 2 and ext_pressure == "高压":
        regime = "⚡ 内外博弈对冲期（国内强政策硬顶美债高压 → 以内资波段/回踩低吸为主，忌单边看空清仓，亦忌高潮追高）"
    elif policy_level >= 2:
        regime = "🚀 政策与流动性共振主升期（积极把握主线回调买点）"
    elif ext_pressure == "高压" and (sox_pct or 0.0) >= 2.0 and (ks_pct or 0.0) >= 1.5:
        regime = "🌤️ 高利率钝化+全球科技修复期（美债压制边际减弱，紧跟全球半导体/AI主线节奏）"
    elif ext_pressure == "高压":
        regime = "🛡️ 外围高利率压制期（控制仓位，逢高防守，静待政策催化或地量缩量信号）"
    else:
        regime = "⚖️ 宏观常态均衡期"

    return {
        'external_rate_status': ext_pressure,
        'policy_level': policy_level,
        'policy_desc': p_desc,
        'regime_summary': regime,
    }


# ---------------------------------------------------------------------------
#  主入口
# ---------------------------------------------------------------------------

def fetch_macro_dashboard(policy_level=0):
    """
    看板 1 主入口：汇总外围宏观流动性、全球科技/亚太共振与双轴政策状态机
    """
    yields = get_macro_yields()
    fx = get_fx_and_dxy()
    fomc = get_fomc_info()
    global_tech = get_global_tech_apac()
    dual_axis = evaluate_dual_axis_regime(yields.get('us_10y'), global_tech, policy_level=policy_level)

    return {
        **yields,
        **fx,
        **fomc,
        'global_tech_apac': global_tech,
        'dual_axis_regime': dual_axis,
    }


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--policy-level', type=int, default=0, choices=[0, 1, 2, 3])
    args = p.parse_args()
    res = fetch_macro_dashboard(policy_level=args.policy_level)
    print(json.dumps(res, ensure_ascii=False, indent=2))

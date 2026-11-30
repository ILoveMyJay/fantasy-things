# 🤖 Muse (7×24 AI Agent) × `ashare-quant-review` 一键接入与定时任务最佳实践

本指南专为 **7×24 信息流 AI Agent（如 Muse）** 编写，将全网快讯（风向旗 / Readhub / 路透彭博 WSJ / 新华社 / 财联社 / 新浪 7×24 / 金十 / 华尔街见闻 / Truth Social）与本地硬量化引擎无缝融合，实现**“消息催化定方向 × Level-2 主力 DDX 验真伪 × 宏观政策双轴定仓位”**。

---

## 一、核心用法一：盘中事件驱动（Muse 抓到快讯秒级验毒）

### 1. 命中 A / B / C 级个股或行业快讯（交易时段 09:30~15:00）
在推送给用户前，先执行一行零依赖 CLI（1~3 秒返回）：
```bash
python scripts/verify_news_ddx.py \
  --names "中际旭创,通富微电,半导体设备ETF" \
  --script B \
  --title "快讯标题摘要" \
  --save-dry-powder \
  --format markdown
```
- 若返回 **`☠️ 红牌-借利好出货(毒药)`**：在推送标题最前面高亮 `⚠️ [DDX验毒红牌：主力借利好出逃，严禁追高]`；
- 若返回 **`🛑 橙牌-情绪高潮/追高禁区`**：高亮 `🛑 [涨停或5日乖离过高，等回踩MA5]`；
- 若返回 **`🔥 绿牌-真主线资金共振`** 或 **`🟢 绿牌-ETF回踩舒适区`**：高亮 `✅ [真金白银确认，回踩分时均线可跟踪]`；
- 若返回 **`🧊 蓝牌-利好钝化(优质干柴)`**：自动归档至 `references/dry_powder_pool.json`。

### 2. 命中 S 级宏观/政策突发（国常会 / 平准基金 / 降准降息 / 两融保证金 / FOMC / 关税）
立即运行双命令，**修正宏观双轴权重并一键唤醒过去存档的“弱市干柴池”**：
```bash
python scripts/run_quant_suite.py --policy-level 3 --format markdown
python scripts/verify_news_ddx.py --check-dry-powder --format markdown
```

---

## 二、核心用法二：盘前 / 盘中 / 盘后黄金 4 节点定时任务（推荐配置）

建议只在**工作日（周一至周五，排除法定节假日）**配置以下 4 个高信噪比定时任务，避免盘中高频刷屏造成情绪焦虑：

| 定时节点 | Cron 表达式（北京时间） | 执行命令 | 业务目的与推送方式 |
| :--- | :--- | :--- | :--- |
| **1. 盘前早报融合 (08:35)** | `35 8 * * 1-5` | `python scripts/run_quant_suite.py --format markdown` | 与 Muse「每日早报」合并：核对隔夜美股 SOX/纳指、日韩开盘共振、昨日完整 T+1 两融余额与今日支撑阻力位 |
| **2. 盘初出清检查 (09:50)** | `50 9 * * 1-5` | `python scripts/verify_news_ddx.py --codes 159516,588200,588000,510300,002371,688012,300308,300502 --script B` | 避开前 15 分钟竞价噪点，检验早盘高开后核心龙头与赛道 ETF 是真承接还是诱多出货 |
| **3. 午间 S 级快扫 (12:45⭐)** | `45 12 * * 1-5` | `python scripts/fetch_news_catalyst.py --midday-alert` | 专抓“朝会午发”国常会/平准基金等 S 级重磅通稿（实测新浪 7×24 12:22 秒发），无大事静默，命中则立刻唤醒干柴池，留足 15 分钟在 13:00 前布局 |
| **4. 尾盘交易决策 (14:10)** | `10 14 * * 1-5` | `python scripts/run_quant_suite.py --format markdown` | 全天最重要下单窗口！判断全天量能、双创 TCR 与 ETF 是否进入 `🟢 回踩舒适区` |
| **5. 收盘清算归档 (15:10)** | `10 15 * * 1-5` | `python scripts/run_quant_suite.py --format markdown --save ./reports/daily.md` | 锁定全天最终 DDX、期指收盘基差与中信席位变化，同步更新次日回踩挂单价 |

> **防骚扰原则**：平时交易日只在上述 4 个节点主动推送；盘中其余时间**仅当**出现 `S级政策突发` 或 `持仓/关注标的触发红牌出货/绿牌舒适区` 时才弹窗提醒。

---

## 三、自选股与 ETF 池维护
所有个人关注标的统一配置在 `references/custom_stocks.json`（含 `etf_watchlist` 与 `stocks` 两个数组），修改 JSON 即可生效，无需改代码。

# 实测踩坑全记录

按「现象 → 原因 → 处理」记录，都是真实踩过的。

## 采集层

### WebFetch 直接抓 douyin.com 失败
- **现象**：网络错误 / 服务器出小差。
- **原因**：抖音 Web 接口带动态签名（a_bogus / X-Bogus / verifyFp）+ 风控。
- **处理**：改用 Playwright + 真 Chrome，拦截页面自身发出的接口响应。

### 分享页是空壳
- **现象**：`iesdouyin.com/share/video/<id>` HTTP 200，但没有 `videoInfoRes`、没有 desc、没有字幕。
- **原因**：豆包说的「公开分享页自带完整文字」在当前环境不可复现，更可能依赖字节内部内容通路。
- **处理**：放弃分享页，走浏览器拦截 + 自建 ASR。

### `/web/api/v2/aweme/iteminfo/` 空响应
- **处理**：放弃该接口。

### `/aweme/detail/` 403 风控
- **现象**：`Blocked by ArgusSecurityPlugin Uifid Not Found`。
- **处理**：改用浏览器页面自然请求 `/aweme/v1/web/aweme/post/`。

### 搜索页登录墙
- **现象**：「登录即可搜索更多精彩视频」。
- **处理**：不依赖搜索页，用 sec_uid 直接访问用户主页。首屏有登录墙时 `--headful` 手动登录一次。

### 视频直链过期（最常踩）
- **现象**：先存 URL 再下载，得到 0KB 文件；ffmpeg 报 `Error opening input: Invalid data found when processing input`。
- **原因**：`play_addr.url_list[0]` 签名有时效。
- **处理**：拦截到列表后当场立刻下载（`download_media.js` 的设计），不要存 URL 以后再下。

## 浏览器层

### 新版 Chrome 默认 profile 的 `/json/version` 返回 404
- **现象**：9222 端口在监听、`Get-NetTCPConnection` 确认 OwningProcess 是 chrome，但 `curl http://127.0.0.1:9222/json/version` 和 `/json/list` 全部 404；`playwright.connect_over_cdp("http://127.0.0.1:9222")` 因此连不上。
- **原因**：Chrome 136+ 对默认 user-data-dir 的调试端口做了访问限制，HTTP 探测端点被封（WebSocket 本身仍可用）。
- **处理**：**不要探测 HTTP**。直接读 `<user-data>/DevToolsActivePort` 文件，内容两行——第一行端口、第二行 `/devtools/browser/<uuid>`，拼成 `ws://127.0.0.1:<port><path>` 交给 `connectOverCDP`，跳过 `/json/version`。见 `scripts/lib_browser.js` 的 `cdpWsUrl()`。
- **注意**：接管模式下**绝不能 `browser.close()`**，那会关掉用户整个 Chrome。只关自己 `newPage()` 出来的标签页。

### Cookies 数据库被独占锁，读不出来
- **现象**：`cp` 报 `Device or resource busy`；PowerShell 用 `FileShare.ReadWrite` 打开也失败；sqlite `?immutable=1` 打不开。
- **原因**：Chrome 运行时独占 `Default/Network/Cookies`。
- **处理**：放弃解密 cookie 这条路，直接 CDP 接管或持久化 profile。解密还会撞上 Chrome 127+ 的 App-Bound Encryption（v20 前缀）。

### 未登录只放行首屏 19 条
- **现象**：接口返回 `aweme_list` 19 条、`has_more: 1`，但怎么滚都不再发第二页请求。
- **原因**：登录墙。未登录访客只给一页。
- **处理**：必须用已登录的 Chrome。登录后实测 43 条 = 19 + 17 + 7，一滚动就全出。`fetch_posts.js` 会对比「页面显示作品数」和「实际抓到数」给出警告。

### 登录弹窗吞掉滚动事件
- **现象**：明明已登录，还是加载不出第二页。
- **原因**：登录弹窗遮罩挂在页面上，`mouse.wheel` 被它吃掉。
- **处理**：`dismissLoginWall()`——移除 `[class*=login]` 节点并重置 body overflow。

### window 不滚动
- **现象**：`window.scrollTo` 无效，`document.scrollingElement.scrollHeight` 恒等于视口高。
- **原因**：抖音主页用内部 div 滚动（`.parent-route-container` 等）。
- **处理**：把所有 `scrollHeight > clientHeight + 100` 且 `clientHeight > 300` 的容器 `scrollTop` 拉到底，再补一次 `mouse.wheel`（有些懒加载只监听 wheel）。

## 转写层

### 0 秒异常视频
- **现象**：某条视频 duration=0，下载/抽帧失败，ffmpeg 报 `Output file does not contain any stream`。
- **处理**：`make_groups.py` 里过滤 `dur > 2` 的条目。

### ASR 输出过大被存成文件
- **现象**：每组转写结果 50KB+，被 agent 平台持久化到 tool-results 目录，而不是直接返回。
- **处理**：读取持久化文件路径，交给 `split_transcript.py` 处理。

### 双层 JSON 转义导致解析出 0 片段
- **现象**：`split_transcript.py` 初次解析出 0 个片段。
- **原因**：结果文件头部是 `{"content":"{\"type\":\"audio_transcribe_tool_result\", ... }"}`，外层 content 里套内层 JSON 字符串。
- **处理**：`load()` 连续 `json.loads` 两次。

### groups.json 覆盖数误判
- **现象**：打印脚本只显示了部分字段，误以为只覆盖 16 条，实际是 54 条。
- **处理**：核对时打印每个 group 的 items 明细，别只看汇总数字。

### 增量脚本 known 集合不全
- **现象**：第二轮增量把上一轮的 9 条又当成新视频重复下载。
- **原因**：known 只读了首批 manifest，没合并第一轮增量。
- **处理**：known 集合 = **所有历史批次** id 的并集，输出用新的 manifest 文件名避免覆盖。

## 本地 whisper 路线受阻
- **环境**：RTX 2060 4GB、Python 3.14。
- **判断**：`ctranslate2` / `torch` 对 Python 3.14 支持不完整。
- **处理**：优先用 agent 内置 ASR 工具，不绑定本地模型。

## 画面层

### 均匀抽帧全是人脸/硬字幕
- **处理**：关键词驱动密抽（见 pipeline Step 5），从逐字稿定位时间点，别按固定间隔抽。

## 清理层

### 内联 Python 反斜杠转义报错
- **现象**：shell 内联 `dp.replace('\','/')` 报 `SyntaxError: unterminated string literal`。
- **处理**：写成 .py 脚本文件再执行，别用 shell 内联长 Python。

### 扫描数与实际删除数不一致
- **现象**：扫描到 338 个媒体文件 / 3.55 GB，实际删除 238 个 / 2.02 GB。
- **原因**：删除规则排除了 node_modules，且两轮统计口径不同。
- **处理**：删除后重新扫描一次确认残留为 0，以二次扫描为准。

## 成稿层

### ffmpeg 输出用相对路径 → 文件落到错误目录
- **现象**：43 条里 39 条"抽音频失败"，但手动跑同一条 ffmpeg 完全正常，且 stderr 是空的。
- **原因**：输入用相对文件名 + `cwd=video目录`，输出也只给了相对名，m4a 实际写进了 `video/` 而不是 `audio/`；脚本回头检查 `audio/NN.m4a` 自然不存在，于是全部判失败。
- **处理**：**输出路径一律 `path.resolve()` 成绝对路径**。判失败时先 `ls` 目标目录看文件去哪了，别急着怀疑编码或路径中文。

### 主对话逐条转写撑爆上下文
- **现象**：43 条约 17 万字转写全进主对话，做到第 15 条开始丢前面信息，越写越飘。
- **处理**：切组交给并行子 agent，见 `references/parallel-writing.md`。主 agent 只保留样板稿和总纲。

### 多个子 agent 各自改 ASR 错字 → 人名打架
- **现象**：同一个受访者在两篇稿里叫「程泓宁」和「陈鸿宁」，事后再 `grep -rl` + `sed` 回捞。
- **处理**：每个子 agent 的 prompt 里明确要求「先读 `asr-corrections.md`」，并在汇报里列出不确定项，主 agent 集中核对一次。

## 环境层

### `require('playwright-core')` 报 MODULE_NOT_FOUND
- **现象**：脚本一跑就找不到模块。
- **原因**：skill 目录下没有 `node_modules`（多数时候是在别的工作目录跑的，或装完被清掉）。
- **处理**：`npm install playwright-core`。只有 2MB 左右，**不下载 Chromium**——脚本用 `channel: 'chrome'` 复用本机已装的 Chrome。`node_modules/` 已在 `.gitignore` 里。

// 共用浏览器层：统一「打开一个带登录态的 Chrome 页面」这件事。
//
// 两种模式，按顺序尝试：
//   cdp      接管本机**已经在运行**的 Chrome（免登录，登录态现成）。需要该 Chrome 启动时带了
//            --remote-debugging-port。地址从 DevToolsActivePort 文件读，不用探测 /json/version
//            （新版 Chrome 对默认 profile 会返回 404，见 pitfalls.md）。
//   persist  启动一个独立的持久化 profile（.udd/），首次用 --headful 手动登录一次，之后可无头。
//
// 统一入口，避免 fetch_posts.js / download_media.js 各写一份。

const fs = require('fs');
const os = require('os');
const path = require('path');
const { chromium } = require('playwright-core');

const UDD = path.join(__dirname, '..', '.udd');
const UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36';

// 常见 Chrome user-data 根目录，按平台列一遍
function chromeDataDirs() {
  const h = os.homedir();
  return [
    path.join(h, 'AppData/Local/Google/Chrome/User Data'), // Windows
    path.join(h, 'Library/Application Support/Google/Chrome'), // macOS
    path.join(h, '.config/google-chrome'), // Linux
    path.join(h, 'AppData/Local/Microsoft/Edge/User Data'), // Windows Edge 兜底
  ];
}

// 从 DevToolsActivePort 读出 ws 地址。文件内容两行：端口 / /devtools/browser/<uuid>
function cdpWsUrl() {
  if (process.env.CDP_URL) return process.env.CDP_URL;
  for (const base of chromeDataDirs()) {
    const f = path.join(base, 'DevToolsActivePort');
    try {
      const lines = fs.readFileSync(f, 'utf8').trim().split(/\r?\n/);
      const port = (lines[0] || '').trim();
      const wsPath = (lines[1] || '').trim();
      if (port && wsPath) return `ws://127.0.0.1:${port}${wsPath}`;
    } catch (e) {
      /* 没这个文件就跳过 */
    }
  }
  return null;
}

async function stealth(page) {
  await page
    .addInitScript(() => {
      Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    })
    .catch(() => {});
}

/**
 * 打开一个页面。
 * @param {object} opts
 * @param {boolean} opts.headful  持久化模式下是否显示窗口（首登用）
 * @param {'auto'|'only'|'never'} opts.cdp  auto=先试接管再回落；only=只接管；never=只开新 profile
 * @param {function} opts.log
 * @returns {{page: import('playwright-core').Page, mode: string, close: function}}
 */
async function openPage({ headful = false, cdp = 'auto', log = console.log } = {}) {
  if (cdp !== 'never') {
    const ws = cdpWsUrl();
    if (ws) {
      try {
        const browser = await chromium.connectOverCDP(ws);
        const ctx = browser.contexts()[0] || (await browser.newContext());
        const page = await ctx.newPage();
        await stealth(page);
        log(`[browser] 已接管运行中的 Chrome（${ws.slice(0, 46)}…），登录态现成`);
        return {
          page,
          mode: 'cdp',
          // 只关自己新建的标签页，绝不 browser.close()——那会关掉用户整个 Chrome
          close: async () => {
            try {
              await page.close();
            } catch (e) {}
          },
        };
      } catch (e) {
        log(`[browser] CDP 接管失败：${String(e.message).split('\n')[0]}`);
        if (cdp === 'only') throw e;
      }
    } else {
      log('[browser] 未发现 DevToolsActivePort，跳过 CDP');
      if (cdp === 'only') throw new Error('没有可接管的 Chrome（缺 DevToolsActivePort / CDP_URL）');
    }
  }

  const ctx = await chromium.launchPersistentContext(UDD, {
    channel: 'chrome',
    headless: !headful,
    viewport: { width: 1440, height: 950 },
    userAgent: UA,
    locale: 'zh-CN',
    args: ['--disable-blink-features=AutomationControlled', '--start-maximized'],
  });
  const page = ctx.pages()[0] || (await ctx.newPage());
  await stealth(page);
  log('[browser] 使用持久化 profile（.udd/），如遇登录墙请加 --headful 手动登录一次');
  return { page, mode: 'persist', close: async () => { try { await ctx.close(); } catch (e) {} } };
}

// 移除登录弹窗遮罩：不移除的话滚动事件会被弹窗吞掉，永远加载不出第二页。
async function dismissLoginWall(page) {
  const removed = await page
    .evaluate(() => {
      let n = 0;
      document.querySelectorAll('[class*="login"],[class*="Login"],[id*="login-panel"]').forEach((e) => {
        if (e.tagName === 'SCRIPT' || e.tagName === 'STYLE') return;
        e.remove();
        n++;
      });
      document.documentElement.style.overflow = 'auto';
      document.body.style.overflow = 'auto';
      return n;
    })
    .catch(() => 0);
  // 弹窗关掉后给一帧时间，否则滚动会落在移除前的布局上
  await page.waitForTimeout(600);
  return removed;
}

/**
 * 滚到底，把作品都收集到 pool 里。
 * 抖音主页 window 不滚动，真正的滚动容器是内部 div；这里两种都做：
 * 先把所有 scrollHeight>clientHeight 的容器拉到底，再补一次鼠标滚轮（有些懒加载只监听 wheel）。
 */
async function collectPosts(page, pool, { maxRounds = 40, idleStop = 5, gap = 2200, max = 0, log = console.log } = {}) {
  let idle = 0;
  for (let i = 0; i < maxRounds; i++) {
    const before = pool.size;
    await page.mouse.move(720, 480).catch(() => {});
    await page.mouse.wheel(0, 4500).catch(() => {});
    await page
      .evaluate(() => {
        [...document.querySelectorAll('*')]
          .filter((e) => e.scrollHeight > e.clientHeight + 100 && e.clientHeight > 300)
          .forEach((e) => {
            if (e.scrollTop < e.scrollHeight - e.clientHeight - 10) e.scrollTop = e.scrollHeight;
          });
      })
      .catch(() => {});
    await page.waitForTimeout(gap);
    if (pool.size === before) idle++;
    else idle = 0;
    log(`  滚动 ${i + 1}：累计 ${pool.size} 条${idle ? `（空转 ${idle}）` : ''}`);
    if (idle >= idleStop) break;
    if (max && pool.size >= max) break;
  }
  return pool.size;
}

// 从页面读「作品 N」总数，用于判断有没有抓全
async function worksCount(page) {
  return page
    .evaluate(() => {
      const m = document.body.innerText.match(/作品\s*([\d.]+[万亿]?)/);
      return m ? m[1] : null;
    })
    .catch(() => null);
}

const POST_API = /aweme\/v1\/web\/aweme\/post/;

module.exports = { openPage, dismissLoginWall, collectPosts, worksCount, cdpWsUrl, POST_API, UA, UDD };

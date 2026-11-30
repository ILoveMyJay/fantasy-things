// 抓取抖音用户全部作品列表：打开真实 Chrome，拦截页面自身的 /aweme/v1/web/aweme/post/ 响应。
// 用法: node scripts/fetch_posts.js <sec_uid> [输出json] [--headful] [--max N] [--cdp|--no-cdp|--cdp-only]
//
// 关键：不逆向签名。页面自己带合法签名请求接口，我们只在旁边监听响应。
//
// 浏览器模式（默认 auto）：
//   先尝试接管本机正在运行、且带 --remote-debugging-port 的 Chrome —— 登录态现成，不用扫码；
//   接管不了再回落到独立的持久化 profile（.udd/），首次需要 --headful 手动登录一次。
const fs = require('fs');
const { openPage, dismissLoginWall, collectPosts, worksCount, POST_API } = require('./lib_browser');

const args = process.argv.slice(2);
const SU = args[0];
if (!SU) {
  console.error('用法: node scripts/fetch_posts.js <sec_uid> [输出json] [--headful] [--max N] [--cdp|--no-cdp|--cdp-only]');
  process.exit(1);
}
const positional = args.filter((a) => !a.startsWith('--')).slice(1);
const OUT = positional[0] || 'posts.json';
const HEADFUL = args.includes('--headful');
const CDP = args.includes('--no-cdp') ? 'never' : args.includes('--cdp-only') ? 'only' : 'auto';
const maxIdx = args.indexOf('--max');
const MAX = maxIdx >= 0 ? parseInt(args[maxIdx + 1], 10) : 0;

(async () => {
  const { page, mode, close } = await openPage({ headful: HEADFUL, cdp: CDP });

  const pool = new Map(); // aweme_id -> aweme，天然去重
  page.on('response', async (res) => {
    if (!POST_API.test(res.url())) return;
    try {
      const j = await res.json();
      (j.aweme_list || []).forEach((a) => pool.set(a.aweme_id, a));
      console.log('[接口] 本批', (j.aweme_list || []).length, '条，累计去重', pool.size);
    } catch (e) {}
  });

  const url = 'https://www.douyin.com/user/' + SU;
  try {
    await page.goto(url, { waitUntil: 'commit', timeout: 60000 });
  } catch (e) {
    console.log('goto 提示:', String(e.message).split('\n')[0]);
  }
  await page.waitForTimeout(7000);
  await dismissLoginWall(page);

  const total = await worksCount(page);
  console.log('页面显示作品数:', total || '未知', '| 浏览器模式:', mode);

  await collectPosts(page, pool, { max: MAX });

  console.log('页面标题:', await page.title());
  await close();

  const rows = [...pool.values()].sort((a, b) => b.create_time - a.create_time);
  fs.writeFileSync(OUT, JSON.stringify(rows, null, 1), 'utf8');
  console.log('完成：抓到', rows.length, '条 ->', OUT);
  if (total && rows.length < parseInt(total, 10)) {
    console.warn(`警告：页面显示 ${total} 条，实际抓到 ${rows.length} 条。多半是没登录（未登录只放行首屏 19 条）。`);
    console.warn('      处理：关掉所有 Chrome → 用带 --remote-debugging-port 的方式重开并登录，或加 --headful 用持久化 profile 登录一次。');
  }
  if (rows.length === 0) {
    console.warn('警告：0 条。检查 sec_uid 是否正确，或加 --headful 登录后重试。');
  }
})().catch((e) => {
  console.error('ERR', e.message);
  process.exit(2);
});

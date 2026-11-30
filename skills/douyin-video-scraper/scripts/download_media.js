// 抓取 + 立即下载 mp4 + 抽 mp3 + 抽关键帧，写 manifest.json。
// 用法: node scripts/download_media.js <sec_uid> [输出目录] [--headful] [--max N] [--cdp|--no-cdp|--cdp-only] [--known manifest.json]
//
// 为什么要在这里重新抓列表，而不是读 fetch_posts.js 存下的 posts.json：
//   视频直链 play_addr.url_list[0] 带签名，有时效。存下来以后再下会拿到 0KB。
//   实战路径是「拦截到列表 → 当场立刻下载」，所以本脚本把抓取和下载放一个流程里。
// fetch_posts.js 只用于先快速看元数据（标题/日期/摘要），不用于下载。
//
// --known：传上一次的 manifest.json，只下载其中没有的新视频（增量更新）。
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { openPage, dismissLoginWall, collectPosts, worksCount, POST_API, UA } = require('./lib_browser');

const args = process.argv.slice(2);
const SU = args[0];
if (!SU) {
  console.error('用法: node scripts/download_media.js <sec_uid> [输出目录] [--headful] [--max N] [--cdp|--no-cdp|--cdp-only] [--known manifest.json]');
  process.exit(1);
}
const positional = args.filter((a) => !a.startsWith('--')).slice(1);
// 绝对路径：ffmpeg 输出走相对路径时会被写到进程 cwd，而不是这里，最容易导致"下载成功但音频全失败"
const OUTDIR = path.resolve(positional[0] || 'all');
const HEADFUL = args.includes('--headful');
const CDP = args.includes('--no-cdp') ? 'never' : args.includes('--cdp-only') ? 'only' : 'auto';
const maxIdx = args.indexOf('--max');
const MAX = maxIdx >= 0 ? parseInt(args[maxIdx + 1], 10) : 0;
const knownIdx = args.indexOf('--known');
const KNOWN_FILE = knownIdx >= 0 ? args[knownIdx + 1] : null;

function have(bin) {
  try {
    execFileSync(bin, ['-version'], { stdio: 'ignore' });
    return true;
  } catch (e) {
    return false;
  }
}

function knownIds() {
  if (!KNOWN_FILE) return new Set();
  try {
    const old = JSON.parse(fs.readFileSync(KNOWN_FILE, 'utf8'));
    return new Set(old.filter((m) => m.ok).map((m) => m.aweme_id));
  } catch (e) {
    console.warn('读取 --known 失败，按全量处理：', e.message);
    return new Set();
  }
}

(async () => {
  if (!have('ffmpeg')) {
    console.error('未找到 ffmpeg，请先安装并加入 PATH');
    process.exit(2);
  }

  const { page, mode, close } = await openPage({ headful: HEADFUL, cdp: CDP });

  const pool = new Map();
  page.on('response', async (res) => {
    if (!POST_API.test(res.url())) return;
    try {
      const j = await res.json();
      (j.aweme_list || []).forEach((a) => pool.set(a.aweme_id, a));
    } catch (e) {}
  });

  try {
    await page.goto('https://www.douyin.com/user/' + SU, { waitUntil: 'commit', timeout: 45000 });
  } catch (e) {
    console.log('goto 提示:', String(e.message).split('\n')[0]);
  }
  await page.waitForTimeout(7000);
  await dismissLoginWall(page);

  const total = await worksCount(page);
  console.log('页面显示作品数:', total || '未知', '| 浏览器模式:', mode);

  await collectPosts(page, pool, { max: MAX });
  console.log('抓到作品', pool.size, '条，开始下载');
  await close(); // 列表已拿到，立刻下载（签名有时效，别拖）

  const rows = [...pool.values()].sort((a, b) => b.create_time - a.create_time);
  const known = knownIds();
  fs.mkdirSync(OUTDIR, { recursive: true });
  const manifest = [];
  let done = 0;
  let fail = 0;

  for (let i = 0; i < rows.length; i++) {
    const a = rows[i];
    const n = i + 1;
    const d = new Date(a.create_time * 1000);
    const dt = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    const base = path.join(OUTDIR, `${String(n).padStart(2, '0')}_${dt}_${a.aweme_id}`);
    const durSec = Math.round((a.duration || 0) / 1000);

    // 增量：已知且本地文件还在，跳过
    if (known.has(a.aweme_id) && fs.existsSync(base + '.mp3')) {
      console.log(`[${n}/${rows.length}] 跳过（已有）${dt}`);
      manifest.push({ n, date: dt, aweme_id: a.aweme_id, dur: durSec, base, ok: true, audio: true, skipped: true });
      continue;
    }

    const url = ((a.video && a.video.play_addr && a.video.play_addr.url_list) || [])[0];
    let ok = false;
    if (url) {
      try {
        const r = await fetch(url, { headers: { 'User-Agent': UA, Referer: 'https://www.douyin.com/' } });
        if (r.ok) {
          const buf = Buffer.from(await r.arrayBuffer());
          if (buf.length > 50000) {
            fs.writeFileSync(base + '.mp4', buf);
            ok = true;
          }
        }
      } catch (e) {}
    }

    let audioOk = false;
    if (ok) {
      try {
        execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', base + '.mp4', '-vn', '-ac', '1', '-ar', '16000', base + '.mp3']);
        audioOk = fs.existsSync(base + '.mp3') && fs.statSync(base + '.mp3').size > 2000;
        // 均匀抽 2 帧仅用于快速判断画面类型；精确的关键帧在成文阶段按关键词密抽。
        for (const [idx, frac] of [0.33, 0.66].entries()) {
          const t = Math.max(1, Math.round(durSec * frac));
          execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-ss', String(t), '-i', base + '.mp4', '-frames:v', '1', '-vf', 'scale=720:-1', '-q:v', '4', `${base}_f${idx + 1}.jpg`]);
        }
      } catch (e) {
        console.log(`  ffmpeg 失败：${String(e.message).split('\n')[0]}`);
      }
    }

    const sz = ok ? Math.round(fs.statSync(base + '.mp4').size / 1024) : 0;
    if (ok && audioOk) done++;
    else fail++;
    console.log(`[${n}/${rows.length}] ${dt} ${durSec}s mp4=${sz}KB audio=${audioOk}`);
    manifest.push({
      n,
      date: dt,
      aweme_id: a.aweme_id,
      dur: durSec,
      base,
      ok,
      audio: audioOk,
      title: a.item_title,
      desc: a.desc,
      abstract: a.chapter_abstract,
      chapters: (a.chapter_list || []).map((c) => ({ t: Math.round((c.timestamp || 0) / 1000), d: c.desc, detail: c.detail })),
      stats: a.statistics,
    });
    fs.writeFileSync('manifest.json', JSON.stringify(manifest, null, 1), 'utf8'); // 每条即时落盘，防中断丢数据
  }

  // 补上被跳过的条目，保证 manifest 覆盖全量
  if (known.size) {
    const seen = new Set(manifest.map((m) => m.aweme_id));
    for (const a of rows) {
      if (!seen.has(a.aweme_id)) manifest.push({ aweme_id: a.aweme_id, skipped: true });
    }
  }
  fs.writeFileSync('manifest.json', JSON.stringify(manifest, null, 1), 'utf8');

  console.log(`完成：新下载 ${done} 条，失败 ${fail} 条，总条目 ${rows.length} -> manifest.json`);
  if (total && rows.length < parseInt(total, 10)) {
    console.warn(`警告：页面显示 ${total} 条，实际抓到 ${rows.length} 条，疑似未登录（未登录只放行首屏 19 条）。`);
  }
})().catch((e) => {
  console.error('ERR', e.message);
  process.exit(2);
});

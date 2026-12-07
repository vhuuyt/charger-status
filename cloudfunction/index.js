/**
 * 腾讯云 CloudBase 云函数 —— 联横充电桩空闲状态
 *
 * 触发方式：
 *   - 定时触发器：每 3 分钟跑一次（cron 表达式：每 3 分钟）
 *   - 手动调用：tcb fn invoke washstatus -e <环境ID>
 *
 * 做的事：
 *   1. 并发抓取 7 个桩的空闲状态（腾讯云国内出口，实测可正常访问 washpayer）
 *   2. 把结果写成 status.json，提交到 GitHub 仓库
 *   3. GitHub Pages 自动重新发布，页面即可看到最新数据
 *
 * 环境变量：
 *   WASHPAYER_TOKEN  —— 登录态（JWT，30 天有效）
 *   GITHUB_TOKEN     —— GitHub 访问令牌（需对该仓库有 contents:write 权限）
 *   GITHUB_REPO      —— 形如 vhuuyt/charger-status
 *   GITHUB_BRANCH    —— 默认 main
 */

const BASE = 'https://www.washpayer.com';
const UPMA_API = 'https://api.upma.cn';

const { createZip } = require('./zip.js');

const PILES = [
  ['G383693', '东南校区工训楼-左'],
  ['G6107746', '东南校区工训楼-中'],
  ['G6107747', '东南校区工训楼-右'],
  ['G6291260', '南食堂南侧-左'],
  ['G601485', '南食堂南侧-右'],
  ['G443463', '生态楼-左'],
  ['G443452', '生态楼-右'],
];

const STATUS_MAP = {
  idle: '空闲', busy: '繁忙', finished: '完成', connected: '已插枪',
  wait_disconnect: '待拔枪', working: '充电中', forbidden: '已禁用',
  fault: '故障', ban: '禁用', estop: '急停状态', ready: '就绪',
  bcu: '电池可用', '0': '空闲', '1': '繁忙', '2': '故障', '3': '禁用', '5': '已插枪',
};
const FREE_STATES = new Set(['idle', '0']);
const BUSY_STATES = new Set(['busy', 'working', 'connected', 'wait_disconnect', 'finished', '1', '5']);
const UNAVAILABLE_STATES = new Set(['fault', 'forbidden', 'ban', 'estop', '2', '3']);

const TTL = 150;         // 秒（略小于 3 分钟，避开同分钟重复抓）
const PILE_TIMEOUT = 8000;

let CACHE = { at: 0, data: null };

function classify(status) {
  if (status === null || status === undefined) return 'unknown';
  const k = String(status).trim();
  if (FREE_STATES.has(k)) return 'free';
  if (BUSY_STATES.has(k)) return 'busy';
  if (UNAVAILABLE_STATES.has(k)) return 'unavailable';
  return 'unknown';
}

function statusText(status) {
  if (status === null || status === undefined) return '未知';
  const k = String(status).trim();
  return STATUS_MAP[k] || k;
}

async function fetchPile(logical, name, token) {
  const out = {
    logicalCode: logical, name, ok: false,
    free: 0, busy: 0, unavailable: 0, unknown: 0, total: 0, ports: [], error: null,
  };

  const url = `${BASE}/user/device/refreshPortStatus?logicalCode=${encodeURIComponent(logical)}`;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), PILE_TIMEOUT);

  let body;
  try {
    const res = await fetch(url, {
      headers: {
        platform: 'h5',
        'jwt-token': token,
        'jwt-auth-domain': 'MyUser',
        'User-Agent':
          'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ' +
          '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        Referer: `${BASE}/user/index.html`,
        Accept: 'application/json, text/plain, */*',
      },
      signal: ctrl.signal,
    });
    const raw = await res.text();
    if (res.status === 401) {
      out.error = '登录态已失效';
      return out;
    }
    if (res.status !== 200) {
      out.error = `HTTP ${res.status}`;
      return out;
    }
    try {
      body = JSON.parse(raw);
    } catch {
      out.error = `响应不是 JSON`;
      return out;
    }
  } catch (e) {
    out.error = e && e.name === 'AbortError' ? '请求超时' : `${(e && e.name) || 'Error'}`;
    return out;
  } finally {
    clearTimeout(timer);
  }

  if (!body || body.result !== 1) {
    out.error = (body && body.description) || `result=${body && body.result}`;
    return out;
  }

  const payload = body.payload || {};
  const devType = payload.devType || {};
  const ci = devType.chargeIndex || {};
  const entries = Array.isArray(ci)
    ? ci.map((v, i) => [String(i), v])
    : Object.entries(ci);

  for (const [idx, raw] of entries) {
    const info = raw && typeof raw === 'object' ? raw : { status: raw };
    const st = info.status;
    out.ports.push({
      chargeIndex: String(idx),
      portName: info.portName || String(idx),
      rawStatus: st,
      statusText: statusText(st),
      group: classify(st),
    });
  }
  out.ports.sort((a, b) =>
    a.chargeIndex.length - b.chargeIndex.length || a.chargeIndex.localeCompare(b.chargeIndex));

  out.total = out.ports.length;
  out.free = out.ports.filter((p) => p.group === 'free').length;
  out.busy = out.ports.filter((p) => p.group === 'busy').length;
  out.unavailable = out.ports.filter((p) => p.group === 'unavailable').length;
  out.unknown = out.ports.filter((p) => p.group === 'unknown').length;
  out.ok = true;
  return out;
}

function emptyPiles(error) {
  return PILES.map(([c, n]) => ({
    logicalCode: c, name: n, ok: false,
    free: 0, busy: 0, unavailable: 0, unknown: 0, total: 0, ports: [], error,
  }));
}

async function buildPayload(token) {
  const results = await Promise.all(PILES.map(([l, n]) => fetchPile(l, n, token)));
  const failed = results.filter((r) => !r.ok).length;
  return {
    updatedAt: new Date().toISOString(),
    error: failed > 0 ? `${failed} 个桩取数失败` : null,
    piles: results,
  };
}

/** 数据摘要：只有端口状态真的变了才算变化 */
function digest(data) {
  return (data.piles || [])
    .map((p) => `${p.logicalCode}:${p.free}/${p.total}`)
    .join('|');
}

/** 提交 status.json 到 GitHub（Contents API） */
async function commitToGitHub(text, summary) {
  const token = (process.env.GITHUB_TOKEN || '').trim();
  const repo = (process.env.GITHUB_REPO || 'vhuuyt/charger-status').trim();
  const branch = (process.env.GITHUB_BRANCH || 'main').trim();
  if (!token) return { skipped: '未配置 GITHUB_TOKEN' };

  const base = `https://api.github.com/repos/${repo}/contents/status.json`;
  const headers = {
    'Authorization': `Bearer ${token}`,
    'Accept': 'application/vnd.github+json',
    'User-Agent': 'charger-status-cloudbase',
    'Content-Type': 'application/json',
  };

  // 取当前文件（拿到 sha + 旧内容，用于比对是否需要提交）
  let sha = null;
  let prevText = null;
  const cur = await fetch(`${base}?ref=${branch}`, { headers });
  if (cur.ok) {
    const j = await cur.json();
    sha = j.sha;
    if (j.content) {
      try {
        prevText = Buffer.from(j.content.replace(/\n/g, ''), 'base64').toString('utf-8');
      } catch (e) { /* 忽略 */ }
    }
  }

  // 数据没变 → 不提交，避免刷屏
  if (prevText) {
    try {
      const prev = JSON.parse(prevText);
      if (digest(prev) === summary) {
        return { skipped: '状态未变化，未提交', sha: sha ? sha.slice(0, 8) : null };
      }
    } catch (e) { /* 解析失败则照常提交 */ }
  }

  const body = JSON.stringify({
    message: `chore: 更新充电桩空闲状态 ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`,
    content: Buffer.from(text, 'utf-8').toString('base64'),
    branch,
    ...(sha ? { sha } : {}),
  });

  const res = await fetch(base, { method: 'PUT', headers, body });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    return { error: `GitHub ${res.status}: ${JSON.stringify(j).slice(0, 200)}` };
  }
  return { ok: true, commit: j.commit && j.commit.sha ? j.commit.sha.slice(0, 8) : null, created: !sha };
}

/** 部署到上码（upma）：上传 zip → 触发部署 */
async function deployToUpma(statusJson) {
  const token = (process.env.UPMA_DEPLOY_TOKEN || '').trim();
  const project = (process.env.UPMA_PROJECT_ID || '').trim();
  if (!token || !project) {
    return { skipped: '未配置 UPMA_DEPLOY_TOKEN / UPMA_PROJECT_ID' };
  }

  // 组装 zip：index.html（随函数包一起部署）+ status.json
  let indexHtml;
  try {
    indexHtml = require('fs').readFileSync(require('path').join(__dirname, 'index.html'), 'utf-8');
  } catch (e) {
    return { skipped: '函数包里缺少 index.html' };
  }

  const zip = createZip([
    { name: 'index.html', data: indexHtml },
    { name: 'status.json', data: statusJson },
  ]);

  // 1) 取预签名上传地址
  const up = await fetch(`${UPMA_API}/upload`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'x-device-id': 'charger-status-cloudbase' },
    body: JSON.stringify({ fileName: 'upload.zip', fileType: 'application/zip' }),
  });
  if (!up.ok) {
    return { error: `/upload ${up.status}: ${(await up.text()).slice(0, 150)}` };
  }
  const upJson = await up.json();

  // 2) PUT 上传
  const put = await fetch(upJson.uploadUrl, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/zip' },
    body: zip,
  });
  if (!put.ok) {
    return { error: `PUT ${put.status}` };
  }

  // 3) 触发部署
  const dep = await fetch(`${UPMA_API}/deploy/${project}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-device-id': 'charger-status-cloudbase',
      'Authorization': `Bearer ${token}`,
    },
    body: JSON.stringify({ key: upJson.key }),
  });
  const depText = await dep.text();
  if (!dep.ok) {
    return { error: `/deploy ${dep.status}: ${depText.slice(0, 200)}` };
  }
  return { ok: true, key: upJson.key, url: upJson.publicUrl, response: depText.slice(0, 200) };
}

async function handle() {
  const token = (process.env.WASHPAYER_TOKEN || '').trim();
  if (!token) {
    return { error: '未配置环境变量 WASHPAYER_TOKEN', piles: emptyPiles('未配置 token') };
  }

  const now = Date.now();
  if (CACHE.data !== null && now - CACHE.at < TTL * 1000) {
    return CACHE.data;
  }

  const data = await buildPayload(token);
  const ok = data.piles.filter((p) => p.ok).length;

  // 全部失败时不提交，保留仓库里的旧数据
  if (ok === 0) {
    return { ...data, error: '全部失败，未提交' };
  }

  const text = JSON.stringify(data, null, 2);
  const summary = digest(data);

  // 目标 1：GitHub（Pages）
  const gh = await commitToGitHub(text, summary);

  // 目标 2：上码（静态托管，国内最快）
  const upma = await deployToUpma(text);

  CACHE = { at: Date.now(), data: { ...data, github: gh, upma } };
  return CACHE.data;
}

exports.main = async (event, context) => {
  try {
    const data = await handle();
    return {
      statusCode: 200,
      headers: {
        'Content-Type': 'application/json; charset=utf-8',
        'Access-Control-Allow-Origin': '*',
        'Cache-Control': 'no-store',
      },
      body: JSON.stringify(data),
      isBase64Encoded: false,
    };
  } catch (e) {
    return {
      statusCode: 200,
      headers: { 'Content-Type': 'application/json; charset=utf-8' },
      body: JSON.stringify({ error: `${(e && e.message) || e}`, piles: [] }),
      isBase64Encoded: false,
    };
  }
};

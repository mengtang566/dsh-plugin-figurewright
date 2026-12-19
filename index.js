/**
 * dsh-plugin-figurewright —— Host half
 *
 * 把已验证的「图纸 → 参数化三维模型 → STEP + 自检」能力暴露为 DSH 工具。
 * Python 侧资产随插件分发在 ./python，只读；不修改用户环境。
 */
import { spawn } from 'node:child_process'
import { existsSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { dirname, join, resolve, isAbsolute, sep } from 'node:path'
import os from 'node:os'
import { appendLog, listLog, upsertPolicy, listPolicies, promote, searchPolicies, recordApply, mergeStore, kpi as evoKpi, snapshot as evoSnapshot, renderLogMarkdown, renderPolicyMarkdown, searchPoliciesByText, LANES, KINDS, DRAWING_KINDS, PART_TYPES } from './evolve.js'
import { checkEnvironment, installEnvironment, buildInstallCommand, bundledPythonCandidates, detectNetwork, resolveMirror, estimateInstall } from './env.js'
import { DATA_ROOT, BUNDLE_DIR, dataPath, isInsideBundle, avoidBundle, outDirFor } from './data-root.js'

/**
 * 云同步（WebDAV）—— 内联在 index.js 里，避免新增文件导致 DSH 需重启才能热重载。
 */
/**
 * 云同步（WebDAV）
 *
 * 同步对象：<项目>/.cadkit/evolution.v2.json —— 里面就是「建模能力进化日志」+「能力库」两层数据。
 *
 * 设计取舍：
 * - 上传＝用本地覆盖云端（带一份时间戳备份，覆盖前先留一手）
 * - 下载＝云端**合并**进本地，不是覆盖：按 id 去重，两边都有的取 stats 更新的一条。
 *   覆盖式下载会丢掉本地没上传的经验，太危险。
 * - 密码存在项目目录的配置文件里（明文）。坚果云这类服务应使用「应用密码」而不是登录密码，
 *   应用密码可随时在服务商后台吊销，风险可控。文档里要写明这一点。
 */

const REMOTE_FILE = 'evolution.v2.json'
const CONFIG_FILE = 'webdav.json'

/** 常见服务商的默认地址，UI 里做预填。 */
const PROVIDERS = {
  jianguoyun: { label: '坚果云', url: 'https://dav.jianguoyun.com/dav/' },
  nextcloud: { label: 'Nextcloud', url: 'https://your-host/remote.php/dav/files/<user>/' },
  owncloud: { label: 'ownCloud', url: 'https://your-host/remote.php/dav/files/<user>/' },
  custom: { label: '自定义', url: '' },
}

/**
 * 项目根（含 .cadkit 的目录），插件包一律跳过。
 * 只用于判断「产物该落进哪个项目」，不是数据存储位置——存储位置见 data-root.js。
 */
function rootOf(cwd) {
  const start = resolve(String(cwd || process.cwd()))
  try {
    let dir = start
    for (let i = 0; i < 8; i += 1) {
      if (existsSync(join(dir, '.cadkit')) && !isInsideBundle(dir)) return dir
      const up = dirname(dir)
      if (up === dir) break
      dir = up
    }
  } catch { /* ignore */ }
  return isInsideBundle(start) ? os.homedir() : start
}

/**
 * 没给 targetDir 时的「项目目录」。
 *
 * 语义是「这次会话在哪个项目里干活」，用于解释器安装目标与产物归属；
 * 学习数据不按项目分，固定落 DATA_ROOT。会话 cwd 恰好是插件包时
 * （开发/调试插件常这样）退回用户目录，免得把项目数据写进包里。
 *
 * 必须放在模块作用域：cad_env / cad_evolve / cad_policy 在 webServer 注入块之外调用它，
 * 定义在注入回调里会抛 "pickDefaultProject is not defined"（D1）。
 */
function pickDefaultProject(cwd = process.cwd()) {
  const here = resolve(String(cwd || process.cwd()))
  if (!isInsideBundle(here)) return here
  return os.homedir()
}

/** WebDAV 配置固定在数据根，不再按项目分一份。 */
function configPath() {
  return dataPath(CONFIG_FILE)
}

/** 学习数据权威文件固定在数据根。 */
function storePath() {
  return dataPath(REMOTE_FILE)
}

/**
 * 默认产物目录：<项目根>/out/<名>。
 *
 * 旧实现是 join(dirname(specPath), '..', 'out', <spec文件名>)，有两个坑：
 *   1) 内联 spec 落在系统临时目录，'..' 算出来是 %LOCALAPPDATA%\out —— 临时目录外面，
 *      既不在项目里也不会被清理，等于乱丢；
 *   2) spec 恰好放在插件包的 python/params 下时，产物直接写进插件包。
 * 现在内联 spec 与包内 spec 一律改道数据根，其余照旧落在项目根。
 */
function defaultOutDir(specPath, name = 'inline') {
  const leaf = String(name || 'inline').replace(/[^\w.-]/g, '_')
  const specDir = resolve(dirname(specPath))
  const tmp = resolve(os.tmpdir())
  const inTmp = specDir === tmp || specDir.startsWith(tmp + sep)
  if (inTmp || isInsideBundle(specDir)) return outDirFor(leaf)
  return join(rootOf(specDir), 'out', leaf)
}

// ---------- 配置 ----------

function loadConfig(cwd) {
  const p = configPath(cwd)
  const empty = { provider: 'jianguoyun', url: PROVIDERS.jianguoyun.url, account: '', password: '', remoteDir: 'figurewright-sync', lastSyncAt: null, lastSyncAction: null }
  try {
    if (!existsSync(p)) return { ...empty, file: p }
    const j = JSON.parse(readFileSync(p, 'utf8').replace(/^\uFEFF/, ''))
    return { ...empty, ...j, password: j.password || '', file: p }
  } catch {
    return { ...empty, file: p }
  }
}

/** 保存配置；password 传 undefined 表示保持原值不变（避免回填时把密码清空）。 */
function saveConfig(cwd, input) {
  const cur = loadConfig(cwd)
  const next = {
    provider: String(input.provider || cur.provider || 'jianguoyun').slice(0, 30),
    url: String(input.url ?? cur.url ?? '').slice(0, 300),
    account: String(input.account ?? cur.account ?? '').slice(0, 200),
    password: input.clearPassword
      ? ''
      : (input.password === undefined || (input.password === '' && cur.password)
        ? cur.password
        : String(input.password || '').slice(0, 200)),
    remoteDir: String(input.remoteDir ?? cur.remoteDir ?? 'figurewright-sync').replace(/^\/+|\/+$/g, '').slice(0, 120),
    lastSyncAt: input.lastSyncAt !== undefined ? input.lastSyncAt : (cur.lastSyncAt || null),
    lastSyncAction: input.lastSyncAction !== undefined ? input.lastSyncAction : (cur.lastSyncAction || null),
  }
  const p = configPath(cwd)
  mkdirSync(dirname(p), { recursive: true })
  writeFileSync(p, JSON.stringify(next, null, 1), 'utf8')
  return { ok: true, config: { ...next, password: next.password ? '******' : '' }, file: p }
}

// ---------- WebDAV ----------

function basicAuth(cfg) {
  return 'Basic ' + Buffer.from(`${cfg.account}:${cfg.password}`, 'utf8').toString('base64')
}

function normalizeBase(url) {
  let u = String(url || '').trim()
  if (!u) return ''
  if (!/^https?:\/\//i.test(u)) u = 'https://' + u
  if (!u.endsWith('/')) u += '/'
  return u
}

function remoteBase(cfg) {
  const base = normalizeBase(cfg.url)
  if (!base) return ''
  const dir = String(cfg.remoteDir || '').replace(/^\/+|\/+$/g, '')
  return dir ? `${base}${dir}/` : base
}

async function dav(cfg, method, url, opts = {}) {
  const headers = { Authorization: basicAuth(cfg), ...(opts.headers || {}) }
  const res = await fetch(url, { method, headers, body: opts.body, redirect: 'follow' })
  return res
}

/** 表单密码留空表示沿用已保存密码；其他字段仍以表单为准。 */
function effectiveConfig(cwd, override) {
  const saved = loadConfig(cwd)
  const input = override || {}
  const merged = { ...saved, ...input }
  if ((input.password === undefined || input.password === '') && saved.password) merged.password = saved.password
  return merged
}

/** 测试连接：先验证 WebDAV 根目录，再单独判断同步子目录。 */
export async function testConnection(cwd, override) {
  const cfg = effectiveConfig(cwd, override)
  if (!cfg.url) return { ok: false, reason: '缺少服务器地址' }
  if (!cfg.account || !cfg.password) return { ok: false, reason: '缺少账户或密码（坚果云要用「第三方应用密码」）' }
  const server = normalizeBase(cfg.url)
  const target = remoteBase(cfg)
  try {
    const root = await dav(cfg, 'PROPFIND', server, { headers: { Depth: '0', 'Content-Type': 'application/xml' } })
    if (root.status === 401) return { ok: false, reason: '认证失败：账户或应用密码不对' }
    if (root.status === 404) return { ok: false, reason: '服务器地址不存在（HTTP 404），请检查 WebDAV 根地址' }
    if (!root.ok && root.status !== 207) {
      return { ok: false, reason: `服务器根目录探测失败（HTTP ${root.status}），请确认地址是 WebDAV 接口而不是网盘网页地址` }
    }
    if (target === server) return { ok: true, status: root.status, note: '连接正常' }

    const dir = await dav(cfg, 'PROPFIND', target, { headers: { Depth: '0', 'Content-Type': 'application/xml' } })
    if (dir.status === 401) return { ok: false, reason: '认证失败：账户或应用密码不对' }
    if (dir.ok || dir.status === 207) return { ok: true, status: dir.status, note: '连接正常，同步目录已存在' }
    if ([404, 405, 409].includes(dir.status)) {
      return {
        ok: true,
        status: root.status,
        directoryStatus: dir.status,
        note: `账号连接正常；同步目录「${cfg.remoteDir}」尚未确认存在（HTTP ${dir.status}），上传时将尝试创建`,
      }
    }
    return { ok: false, reason: `账号已连接，但同步目录检查返回 HTTP ${dir.status}；请检查目录权限` }
  } catch (e) {
    return { ok: false, reason: `无法连接：${e && e.message ? e.message : e}`, hint: '检查网络、地址是否需要 https、以及服务商是否要求应用密码' }
  }
}

/** 确保远程目录存在（MKCOL；已存在会返回 405，视为成功）。 */
async function ensureDir(cfg) {
  const base = remoteBase(cfg)
  const dir = String(cfg.remoteDir || '').replace(/^\/+|\/+$/g, '')
  if (!dir) return
  const segs = dir.split('/').filter(Boolean)
  let acc = normalizeBase(cfg.url)
  for (const s of segs) {
    acc = acc.endsWith('/') ? acc + s : acc + '/' + s
    try {
      const res = await dav(cfg, 'MKCOL', acc + '/')
      // 201 新建成功；405 已存在；其余不阻断
      if (res.status === 401) throw new Error('认证失败')
    } catch (e) {
      if (String(e && e.message).includes('认证失败')) throw e
    }
  }
}

/** 上传：先把云端旧文件备份一份，再覆盖。 */
async function upload(cwd, override) {
  const cfg = effectiveConfig(cwd, override)
  const local = storePath(cwd)
  if (!existsSync(local)) return { ok: false, reason: '本地还没有进化数据（先建模并记一条经验再同步）' }
  const body = readFileSync(local)
  try {
    await ensureDir(cfg)
    const base = remoteBase(cfg)
    const target = base + REMOTE_FILE
    // 备份旧版本
    let backup = null
    try {
      const old = await dav(cfg, 'GET', target)
      if (old.ok) {
        const stamp = new Date().toISOString().replace(/[:.]/g, '-')
        backup = `${base}${REMOTE_FILE}.${stamp}.bak`
        await dav(cfg, 'PUT', backup, { headers: { 'Content-Type': 'application/json' }, body: await old.text() })
      }
    } catch { /* 备份失败不阻断上传 */ }
    const res = await dav(cfg, 'PUT', target, { headers: { 'Content-Type': 'application/json' }, body })
    if (!res.ok) return { ok: false, reason: `上传失败 HTTP ${res.status}`, backup }
    const c = loadConfig(cwd)
    c.lastSyncAt = new Date().toISOString()
    c.lastSyncAction = 'upload'
    saveConfig(cwd, c)
    return { ok: true, bytes: body.length, target, backup, at: c.lastSyncAt }
  } catch (e) {
    return { ok: false, reason: `上传出错：${e && e.message ? e.message : e}` }
  }
}

// mergeStore 已移到 evolve.js —— 云同步与「老位置迁移」共用同一套去重规则，避免两处标准打架。

/** 下载：合并进本地，不覆盖。 */
async function download(cwd, override) {
  const cfg = effectiveConfig(cwd, override)
  const target = remoteBase(cfg) + REMOTE_FILE
  try {
    const res = await dav(cfg, 'GET', target)
    if (res.status === 404) return { ok: false, reason: '云端还没有同步文件（先上传一次）' }
    if (!res.ok) return { ok: false, reason: `下载失败 HTTP ${res.status}` }
    const text = await res.text()
    let remote
    try { remote = JSON.parse(text) } catch { return { ok: false, reason: '云端文件不是合法 JSON' } }
    if (remote.schema !== 'fw.evolution/2') return { ok: false, reason: `云端 schema 不匹配：${remote.schema || '未知'}` }

    const localFile = storePath(cwd)
    let local = { log: [], policies: [] }
    if (existsSync(localFile)) {
      try { local = JSON.parse(readFileSync(localFile, 'utf8')) } catch { /* 本地坏了就当空 */ }
    }
    const { store, addedLog, addedPol, updatedPol } = mergeStore(local, remote)
    mkdirSync(dirname(localFile), { recursive: true })
    // 合并前留本地快照
    let snapshot = null
    if (existsSync(localFile)) {
      const stamp = new Date().toISOString().replace(/[:.]/g, '-')
      snapshot = join(dirname(localFile), `evolution.v2.${stamp}.bak.json`)
      try { writeFileSync(snapshot, JSON.stringify(local, null, 1), 'utf8') } catch { snapshot = null }
    }
    writeFileSync(localFile, JSON.stringify(store, null, 1), 'utf8')
    const c = loadConfig(cwd)
    c.lastSyncAt = new Date().toISOString()
    c.lastSyncAction = 'download'
    saveConfig(cwd, c)
    return {
      ok: true,
      addedLog,
      addedPol,
      updatedPol,
      totals: { log: store.log.length, policies: store.policies.length },
      snapshot,
      at: c.lastSyncAt,
    }
  } catch (e) {
    return { ok: false, reason: `下载出错：${e && e.message ? e.message : e}` }
  }
}

/** 给 UI 的状态：本地有没有数据、上次同步时间。 */
function syncStatus(cwd) {
  const cfg = loadConfig(cwd)
  const local = storePath(cwd)
  let localCounts = null
  try {
    if (existsSync(local)) {
      const j = JSON.parse(readFileSync(local, 'utf8'))
      localCounts = { log: (j.log || []).length, policies: (j.policies || []).length }
    }
  } catch { /* ignore */ }
  return {
    configured: Boolean(cfg.url && cfg.account && cfg.password),
    provider: cfg.provider,
    url: cfg.url,
    account: cfg.account,
    hasPassword: Boolean(cfg.password),
    remoteDir: cfg.remoteDir,
    lastSyncAt: cfg.lastSyncAt,
    lastSyncAction: cfg.lastSyncAction,
    localCounts,
    file: local,
    configFile: cfg.file,
    providers: PROVIDERS,
  }
}

export const inject = ['tools']

const HERE = BUNDLE_DIR
const PY_DIR = join(HERE, 'python')

/** 定位 Python 解释器：配置 → 数据根 python.path → 项目内 .cadkit/venv → DSH 自带 Python。 */
function resolvePython(config = {}, cwd = process.cwd()) {
  const candidates = []
  if (config.python) candidates.push(config.python)
  if (process.env.CADKIT_PYTHON) candidates.push(process.env.CADKIT_PYTHON)
  // python.path（一行绝对路径）/ config.json，换机器时改这个文件即可。
  // 优先读数据根；旧版曾写在插件包内，这里仍兼容读取，但不再往包里写。
  for (const dir of [DATA_ROOT, HERE]) {
    for (const name of ['python.path', 'config.json']) {
      const p = join(dir, name)
      try {
        if (!existsSync(p)) continue
        const raw = readFileSync(p, 'utf8').trim()
        if (name.endsWith('.json')) {
          const j = JSON.parse(raw)
          if (j && typeof j.python === 'string') candidates.push(j.python)
        } else if (raw && !raw.startsWith('#')) {
          candidates.push(raw)
        }
      } catch { /* ignore */ }
    }
  }
  const wd = cwd || process.cwd()
  for (const rel of [
    '.cadkit/venv/Scripts/python.exe',
    '.cadkit/venv/bin/python',
  ]) candidates.push(resolve(wd, rel))
  // DSH 桌面端自带的 Python 3.12（位于运行时目录，不在 PATH 中）。
  // 放在显式配置、python.path 和项目 venv 之后，保证用户自己的环境优先。
  for (const c of bundledPythonCandidates()) candidates.push(c)
  for (const c of candidates) {
    try { if (c && existsSync(c)) return c } catch { /* ignore */ }
  }
  return null
}

function installHint() {
  return [
    'CAD 建模环境还不完整（需要 Python 3.12 + cadquery-ocp）。',
    '点「一键安装」或调用 cad_env action=install，会在 <项目>/.cadkit/venv 建独立环境并安装：',
    '  cadquery-ocp==7.9.3.1.1（必需）、numpy / pymupdf（可选）。',
    '可用解释器优先顺序：已配置的解释器 → 项目 .cadkit/venv → DSH 自带 Python 3.12 → 系统 PATH。',
    '若都没有，请先准备 Python 3.12.x；插件不会安装 Python 本体，也不会改动系统 Python。',
  ].join('\n')
}

/** 跑 Python：输出写临时文件再读回，避开沙箱对 pipe 的限制。 */
async function runPython(python, args, opts = {}) {
  const timeoutMs = opts.timeoutMs ?? 300000
  const tmp = join(os.tmpdir(), `cadplugin-${Date.now()}-${Math.random().toString(36).slice(2)}.log`)
  const all = [...args]
  return await new Promise((resolveP, rejectP) => {
    let child
    try {
      child = spawn(python, all, {
        cwd: opts.cwd ?? process.cwd(),
        windowsHide: true,
        stdio: ['ignore', 'pipe', 'pipe'],
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
      })
    } catch (e) {
      rejectP(new Error(`无法启动 Python：${e.message}\n${installHint()}`))
      return
    }
    let out = ''
    let err = ''
    const timer = setTimeout(() => {
      try { child.kill() } catch { /* ignore */ }
    }, timeoutMs)
    child.stdout?.on('data', (d) => { out += d.toString() })
    child.stderr?.on('data', (d) => { err += d.toString() })
    child.on('error', (e) => { clearTimeout(timer); rejectP(e) })
    child.on('close', (code) => {
      clearTimeout(timer)
      try { writeFileSync(tmp, `code=${code}\n---stdout---\n${out}\n---stderr---\n${err}`) } catch { /* ignore */ }
      resolveP({ code, stdout: out, stderr: err })
    })
  })
}

/** OCP 偶发 DLL 共享冲突（另一个程序正在使用此文件）→ 重试。 */
function isDllBusy(text) {
  return /DLL load failed|另一个程序正在使用此文件|being used by another process/i.test(text)
}

/** 跑 PowerShell（用于 DLP 环境下的 PNG 落盘：Python 直写会被加密）。 */
async function runPowerShell(script, opts = {}) {
  const timeoutMs = opts.timeoutMs ?? 300000
  return await new Promise((resolveP) => {
    let child
    try {
      child = spawn('powershell.exe',
        ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script],
        { cwd: opts.cwd ?? process.cwd(), windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
    } catch (e) {
      resolveP({ code: -1, stdout: '', stderr: `无法启动 PowerShell：${e.message}` })
      return
    }
    let out = ''
    let err = ''
    const timer = setTimeout(() => { try { child.kill() } catch { /* ignore */ } }, timeoutMs)
    child.stdout?.on('data', (d) => { out += d.toString() })
    child.stderr?.on('data', (d) => { err += d.toString() })
    child.on('error', (e) => { clearTimeout(timer); resolveP({ code: -1, stdout: '', stderr: e.message }) })
    child.on('close', (code) => { clearTimeout(timer); resolveP({ code, stdout: out, stderr: err }) })
  })
}

async function runPythonRetry(python, args, opts = {}) {
  const tries = opts.tries ?? 3
  let last
  for (let i = 0; i < tries; i++) {
    last = await runPython(python, args, opts)
    if (last.code === 0) return last
    if (!isDllBusy(last.stderr + last.stdout)) return last
    await new Promise((r) => setTimeout(r, 6000))
  }
  return last
}

/** 把工具名渲染成给人看的短标签（cad_policy list 用）；不认识的原样返回。 */
function plainTool(name) {
  const map = {
    cad_build: '建模构建', cad_validate: '尺寸对账', cad_render: '出图',
    cad_compare: '几何比对', cad_probe_pdf: '图纸探测', cad_env: '环境检查',
    cad_setup: '环境自检', cad_policy: '能力库', cad_evolve: '进化日志',
  }
  const key = String(name ?? '').trim()
  if (!key) return '（未指定工具）'
  return map[key] || key
}

/** 验收条件兜底：空值给一句可读的占位，避免列表里出现 undefined。 */
function plainText(value) {
  if (value === null || value === undefined) return '（未写验收条件）'
  const text = String(value).trim()
  return text || '（未写验收条件）'
}

function textRender(_args, value) {
  const v = value ?? {}
  const lines = []
  if (v.ok === false) lines.push(`失败：${v.error ?? '未知错误'}`)
  if (v.summary) lines.push(v.summary)
  if (v.step) lines.push(`STEP: ${v.step}`)
  if (v.checks) lines.push(`检查：通过 ${v.checks.pass ?? '?'} / 失败 ${v.checks.fail ?? '?'}`)
  if (Array.isArray(v.warnings) && v.warnings.length) lines.push(`警告：${v.warnings.join('；')}`)
  if (v.hint) lines.push(v.hint)
  return [{ type: 'text', text: lines.join('\n') || '（无输出）' }]
}

const outSchema = {
  type: 'object',
  properties: {
    ok: { type: 'boolean' },
    summary: { type: 'string' },
    step: { type: 'string' },
    report: { type: 'string' },
    checks: { type: 'object', additionalProperties: true },
    error: { type: 'string' },
    hint: { type: 'string' },
  },
  additionalProperties: true,
}

/**
 * 构建失败时主动去经验库找相关条目。
 * 只做提示、不改判定：拿不到就返回空字符串。
 */
function projectDirFrom(filePath) {
  // 从 spec/step 所在目录往上找，遇到含 .cadkit 的目录就当作项目根（插件包不算）
  try {
    let dir = dirname(resolve(String(filePath || '')))
    for (let i = 0; i < 8; i += 1) {
      if (existsSync(join(dir, '.cadkit')) && !isInsideBundle(dir)) return dir
      const up = dirname(dir)
      if (up === dir) break
      dir = up
    }
  } catch { /* ignore */ }
  return pickDefaultProject()
}

function hintFromExperience(errText, cwd) {
  try {
    const text = String(errText || '')
    if (!text) return ''
    // 从错误里挑几个有辨识度的词去检索
    const keywords = []
    // 只保留有辨识度的词；越靠前越具体，最多取 4 个，避免"空/失败"这类词把不相关条目全拉进来
    const KW_RANKED = ['solids>1', 'solid_count', 'solids', '不支持', '未支持', '图元', 'phase',
                       '凸台', '自交', '交集', '圆角', 'diameter', 'section', '体积', 'volume',
                       'faces', 'bounds']
    for (const kw of KW_RANKED) {
      if (text.includes(kw)) keywords.push(kw)
      if (keywords.length >= 4) break
    }
    const r = searchPoliciesByText(text, cwd, 3)
    if (!r.picked.length) return ''
    const lines = ['', `—— 能力库里有 ${r.picked.length} 条相关策略，可能对你有帮助：`]
    for (const { policy: p } of r.picked) {
      lines.push(`  · ${p.title}（${p.confidence} 级 · ${p.origin}）`)
      if ((p.action.steps || []).length) lines.push(`    做法：${p.action.steps[0]}`)
      if (p.verify && p.verify.pass) lines.push(`    验收：${p.verify.pass}`)
    }
    lines.push('  （完整列表：cad_policy action=search）')
    return lines.join('\n')
  } catch {
    return ''
  }
}

/** preset 里「只留 CAD 工具」用的白名单。 */
export const CAD_TOOL_NAMES = [
  'cad_setup', 'cad_env', 'cad_probe_pdf', 'cad_build',
  'cad_validate', 'cad_render', 'cad_compare',
  'cad_evolve', 'cad_policy',
]

/**
 * 工具窗口：只在 preset 的 scope 里跑。
 *
 * preset 声明本身没有 tools 字段，而 cad_* 是 Host 级全局工具（所有会话都可见）。
 * 要让某个 preset 只看到这些工具，必须在 preset scope 里调 restrict。
 *
 * restrict 要求被点名的工具「已注册」，否则抛 "names unknown global tool"，
 * 整个 preset 会被判 broken —— 所以这里 try/catch + 监听重试。
 */
function applyToolWindow(ctx, config = {}) {
  const allow = Array.isArray(config.allow) && config.allow.length > 0 ? config.allow : CAD_TOOL_NAMES
  const deny = Array.isArray(config.deny) && config.deny.length > 0 ? config.deny : undefined
  if (!allow && !deny) return

  const tryRestrict = () => {
    try {
      return ctx.tools.restrict({ ...(allow ? { allow } : {}), ...(deny ? { deny } : {}) })
    } catch {
      return undefined
    }
  }

  ctx.effect(() => {
    let dispose = tryRestrict()
    let stop = () => {}
    if (dispose === undefined) {
      try {
        stop = ctx.on('tools/change', () => {
          if (dispose === undefined) dispose = tryRestrict()
        })
      } catch { /* 没有该事件就放弃重试 */ }
    }
    return () => {
      try { stop() } catch { /* ignore */ }
      try { dispose?.() } catch { /* ignore */ }
    }
  }, 'figurewright tool window')
}

export function apply(ctx, config = {}) {
  // 同一个包在 preset 里会被第二次挂载（role=preset-window）：
  // 那时只做工具裁剪，绝不能再注册工具或 HTTP 路由（同路径二次注册会抛错）。
  if (config && config.role === 'preset-window') {
    applyToolWindow(ctx, config)
    return
  }

  ctx.effect(() => {
    const disposers = []

    disposers.push(ctx.tools.register({
      name: 'cad_setup',
      description: '检查 CAD 建模环境（Python + OCP）是否可用。返回状态与缺失项；不可用时给出逐条可复制的安装命令。不自动安装任何包。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
      output: { schema: outSchema, render: textRender },
      execute: async () => {
        const python = resolvePython(config)
        if (!python) return { ok: false, error: '未找到 Python 解释器', hint: installHint() }
        const probe = join(PY_DIR, 'probe_env.py')
        const r = await runPythonRetry(python, ['-B', probe], { timeoutMs: 180000 })
        if (r.code === 0) {
          return { ok: true, summary: `环境可用：${python}\n${r.stdout.trim()}`, hint: '' }
        }
        return {
          ok: false,
          error: `环境自检失败（exit ${r.code}）`,
          summary: (r.stderr || r.stdout).slice(-1200),
          hint: installHint(),
        }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_build',
      description: '按参数化 spec 生成 STEP 实体并跑自检。spec 是 JSON（可传路径或内联对象）。图元 13 种：box/stack/cylinder/slot/prism/extrude/fillet（基础）· loft（多截面放样，sections 每项 {plane,offset,section}，支持 ruled）· revolve（剖面绕轴旋转，支持 center）· pattern（阵列）· sphere/cone/torus（解析曲面）。cylinder 支持 diameter2 与 inner_diameter；extrude 的 section 每点可写 [u,v,bulge]（真圆弧）并支持多环。fillet.edges 可按 axis/center/bbox/长度选边。phase 分组顺序执行；cut 空操作、圆角未执行默认报错（显式 allowNoOp/onFailure=warn 才允许警告，警告仍不得冒充 pass）。自检读 spec.expect（volumeMm3/volume、boundsMm/bounds、solids、faces、lengthToleranceMm 等）。',
      parameters: {
        type: 'object',
        properties: {
          specPath: { type: 'string', description: 'spec JSON 的绝对或工作区相对路径' },
          spec: {
            type: 'object',
            description: '内联 spec 对象（与 specPath 二选一；同时给时以 spec 为准）',
            additionalProperties: true,
          },
          outDir: { type: 'string', description: '输出目录。省略时落 <项目根>/out/<spec名>；若 spec 是内联对象、或 spec 位于插件包内，则落数据根 out/<spec名>（Windows 下为 %LOCALAPPDATA%/figurewright/out）。插件包内路径会自动改道。' },
          noViews: { type: 'boolean', description: '跳过四视图出图（默认 true，出图需 PowerShell）' },
        },
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const python = resolvePython(config)
        if (!python) return { ok: false, error: '未找到 Python 解释器', hint: installHint() }

        let specPath
        let tempSpec = null
        let specName = null
        if (args.spec && typeof args.spec === 'object') {
          // 内联 spec：补齐必填字段后落到临时文件，再交给 run.py
          specName = String(args.spec.name || 'inline').replace(/[^\w.-]/g, '_')
          const full = { schemaVersion: '1.0', units: 'mm', ...args.spec }
          specPath = join(os.tmpdir(), `cad-inline-${specName}-${Date.now()}.json`)
          writeFileSync(specPath, JSON.stringify(full, null, 1), 'utf8')
          tempSpec = specPath
        } else if (args.specPath) {
          specPath = isAbsolute(args.specPath) ? args.specPath : resolve(process.cwd(), args.specPath)
          specName = specPath.replace(/^.*[\\/]/, '').replace(/\.json$/i, '').replace(/[^\w.-]/g, '_')
        } else {
          return { ok: false, error: '必须提供 specPath 或 spec' }
        }
        if (!existsSync(specPath)) return { ok: false, error: `spec 不存在：${specPath}` }

        const wantOut = args.outDir
          ? (isAbsolute(args.outDir) ? args.outDir : resolve(process.cwd(), args.outDir))
          : defaultOutDir(specPath, specName)
        // 兜底守卫：显式给的目录若落在插件包里也改道。插件包只放代码，不放建模产物。
        const outGuard = avoidBundle(wantOut, specName || 'inline')
        const outDir = outGuard.dir
        // 内联 spec 持久化一份到 outDir，方便后续 cad_validate 复用
        // 无论内联还是路径，都把 spec 落一份到 outDir，保证 cad_validate 能直接用
        let persistedSpec = null
        if (specName) {
          try {
            mkdirSync(outDir, { recursive: true })
            persistedSpec = join(outDir, `${specName}.spec.json`)
            writeFileSync(persistedSpec, readFileSync(tempSpec ?? specPath), 'utf8')
          } catch { persistedSpec = null }
        }
        const cli = ['-B', join(PY_DIR, 'run.py'), specPath, '--out', outDir]
        if (args.noViews !== false) cli.push('--no-views')
        const r = await runPythonRetry(python, cli, { timeoutMs: 600000 })
        const sumPath = join(outDir, 'summary.json')
        let summary = null
        try { summary = JSON.parse(readFileSync(sumPath, 'utf8')) } catch { /* ignore */ }
        if (tempSpec) { try { unlinkSync(tempSpec) } catch { /* ignore */ } }
        if (!summary) {
          const raw = ((r.stderr || '') + '\n' + (r.stdout || '')).slice(-2000)
          const hint = hintFromExperience(raw, outDir)
          return { ok: false, error: `构建未产出 summary（exit ${r.code}）`, summary: raw + hint }
        }
        const ev = summary.evidence ?? {}
        const checks = summary.selfcheck ?? {}
        const buildOk = r.code === 0 && summary.status === 'pass'
        const warnings = Array.isArray(summary.warnings) ? summary.warnings : []
        const png = (summary.files ?? []).find((p) => String(p).toLowerCase().endsWith('.png'))
        return {
          ok: buildOk,
          summary: `status=${summary.status} solids=${ev.solids} faces=${ev.faces} vol=${Math.round(ev.volumeMm3 ?? 0)} mm3\nbounds=[${(ev.boundsMm?.min ?? []).join(', ')}] → [${(ev.boundsMm?.max ?? []).join(', ')}]`,
          step: summary.step ?? '',
          spec: persistedSpec ?? specPath,
          outDir,
          report: checks.report ?? '',
          checks: { pass: summary.selfcheck?.status === 'pass' ? 'all' : 'see report', fail: summary.selfcheck?.failedCount ?? 0 },
          warnings,
          ...(png ? { png } : {}),
          ...(summary.draw ? { draw: summary.draw } : {}),
          ...(outGuard.redirected
            ? { note: `产物已改道到数据根：${outDir}（原目标在插件包内，不往里写）` }
            : {}),
          ...(buildOk
            ? {}
            : { error: (summary.error ?? `构建/自检未通过（exit ${r.code}）`) + hintFromExperience(`${summary.error ?? ''} ${checks.status ?? ''}`, outDir) }),
        }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_validate',
      description: '对已有 STEP 跑自检：反读包围盒、体积、实体数、闭合壳、圆柱面轴线位置，与 spec 的 expect 逐项比对。返回逐项 pass/fail；给 csvPath 同时输出尺寸对照表 CSV（复合值用 JSON 表示）。',
      parameters: {
        type: 'object',
        properties: {
          stepPath: { type: 'string', description: 'STEP 文件路径' },
          specPath: { type: 'string', description: '对应 spec（提供 expect 与其图元声明）' },
          csvPath: { type: 'string', description: '可选：尺寸对照表 CSV 输出路径（复合值用 JSON 表示）' },
        },
        required: ['stepPath', 'specPath'],
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const python = resolvePython(config)
        if (!python) return { ok: false, error: '未找到 Python 解释器', hint: installHint() }
        const stepPath = isAbsolute(args.stepPath) ? args.stepPath : resolve(process.cwd(), args.stepPath)
        const specPath = isAbsolute(args.specPath) ? args.specPath : resolve(process.cwd(), args.specPath)
        for (const p of [stepPath, specPath]) {
          if (!existsSync(p)) return { ok: false, error: `文件不存在：${p}` }
        }
        const outJson = join(os.tmpdir(), `cad-validate-${Date.now()}.json`)
        const cli = ['-B', join(PY_DIR, 'validate_cli.py'), stepPath, specPath, outJson]
        const csvPath = args.csvPath
          ? (isAbsolute(args.csvPath) ? args.csvPath : resolve(process.cwd(), args.csvPath))
          : null
        if (csvPath) cli.push('--csv', csvPath)
        const r = await runPythonRetry(python, cli, { timeoutMs: 300000 })
        let rep = null
        try { rep = JSON.parse(readFileSync(outJson, 'utf8')) } catch { /* ignore */ }
        if (!rep) return { ok: false, error: `校验未产出报告（exit ${r.code}）`, summary: (r.stderr || r.stdout).slice(-1500) }
        const pass = (rep.checks ?? []).filter((c) => c.pass).length
        const fail = (rep.checks ?? []).filter((c) => !c.pass).length
        return {
          ok: fail === 0,
          summary: `status=${rep.status} 通过 ${pass} / 失败 ${fail}`,
          report: outJson,
          ...(csvPath ? { csv: csvPath } : {}),
          checks: { pass, fail },
          ...(fail === 0 ? {} : { error: (rep.checks ?? []).filter((c) => !c.pass).slice(0, 5).map((c) => `${c.id}: ${c.note ?? ''}`).join('; ') }),
        }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_probe_pdf',
      description: '探测机械图纸 PDF：列出每页文字/矢量/图片数量，并按关键词（外形/尺寸/结构/Dimension/Outline）给尺寸页打分排序。优先用 Python 直读 pdfPath；中文/网络路径直读失败时才用 b64Json 回退（本机 ESAFENET 下 PowerShell 预读可能是密文，此时不要预转 base64）。',
      parameters: {
        type: 'object',
        properties: {
          pdfPath: { type: 'string', description: 'PDF 路径（纯英文路径可直接给）' },
          b64Json: { type: 'string', description: '可选：直读失败时使用的 {"b64":"..."} JSON 回退路径' },
          renderPages: { type: 'string', description: '可选：要渲染的页码，逗号分隔（如 "12,14"）' },
          outDir: { type: 'string', description: '渲染输出目录（与 renderPages 配套）' },
        },
        required: ['pdfPath'],
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const python = resolvePython(config)
        if (!python) return { ok: false, error: '未找到 Python 解释器', hint: installHint() }
        const pdf = isAbsolute(args.pdfPath) ? args.pdfPath : resolve(process.cwd(), args.pdfPath)
        const cli = ['-B', join(PY_DIR, 'pdf_cli.py'), pdf]
        if (args.b64Json) cli.push('--b64', String(args.b64Json))
        if (args.renderPages) cli.push('--render', String(args.renderPages))
        if (args.outDir) {
          const wantPages = isAbsolute(args.outDir) ? args.outDir : resolve(process.cwd(), args.outDir)
          cli.push('--outdir', avoidBundle(wantPages, 'pdf-pages').dir)
        }
        const r = await runPythonRetry(python, cli, { timeoutMs: 300000 })
        let meta = null
        try { meta = JSON.parse(r.stdout.trim().split('\n').pop()) } catch { /* ignore */ }
        if (!meta) {
          return { ok: false, error: `PDF 探测失败（exit ${r.code}）`, summary: (r.stderr || r.stdout).slice(-1000) }
        }
        if (meta.ok === false) {
          return { ok: false, error: meta.error ?? '未知错误', ...(meta.hint ? { hint: meta.hint } : {}) }
        }
        // 渲染页自动转 PNG（复用 save_png.ps1，规避 DLP）
        const pngs = []
        const renderFails = []
        if (meta.rendered?.length) {
          const savePs = join(PY_DIR, 'save_png.ps1')
          if (!existsSync(savePs)) {
            renderFails.push('缺 save_png.ps1')
          } else {
            for (const r of meta.rendered) {
              const pngPath = r.rgbJson.replace(/\.rgb\.json$/i, '.png')
              const script = [
                `$code=[IO.File]::ReadAllText(${JSON.stringify(savePs)},[Text.Encoding]::UTF8)`,
                `& ([scriptblock]::Create($code)) -Json ${JSON.stringify(r.rgbJson)} -Out ${JSON.stringify(pngPath)}`,
              ].join('; ')
              const pr = await runPowerShell(script, { timeoutMs: 180000 })
              if (pr.code === 0) pngs.push(pngPath)
              else renderFails.push(`p${r.page}: ${(pr.stderr || pr.stdout).slice(-160)}`)
            }
          }
        }

        const cands = (meta.dimensionCandidates ?? []).slice(0, 4)
        const lines = [
          `页数: ${meta.pageCount}`,
          '尺寸页候选:',
          ...cands.map((c, i) => `  ${i + 1}. p${c.page}  关键词=${(c.words ?? []).join('/')}  矢量=${c.vectorPaths}`),
        ]
        if (meta.note) lines.push(`注意: ${meta.note}`)
        if (meta.rendered?.length) {
          lines.push(`已渲染: ${meta.rendered.map((x) => 'p' + x.page).join(', ')}`)
          lines.push(...pngs.map((p) => '  ' + p))
          if (renderFails.length) lines.push('  转换失败: ' + renderFails.join('; '))
        }
        return {
          ok: true,
          summary: lines.join('\n'),
          ...(cands.length ? { topPage: String(cands[0].page) } : {}),
        }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_render',
      description: '把 STEP 渲染成视图 PNG。Python 只出视图 JSON，PNG 由 PowerShell GDI+ 落盘（本机 DLP 会加密 Python 直写的图片）。',
      parameters: {
        type: 'object',
        properties: {
          stepPath: { type: 'string', description: 'STEP 文件路径' },
          outDir: { type: 'string', description: '输出目录' },
          views: { type: 'string', description: '逗号分隔的视图名，可选 iso/product/clip/top/front/port/back，默认 iso,product' },
        },
        required: ['stepPath'],
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const python = resolvePython(config)
        if (!python) return { ok: false, error: '未找到 Python 解释器', hint: installHint() }
        const stepPath = isAbsolute(args.stepPath) ? args.stepPath : resolve(process.cwd(), args.stepPath)
        if (!existsSync(stepPath)) return { ok: false, error: `STEP 不存在：${stepPath}` }
        const renderName = stepPath.replace(/^.*[\\/]/, '').replace(/\.(step|stp)$/i, '')
        const wantRender = args.outDir
          ? (isAbsolute(args.outDir) ? args.outDir : resolve(process.cwd(), args.outDir))
          : join(dirname(stepPath), 'renders')
        // 模型本身若落在插件包里（历史残留），渲染图也一并改道出去
        const outDir = avoidBundle(wantRender, `${renderName}-renders`).dir
        const views = String(args.views || 'iso,product')

        const r = await runPythonRetry(python,
          ['-B', join(PY_DIR, 'render_cli.py'), stepPath, outDir, '--views', views],
          { timeoutMs: 900000 })
        let meta = null
        try { meta = JSON.parse(r.stdout.trim().split('\n').pop()) } catch { /* ignore */ }
        if (!meta || !meta.views?.length) {
          return { ok: false, error: `渲染未产出视图（exit ${r.code}）`, summary: (r.stderr || r.stdout).slice(-1200) }
        }

        const savePs = join(PY_DIR, 'save_png.ps1')
        const pngs = []
        const fails = []
        if (!existsSync(savePs)) {
          return { ok: false, error: `缺 save_png.ps1：${savePs}` }
        }
        for (const v of meta.views) {
          const pngPath = v.json.replace(/\.json$/i, '.png')
          // 用 JSON.stringify 生成 PowerShell 字符串字面量，规避手写转义
          const script = [
            `$code=[IO.File]::ReadAllText(${JSON.stringify(savePs)},[Text.Encoding]::UTF8)`,
            `& ([scriptblock]::Create($code)) -Json ${JSON.stringify(v.json)} -Out ${JSON.stringify(pngPath)}`,
          ].join('; ')
          const pr = await runPowerShell(script, { timeoutMs: 180000 })
          if (pr.code === 0) pngs.push(pngPath)
          else fails.push(`${v.view}: ${(pr.stderr || pr.stdout).slice(-200)}`)
        }
        return {
          ok: pngs.length > 0,
          summary: [
            `视图: ${meta.views.map((v) => v.view).join(', ')}`,
            `PNG: ${pngs.length} 张`,
            ...pngs,
            ...(fails.length ? ['失败: ' + fails.join('; ')] : []),
          ].join('\n'),
          step: stepPath,
          ...(pngs.length ? {} : { error: fails.join('; ') }),
        }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_compare',
      description: '把两个 STEP 做几何比对：包围盒/面数/体积差，以及三角化采样后的双向表面距离。outerOnly=true 时只取各自最外层壳，忽略内部结构——比较"薄壁参照件 vs 实心自建件"时必须开。reportPath 可保存完整报告；maxMeanMm/maxP95Mm/minCoverage/maxBoundsDeltaMm 可启用真正的通过/失败验收。',
      parameters: {
        type: 'object',
        properties: {
          mine: { type: 'string', description: '自己建的 STEP 路径' },
          ref: { type: 'string', description: '参照（正确答案）STEP 路径' },
          outerOnly: { type: 'boolean', description: '只比外表面（默认 true）' },
          samples: { type: 'number', description: '每侧采样点数，默认 1200' },
          noAlign: { type: 'boolean', description: '跳过按包围盒中心对齐（默认对齐）' },
          reportPath: { type: 'string', description: '可选：完整比对 JSON 的保存路径；默认写系统临时目录' },
          maxMeanMm: { type: 'number', description: '可选验收：双向表面距离均值上限（mm）' },
          maxP95Mm: { type: 'number', description: '可选验收：双向表面距离 p95 上限（mm）' },
          minCoverage: { type: 'number', description: '可选验收：外表面覆盖率下限，0..1（如 0.95）' },
          maxBoundsDeltaMm: { type: 'number', description: '可选验收：X/Y/Z 包围盒尺寸差绝对值上限（mm）' },
        },
        required: ['mine', 'ref'],
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const python = resolvePython(config)
        if (!python) return { ok: false, error: '未找到 Python 解释器', hint: installHint() }
        const mine = isAbsolute(args.mine) ? args.mine : resolve(process.cwd(), args.mine)
        const ref = isAbsolute(args.ref) ? args.ref : resolve(process.cwd(), args.ref)
        for (const p of [mine, ref]) {
          if (!existsSync(p)) return { ok: false, error: `文件不存在：${p}` }
        }
        const outJson = args.reportPath
          ? (isAbsolute(args.reportPath) ? args.reportPath : resolve(process.cwd(), args.reportPath))
          : join(os.tmpdir(), `cad-compare-${Date.now()}.json`)
        const cli = ['-B', join(PY_DIR, 'compare.py'),
          '--mine', mine, '--ref', ref, '--report', outJson,
          '--samples', String(Math.max(200, Math.min(5000, Number(args.samples) || 1200)))]
        if (args.outerOnly !== false) cli.push('--outer-only')
        if (args.noAlign) cli.push('--no-align')
        const r = await runPythonRetry(python, cli, { timeoutMs: 900000 })
        let rep = null
        try { rep = JSON.parse(readFileSync(outJson, 'utf8')) } catch { /* ignore */ }
        if (!rep) return { ok: false, error: `比对未产出报告（exit ${r.code}）`, summary: (r.stderr || r.stdout).slice(-1500) }
        const ds = rep.bounds?.deltaSize ?? []
        const os_ = rep.outerSurface ?? rep.surface ?? {}
        const fwd = os_.forward ?? {}
        const bwd = os_.backward ?? {}
        const cov = os_.coverage?.ratio ?? os_.coverage
        const lines = [
          `尺寸差(X,Y,Z): ${ds.map((v) => Number(v).toFixed(3)).join(', ')}`,
          `面数: mine=${rep.faces?.mine} ref=${rep.faces?.ref}`,
        ]
        if (fwd.mean !== undefined) lines.push(`forward  mean=${fwd.mean} p50=${fwd.p50} p95=${fwd.p95} max=${fwd.max}`)
        if (bwd.mean !== undefined) lines.push(`backward mean=${bwd.mean} p50=${bwd.p50} p95=${bwd.p95} max=${bwd.max}`)
        if (cov !== undefined) lines.push(`coverage: ${typeof cov === 'number' ? (cov * 100).toFixed(2) + '%' : cov}`)
        const failures = []
        if (args.maxMeanMm !== undefined) {
          for (const [side, m] of [['forward', fwd], ['backward', bwd]]) {
            if (!Number.isFinite(m.mean) || m.mean > Number(args.maxMeanMm)) failures.push(`${side}.mean=${m.mean} > ${args.maxMeanMm}`)
          }
        }
        if (args.maxP95Mm !== undefined) {
          for (const [side, m] of [['forward', fwd], ['backward', bwd]]) {
            if (!Number.isFinite(m.p95) || m.p95 > Number(args.maxP95Mm)) failures.push(`${side}.p95=${m.p95} > ${args.maxP95Mm}`)
          }
        }
        if (args.minCoverage !== undefined && (!Number.isFinite(cov) || cov < Number(args.minCoverage))) {
          failures.push(`coverage=${cov} < ${args.minCoverage}`)
        }
        if (args.maxBoundsDeltaMm !== undefined && ds.some((v) => !Number.isFinite(v) || Math.abs(v) > Number(args.maxBoundsDeltaMm))) {
          failures.push(`bounds.deltaSize=[${ds.join(', ')}] 超过 ${args.maxBoundsDeltaMm} mm`)
        }
        if (r.code !== 0) failures.push(`比对进程 exit ${r.code}`)
        const hasAcceptance = ['maxMeanMm', 'maxP95Mm', 'minCoverage', 'maxBoundsDeltaMm'].some((k) => args[k] !== undefined)
        if (hasAcceptance) lines.push(failures.length ? `验收失败 ${failures.length} 项` : '验收通过')
        return {
          ok: failures.length === 0,
          summary: lines.join('\n'),
          report: outJson,
          checks: { pass: hasAcceptance && failures.length === 0 ? 'all' : 'n/a', fail: failures.length },
          ...(failures.length ? { error: failures.join('；') } : {}),
          metrics: { boundsDelta: ds, forward: fwd, backward: bwd, coverage: cov },
        }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_env',
      description: '检查或安装 CAD 建模环境。action=check 返回 Python/OCP/numpy/pymupdf 逐项状态；action=install 在当前项目建独立 venv 并安装依赖（不污染系统 Python，可选用默认 PyPI 或国内清华镜像）；action=commands 只返回将执行的命令不执行。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', enum: ['check', 'install', 'commands'], description: 'check（默认）/ install / commands' },
          basePython: { type: 'string', description: 'action=install 时可选：用哪个 python 建 venv（默认自动探测：已配置解释器 → 项目 .cadkit/venv → DSH 自带 Python 3.12 → PATH）' },
          targetDir: { type: 'string', description: '把独立环境建在哪个目录（默认当前目录）。建议传你的项目目录绝对路径。' },
          mirror: { type: 'string', enum: ['auto', 'default', 'cn'], description: 'action=commands/install 时可选：auto（默认，检测到 Clash/系统代理走默认 PyPI，否则国内清华镜像）/ default / cn' },
        },
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const action = args.action || 'check'
        const cwd = args.targetDir || pickDefaultProject()
        const python = resolvePython(config, cwd)
        if (action === 'commands') {
          const c = buildInstallCommand(cwd, python, args.mirror || 'auto')
          return { ok: true, summary: `将在 ${c.venv} 建独立环境（下载源：${c.mirror.label}，${c.estimate.label}）：\n${c.steps.join('\n')}`, python: python || '' }
        }
        if (action === 'install') {
          const r = await installEnvironment({ cwd, basePython: args.basePython || python, pluginDir: HERE, mirror: args.mirror || 'auto' })
          const head = r.ok
            ? `安装完成，解释器：${r.python}${r.pathWritten ? '（已写入 python.path）' : ''}`
            : `安装未完成：${r.reason || '未知原因'}`
          const log = (r.steps || []).map((s) => {
            const tag = s.code === 0 ? '✓' : `✗(${s.code})`
            const tail = s.code === 0 ? '' : `\n${(s.output || '').split('\n').slice(-6).join('\n')}`
            return `${tag} ${s.label}\n    ${s.command}${tail}`
          }).join('\n')
          const mirrorLine = r.mirror ? `下载源：${r.mirror.label}\n` : ''
          return { ok: Boolean(r.ok), summary: `${head}\n${mirrorLine}${log}`, python: r.python || '', ...(r.ok ? {} : { error: r.reason || '安装失败', hint: r.helpUrl || '' }) }
        }
        const e = await checkEnvironment(python, { cwd })
        const mark = (x) => (x.ok || x.found ? '✓' : '✗')
        const lines = [
          `${mark(e.python)} Python  ${e.python.version || '未找到'}  ${e.python.path || ''}`,
          `${mark(e.ocp)} OCP     ${e.ocp.ok ? e.ocp.version : (e.ocp.reason || '未安装')}`,
          `${mark(e.numpy)} numpy   ${e.numpy.ok ? e.numpy.version : '未安装（仅渲染需要）'}`,
          `${mark(e.pymupdf)} pymupdf ${e.pymupdf.ok ? '已安装' : '未安装（仅 PDF 抽取需要）'}`,
          e.ready ? '结论：可以直接建模' : '结论：缺 OCP，点一键安装或调用 cad_env action=install',
        ]
        return { ok: true, summary: lines.join('\n'), env: e }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_evolve',
      description: '建模能力进化日志（插件自身的能力成长，不是开发者改动日志）。action=add 记一条带量化度量的进化（domain 只能是 modeling/verification，插件代码修补会被拒收）；action=list 查看；action=summary 看 KPI。字段：kind(baseline/breakthrough/correction/guard/regression)、lane(read/structure/primitive/dimension/boolean/verify)、drawingKind(dimensioned/outline/outline+render/spec-table/none)、delta 数组（度量前后对比）。【记录语言】action=add 写入的所有给人读的自然语言字段（title、traits、symptom、rootCause、fix、lesson、tags 等）必须使用你和用户当前对话所用的语言：用户用日语就写日语，用英语就写英语，用中文就写中文（其他语言同理）。不要按插件界面语言或本说明的语言来写；枚举值、工具名、指标 key 等机器标识保持原样。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', enum: ['add', 'list', 'summary'], description: 'add / list / summary' },
          domain: { type: 'string', enum: ['modeling', 'verification'], description: 'add：领域（engineering 会被拒收）' },
          kind: { type: 'string', enum: ['baseline', 'breakthrough', 'correction', 'guard', 'regression'], description: 'add：事件类型' },
          lane: { type: 'string', enum: ['read', 'structure', 'primitive', 'dimension', 'boolean', 'verify'], description: 'add：能力域' },
          title: { type: 'string', description: 'add：动词开头，说能力发生了什么变化' },
          partName: { type: 'string', description: 'add：零件名' },
          partType: { type: 'string', enum: ['relay', 'contactor', 'display', 'sensor', 'terminal', 'busbar', 'connector', 'housing', 'module', 'other'], description: 'add：零件类型' },
          traits: { type: 'array', items: { type: 'string' }, description: 'add：特征标签（如 外壳、内部层级、方形底座）' },
          drawingKind: { type: 'string', enum: ['dimensioned', 'outline', 'outline+render', 'spec-table', 'none'], description: 'add：图纸种类（决定性字段）' },
          epoch: { type: 'string', description: 'add：攻坚批次标识（同批次会分组显示）' },
          symptom: { type: 'string', description: 'add：现象' },
          rootCause: { type: 'string', description: 'add：根因' },
          fix: { type: 'string', description: 'add：改成了什么' },
          delta: {
            type: 'array',
            description: 'add：量化对照（至少一项才算"有度量"）',
            items: {
              type: 'object',
              properties: {
                metric: { type: 'string' },
                before: { type: 'number' },
                after: { type: 'number' },
                unit: { type: 'string' },
                direction: { type: 'string', enum: ['higher-better', 'lower-better'] },
              },
              required: ['metric', 'after'],
              additionalProperties: false,
            },
          },
          evidence: { type: 'string', enum: ['A', 'B', 'C', 'D'], description: 'add：证据等级（A 有参考模型量化）' },
          lesson: { type: 'string', description: 'add：一句话结论' },
          tags: { type: 'array', items: { type: 'string' }, description: 'add：标签' },
          targetDir: { type: 'string', description: '项目目录（默认当前目录）' },
        },
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const action = args.action || 'summary'
        const dir = args.targetDir || pickDefaultProject()
        if (action === 'add') {
          if (!args.title) return { ok: false, error: 'add 需要 title' }
          const r = appendLog({
            domain: args.domain || 'modeling',
            kind: args.kind, lane: args.lane, title: args.title,
            part: { name: args.partName, type: args.partType, traits: args.traits },
            drawingKind: args.drawingKind, epoch: args.epoch,
            problem: { symptom: args.symptom, rootCause: args.rootCause },
            change: { type: 'workflow', to: args.fix },
            delta: args.delta, evidence: args.evidence, lesson: args.lesson, tags: args.tags,
          }, dir)
          if (!r.ok) return { ok: false, error: r.reason, hint: r.file || '' }
          return {
            ok: true,
            summary: `已记录（第 ${r.total} 条）：${r.entry.title}\n` +
              `领域 ${r.entry.domain} · ${r.entry.kind} · ${r.entry.lane}` +
              (r.entry.delta.length ? `\n度量：${r.entry.delta.map((d) => `${d.metric} ${d.before ?? '—'}→${d.after}${d.unit}`).join('，')}` : '\n（无量化度量，不会进趋势曲线）'),
            entry: r.entry,
          }
        }
        if (action === 'list') {
          const r = listLog(dir)
          return { ok: true, summary: renderLogMarkdown(r.entries), entries: r.entries }
        }
        const k = evoKpi(dir)
        return {
          ok: true,
          summary: [
            `日志 ${k.logTotal} 条（建模 ${k.modelingTotal} / 验证类 ${k.engineeringTotal} 已隔离）`,
            `攻坚批次 ${k.epochs} 个`,
            k.bestP50 !== null ? `外形图精度最好 p50 ${k.bestP50} mm` : '外形图精度：暂无结构化度量',
            k.bestCoverage !== null ? `参考覆盖率最好 ${k.bestCoverage}%` : '参考覆盖率：暂无',
            `能力库 ${k.policies.active}/${k.policies.total} 条启用，其中 ${k.policies.auto} 条已自动化`,
            `文件：${k.file}`,
          ].join('\n'),
          kpi: k,
        }
      },
    }))

    disposers.push(ctx.tools.register({
      name: 'cad_policy',
      description: '建模能力库：工程师纠正后沉淀的「类型策略」，可检索、可执行、可验证。action=search 按当前零件场景检索（开工前先查，drawingKind 不匹配会被硬扣分）；action=add 新增（缺 action.steps 或 verify 会被拒收——散文不是策略）；action=list 列出；action=promote 把一条日志晋升为草稿策略；action=applied 记命中回执。【记录语言】action=add 或 promote 时新写入的所有给人读的自然语言字段（title、when、signal、steps、forbidden、verifyPass、exemplars 等）必须使用你和用户当前对话所用的语言：用户用日语就写日语，用英语就写英语，用中文就写中文（其他语言同理）。不要按插件界面语言或本说明的语言来写；枚举值、工具名、指标 key 等机器标识保持原样。',
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', enum: ['search', 'add', 'list', 'promote', 'applied'], description: 'search / add / list / promote / applied' },
          // search
          partType: { type: 'string', description: 'search：零件类型' },
          drawingKind: { type: 'string', description: 'search：图纸种类（决定性）' },
          traits: { type: 'array', items: { type: 'string' }, description: 'search：特征' },
          stage: { type: 'string', description: 'search：当前阶段 pre_model/mid_model/post_validate/on_error' },
          symptom: { type: 'string', description: 'search：当前现象' },
          limit: { type: 'number', description: 'search：返回条数，默认 5' },
          // add
          title: { type: 'string', description: 'add：策略标题' },
          lane: { type: 'string', enum: ['read', 'structure', 'primitive', 'dimension', 'boolean', 'verify'], description: 'add：能力域' },
          applyAt: { type: 'string', enum: ['pre_model', 'mid_model', 'post_validate', 'on_error'], description: 'add：调用时机' },
          enforcement: { type: 'string', enum: ['must', 'should', 'note'], description: 'add：强制力度' },
          when: { type: 'array', items: { type: 'string' }, description: 'add：触发条件（机器可判定的）' },
          signal: { type: 'string', description: 'add：现象信号' },
          steps: { type: 'array', items: { type: 'string' }, description: 'add：明确动作步骤（必填）' },
          forbidden: { type: 'array', items: { type: 'string' }, description: 'add：明确禁止的做法' },
          verifyTool: { type: 'string', description: 'add：用什么工具验证' },
          verifyPass: { type: 'string', description: 'add：达成什么数值算成功（必填）' },
          partTypes: { type: 'array', items: { type: 'string' }, description: 'add：适用零件类型' },
          drawingKinds: { type: 'array', items: { type: 'string' }, description: 'add：适用图纸种类' },
          exemplars: { type: 'array', items: { type: 'string' }, description: 'add：样例零件' },
          confidence: { type: 'string', enum: ['A', 'B', 'C', 'D'], description: 'add：可信度' },
          origin: { type: 'string', description: 'add：来源 engineer-correction / agent-self-discovery / reference-diff' },
          fromLog: { type: 'array', items: { type: 'string' }, description: 'add：来源日志 id' },
          // promote / applied
          logId: { type: 'string', description: 'promote：要晋升的日志 id' },
          policyId: { type: 'string', description: 'applied：策略 id' },
          success: { type: 'boolean', description: 'applied：这次是否成功' },
          targetDir: { type: 'string', description: '项目目录（默认当前目录）' },
        },
        additionalProperties: false,
      },
      output: { schema: outSchema, render: textRender },
      execute: async (args) => {
        const action = args.action || 'search'
        const dir = args.targetDir || pickDefaultProject()
        if (action === 'add') {
          const r = upsertPolicy({
            title: args.title, lane: args.lane, applyAt: args.applyAt, enforcement: args.enforcement,
            status: 'draft',
            trigger: { when: args.when, signal: args.signal },
            action: { type: 'workflow_step', steps: args.steps, forbidden: args.forbidden },
            verify: { tool: args.verifyTool, pass: args.verifyPass },
            scope: { partTypes: args.partTypes, drawingKinds: args.drawingKinds, traits: args.traits, exemplars: args.exemplars },
            confidence: args.confidence, origin: args.origin,
            provenance: { fromLog: args.fromLog },
          }, dir)
          if (!r.ok) return { ok: false, error: r.reason, hint: '策略必须给出 steps（明确动作）和 verify.pass（明确验收数值）' }
          return { ok: true, summary: `已新增草稿策略 ${r.policy.id}：${r.policy.title}\n（draft 状态不会在开工前强制注入，确认后请升级为 active）`, policy: r.policy }
        }
        if (action === 'promote') {
          if (!args.logId) return { ok: false, error: 'promote 需要 logId' }
          const r = promote(args.logId, dir, { verify: args.verifyPass ? { tool: args.verifyTool || '', pass: args.verifyPass } : undefined, steps: args.steps })
          if (!r.ok) return { ok: false, error: r.reason }
          return { ok: true, summary: `已把日志 ${args.logId} 晋升为草稿策略 ${r.policy.id}\n请补齐 verify.pass 后升级为 active`, policy: r.policy }
        }
        if (action === 'applied') {
          if (!args.policyId) return { ok: false, error: 'applied 需要 policyId' }
          const r = recordApply(args.policyId, args.success !== false, dir)
          if (!r.ok) return { ok: false, error: r.reason }
          return { ok: true, summary: `已记命中：${r.policy.id} 累计 ${r.policy.stats.applied} 次（成功 ${r.policy.stats.succeeded}）`, policy: r.policy }
        }
        if (action === 'list') {
          const l = listPolicies(dir)
          if (!l.policies.length) return { ok: true, summary: '能力库还是空的。用 cad_policy action=add 新增，或从日志 promote。', policies: [] }
          const lines = [`共 ${l.total} 条：`]
          for (const p of l.policies) {
            lines.push('', `### [${p.status}] ${p.title}`)
            lines.push(`- ${p.lane} · ${p.applyAt} · ${p.enforcement} · 可信度 ${p.confidence} · ${p.origin}`)
            if ((p.action.steps || []).length) lines.push(`- 做法：${p.action.steps.join(' → ')}`)
            lines.push(`- 怎么算做对了：${plainTool(p.verify.tool)} → ${plainText(p.verify.pass)}`)
            if (p.checkId) lines.push(`- 已自动化：${p.checkId}`)
          }
          return { ok: true, summary: lines.join('\n'), policies: l.policies }
        }
        const r = searchPolicies({
          partType: args.partType, drawingKind: args.drawingKind, traits: args.traits,
          stage: args.stage, symptom: args.symptom,
        }, dir, Math.max(1, Math.min(20, Number(args.limit) || 5)))
        return {
          ok: true,
          summary: renderPolicyMarkdown(r.picked, r.total) + (r.cold ? '\n（没有命中：可按 lane 内置启发式起步，收尾后再补一条策略）' : ''),
          picked: r.picked,
        }
      },
    }))

    // ---- 给插件页面用的 HTTP 通道 ----
    // 必须用 ctx.inject 等 webServer 就绪：冷启动时 ctx.get('webServer') 会返回 undefined，
    // 那样整个路由块会被跳过，页面所有请求都 404（这个坑实际踩过）。
    // 没有 ctx.inject 的宿主（老版本 DSH、以及测试脚本的假 ctx）直接跳过路由，
    // 否则整个插件挂载会抛 TypeError。
    if (typeof ctx.inject === 'function') ctx.inject(['webServer'], (routed) => {
    const webServer = routed.webServer
    if (!webServer || typeof webServer.register !== 'function') return () => {}
      const json = (obj, code = 200) => new Response(JSON.stringify(obj), {
        status: code,
        headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
      })
      // WebResource 路由只接受 GET/HEAD；提交 JSON 的接口必须注册原始 handler，
      // 否则宿主会在进入插件前直接返回 405（曾被误判为坚果云拒绝连接）。
      const reg = (path, resource, withBody = false) => {
        try {
          if (!withBody) {
            disposers.push(webServer.register({ kind: 'exact', path, resource }))
            return
          }
          disposers.push(webServer.register({ kind: 'exact', path, handler: async (req, res) => {
            try {
              const response = await resource(req)
              res.statusCode = response.status
              response.headers.forEach((value, key) => res.setHeader(key, value))
              if (req.method === 'HEAD') { res.end(); return }
              res.end(Buffer.from(await response.arrayBuffer()))
            } catch (error) {
              if (!res.headersSent) {
                res.statusCode = 500
                res.setHeader('content-type', 'application/json; charset=utf-8')
                res.end(JSON.stringify({ ok: false, reason: String(error?.message || error) }))
              } else res.end()
            }
          } }))
        } catch { /* 重复注册或不可用，忽略 */ }
      }

      let installJob = { id: null, state: 'idle', startedAt: null, finishedAt: null, result: null, error: null, mirror: null, estimate: null, progress: null }

      // 轮询时按阶段已用时间对进度做一点平滑插值（长阶段主要是 OCP 下载），不改真实状态。
      function presentJob(job) {
        if (!job || job.state !== 'running' || !job.progress) return job
        const p = job.progress
        const now = Date.now()
        const from = Number(p.percent) || 0
        const to = Number.isFinite(Number(p.targetPercent)) ? Number(p.targetPercent) : from
        const stageStart = Date.parse(p.stageStartedAt || '')
        const stageMs = Number(p.stageExpectedMs) || 0
        let percent = from
        if (stageMs > 0 && Number.isFinite(stageStart)) {
          const frac = Math.max(0, Math.min(0.95, (now - stageStart) / stageMs))
          percent = from + (to - from) * frac
        }
        percent = Math.max(0, Math.min(99, Math.round(percent)))
        const started = Date.parse(job.startedAt || '')
        const elapsedSeconds = Number.isFinite(started) ? Math.max(0, Math.round((now - started) / 1000)) : 0
        const expected = job.estimate && Number(job.estimate.expectedSeconds)
        const etaSeconds = expected ? Math.max(5, Math.round(expected * (1 - percent / 100))) : null
        return { ...job, elapsedSeconds, etaSeconds, progress: { ...p, percent } }
      }

      // pickDefaultProject 已提到模块作用域（见文件顶部），这里直接复用。
      const dirOf = (req) => {
        try {
          // 原始 handler 收到的是相对 req.url 时，也必须能读到页面「项目目录」传入的 dir。
          const q = new URL(req.url, 'http://localhost').searchParams.get('dir')
          if (q && q.trim()) return q.trim()
        } catch { /* ignore */ }
        return pickDefaultProject()
      }
      reg('/dsh-cad/api/env', async (req) => {
        try {
          const cwd = dirOf(req)
          const lang = new URL(req.url, 'http://localhost').searchParams.get('lang') === 'en' ? 'en' : 'zh'
          const e = await checkEnvironment(resolvePython(config, cwd), { cwd, lang })
          return json({ ...e, network: detectNetwork() })
        }
        catch (e) { return json({ error: String(e && e.message || e) }, 500) }
      })

      reg('/dsh-cad/api/commands', async (req) => {
        try {
          const cwd = dirOf(req)
          const search = new URL(req.url, 'http://localhost').searchParams
          const mode = search.get('mirror') || 'auto'
          const lang = search.get('lang') === 'en' ? 'en' : 'zh'
          return json(buildInstallCommand(cwd, resolvePython(config, cwd), mode, lang))
        }
        catch (e) { return json({ error: String(e && e.message || e) }, 500) }
      })

      let installTarget = process.cwd()
      reg('/dsh-cad/api/install/start', async (req) => {
        installTarget = dirOf(req)
        if (installJob.state === 'running') {
          return json({ ok: false, reason: '已有安装任务在运行', job: presentJob(installJob) })
        }
        const body = await readBody(req)
        const lang = body && body.lang === 'en' ? 'en' : 'zh'
        const network = detectNetwork()
        const mirror = resolveMirror(body && body.mirror, network)
        const estimate = estimateInstall(mirror.chosen, network)
        const startedAt = new Date().toISOString()
        installJob = {
          id: `job-${Date.now()}`, state: 'running', startedAt, finishedAt: null, result: null, error: null,
          mirror, estimate,
          progress: {
            step: 1, totalSteps: 7, stage: 'prepare', label: lang === 'en' ? 'Preparing installation' : '准备安装', percent: 0, targetPercent: 1,
            detail: '', stageStartedAt: startedAt, stageExpectedMs: 1000,
          },
        }
        const jobId = installJob.id
        ;(async () => {
          try {
            // 复用刚解析到的解释器当母 Python：不要求它在 PATH 里，也不要求系统另装。
            const r = await installEnvironment({
              cwd: installTarget, pluginDir: HERE, basePython: resolvePython(config, installTarget),
              mirror: mirror.chosen, network, lang,
              onProgress: (p) => {
                if (installJob.id !== jobId) return
                installJob = { ...installJob, progress: { ...(installJob.progress || {}), ...p } }
              },
            })
            if (installJob.id === jobId) {
              const progress = r.ok
                ? { ...(installJob.progress || {}), percent: 100, targetPercent: 100, label: lang === 'en' ? 'Installation complete' : '安装完成', detail: '' }
                : { ...(installJob.progress || {}), detail: (lang === 'en' ? `Failed: ${r.reason || 'Unknown reason'}` : `失败：${r.reason || '未知原因'}`).slice(0, 180) }
              installJob = { ...installJob, state: r.ok ? 'done' : 'failed', finishedAt: new Date().toISOString(), result: r, progress }
            }
          } catch (e) {
            if (installJob.id === jobId) {
              installJob = {
                ...installJob, state: 'failed', finishedAt: new Date().toISOString(), error: String(e && e.message || e),
                progress: { ...(installJob.progress || {}), detail: (lang === 'en' ? `Error: ${String(e && e.message || e)}` : `异常：${String(e && e.message || e)}`).slice(0, 180) },
              }
            }
          }
        })()
        return json({ ok: true, job: presentJob(installJob) })
      }, true)

      reg('/dsh-cad/api/install/status', async () => json(presentJob(installJob)))

      // ---- 云同步（WebDAV）----
      const readBody = async (req) => {
        try {
          const chunks = []
          for await (const c of req) chunks.push(c)
          const text = Buffer.concat(chunks).toString('utf8')
          return text ? JSON.parse(text) : {}
        } catch { return {} }
      }

      reg('/dsh-cad/api/sync', async (req) => {
        try { return json(syncStatus(dirOf(req))) }
        catch (e) { return json({ error: String(e && e.message || e) }, 500) }
      })

      reg('/dsh-cad/api/sync/config', async (req) => {
        try {
          const body = await readBody(req)
          const dir = dirOf(req)
          const r = saveConfig(dir, body)
          return json({ ok: r.ok, config: r.config, file: r.file, status: syncStatus(dir) })
        } catch (e) { return json({ ok: false, reason: String(e && e.message || e) }, 500) }
      }, true)

      reg('/dsh-cad/api/sync/test', async (req) => {
        try {
          const body = await readBody(req)
          const r = await testConnection(dirOf(req), body)
          return json(r)
        } catch (e) { return json({ ok: false, reason: String(e && e.message || e) }, 500) }
      }, true)

      reg('/dsh-cad/api/sync/upload', async (req) => {
        try {
          const body = await readBody(req)
          const dir = dirOf(req)
          const r = await upload(dir, body)
          return json({ ...r, status: syncStatus(dir) })
        } catch (e) { return json({ ok: false, reason: String(e && e.message || e) }, 500) }
      }, true)

      reg('/dsh-cad/api/sync/download', async (req) => {
        try {
          const body = await readBody(req)
          const dir = dirOf(req)
          const r = await download(dir, body)
          return json({ ...r, status: syncStatus(dir) })
        } catch (e) { return json({ ok: false, reason: String(e && e.message || e) }, 500) }
      }, true)

      // 诊断端点：看「图匠」preset 是否 broken、各行是否 active
      reg('/dsh-cad/api/presets', async () => {
        try {
          const svc = (() => { try { return ctx.get('agentPresets') } catch { return undefined } })()
          if (!svc || typeof svc.compositionInventory !== 'function') {
            return json({ ok: false, reason: 'agentPresets 服务不可用（该 profile 未启用 agent preset）' })
          }
          const inv = await svc.compositionInventory()
          const mine = inv.find((x) => x.id === 'figurewright')
          return json({
            ok: true,
            total: inv.length,
            all: inv.map((x) => ({ id: x.id, broken: x.broken || null, rows: x.rows.length })),
            figurewright: mine || null,
          })
        } catch (e) {
          return json({ ok: false, reason: String(e && e.message || e) }, 500)
        }
      })

      reg('/dsh-cad/api/evolution', async (req) => {
        try {
          const url = new URL(req.url)
          const q = url.searchParams.get('q') || ''
          const dir = dirOf(req)
          const snap = evoSnapshot(dir)
          if (q) return json({ ...snap, query: q, matched: searchPoliciesByText(q, dir, 20).picked })
          return json(snap)
        } catch (e) { return json({ error: String(e && e.message || e) }, 500) }
      })
    })

    return () => { for (const d of disposers) { try { d() } catch { /* ignore */ } } }
  })
}

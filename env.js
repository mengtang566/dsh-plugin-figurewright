/**
 * 环境检查与一键安装。
 *
 * 检查：Python 本体、OCP（唯一硬依赖）、numpy（渲染）、pymupdf（PDF 抽取）。
 * 安装：在目标目录建 venv 并 pip install，全程把命令原样返回给调用方展示。
 *
 * 沙箱注意：不能用管道读子进程输出（会被拒绝），统一写临时文件再读回。
 */
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, readFileSync, unlinkSync, mkdirSync, writeFileSync, readdirSync, statSync } from 'node:fs'
import { join, dirname, resolve } from 'node:path'
import os from 'node:os'
import { DATA_ROOT, ensureDir, statePath } from './data-root.js'

const OCP_PIN = 'cadquery-ocp==7.9.3.1.1'
const OPTIONAL_PKGS = ['numpy', 'pymupdf']
const normLang = (lang) => (lang === 'en' ? 'en' : 'zh')
const tr = (lang, zh, en) => (lang === 'en' ? en : zh)

/** 可选的下载源。默认源走 pypi.org，国内源使用清华 TUNA。 */
export const PYPI_MIRRORS = {
  default: { label: '默认 PyPI', labelEn: 'Default PyPI', indexUrl: 'https://pypi.org/simple', host: 'pypi.org' },
  cn: { label: '国内镜像（清华 TUNA）', labelEn: 'China mirror (Tsinghua TUNA)', indexUrl: 'https://pypi.tuna.tsinghua.edu.cn/simple', host: 'pypi.tuna.tsinghua.edu.cn' },
}

/** 检测 Clash / 系统代理 / 代理环境变量，决定自动模式下推荐哪个下载源。 */
export function detectNetwork() {
  const env = process.env
  let reason = null
  let detail = ''
  let detailEn = ''
  for (const key of ['HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy']) {
    if (typeof env[key] === 'string' && env[key].trim()) {
      reason = 'env-proxy'
      detail = 'HTTP(S) 代理环境变量'
      detailEn = 'HTTP(S) proxy settings'
      break
    }
  }
  if (!reason && process.platform === 'win32') {
    try {
      // pip 在 Windows 上也会用 WinINet 系统代理；ProxyEnable=0 时不算启用（Clash TUN 模式会继续检测进程）。
      const r = spawnSync('reg.exe', ['query', 'HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings'], { encoding: 'utf8', windowsHide: true, timeout: 3000 })
      const out = r.stdout || ''
      const enabled = /ProxyEnable\s+REG_DWORD\s+0x([0-9a-f]+)/i.exec(out)
      if (enabled && parseInt(enabled[1], 16) !== 0) {
        reason = 'system-proxy'
        detail = 'Windows 系统代理已开启'
        detailEn = 'Windows system proxy'
      }
    } catch { /* ignore */ }
  }
  if (!reason) {
    try {
      // 有些 Clash 版本用 TUN 或未开系统代理，此时进程仍在，也按「有 Clash」处理。
      const r = process.platform === 'win32'
        ? spawnSync('tasklist.exe', ['/FO', 'CSV', '/NH'], { encoding: 'utf8', windowsHide: true, timeout: 3000 })
        : spawnSync('ps', ['-A', '-o', 'comm='], { encoding: 'utf8', timeout: 3000 })
      const line = (r.stdout || '').split(/\r?\n/).find(x => /clash|mihomo|verge/i.test(x))
      if (line) {
        reason = 'clash-process'
        const name = process.platform === 'win32' ? line.split(',')[0].replace(/"/g, '').trim() : line.trim()
        detail = `Clash/mihomo 进程运行中（${name.slice(0, 60)}）`
        detailEn = `Clash/mihomo process (${name.slice(0, 60)})`
      }
    } catch { /* ignore */ }
  }
  const proxyDetected = Boolean(reason)
  const recommended = proxyDetected ? 'default' : 'cn'
  return {
    proxyDetected,
    reason: reason || null,
    detail: detail || '',
    detailEn: detailEn || '',
    recommended,
    recommendedLabel: PYPI_MIRRORS[recommended].label,
    recommendedLabelEn: PYPI_MIRRORS[recommended].labelEn,
    hint: proxyDetected
      ? `检测到 ${detail}：默认走 PyPI 即可`
      : '未检测到 Clash 或系统代理：建议用国内镜像，下载更快',
    hintEn: proxyDetected
      ? `Detected ${detailEn}: Default PyPI is recommended.`
      : 'No Clash or system proxy detected: the China mirror is recommended for faster downloads.',
  }
}

/** 将 auto/default/cn 解析为实际下载源。auto：有 Clash/代理走默认，否则走国内镜像。 */
export function resolveMirror(mode = 'auto', network = detectNetwork()) {
  const requested = mode === 'default' || mode === 'cn' ? mode : 'auto'
  const chosen = requested === 'auto'
    ? (network && network.recommended === 'default' ? 'default' : 'cn')
    : requested
  const source = PYPI_MIRRORS[chosen]
  return { mode: requested, chosen, label: source.label, labelEn: source.labelEn, indexUrl: source.indexUrl, host: source.host }
}

/** 粗略估时：给进度面板和确认框一个可读的范围，实际耗时取决于网速。 */
export function estimateInstall(chosen, network = {}) {
  if (chosen === 'cn') return { minSeconds: 60, maxSeconds: 180, expectedSeconds: 100, label: '约 1～3 分钟', labelEn: 'about 1–3 min' }
  if (network && network.proxyDetected) return { minSeconds: 120, maxSeconds: 300, expectedSeconds: 180, label: '约 2～5 分钟', labelEn: 'about 2–5 min' }
  return { minSeconds: 300, maxSeconds: 900, expectedSeconds: 480, label: '约 5～15 分钟', labelEn: 'about 5–15 min' }
}

/**
 * 读取 primary runtime 的 runtime.json，确认它属于当前平台/架构。
 * 返回 { compatible: false } 表示明确不兼容；null 表示不是有效的 runtime 清单。
 * 兼容旧版把版本号放在 components.python 的清单。
 */
function readRuntimeManifest(root) {
  try {
    const raw = JSON.parse(readFileSync(join(root, 'runtime.json'), 'utf8'))
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
    if ((typeof raw.platform === 'string' && raw.platform !== process.platform)
      || (typeof raw.arch === 'string' && raw.arch !== process.arch)) return { compatible: false }
    if (typeof raw.desktopVersion !== 'string' || !raw.desktopVersion) return null
    const versions = raw.components && typeof raw.components === 'object' ? raw.components : raw
    const python = typeof versions.python === 'string' && /^\d+\.\d+/.test(versions.python) ? versions.python : null
    return { compatible: true, python }
  } catch { return null }
}

/**
 * 识别 DSH 当前版本实际使用的受管 Python。不同 DSH 版本的安装目录、运行时目录名和
 * 附带 Python 版本都可能变化，所以不写死某个版本目录：
 *   1) 首选 Desktop/SDK 设置的官方指针 DSH_PRIMARY_RUNTIME；
 *   2) 再找运行 DSH 的可执行文件同级的 resources/runtime（兼容各版本的实际目录名）；
 *   3) 最后扫描 DSH_HOME/dsh-runtimes 下由工作区依赖工具登记或复制的 runtime。
 * 每个 runtime 都读 runtime.json 校验平台/架构，并按其声明的 Python 版本推导解释器路径。
 * 只返回真实存在且可用的候选，找不到返回 []。
 */
export function bundledPythonCandidates() {
  const found = []
  const seen = new Set()
  const seenRoots = new Set()
  const addPath = (candidate) => {
    const key = process.platform === 'win32' ? candidate.toLowerCase() : candidate
    if (seen.has(key)) return
    seen.add(key)
    try { if (statSync(candidate).isFile()) found.push(candidate) } catch { /* ignore */ }
  }
  const addRoot = (root, trusted = false) => {
    if (typeof root !== 'string' || !root.trim()) return
    let full
    try { full = resolve(root.trim()) } catch { return }
    const rootKey = process.platform === 'win32' ? full.toLowerCase() : full
    if (seenRoots.has(rootKey)) return
    seenRoots.add(rootKey)
    const manifest = readRuntimeManifest(full)
    if (manifest && manifest.compatible === false) return
    // 目录扫描只接受带有效清单的 runtime；DSH 自己给出的指针/安装位置可容忍旧版清单缺失。
    if (!manifest && !trusted) return
    const pyDir = join(full, 'dependencies', 'python')
    if (process.platform === 'win32') {
      addPath(join(pyDir, 'python.exe'))
      addPath(join(pyDir, 'Scripts', 'python.exe'))
    } else {
      addPath(join(pyDir, 'bin', 'python3'))
      addPath(join(pyDir, 'bin', 'python'))
      const mm = manifest && manifest.python ? manifest.python.split('.').slice(0, 2).join('.') : null
      if (mm) addPath(join(pyDir, 'bin', `python${mm}`))
    }
  }
  const scanRuntimeRoots = (dir) => {
    try {
      for (const name of readdirSync(dir).sort()) addRoot(join(dir, name))
    } catch { /* ignore */ }
  }

  // 1) 官方指针：当前进程启动时由 DSH 设置，优先级最高，不要求目录名叫 primary-runtime。
  addRoot(process.env.DSH_PRIMARY_RUNTIME, true)

  // 2) 与 DSH 可执行文件同级的 resources/runtime（不同版本可能换子目录名）。
  for (const exe of [process.execPath, process.env.DSH_NODE_EXECUTABLE]) {
    if (!exe) continue
    const runtimeDir = join(dirname(exe), 'resources', 'runtime')
    addRoot(join(runtimeDir, 'primary-runtime'), true)
    addRoot(runtimeDir, true)
    scanRuntimeRoots(runtimeDir)
  }

  // 3) DSH_HOME 下的 runtime 根目录：版本升级后名字可能不同，逐个按 runtime.json 识别。
  const home = process.env.DSH_HOME || join(os.homedir(), '.dsh')
  const runtimes = join(home, 'dsh-runtimes')
  addRoot(runtimes, false)
  scanRuntimeRoots(runtimes)
  return found
}

function tmpLog(tag) {
  return join(os.tmpdir(), `cad-env-${tag}-${Date.now()}-${Math.random().toString(36).slice(2)}.log`)
}

/** 跑一个命令，输出走临时文件；返回 { code, out }。 */
export function runCaptured(command, args, opts = {}) {
  const timeoutMs = opts.timeoutMs ?? 120000
  const log = tmpLog('run')
  return new Promise((resolveP) => {
    let child
    const done = (code) => {
      let out = ''
      try { out = readFileSync(log, 'utf8') } catch { /* ignore */ }
      try { unlinkSync(log) } catch { /* ignore */ }
      resolveP({ code, out })
    }
    try {
      child = spawn(command, args, {
        cwd: opts.cwd,
        env: { ...process.env, ...(opts.env || {}), PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1', PYTHONUNBUFFERED: '1' },
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (e) {
      resolveP({ code: -1, out: `spawn 失败: ${e.message}` })
      return
    }
    let buf = ''
    const feed = (d) => {
      buf += d
      try { opts.onData?.(d.toString()) } catch { /* 进度回调不能影响安装 */ }
    }
    child.stdout?.on('data', feed)
    child.stderr?.on('data', feed)
    const timer = setTimeout(() => {
      try { child.kill() } catch { /* ignore */ }
      buf += `\n[超时 ${timeoutMs} ms，已终止]`
    }, timeoutMs)
    child.on('error', (e) => { clearTimeout(timer); buf += `\n启动错误: ${e.message}`; done(-1) })
    child.on('close', (code) => {
      clearTimeout(timer)
      try { writeFileSync(log, buf, 'utf8') } catch { /* ignore */ }
      done(code ?? -1)
    })
  })
}

/** 只跑一个 import 探测，返回版本号或 null。 */
async function probeModule(python, moduleName, versionExpr) {
  if (!python) return { ok: false, reason: '缺少 Python' }
  const code = `import ${moduleName} as _m\nprint(${versionExpr})`
  const r = await runCaptured(python, ['-c', code], { timeoutMs: 60000 })
  if (r.code !== 0) {
    const tail = (r.out || '').trim().split('\n').slice(-2).join(' ')
    return { ok: false, reason: tail.slice(0, 300) || '导入失败' }
  }
  return { ok: true, version: (r.out || '').trim().split('\n').pop()?.trim() ?? '' }
}

/**
 * 全面检查环境。
 * @param {string|null} python 已解析到的解释器路径（可为 null）
 * @param {object} opts { cwd, pythonHint }
 */
export async function checkEnvironment(python, opts = {}) {
  const cwd = opts.cwd || process.cwd()
  const lang = normLang(opts.lang)
  const result = {
    python: { found: false, path: python || null, version: null, reason: null },
    ocp: { ok: false, version: null, reason: null },
    numpy: { ok: false, version: null, reason: null },
    pymupdf: { ok: false, version: null, reason: null },
    ready: false,
    checkedAt: new Date().toISOString(),
    targetVenv: join(cwd, '.cadkit', 'venv'),
  }

  if (!python) {
    // 退而求其次：看看系统 PATH 上有没有 python
    const sys = process.platform === 'win32' ? 'python' : 'python3'
    const r = await runCaptured(sys, ['--version'], { timeoutMs: 20000 })
    result.python.reason = tr(lang,
      '插件未找到可用的解释器；' + (r.code === 0
        ? `系统 PATH 上有 ${sys}（${(r.out || '').trim()}），可点「一键安装」为当前项目创建独立环境。`
        : '系统 PATH 上也没有可用的 python（Microsoft Store 的占位别名不算数）。'),
      'No usable Python interpreter was found; ' + (r.code === 0
        ? `${sys} is available on PATH (${(r.out || '').trim()}). Click "One-click install" to create an isolated environment for this project.`
        : 'no usable python is on PATH either (the Microsoft Store placeholder does not count).'))
    result.installCommand = buildInstallCommand(cwd, null, 'auto', lang)
    return result
  }

  result.python.found = true
  const v = await runCaptured(python, ['--version'], { timeoutMs: 30000 })
  result.python.version = (v.out || '').trim().split('\n').pop()?.trim() ?? null
  result.python.ok = v.code === 0

  const [ocp, np, pym] = await Promise.all([
    probeModule(python, 'OCP', 'getattr(_m, "__version__", "unknown")'),
    probeModule(python, 'numpy', '_m.__version__'),
    probeModule(python, 'fitz', 'getattr(_m, "__doc__", "") or "unknown"'),
  ])
  result.ocp = ocp
  result.numpy = np
  result.pymupdf = pym
  result.ready = Boolean(result.python.ok && ocp.ok)
  result.installCommand = buildInstallCommand(cwd, python, 'auto', lang)
  return result
}

/** 生成给人看的安装命令（也用于实际执行）。mirrorMode: auto / default / cn。 */
export function buildInstallCommand(cwd, python = null, mirrorMode = 'auto', langInput = 'zh') {
  const lang = normLang(langInput)
  const network = detectNetwork()
  const mirror = resolveMirror(mirrorMode, network)
  const estimate = estimateInstall(mirror.chosen, network)
  const isWin = process.platform === 'win32'
  const venv = join(cwd, '.cadkit', 'venv')
  const py = isWin ? join(venv, 'Scripts', 'python.exe') : join(venv, 'bin', 'python')
  const base = python || (isWin ? 'python' : 'python3')
  const pipFlags = `--index-url ${mirror.indexUrl} --progress-bar off --disable-pip-version-check --no-input`
  return {
    venv,
    python: py,
    mirror,
    estimate,
    steps: [
      tr(lang, `# 下载源：${mirror.label}（${mirror.indexUrl}），预计 ${estimate.label}`,
        `# Source: ${mirror.labelEn} (${mirror.indexUrl}); estimated ${estimate.labelEn}`),
      tr(lang, `# 1) 建独立环境（不影响系统 Python）`, '# 1) Create an isolated environment (system Python is untouched)'),
      `${base} -m venv "${venv}"`,
      tr(lang, `# 2) 装 OpenCascade 内核（含 vtk 等传递依赖，首次约 150 MB）`,
        '# 2) Install the OpenCascade core (pulls vtk and other dependencies; about 150 MB the first time)'),
      `"${py}" -m pip install ${pipFlags} --upgrade pip`,
      `"${py}" -m pip install ${pipFlags} ${OCP_PIN}`,
      tr(lang, `# 3) 可选：渲染与 PDF 抽取（约 80 MB）`, '# 3) Optional: rendering and PDF extraction (about 80 MB)'),
      `"${py}" -m pip install ${pipFlags} ${OPTIONAL_PKGS.join(' ')}`,
    ],
  }
}

/**
 * 执行安装。分步跑，每步的输��都收集起来供 UI 展示。
 * @returns {Promise<{ok, steps:[{label, command, code, output}], python, installLog}>}
 */
export async function installEnvironment(opts = {}) {
  const cwd = opts.cwd || process.cwd()
  const lang = normLang(opts.lang)
  const steps = []
  const isWin = process.platform === 'win32'
  const venv = join(cwd, '.cadkit', 'venv')
  const venvPy = isWin ? join(venv, 'Scripts', 'python.exe') : join(venv, 'bin', 'python')
  const network = opts.network || detectNetwork()
  const mirror = resolveMirror(opts.mirror, network)
  const estimate = estimateInstall(mirror.chosen, network)

  // ---- 进度上报：固定 7 步（准备 → venv → pip → OCP → numpy → pymupdf → 收尾） ----
  const TOTAL_STEPS = 7
  let stepNo = 0
  let currentStage = 'prepare'
  let stageStartMs = Date.now()
  let lastDetail = ''
  const emit = (patch) => {
    if (typeof opts.onProgress !== 'function') return
    try { opts.onProgress({ step: stepNo, totalSteps: TOTAL_STEPS, stage: currentStage, ...patch }) } catch { /* ignore */ }
  }
  const begin = (stage, label, percent, targetPercent, expectedSeconds) => {
    stepNo += 1
    currentStage = stage
    stageStartMs = Date.now()
    lastDetail = ''
    emit({
      stage, label, percent, targetPercent, detail: '',
      stageStartedAt: new Date(stageStartMs).toISOString(),
      stageExpectedMs: Math.max(0, Math.round(expectedSeconds * 1000)),
    })
  }
  // 流式接收 pip 输出，只把最后一条完整行作为「当前动作」发给进度面板。
  const tap = () => {
    let pending = ''
    return (chunk) => {
      pending += chunk
      const pieces = pending.split(/\r\n|\n|\r/)
      pending = pieces.pop() || ''
      for (const raw of pieces) {
        const clean = raw.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, '').replace(/\s+/g, ' ').trim()
        if (!clean || clean === lastDetail) continue
        lastDetail = clean.slice(0, 180)
        emit({ detail: lastDetail })
      }
    }
  }
  const fixedSeconds = { prepare: 1, venv: 8, pip: 5, numpy: 8, pymupdf: 22, finish: 1 }
  const ocpSeconds = Math.max(20, estimate.expectedSeconds - Object.values(fixedSeconds).reduce((a, b) => a + b, 0))

  begin('prepare', tr(lang, '检查 Python', 'Check Python'), 0, 1, fixedSeconds.prepare)
  // 找 base python
  let base = opts.basePython || null
  if (!base) {
    for (const c of ['py', 'python3.12', 'python3', 'python']) {
      const r = await runCaptured(c, ['--version'], { timeoutMs: 20000 })
      if (r.code === 0) { base = c; break }
    }
  }
  // 最后再兜底找一次 DSH 自带 Python：调用方已经把解析到的解释器传进来，
  // 这里保证直接调用本函数（如脚本/测试）时也能找到。
  if (!base) base = bundledPythonCandidates()[0] || null
  if (!base) {
    return {
      ok: false,
      reason: tr(lang,
        '找不到可用来创建虚拟环境的 Python 3.12。插件已尝试 DSH 自带运行时和系统 PATH（py / python3 / python）；请先准备 Python 3.12.x，再回来点「一键安装」。',
        'Could not find a Python 3.12 interpreter to create the virtual environment. Tried the DSH bundled runtime and system PATH (py / python3 / python). Prepare Python 3.12.x, then click "One-click install" again.'),
      steps,
      helpUrl: 'https://www.python.org/downloads/',
      mirror, estimate,
    }
  }

  const run = async (label, command, args, timeoutMs = 600000, onData = null) => {
    steps.push({ label, command: [command, ...args].join(' ') })
    const r = await runCaptured(command, args, { cwd, timeoutMs, onData })
    const last = steps[steps.length - 1]
    last.code = r.code
    last.output = (r.out || '').slice(-4000)
    return r.code === 0
  }
  const pipArgs = (...pkgs) => [
    '-m', 'pip', 'install', '--index-url', mirror.indexUrl,
    '--progress-bar', 'off', '--disable-pip-version-check', '--no-input', ...pkgs,
  ]

  // 1) 建 venv（已存在就跳过）
  if (!existsSync(venvPy)) {
    begin('venv', tr(lang, '创建独立环境', 'Create isolated environment'), 1, 7, fixedSeconds.venv)
    const ok = await run(tr(lang, '创建独立环境', 'Create isolated environment'), base, ['-m', 'venv', venv], 600000, tap())
    if (!ok) {
      return {
        ok: false, reason: tr(lang, '创建 venv 失败，见下方输出。', 'Creating the venv failed; see the output below.'),
        steps, python: null, mirror, estimate,
      }
    }
  } else {
    begin('venv', tr(lang, '创建独立环境（已存在，跳过）', 'Create isolated environment (already exists, skipped)'), 7, 7, 0)
    steps.push({
      label: tr(lang, '创建独立环境', 'Create isolated environment'),
      command: tr(lang, '(已存在，跳过)', '(already exists, skipped)'),
      code: 0, output: venv,
    })
  }

  // 2) 装 OCP（大头：会拉 vtk、matplotlib、numpy）
  begin('pip', tr(lang, '升级 pip', 'Upgrade pip'), 7, 9, fixedSeconds.pip)
  await run(tr(lang, '升级 pip', 'Upgrade pip'), venvPy, pipArgs('--upgrade', 'pip'), 300000, tap())
  begin('ocp', tr(lang, '安装 OpenCascade 内核（cadquery-ocp + vtk）', 'Install OpenCascade core (cadquery-ocp + vtk)'), 9, 82, ocpSeconds)
  const ocpOk = await run(tr(lang, '安装 OpenCascade 内核', 'Install OpenCascade core'), venvPy, pipArgs(OCP_PIN), 1800000, tap())
  if (!ocpOk) {
    return {
      ok: false,
      reason: tr(lang,
        '安装 cadquery-ocp 失败。常见原因：网络不通、需要代理、镜像/网络太慢，或 Python 版本不兼容。可尝试切换下载源后重试。',
        'Installing cadquery-ocp failed. Common causes: no network access, a required proxy, a slow mirror/network, or an incompatible Python version. Try switching the download source and retrying.'),
      steps, python: venvPy, mirror, estimate,
    }
  }

  // 3) 可选包（失败不阻断）
  begin('numpy', tr(lang, '安装 numpy', 'Install numpy'), 82, 85, fixedSeconds.numpy)
  await run(tr(lang, '安装 numpy', 'Install numpy'), venvPy, pipArgs('numpy'), 600000, tap())
  begin('pymupdf', tr(lang, '安装 pymupdf（含 PDF 依赖）', 'Install pymupdf (with PDF dependencies)'), 85, 98, fixedSeconds.pymupdf)
  await run(tr(lang, '安装 pymupdf', 'Install pymupdf'), venvPy, pipArgs('pymupdf'), 600000, tap())

  // 4) 写 python.path，让插件下次直接用。
  //    必须落在数据根：插件包只放代码，写进去会在升级/重装时被覆盖，也弄脏源码目录。
  begin('finish', tr(lang, '写入环境配置', 'Write environment settings'), 98, 100, fixedSeconds.finish)
  let pathWritten = false
  const pathFile = statePath('python.path')
  try {
    ensureDir(DATA_ROOT)
    writeFileSync(pathFile, venvPy + '\n', 'utf8')
    pathWritten = true
  } catch { /* ignore */ }

  return { ok: true, steps, python: venvPy, pathWritten, pathFile, venv, mirror, estimate }
}

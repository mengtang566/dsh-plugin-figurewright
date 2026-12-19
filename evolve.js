/**
 * 图匠 · 能力存储（v2）
 *
 * 两层结构：
 *   层一 log[]      —— 建模能力进化日志（append-only）。只收「建模产出质量的改变」，
 *                      插件自身的代码修补走 CHANGELOG，不进这里（domain 白名单强制）。
 *   层二 policies[] —— 能力库。工程师纠正后沉淀的「类型策略」，可检索、可执行、可验证。
 *
 * 两层之间的三条桥：
 *   promote   日志 → 策略（需人确认，默认 draft）
 *   apply     策略 → 统计（命中回执，不改日志避免刷屏）
 *   supersede 策略 → 策略（新证据冲突时旧条目标 superseded，永久保留可考古）
 *
 * 存储布局（换文件名而非原地升级，防止旧版本插件写回时抹掉新结构）：
 *   <项目>/.cadkit/evolution.v2.json      权威容器 {schema, version, log[], policies[]}
 *   <项目>/.cadkit/evolution.json         v1 冻结归档（迁移后 entries 清空且标 frozen）
 *   <项目>/.cadkit/evolution.v1.bak.json  迁移前快照
 */
import { existsSync, readFileSync, writeFileSync, mkdirSync, renameSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import os from 'node:os'
import { DATA_ROOT, ensureDir, isInsideBundle } from './data-root.js'

const SCHEMA = 'fw.evolution/2'
const VERSION = 2
const MAX_LOG = 2000 // 只是安全阀；正常靠滚动归档，不靠截断

/** domain 白名单：engineering 不进主时间线 */
export const DOMAINS = ['modeling', 'verification', 'engineering']
/** 日志事件类型 */
export const KINDS = ['baseline', 'breakthrough', 'correction', 'guard', 'regression']
/** 能力域（两层共用） */
export const LANES = ['read', 'structure', 'primitive', 'dimension', 'boolean', 'verify']
/** 图纸种类 —— 决定性字段：同一个零件，有尺寸图和只有外形图的正确做法相反 */
export const DRAWING_KINDS = ['dimensioned', 'outline', 'outline+render', 'spec-table', 'none']
/** 零件类型 */
export const PART_TYPES = ['relay', 'contactor', 'display', 'sensor', 'terminal', 'busbar', 'connector', 'housing', 'module', 'other']
/** 证据等级 */
export const EVIDENCE = ['A', 'B', 'C', 'D']
/** 调用时机 */
export const APPLY_AT = ['pre_model', 'mid_model', 'post_validate', 'on_error']
/** 强制力度 */
export const ENFORCEMENT = ['must', 'should', 'note']

const LANE_LABEL = {
  read: '看图纸', structure: '推断内部结构', primitive: '选形状画法',
  dimension: '量尺寸', boolean: '合并与挖空', verify: '检验',
}
const KIND_LABEL = {
  baseline: '第一次记录', breakthrough: '突破', correction: '被纠正',
  guard: '新增检查', regression: '退步',
}
export { LANE_LABEL, KIND_LABEL }

// ---------- 路径 ----------

/** 从给定目录往上找已含 .cadkit 的项目根，最多 8 层。插件包永远不算项目根。 */
function findProjectRoot(start = process.cwd()) {
  try {
    let dir = resolve(String(start || process.cwd()))
    for (let i = 0; i < 8; i += 1) {
      if (existsSync(join(dir, '.cadkit')) && !isInsideBundle(dir)) return dir
      const up = dirname(dir)
      if (up === dir) break
      dir = up
    }
  } catch { /* ignore */ }
  return null
}

/**
 * 老位置候选 —— 只用于一次性迁移，不是写入目标。
 * 历史上数据存在 <项目>/.cadkit/，本机还分裂成了两处（工作区 + profile）。
 * 插件包内的 .cadkit 一律排除，否则迁移会把包里的残留又搬进来。
 */
function legacyRoots(cwd = process.cwd()) {
  const list = []
  const push = (p) => {
    try {
      if (!p) return
      const abs = resolve(String(p))
      if (isInsideBundle(abs)) return
      list.push(abs)
    } catch { /* ignore */ }
  }
  push(findProjectRoot(cwd))
  push(cwd || process.cwd())
  push(process.env.DSH_PROFILE_DIR)
  push(join(os.homedir(), '.dsh-cad'))
  return [...new Set(list)]
}

/** 数据根下的布局。不经 .cadkit 中间层，文件一眼能认出来。 */
function pathsFor(root) {
  return {
    v2: join(root, 'evolution.v2.json'),
    v1: join(root, 'evolution.json'),
    v2Dir: root,
  }
}

/** 数据根固定，不再按项目分散（见 data-root.js）。 */
function pickRoot() {
  ensureDir(DATA_ROOT)
  return DATA_ROOT
}

// ---------- 读写 ----------

function emptyStore() {
  return { schema: SCHEMA, version: VERSION, log: [], policies: [] }
}

function readJson(file) {
  try {
    if (!existsSync(file)) return null
    return JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''))
  } catch { return null }
}

/**
 * 去掉值为 undefined 的键（深层）。
 *
 * 工具返回值要过 DSH 的无损 JSON 校验：`{version: undefined}` 这类属性
 * JSON 往返后会消失，会被判成有损并报 "value is not lossless JSON"——
 * 而数据其实已经写成功了（D4），界面上看着像失败，容易误判。
 */
export function jsonSafe(value) {
  if (Array.isArray(value)) return value.map(jsonSafe)
  if (value && typeof value === 'object') {
    const out = {}
    for (const [k, v] of Object.entries(value)) {
      if (v !== undefined) out[k] = jsonSafe(v)
    }
    return out
  }
  return value
}

/** 原子写：先写临时文件再 rename，避免并发写坏。 */
function writeJson(file, data) {
  mkdirSync(dirname(file), { recursive: true })
  const tmp = `${file}.tmp-${process.pid}-${Date.now()}`
  writeFileSync(tmp, JSON.stringify(data, null, 1), 'utf8')
  renameSync(tmp, file)
}

/** v1 → v2 分类映射。 */
function migrateV1Entry(e, seq) {
  const codeish = /\.py$|\.js$|\.mjs$|selfcheck|evolve\.js|index\.js/i.test(String(e.part || ''))
  const isGuard = /自检|检查项|盲区|不查/.test(String(e.title || ''))
  const domain = codeish ? 'engineering' : 'modeling'
  const lane = /读图|图纸|目录|误判/.test(String(e.title || '')) ? 'read'
    : /结构|渲染|截面/.test(String(e.title || '')) ? 'structure'
      : /图元|extrude|卡扣/.test(String(e.title || '')) ? 'primitive'
        : /尺寸|边界|底座/.test(String(e.title || '')) ? 'dimension'
          : /布尔|凸台|solids|重叠/.test(String(e.title || '')) ? 'boolean'
            : 'verify'
  return {
    id: e.id,
    seq,
    at: e.at,
    kind: isGuard ? 'guard' : 'correction',
    domain,
    lane,
    title: e.title,
    part: { name: e.part || '通用', type: 'other', traits: [] },
    drawing: { kind: 'none' },
    problem: { symptom: e.symptom || '', rootCause: e.rootCause || '' },
    change: { type: 'workflow', from: '', to: e.fix || '' },
    delta: [],
    metricsStructured: false, // 老数据不画曲线，避免曲线撒谎
    artifacts: {},
    attribution: { by: 'agent' },
    evidence: 'C',
    lesson: e.fix || '',
    promotedTo: [],
    tags: Array.isArray(e.tags) ? e.tags : [],
    migratedFrom: { schema: 'fw.evolution.log/1', id: e.id },
  }
}

/**
 * 合并两份 store：日志按 id 去重（先到的为准），策略按 id 取 revision 大的。
 * Cloud 同步和「老位置迁移」共用这一套规则，避免两处去重标准打架。
 */
export function mergeStore(local, remote) {
  const out = emptyStore()
  const seen = new Set()
  const addLog = (e) => { if (!e || !e.id || seen.has(e.id)) return; seen.add(e.id); out.log.push(e) }
  for (const e of (local.log || [])) addLog(e)
  let addedLog = 0
  for (const e of (remote.log || [])) {
    if (e && e.id && !seen.has(e.id)) { addLog(e); addedLog += 1 }
  }
  // 策略按 id 合并：字段取 revision 大的那条，但 stats（使用统计）要按字段取最大值，
  // 否则「云端 revision 高但用得少」会把本地累积的命中次数抹掉。
  const mergeStats = (a, b) => {
    const x = a || {}; const y = b || {}
    const at = (v) => (typeof v === 'string' && v ? v : null)
    const pick = (k) => Math.max(Number(x[k]) || 0, Number(y[k]) || 0)
    const last = [at(x.lastAppliedAt), at(y.lastAppliedAt)].filter(Boolean).sort().pop() || null
    return {
      applied: pick('applied'), succeeded: pick('succeeded'),
      failed: pick('failed'), violated: pick('violated'),
      lastAppliedAt: last,
    }
  }
  const polIndex = new Map()
  for (const p of (local.policies || [])) if (p && p.id) polIndex.set(p.id, p)
  let addedPol = 0
  let updatedPol = 0
  for (const p of (remote.policies || [])) {
    if (!p || !p.id) continue
    const cur = polIndex.get(p.id)
    if (!cur) { polIndex.set(p.id, p); addedPol += 1; continue }
    if ((p.revision || 1) > (cur.revision || 1)) {
      polIndex.set(p.id, { ...p, stats: mergeStats(cur.stats, p.stats) })
      updatedPol += 1
    } else if ((p.revision || 1) === (cur.revision || 1)) {
      // revision 相同：保留本地字段，只把 stats 取最大值合并
      polIndex.set(p.id, { ...cur, stats: mergeStats(cur.stats, p.stats) })
    }
  }
  out.policies = [...polIndex.values()]
  return { store: out, addedLog, addedPol, updatedPol }
}

/**
 * 首次运行时把老位置的数据合并进数据根。
 * 只在数据根还没有权威文件时执行一次；老文件原地留档，不删不改。
 */
function migrateLegacyInto(dataRoot, cwd) {
  const target = pathsFor(dataRoot).v2
  if (existsSync(target)) return { sources: [], addedLog: 0, addedPol: 0 }
  const sources = []
  let merged = emptyStore()
  let addedLog = 0
  let addedPol = 0
  for (const root of legacyRoots(cwd)) {
    const base = join(root, '.cadkit')
    const v2p = join(base, 'evolution.v2.json')
    let s = readJson(v2p)
    if (s && s.schema === SCHEMA) {
      sources.push(v2p)
    } else {
      // 只有 v1 的老项目：先转成 v2 结构再参与合并
      const v1p = join(base, 'evolution.json')
      const v1 = readJson(v1p)
      const old = Array.isArray(v1) ? v1 : (v1 && Array.isArray(v1.entries) ? v1.entries : [])
      if (!old.length) continue
      sources.push(v1p)
      s = emptyStore()
      old.forEach((e, i) => { s.log.push(migrateV1Entry(e, i + 1)) })
    }
    const r = mergeStore(merged, s)
    merged = r.store
    addedLog += r.addedLog
    addedPol += r.addedPol
  }
  if (!sources.length) return { sources: [], addedLog: 0, addedPol: 0 }
  try { writeJson(target, merged) } catch { return { sources, addedLog: 0, addedPol: 0 } }
  return { sources, addedLog, addedPol }
}

/**
 * 载入 store，必要时从 v1 迁移。
 * @returns {{store, root, file, migrated, inbox, migration}}
 */
export function loadStore(cwd) {
  const root = pickRoot()
  const migration = migrateLegacyInto(root, cwd)
  const p = pathsFor(root)
  let store = readJson(p.v2)
  let migrated = 0
  let inbox = []

  if (!store || store.schema !== SCHEMA) {
    // 首次迁移
    const v1 = readJson(p.v1)
    const old = Array.isArray(v1) ? v1 : (v1 && Array.isArray(v1.entries) ? v1.entries : [])
    store = emptyStore()
    old.forEach((e, i) => { store.log.push(migrateV1Entry(e, i + 1)) })
    migrated = old.length
    if (migrated) {
      // 冻结 v1 文件：旧版本插件写它也不会毁掉 v2
      try {
        writeJson(p.v1, { version: 1, entries: [], frozen: true, movedTo: 'evolution.v2.json' })
      } catch { /* ignore */ }
      // 迁移结果必须立即落盘，否则下次 loadStore 又从已冻结的 v1 读到空
      try { writeJson(p.v2, store) } catch { /* ignore */ }
    }
  } else {
    // v1 文件被旧版本又写入了 → 收进待归类收件箱
    const v1 = readJson(p.v1)
    const old = Array.isArray(v1) ? v1 : (v1 && Array.isArray(v1.entries) ? v1.entries : [])
    if (old.length) {
      inbox = old
      try { writeJson(p.v1, { version: 1, entries: [], frozen: true, movedTo: 'evolution.v2.json' }) } catch { /* ignore */ }
    }
  }

  if (!Array.isArray(store.log)) store.log = []
  if (!Array.isArray(store.policies)) store.policies = []
  return { store, root, file: p.v2, migrated, inbox, migration }
}

function saveStore(root, store) {
  const p = pathsFor(root)
  if (store.log.length > MAX_LOG) store.log = store.log.slice(-MAX_LOG)
  writeJson(p.v2, store)
}

// ---------- id ----------

let seqCounter = 0
function makeId(prefix) {
  seqCounter += 1
  const t = new Date()
  const pad = (n) => String(n).padStart(2, '0')
  const stamp = `${t.getFullYear()}${pad(t.getMonth() + 1)}${pad(t.getDate())}-${pad(t.getHours())}${pad(t.getMinutes())}${pad(t.getSeconds())}`
  return `${prefix}-${stamp}-${seqCounter}`
}

// ---------- 层一：进化日志 ----------

function normalizeDelta(delta) {
  if (!Array.isArray(delta)) return []
  return delta.slice(0, 6).map((d) => ({
    metric: String(d.metric || 'metric').slice(0, 40),
    before: (d.before === null || d.before === undefined) ? null : Number(d.before),
    after: (d.after === null || d.after === undefined) ? null : Number(d.after),
    unit: String(d.unit || '').slice(0, 12),
    direction: d.direction === 'lower-better' ? 'lower-better' : 'higher-better',
  }))
}

/**
 * 追加一条进化日志。
 * 只接受 domain ∈ {modeling, verification}——engineering 会被拒收并提示写 CHANGELOG。
 */
export function appendLog(input, cwd) {
  const { store, root, file } = loadStore(cwd)
  const domain = String(input.domain || 'modeling')
  if (domain === 'engineering') {
    return {
      ok: false,
      reason: 'engineering 类（插件自身代码修补）不进建模进化日志。请写 CHANGELOG。',
      file,
    }
  }
  if (!DOMAINS.includes(domain)) return { ok: false, reason: `domain 必须是 ${DOMAINS.join('/')}` }
  const kind = KINDS.includes(input.kind) ? input.kind : 'correction'
  const lane = LANES.includes(input.lane) ? input.lane : 'verify'
  if (!input.title) return { ok: false, reason: 'title 必填' }

  const seq = store.log.reduce((m, e) => Math.max(m, Number(e.seq) || 0), 0) + 1
  const entry = {
    id: makeId('evo'),
    seq,
    at: new Date().toISOString(),
    kind,
    domain,
    lane,
    title: String(input.title).slice(0, 200),
    part: {
      name: String((input.part && input.part.name) || input.part || '通用').slice(0, 80),
      type: PART_TYPES.includes((input.part && input.part.type)) ? input.part.type : 'other',
      traits: Array.isArray(input.part && input.part.traits) ? input.part.traits.slice(0, 8) : [],
    },
    drawing: { kind: DRAWING_KINDS.includes(input.drawingKind) ? input.drawingKind : 'none' },
    epoch: String(input.epoch || '').slice(0, 60),
    version: input.version && typeof input.version === 'object' ? input.version : undefined,
    problem: {
      symptom: String((input.problem && input.problem.symptom) || input.symptom || '').slice(0, 800),
      rootCause: String((input.problem && input.problem.rootCause) || input.rootCause || '').slice(0, 800),
    },
    change: {
      type: String((input.change && input.change.type) || 'workflow').slice(0, 40),
      from: String((input.change && input.change.from) || '').slice(0, 400),
      to: String((input.change && input.change.to) || input.fix || '').slice(0, 800),
    },
    delta: normalizeDelta(input.delta),
    metricsStructured: Array.isArray(input.delta) && input.delta.length > 0,
    measurement: input.measurement ? {
      tool: String(input.measurement.tool || '').slice(0, 40),
      params: input.measurement.params || {},
      ref: String(input.measurement.ref || '').slice(0, 120),
    } : undefined,
    artifacts: input.artifacts && typeof input.artifacts === 'object'
      ? Object.fromEntries(Object.entries(input.artifacts).slice(0, 6).map(([k, v]) => [k, String(v).slice(0, 300)]))
      : {},
    attribution: {
      by: String((input.attribution && input.attribution.by) || 'agent').slice(0, 20),
    },
    evidence: EVIDENCE.includes(input.evidence) ? input.evidence : 'C',
    lesson: String(input.lesson || '').slice(0, 600),
    promotedTo: [],
    tags: Array.isArray(input.tags) ? input.tags.slice(0, 12).map((t) => String(t).slice(0, 40)) : [],
  }
  store.log.push(entry)
  saveStore(root, store)
  return { ok: true, entry: jsonSafe(entry), total: store.log.length, file }
}

/** 列出日志（新→旧），可按 domain / lane / kind / 证据过滤。 */
export function listLog(cwd, filter = {}) {
  const { store, file } = loadStore(cwd)
  let rows = [...store.log]
  if (filter.domain) rows = rows.filter((e) => e.domain === filter.domain)
  if (filter.lane) rows = rows.filter((e) => e.lane === filter.lane)
  if (filter.kind) rows = rows.filter((e) => e.kind === filter.kind)
  if (filter.evidence) rows = rows.filter((e) => e.evidence === filter.evidence)
  if (filter.promotedOnly) rows = rows.filter((e) => (e.promotedTo || []).length > 0)
  rows.sort((a, b) => String(b.at).localeCompare(String(a.at)))
  return { entries: rows, total: store.log.length, file }
}

// ---------- 层二：能力库 ----------

/** 写入一条策略。缺 action.steps 或 verify 直接拒收——在入口挡住散文。 */
export function upsertPolicy(input, cwd) {
  const { store, root, file } = loadStore(cwd)
  const steps = Array.isArray(input.action && input.action.steps) ? input.action.steps.filter(Boolean) : []
  if (!steps.length) {
    return { ok: false, reason: '这不是可执行规则：缺少 action.steps（明确动词 + 目标字段 + 数值区间）', file }
  }
  if (!input.verify || !input.verify.pass) {
    return { ok: false, reason: '这不是可执行规则：缺少 verify.pass（达成什么数值算成功）', file }
  }
  const lane = LANES.includes(input.lane) ? input.lane : 'verify'
  const policy = {
    schema: 'fw.policy/1',
    id: input.id || makeId('pol'),
    revision: 1,
    status: input.status === 'active' ? 'active' : 'draft',
    lane,
    applyAt: APPLY_AT.includes(input.applyAt) ? input.applyAt : 'pre_model',
    enforcement: ENFORCEMENT.includes(input.enforcement) ? input.enforcement : 'should',
    title: String(input.title || '').slice(0, 200),
    trigger: {
      when: Array.isArray(input.trigger && input.trigger.when) ? input.trigger.when.slice(0, 8).map((s) => String(s).slice(0, 160)) : [],
      signal: String((input.trigger && input.trigger.signal) || '').slice(0, 300),
    },
    action: {
      type: String((input.action && input.action.type) || 'workflow_step').slice(0, 40),
      steps: steps.slice(0, 12).map((s) => String(s).slice(0, 400)),
      forbidden: Array.isArray(input.action && input.action.forbidden)
        ? input.action.forbidden.slice(0, 6).map((s) => String(s).slice(0, 200)) : [],
    },
    verify: {
      tool: String(input.verify.tool || '').slice(0, 40),
      pass: String(input.verify.pass).slice(0, 400),
      params: input.verify.params || {},
    },
    scope: {
      partTypes: Array.isArray(input.scope && input.scope.partTypes)
        ? input.scope.partTypes.filter((t) => PART_TYPES.includes(t)).slice(0, 8) : [],
      drawingKinds: Array.isArray(input.scope && input.scope.drawingKinds)
        ? input.scope.drawingKinds.filter((k) => DRAWING_KINDS.includes(k)).slice(0, 5) : [],
      traits: Array.isArray(input.scope && input.scope.traits) ? input.scope.traits.slice(0, 8) : [],
      exemplars: Array.isArray(input.scope && input.scope.exemplars) ? input.scope.exemplars.slice(0, 6) : [],
    },
    origin: String(input.origin || 'agent-self-discovery').slice(0, 30),
    confidence: EVIDENCE.includes(input.confidence) ? input.confidence : 'C',
    provenance: {
      fromLog: Array.isArray(input.provenance && input.provenance.fromLog) ? input.provenance.fromLog.slice(0, 6) : [],
      correctedBy: String((input.provenance && input.provenance.correctedBy) || '').slice(0, 30),
    },
    evidence: Array.isArray(input.evidence) ? input.evidence.slice(0, 5) : [],
    stats: { applied: 0, succeeded: 0, failed: 0, violated: 0, lastAppliedAt: null },
    checkId: input.checkId ? String(input.checkId).slice(0, 60) : null,
    supersedes: input.supersedes || null,
    conflicts: Array.isArray(input.conflicts) ? input.conflicts.slice(0, 6) : [],
    seeAlso: Array.isArray(input.seeAlso) ? input.seeAlso.slice(0, 6) : [],
  }
  const idx = store.policies.findIndex((p) => p.id === policy.id)
  if (idx >= 0) {
    policy.revision = (store.policies[idx].revision || 1) + 1
    policy.stats = store.policies[idx].stats || policy.stats
    store.policies[idx] = policy
  } else {
    store.policies.push(policy)
  }
  saveStore(root, store)
  return { ok: true, policy: jsonSafe(policy), total: store.policies.length, file }
}

export function listPolicies(cwd, filter = {}) {
  const { store, file } = loadStore(cwd)
  let rows = [...store.policies]
  if (filter.status) rows = rows.filter((p) => p.status === filter.status)
  if (filter.lane) rows = rows.filter((p) => p.lane === filter.lane)
  if (filter.partType) rows = rows.filter((p) => (p.scope.partTypes || []).includes(filter.partType))
  if (filter.autoOnly) rows = rows.filter((p) => Boolean(p.checkId))
  rows.sort((a, b) => String(b.stats?.lastAppliedAt || '').localeCompare(String(a.stats?.lastAppliedAt || '')))
  return { policies: rows, total: store.policies.length, file }
}

/** 日志 → 策略晋升：新建 draft，provenance 指回日志。 */
export function promote(logId, cwd, overrides = {}) {
  const { store, root, file } = loadStore(cwd)
  const entry = store.log.find((e) => e.id === logId)
  if (!entry) return { ok: false, reason: `找不到日志 ${logId}`, file }
  const steps = overrides.steps || [
    entry.change && entry.change.to ? entry.change.to : '（补：明确动作步骤）',
  ]
  const res = upsertPolicy({
    ...overrides,
    title: overrides.title || entry.title,
    lane: entry.lane,
    applyAt: overrides.applyAt || 'pre_model',
    enforcement: overrides.enforcement || 'should',
    trigger: { when: overrides.when || [`part.type = ${entry.part.type}`], signal: entry.problem.symptom },
    action: { type: 'workflow_step', steps, forbidden: overrides.forbidden || [] },
    verify: overrides.verify || { tool: entry.measurement?.tool || '', pass: '（补：达成什么数值算成功）' },
    scope: {
      partTypes: entry.part.type && entry.part.type !== 'other' ? [entry.part.type] : (overrides.partTypes || []),
      drawingKinds: entry.drawing.kind && entry.drawing.kind !== 'none' ? [entry.drawing.kind] : [],
      traits: entry.part.traits || [],
      exemplars: [entry.part.name],
    },
    origin: entry.attribution.by === 'engineer' ? 'engineer-correction' : 'agent-self-discovery',
    confidence: entry.evidence,
    provenance: { fromLog: [entry.id], correctedBy: entry.attribution.by },
    evidence: entry.delta.filter((d) => d.before !== null).map((d) => ({
      part: entry.part.name, before: `${d.before}${d.unit}`, after: `${d.after}${d.unit}`, artifact: entry.artifacts?.step || '',
    })),
  }, cwd)
  if (!res.ok) return res
  // 回填 promotedTo
  const { store: s2, root: r2 } = loadStore(cwd)
  const e2 = s2.log.find((e) => e.id === logId)
  if (e2) {
    e2.promotedTo = [...new Set([...(e2.promotedTo || []), res.policy.id])]
    saveStore(r2, s2)
  }
  return res
}

/**
 * 检索打分（设计文档 D.2 的简化实现）。
 * 关键：drawingKind 不匹配要硬扣分——同一零件，有尺寸图和只有外形图的正确做法相反。
 */
export function searchPolicies(ctx, cwd, limit = 5, mode = 'work') {
  const { store, file } = loadStore(cwd)
  const q = {
    partType: PART_TYPES.includes(ctx.partType) ? ctx.partType : null,
    drawingKind: DRAWING_KINDS.includes(ctx.drawingKind) ? ctx.drawingKind : null,
    traits: Array.isArray(ctx.traits) ? ctx.traits : [],
    stage: APPLY_AT.includes(ctx.stage) ? ctx.stage : null,
    symptom: String(ctx.symptom || '').toLowerCase(),
  }
  const FAMILY = { relay: ['contactor', 'module'], contactor: ['relay', 'module'], housing: ['connector', 'module'], connector: ['housing'] }
  const ADJACENT = { pre_model: ['mid_model'], mid_model: ['pre_model', 'post_validate'], post_validate: ['mid_model'], on_error: ['post_validate'] }
  const CONF = { A: 8, B: 6, C: 3, D: 1 }

  const scored = []
  for (const p of store.policies) {
    if (p.status !== 'active' && mode !== 'brainstorm') continue
    let s = 0
    const why = []
    // 1 类型
    if ((p.scope.partTypes || []).length === 0) { s += 8; why.push('通用') }
    else if (q.partType && p.scope.partTypes.includes(q.partType)) { s += 25; why.push('类型命中') }
    else if (q.partType && (FAMILY[q.partType] || []).some((f) => p.scope.partTypes.includes(f))) { s += 12; why.push('同族') }
    // 2 图纸种类（决定性）
    if ((p.scope.drawingKinds || []).length === 0) s += 8
    else if (q.drawingKind && p.scope.drawingKinds.includes(q.drawingKind)) { s += 20; why.push('图纸匹配') }
    else if (q.drawingKind) { s -= 25; why.push('图纸不适用') }
    // 3 特征重叠
    if (q.traits.length && (p.scope.traits || []).length) {
      const a = new Set(q.traits); const b = new Set(p.scope.traits)
      const inter = [...a].filter((x) => b.has(x)).length
      s += 15 * (inter / new Set([...a, ...b]).size)
    }
    // 4 现象命中
    if (q.symptom && p.trigger.signal) {
      const sig = String(p.trigger.signal).toLowerCase()
      const words = q.symptom.split(/[\s,，、]+/).filter(Boolean)
      const hit = words.filter((w) => sig.includes(w)).length
      if (hit) { s += 18 * (hit / Math.max(1, words.length)); why.push('现象命中') }
    }
    // 5 阶段
    if (q.stage && p.applyAt === q.stage) { s += 8; why.push('时机匹配') }
    else if (q.stage && (ADJACENT[q.stage] || []).includes(p.applyAt)) s += 4
    // 6-9
    s += CONF[p.confidence] || 1
    const st = p.stats || {}
    s += 10 * ((st.succeeded || 0) + 1) / ((st.succeeded || 0) + (st.failed || 0) + 2)
    const last = st.lastAppliedAt ? new Date(st.lastAppliedAt).getTime() : 0
    const days = last ? (Date.now() - last) / 86400000 : 999
    s += days <= 90 ? 4 : days <= 180 ? 2 : 1
    if (p.checkId) { s += 4; why.push('已自动化') }
    scored.push({ policy: p, score: Math.round(s), why })
  }
  scored.sort((a, b) => b.score - a.score)
  return {
    picked: scored.filter((x) => x.score >= 40).slice(0, limit),
    cold: scored.filter((x) => x.score >= 40).slice(0, limit).length === 0,
    total: store.policies.length,
    file,
  }
}

/**
 * 按一段文本（通常是报错信息）检索策略。
 * 不做结构化解构，只按关键词匹配标题、steps、forbidden、verify——用于报错时自动提示。
 */
export function searchPoliciesByText(text, cwd, limit = 3) {
  const { store, file } = loadStore(cwd)
  const src = String(text || '').toLowerCase()
  if (!src) return { picked: [], total: store.policies.length, file }
  // 从常见报错里提取有辨识度的词
  const KW = ['solids', 'solid_count', 'solid', '不支持', '未支持', '图元', 'phase', '凸台', '自交',
    '交集', '圆角', 'diameter', 'section', '体积', 'volume', 'faces', 'bounds', '覆盖', 'coverage',
    '重叠', '卡扣', '底座', '边界', '孔']
  const hits = KW.filter((k) => src.includes(k.toLowerCase()))
  const scored = []
  for (const p of store.policies) {
    if (p.status !== 'active') continue
    const hay = [
      p.title, (p.action.steps || []).join(' '), (p.action.forbidden || []).join(' '),
      p.verify.pass, p.trigger.signal, (p.scope.traits || []).join(' '), (p.scope.exemplars || []).join(' '),
    ].join(' ').toLowerCase()
    let s = 0
    for (const k of hits) if (hay.includes(k.toLowerCase())) s += 3
    if (s > 0) {
      s += ({ A: 8, B: 6, C: 3, D: 1 })[p.confidence] || 1
      scored.push({ policy: p, score: s, why: hits.filter((k) => hay.includes(k.toLowerCase())) })
    }
  }
  scored.sort((a, b) => b.score - a.score)
  return { picked: scored.slice(0, limit), total: store.policies.length, file }
}

/** 记一次命中回执。 */
export function recordApply(policyId, success, cwd) {
  const { store, root, file } = loadStore(cwd)
  const p = store.policies.find((x) => x.id === policyId)
  if (!p) return { ok: false, reason: `找不到策略 ${policyId}`, file }
  p.stats = p.stats || { applied: 0, succeeded: 0, failed: 0, violated: 0 }
  p.stats.applied += 1
  if (success) p.stats.succeeded += 1; else p.stats.failed += 1
  p.stats.lastAppliedAt = new Date().toISOString()
  saveStore(root, store)
  return { ok: true, policy: jsonSafe(p), file }
}

// ---------- 统计 ----------

/** 首屏 KPI：只选 4 个能下钻的刻度。 */
export function kpi(cwd) {
  const { store, file } = loadStore(cwd)
  const modeling = store.log.filter((e) => e.domain === 'modeling')
  const structured = modeling.filter((e) => e.metricsStructured && Array.isArray(e.delta) && e.delta.length)
  const best = (metric, dir) => {
    const vals = []
    for (const e of structured) for (const d of e.delta) {
      if (d.metric === metric && d.after !== null && Number.isFinite(d.after)) vals.push(d.after)
    }
    if (!vals.length) return null
    return dir === 'lower' ? Math.min(...vals) : Math.max(...vals)
  }
  const epochs = new Set(modeling.map((e) => e.epoch).filter(Boolean))
  const active = store.policies.filter((p) => p.status === 'active')
  return {
    file,
    logTotal: store.log.length,
    modelingTotal: modeling.length,
    engineeringTotal: store.log.filter((e) => e.domain === 'engineering').length,
    epochs: epochs.size,
    bestP50: best('forwardP50', 'lower'),
    bestCoverage: best('coverage', 'higher'),
    policies: { total: store.policies.length, active: active.length, auto: active.filter((p) => p.checkId).length },
    latestAt: store.log.length ? store.log.map((e) => e.at).sort().pop() : null,
  }
}

/** 供 UI 一次取全：日志（按 epoch 分组）+ 策略 + KPI。 */
export function snapshot(cwd) {
  const { store, file, migrated } = loadStore(cwd)
  const log = [...store.log].sort((a, b) => String(b.at).localeCompare(String(a.at)))
  // 按 epoch 分组；组间按最新时间倒序，组内按版本正序
  const groups = new Map()
  for (const e of log) {
    const key = e.epoch || `__single__${e.id}`
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(e)
  }
  const epochs = [...groups.entries()].map(([key, items]) => {
    const sorted = [...items].sort((a, b) => String(a.at).localeCompare(String(b.at)))
    return {
      epoch: key.startsWith('__single__') ? '' : key,
      label: key.startsWith('__single__') ? (items[0].part.name || '零散经验') : key,
      items: key.startsWith('__single__') ? items : sorted,
      latestAt: items.map((i) => i.at).sort().pop(),
      netDelta: items.flatMap((i) => i.delta || []).filter((d) => d.before !== null && d.after !== null),
    }
  }).sort((a, b) => String(b.latestAt).localeCompare(String(a.latestAt)))
  return { kpi: kpi(cwd), epochs, policies: store.policies, log, migrated, file }
}

// ---------- 纯文本渲染（给工具返回） ----------

// ── 只做「枚举值」的翻译；正文内容由写入方直接写人话 ──
// 为什么不维护术语对照表：词表永远不全，漏掉的照样翻不出来。
// 正确做法是让写入方（模型）直接写工程师语言，这里只兜底结构化枚举。
const LABEL = {
  // 能力域
  lane: { read: '看图纸', structure: '推断内部结构', primitive: '选形状画法',
          dimension: '量尺寸', boolean: '合并与挖空', verify: '检验' },
  // 事件类型
  kind: { baseline: '第一次记录', breakthrough: '突破', correction: '被纠正',
          guard: '新增检查', regression: '退步' },
  // 时机
  stage: { pre_model: '动手前', mid_model: '建模中', post_validate: '核对时', on_error: '出错时' },
  // 强制力度
  enforce: { must: '必须照做', should: '建议这么做', note: '仅供参考' },
  // 来源
  origin: { 'engineer-correction': '工程师纠正', 'reference-diff': '与参照模型比对发现',
            'agent-self-discovery': '自主发现', 'supplier-model': '参照模型给出' },
  // 零件类型
  part: { relay: '继电器', contactor: '接触器', display: '显示屏', sensor: '传感器',
          terminal: '接线端子', busbar: '铜排', connector: '接插件', housing: '壳体',
          module: '模块', other: '其他' },
  // 图纸种类
  drawing: { dimensioned: '三视图带尺寸标注', outline: '只有外形图',
             'outline+render': '外形图加渲染图', 'spec-table': '只有规格表没有图', none: '' },
}
const pick = (group, v) => (LABEL[group] && LABEL[group][v]) || v || ''

export function renderLogMarkdown(rows) {
  if (!rows.length) return '进化日志还是空的。'
  const lines = [`共 ${rows.length} 条：`]
  for (const e of rows) {
    lines.push('')
    lines.push(`### [${KIND_LABEL[e.kind] || e.kind} · ${LANE_LABEL[e.lane] || e.lane}] ${e.title}`)
    const meta = [e.part?.name, e.part?.type !== 'other' ? pick('part', e.part.type) : '', e.drawing?.kind !== 'none' ? pick('drawing', e.drawing.kind) : ''].filter(Boolean)
    if (meta.length) lines.push(`- 对象：${meta.join(' · ')}`)
    if (e.problem?.symptom) lines.push(`- 现象：${e.problem.symptom}`)
    if (e.problem?.rootCause) lines.push(`- 根因：${e.problem.rootCause}`)
    if (e.change?.to) lines.push(`- 改为：${e.change.to}`)
    for (const d of e.delta || []) {
      lines.push(`- ${d.metric}：${d.before ?? '—'} → ${d.after ?? '—'} ${d.unit}（${d.direction === 'lower-better' ? '越低越好' : '越高越好'}）`)
    }
    if (e.lesson) lines.push(`- 结论：${e.lesson}`)
    if ((e.promotedTo || []).length) lines.push(`- 已沉淀为策略：${e.promotedTo.join('、')}`)
  }
  return lines.join('\n')
}

export function renderPolicyMarkdown(picked, total) {
  if (!picked.length) return `能力库共 ${total} 条，没有匹配到当前场景的策略。`
  const lines = [`匹配 ${picked.length} / 共 ${total} 条策略：`]
  for (const { policy: p, score, why } of picked) {
    lines.push('')
    lines.push(`### ${p.title}`)
    lines.push(`- 什么时候用：${LANE_LABEL[p.lane] || p.lane} · ${pick('stage', p.applyAt)} · ${pick('enforce', p.enforcement)}`)
    lines.push(`- 这条怎么来的：${pick('origin', p.origin)}（可信度 ${p.confidence} 级）`)
    const scopeBits = []
    if ((p.scope.partTypes || []).length) scopeBits.push(p.scope.partTypes.map((v) => pick('part', v)).join('、'))
    if ((p.scope.drawingKinds || []).length) scopeBits.push(p.scope.drawingKinds.map((v) => pick('drawing', v)).join('、'))
    if ((p.scope.traits || []).length) scopeBits.push(p.scope.traits.join('、'))
    if (scopeBits.length) lines.push(`- 适用：${scopeBits.join(' · ')}`)
    if ((p.action.steps || []).length) {
      lines.push('- 怎么做：')
      p.action.steps.forEach((s, i) => lines.push(`  ${i + 1}) ${s}`))
    }
    if ((p.action.forbidden || []).length) lines.push(`- 不要做：${p.action.forbidden.join('；')}`)
    lines.push(`- 怎么算做对了：${p.verify.pass}`)
    const st = p.stats || {}
    if (st.applied) lines.push(`- 用过 ${st.applied} 次，其中 ${st.succeeded} 次有效`)
    if (p.checkId) lines.push(`- 这条已经写进自动检查，不靠自觉`)
  }
  return lines.join('\n')
}

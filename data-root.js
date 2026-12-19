/**
 * 数据根（Data Root）—— 插件包之外唯一的运行期落地位置。
 *
 * 为什么要这个文件：
 *   插件包（默认安装位置是 profile 的 node_modules/dsh-plugin-figurewright）
 *   只放代码。以前三类运行期数据会随手落进包里，导致升级/重装插件时被覆盖，
 *   源码目录也被弄脏：
 *     1) python.path                     —— 解释器路径，由 env.js 写进 pluginDir
 *     2) .cadkit/evolution.v2.json 等     —— 学习数据、WebDAV 配置
 *     3) out/<名>/（STEP/PNG/summary）    —— spec 恰好放在包内 python/params 时的建模产物
 *
 * 现在统一到这里（可用环境变量 FIGUREWRIGHT_DATA 覆盖）：
 *   Windows : %LOCALAPPDATA%\figurewright
 *   macOS   : ~/Library/Application Support/figurewright
 *   Linux   : $XDG_DATA_HOME/figurewright 或 ~/.local/share/figurewright
 *
 * 产物本身的归属仍是调用方说了算：项目目录里的 spec，STEP 依然落在 <项目根>\out\；
 * 只有「不该落进插件包」的写入才会被本模块改道到数据根。
 */
import { existsSync, mkdirSync, realpathSync } from 'node:fs'
import { basename, dirname, join, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import os from 'node:os'

/** 插件包根。本机是 Junction，所以下面会把联接路径与真实路径都登记成守卫前缀。 */
export const BUNDLE_DIR = dirname(fileURLToPath(import.meta.url))

/** 大小写不敏感的绝对路径真身；路径不存在时退回 resolve 结果。 */
function realish(p) {
  try { return realpathSync.native(p) } catch { /* 不存在就走下面 */ }
  try { return realpathSync(p) } catch { return resolve(p) }
}

/**
 * 逐级上溯解析真身。
 *
 * 目标路径常常还不存在（要新建的 out 目录），直接 realpath 会失败。
 * 但它的某个前缀一定存在 —— 从那里解析，再把尾部拼回去。
 * 这一条专治 Junction：包从 node_modules 联接进来时，路径前缀是联接路径，
 * 只比对真实路径会漏判，守卫就形同虚设。
 */
function realishDeep(p) {
  let cur = resolve(p)
  const tail = []
  for (let i = 0; i < 16; i += 1) {
    try {
      const real = realpathSync.native(cur)
      return tail.length ? join(real, ...tail.reverse()) : real
    } catch { /* 继续上溯 */ }
    const up = dirname(cur)
    if (up === cur) break
    tail.push(basename(cur))
    cur = up
  }
  return null
}

const BUNDLE_PREFIXES = (() => {
  const set = new Set()
  const add = (p) => {
    try {
      const n = resolve(p).replace(/[\\/]+$/, '').toLowerCase() + sep
      if (n.length > sep.length) set.add(n)
    } catch { /* ignore */ }
  }
  add(BUNDLE_DIR)
  add(realish(BUNDLE_DIR))
  return [...set]
})()

function defaultDataRoot() {
  const override = process.env.FIGUREWRIGHT_DATA
  if (override && override.trim()) return resolve(override.trim())
  if (process.platform === 'win32') {
    const base = process.env.LOCALAPPDATA || join(os.homedir(), 'AppData', 'Local')
    return join(base, 'figurewright')
  }
  if (process.platform === 'darwin') {
    return join(os.homedir(), 'Library', 'Application Support', 'figurewright')
  }
  const xdg = process.env.XDG_DATA_HOME || join(os.homedir(), '.local', 'share')
  return join(xdg, 'figurewright')
}

/** 数据根绝对路径（不保证已创建）。 */
export const DATA_ROOT = defaultDataRoot()

/** 路径是否落在插件包内（含包根本身）。Junction 联接路径也认。 */
export function isInsideBundle(p) {
  if (!p) return false
  let raw
  try { raw = resolve(String(p)) } catch { return false }
  const cands = [raw]
  const deep = realishDeep(raw)
  if (deep && deep !== raw) cands.push(deep)
  for (const c of cands) {
    const n = c.replace(/[\\/]+$/, '').toLowerCase() + sep
    if (BUNDLE_PREFIXES.some((pre) => n.startsWith(pre))) return true
  }
  return false
}

/** 建目录（递归），返回入参。 */
export function ensureDir(p) {
  mkdirSync(p, { recursive: true })
  return p
}

/** 数据根下的路径。 */
export function dataPath(...parts) {
  return join(DATA_ROOT, ...parts)
}

/** 学习数据 / 配置文件的落点：<数据根>/<name>。 */
export function statePath(name) {
  return dataPath(name)
}

/** 默认建模产物落点：<数据根>/out/<名>。 */
export function outDirFor(name) {
  return join(DATA_ROOT, 'out', String(name || 'inline'))
}

/**
 * 守卫：把「本会写进插件包」的路径改道到数据根。
 * 不在包内就原样返回，调用方无感。
 *
 * @param {string} p        候选路径（绝对）
 * @param {string} leafName 改道时在数据根下使用的名字
 * @returns {{ dir: string, redirected: boolean, original: string }}
 */
export function avoidBundle(p, leafName) {
  const original = p
  if (!p) return { dir: outDirFor(leafName), redirected: true, original }
  if (!isInsideBundle(p)) return { dir: p, redirected: false, original }
  return { dir: outDirFor(leafName), redirected: true, original }
}

/** 数据根是否已存在（UI 用来判断「首次运行」）。 */
export function dataRootExists() {
  return existsSync(DATA_ROOT)
}

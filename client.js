/**
 * 图匠 Figurewright —— Client half
 *
 * 侧边栏主列表条目（sidebar.panellist）+ 中央面板（main）。
 * 面板内含三块：
 *   1) 环境检查 / 一键安装
 *   2) 建模能力进化日志（时间线，按攻坚批次分组，带量化度量）
 *   3) 能力库（工程师纠正后沉淀的类型策略）
 * 顶部提供「新建图纸建模会话」——用专用 preset 启动，外部对话不受影响。
 */
window.__ModuleLoader__.load({
  id: 'dsh-plugin-figurewright',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const { useState, useEffect, useRef } = React

    const PANEL_KEY = 'cad-evolution'
    const LANG_KEY = 'figurewright:lang'

    // 界面语言：用户在面板右上角切换，选择会保存在浏览器里。
    function loadLang() {
      try {
        const saved = localStorage.getItem(LANG_KEY)
        if (saved === 'zh' || saved === 'en') return saved
      } catch { /* ignore */ }
      try { return (navigator.language || '').toLowerCase().startsWith('zh') ? 'zh' : 'en' } catch { return 'zh' }
    }
    function saveLang(lang) {
      try { localStorage.setItem(LANG_KEY, lang) } catch { /* ignore */ }
    }
    const tr = (lang, zh, en) => (lang === 'en' ? en : zh)

    // ---------- 主题样式 ----------
    const C = {
      bg0: 'var(--dsw-alias-bg-base)',
      bg1: 'var(--dsw-alias-bg-layer-1)',
      bg2: 'var(--dsw-alias-bg-layer-2)',
      line: 'var(--dsw-alias-border-l1)',
      line2: 'var(--dsw-alias-border-l2)',
      text: 'var(--dsw-alias-label-primary)',
      dim: 'var(--dsw-alias-label-secondary)',
      ok: 'var(--dsw-alias-state-success-primary)',
      bad: 'var(--dsw-alias-state-error-primary)',
      warn: 'var(--dsw-alias-state-warn-primary)',
      idle: 'var(--dsw-alias-state-idle-primary)',
      brand: 'var(--dsw-alias-brand-primary)',
    }
    const mono = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace'
    const S = {
      // 页面容器自己要能滚：宿主给的高度有时是 auto，只写 height:100% 会失效。
      // 三层兜底：height 100%（宿主有高度时）→ max-height 100vh（视口兜底）→ overflow auto。
      page: {
        padding: '20px 24px',
        color: C.text, fontSize: '13px', lineHeight: '1.6',
        maxWidth: '1000px', width: '100%',
        height: '100%', maxHeight: '100vh',
        overflowY: 'auto', overflowX: 'hidden',
        boxSizing: 'border-box', overscrollBehavior: 'contain',
        scrollbarGutter: 'stable',
      },
      pageInner: { minHeight: 'min-content' },
      card: { background: C.bg1, border: `1px solid ${C.line}`, borderRadius: '8px', padding: '14px 16px', marginBottom: '16px' },
      h1: { fontSize: '17px', fontWeight: 600, margin: '0 0 3px' },
      h2: { fontSize: '14px', fontWeight: 600, margin: '0 0 3px' },
      sub: { color: C.dim, fontSize: '12px', margin: '0 0 12px' },
      row: { display: 'flex', alignItems: 'center', gap: '8px', padding: '3px 0' },
      name: { width: '84px', flex: 'none', color: C.dim },
      val: { flex: 1, wordBreak: 'break-all' },
      btn: { appearance: 'none', cursor: 'pointer', fontSize: '12px', padding: '5px 12px', borderRadius: '6px', border: `1px solid ${C.line2}`, background: C.bg2, color: C.text },
      btnPrimary: { appearance: 'none', cursor: 'pointer', fontSize: '12.5px', padding: '7px 16px', borderRadius: '6px', border: `1px solid ${C.brand}`, background: C.brand, color: '#fff', fontWeight: 500 },
      btnOff: { opacity: 0.5, cursor: 'not-allowed' },
      toolbar: { display: 'flex', gap: '8px', marginTop: '12px', flexWrap: 'wrap', alignItems: 'center' },
      pre: { background: C.bg2, border: `1px solid ${C.line}`, borderRadius: '6px', padding: '10px', marginTop: '10px', fontSize: '11.5px', lineHeight: '1.5', overflow: 'auto', maxHeight: '240px', whiteSpace: 'pre-wrap', wordBreak: 'break-all', color: C.dim, fontFamily: mono },
      tag: { display: 'inline-block', padding: '0 6px', borderRadius: '4px', fontSize: '11px', background: C.bg2, border: `1px solid ${C.line}`, color: C.dim, marginRight: '5px', marginTop: '3px' },
      input: { flex: 1, minWidth: '120px', fontSize: '12px', padding: '5px 9px', borderRadius: '6px', border: `1px solid ${C.line2}`, background: C.bg0, color: C.text },
      empty: { color: C.dim, fontSize: '12.5px', padding: '8px 0' },
      grid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '8px', marginTop: '10px' },
      cell: { background: C.bg2, borderRadius: '6px', padding: '9px 11px', border: `1px solid ${C.line}` },
      num: { fontSize: '17px', fontWeight: 600, lineHeight: '1.25' },
      lab: { fontSize: '11px', color: C.dim, marginTop: '2px' },
      tabs: { display: 'flex', gap: '4px', marginBottom: '16px', borderBottom: `1px solid ${C.line}` },
      tab: (on) => ({ appearance: 'none', cursor: 'pointer', fontSize: '13px', padding: '7px 14px', border: 'none', borderBottom: on ? `2px solid ${C.brand}` : '2px solid transparent', background: 'transparent', color: on ? C.text : C.dim, fontWeight: on ? 600 : 400 }),
      epochHead: { marginTop: '14px', padding: '8px 12px', background: C.bg2, borderRadius: '6px', border: `1px solid ${C.line}` },
      epochTitle: { fontSize: '12.5px', fontWeight: 600 },
      epochNet: { fontSize: '11.5px', color: C.dim, marginTop: '2px' },
      entry: { padding: '10px 0 10px 12px', borderLeft: `2px solid ${C.line}` },
      entryTitle: { fontSize: '13px', fontWeight: 600, margin: '0 0 2px' },
      meta: { fontSize: '11.5px', color: C.dim, margin: '1px 0' },
      deltaBox: { display: 'flex', gap: '14px', flexWrap: 'wrap', margin: '6px 0', padding: '7px 10px', background: C.bg2, borderRadius: '6px' },
      deltaItem: { fontSize: '12px' },
      deltaNum: { fontSize: '14px', fontWeight: 600, fontFamily: mono },
      policy: { padding: '10px 0', borderTop: `1px solid ${C.line}` },
      polTitle: { fontSize: '13px', fontWeight: 600, margin: '0 0 3px' },
      line: { margin: '1px 0', fontSize: '12px', color: C.dim },
      label: { color: C.dim, marginRight: '4px' },
    }

    // ---------- 目录 ----------
    const DIR_KEY = 'figurewright:project-dir'
    function loadDir() { try { return localStorage.getItem(DIR_KEY) || '' } catch { return '' } }
    function saveDir(v) { try { localStorage.setItem(DIR_KEY, v) } catch { /* ignore */ } }
    function withDir(path) {
      const dir = (loadDir() || '').trim()
      if (!dir) return path
      return path + (path.includes('?') ? '&' : '?') + 'dir=' + encodeURIComponent(dir)
    }
    function withLang(path, lang) {
      const withDirPath = withDir(path)
      return withDirPath + (withDirPath.includes('?') ? '&' : '?') + 'lang=' + encodeURIComponent(lang || 'zh')
    }

    async function getJSON(path) {
      const r = await fetch(path, { headers: { accept: 'application/json' }, credentials: 'same-origin' })
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      return await r.json()
    }
    async function postJSON(path, body) {
      const headers = { accept: 'application/json' }
      if (body !== undefined) headers['content-type'] = 'application/json'
      const r = await fetch(path, {
        method: 'POST', headers, credentials: 'same-origin',
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      })
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      return await r.json()
    }

    function Dot(ok) {
      return h('span', { style: { color: ok === true ? C.ok : ok === false ? C.bad : C.idle, width: '14px', flex: 'none' } }, ok === true ? '●' : ok === false ? '●' : '○')
    }

    const LABELS = {
      zh: {
        kind: { baseline: '第一次记录', breakthrough: '突破', correction: '被纠正', guard: '新增检查', regression: '退步' },
        stage: { pre_model: '动手前', mid_model: '建模中', post_validate: '核对时', on_error: '出错时' },
        enforce: { must: '必须照做', should: '建议这么做', note: '仅供参考' },
        origin: { 'engineer-correction': '工程师纠正', 'reference-diff': '与参照模型比对发现', 'agent-self-discovery': '自主发现', 'supplier-model': '参照模型给出' },
        part: { relay: '继电器', contactor: '接触器', display: '显示屏', sensor: '传感器', terminal: '接线端子', busbar: '铜排', connector: '接插件', housing: '壳体', module: '模块', other: '其他' },
        draw: { dimensioned: '三视图带尺寸标注', outline: '只有外形图', 'outline+render': '外形图加渲染图', 'spec-table': '只有规格表没有图', none: '' },
        lane: { read: '看图纸', structure: '推断内部结构', primitive: '选形状画法', dimension: '量尺寸', boolean: '合并与挖空', verify: '检验' },
      },
      en: {
        kind: { baseline: 'First record', breakthrough: 'Breakthrough', correction: 'Correction', guard: 'New check', regression: 'Regression' },
        stage: { pre_model: 'Before modeling', mid_model: 'While modeling', post_validate: 'On verification', on_error: 'On error' },
        enforce: { must: 'Must follow', should: 'Recommended', note: 'For reference' },
        origin: { 'engineer-correction': 'Engineer correction', 'reference-diff': 'Reference comparison', 'agent-self-discovery': 'Self-discovered', 'supplier-model': 'From reference model' },
        part: { relay: 'Relay', contactor: 'Contactor', display: 'Display', sensor: 'Sensor', terminal: 'Terminal block', busbar: 'Busbar', connector: 'Connector', housing: 'Housing', module: 'Module', other: 'Other' },
        draw: { dimensioned: 'Dimensioned three-view drawing', outline: 'Outline drawing only', 'outline+render': 'Outline + render', 'spec-table': 'Spec table only (no drawing)', none: '' },
        lane: { read: 'Read drawing', structure: 'Infer internal structure', primitive: 'Choose primitives', dimension: 'Read dimensions', boolean: 'Combine / cut', verify: 'Verify' },
      },
    }
    const labelsFor = (lang) => LABELS[lang] || LABELS.zh
    const KIND_COLOR = (kind) => ({
      baseline: C.idle, breakthrough: C.ok, correction: C.warn, guard: C.brand, regression: C.bad,
    }[kind] || C.dim)

    // 只翻译结构化枚举；日志/策略正文由写入方写人话，保留原文不自动翻译。
    const pick = (g, v, lang = 'zh') => (labelsFor(lang)[g] || {})[v] || v || ''

    function fmtDelta(d) {
      const arrow = d.direction === 'lower-better' ? '↓' : '↑'
      return `${d.before === null || d.before === undefined ? '—' : d.before} → ${d.after}${d.unit ? ' ' + d.unit : ''} ${arrow}`
    }

    function fmtDuration(seconds, lang = 'zh') {
      const s = Math.max(0, Math.round(Number(seconds) || 0))
      const m = Math.floor(s / 60)
      return m > 0
        ? tr(lang, `${m} 分 ${s % 60} 秒`, `${m} min ${s % 60} s`)
        : tr(lang, `${s} 秒`, `${s} s`)
    }
    function autoMirrorLabel(network, lang = 'zh') {
      if (!network) return tr(lang, '检测中…', 'Detecting…')
      return network.recommended === 'default'
        ? tr(lang, '默认 PyPI', 'Default PyPI')
        : tr(lang, '国内镜像', 'China mirror')
    }
    function mirrorLabel(mirror, lang = 'zh') {
      if (!mirror) return ''
      const chosen = mirror.chosen || (String(mirror.indexUrl || '').includes('tuna') ? 'cn' : 'default')
      if (lang === 'en') return chosen === 'cn' ? 'China mirror (Tsinghua TUNA)' : 'Default PyPI'
      return mirror.label || (chosen === 'cn' ? '国内镜像（清华 TUNA）' : '默认 PyPI')
    }
    function fmtEstimate(est, lang = 'zh') {
      if (!est) return ''
      if (lang === 'en') {
        if (Number.isFinite(est.minSeconds) && Number.isFinite(est.maxSeconds)) {
          return `about ${Math.round(est.minSeconds / 60)}–${Math.round(est.maxSeconds / 60)} min`
        }
        return est.labelEn || 'a few minutes'
      }
      return est.label || '几分钟'
    }
    function mirrorHintText(mode, network, lang = 'zh') {
      if (!network) return ''
      if (mode === 'auto') return (lang === 'en' ? network.hintEn : network.hint) || ''
      if (mode === 'default') {
        return network.proxyDetected
          ? (lang === 'en' ? (network.hintEn || 'A proxy was detected; Default PyPI is recommended.') : (network.hint || '已检测到代理，默认走 PyPI 即可'))
          : tr(lang, '未检测到 Clash 或系统代理：默认 PyPI 可能较慢，建议改用国内镜像',
            'No Clash or system proxy detected: Default PyPI may be slow; the China mirror is recommended.')
      }
      if (mode === 'cn') {
        return network.proxyDetected
          ? tr(lang, '当前检测到 Clash/代理：如下载变慢，可切回默认 PyPI',
            'A Clash/proxy is detected: if downloads are slow, switch back to Default PyPI.')
          : (lang === 'en' ? (network.hintEn || 'China mirror (Tsinghua TUNA) selected; usually faster on mainland China networks.') : (network.hint || '已选国内镜像（清华 TUNA）'))
      }
      return ''
    }

    // 安装中的进度面板：阶段 n/7、百分比条、pip 当前动作、已用/预计剩余时间。
    function InstallProgress({ job, lang = 'zh' }) {
      if (!job || job.state !== 'running') return null
      const p = job.progress || {}
      const percent = Math.max(0, Math.min(100, Math.round(Number(p.percent) || 0)))
      const label = p.label || tr(lang, '正在安装…', 'Installing…')
      const stepText = p.step && p.totalSteps ? tr(lang, `第 ${p.step}/${p.totalSteps} 步 · `, `Step ${p.step}/${p.totalSteps} · `) : ''
      const est = job.estimate || {}
      const parts = [tr(lang, `预计全程 ${fmtEstimate(est, lang)}`, `Estimated total: ${fmtEstimate(est, lang)}`)]
      if (job.elapsedSeconds !== undefined) parts.push(tr(lang, `已用 ${fmtDuration(job.elapsedSeconds, lang)}`, `Elapsed ${fmtDuration(job.elapsedSeconds, lang)}`))
      if (job.etaSeconds !== undefined && job.etaSeconds !== null) parts.push(tr(lang, `预计还需约 ${fmtDuration(job.etaSeconds, lang)}`, `About ${fmtDuration(job.etaSeconds, lang)} remaining`))
      const detail = p.detail ? String(p.detail).replace(/\s+/g, ' ').slice(0, 160) : ''
      return h('div', { style: { marginTop: '10px', padding: '10px 12px', border: `1px solid ${C.line}`, borderRadius: '6px', background: C.bg2 } },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', gap: '10px', fontSize: '12.5px' } },
          h('span', null, stepText + label),
          h('strong', null, `${percent}%`)),
        h('div', { style: { height: '8px', marginTop: '7px', borderRadius: '4px', background: C.bg0, overflow: 'hidden' } },
          h('div', { style: { height: '100%', width: `${percent}%`, borderRadius: '4px', background: C.brand, transition: 'width 0.6s ease' } })),
        detail ? h('div', { style: { ...S.sub, margin: '7px 0 0', fontSize: '11.5px', fontFamily: mono, wordBreak: 'break-all' } }, detail) : null,
        h('div', { style: { ...S.sub, margin: '7px 0 0', fontSize: '11.5px' } }, `${parts.join(' · ')}${tr(lang, '（实际取决于网速）', ' (depends on network speed)')}`),
      )
    }

    // 安装结果：成功/失败原因 + 失败的步骤尾部输出。早期失败时 steps 为空，
    // 过去只渲染 steps，导致页面只剩「安装未完成」和一个空框。
    function InstallResult({ job, lang = 'zh' }) {
      if (!job || job.state === 'idle' || job.state === 'running') return null
      const result = job.result || {}
      const steps = Array.isArray(result.steps) ? result.steps : []
      const reason = job.error || result.reason
      const failed = job.state !== 'done'
      const mirror = job.mirror || result.mirror
      return h('div', null,
        h('div', { style: { ...S.sub, marginTop: '10px', color: failed ? C.warn : C.ok } }, failed ? tr(lang, '安装未完成', 'Installation incomplete') : tr(lang, '安装完成', 'Installation complete')),
        mirror ? h('div', { style: { ...S.sub, margin: '6px 0 0', fontSize: '11.5px' } }, tr(lang, `下载源：${mirrorLabel(mirror, lang)}`, `Download source: ${mirrorLabel(mirror, lang)}`)) : null,
        reason ? h('pre', { style: { ...S.pre, ...(failed ? { color: C.bad } : {}) } }, failed ? tr(lang, `原因：${reason}`, `Reason: ${reason}`) : reason) : null,
        failed && !reason ? h('div', { style: { ...S.sub, marginTop: '6px' } }, tr(lang, '未返回失败原因：请查看下面的步骤输出或 DSH 日志。', 'No failure reason was returned: see the step output below or the DSH logs.')) : null,
        result.helpUrl ? h('div', { style: { ...S.sub, marginTop: '6px' } },
          tr(lang, '参考：', 'Reference: '), h('a', { href: result.helpUrl, target: '_blank', rel: 'noreferrer', style: { color: C.brand } }, result.helpUrl)) : null,
        steps.length ? h('pre', { style: S.pre }, steps.map((s) => {
          const head = `${s.code === 0 ? '✓' : '✗'} ${s.label}\n    ${s.command}`
          if (s.code === 0 || !s.output) return head
          const tail = String(s.output).trimEnd().split(/\r?\n/).slice(-12).join('\n')
          return tail ? `${head}\n    ${tail.replace(/\n/g, '\n    ')}` : head
        }).join('\n')) : null)
    }

    // ---------- 1. 环境 ----------
    function EnvCard({ lang }) {
      const [env, setEnv] = useState(null)
      const [err, setErr] = useState(null)
      const [busy, setBusy] = useState(false)
      const [job, setJob] = useState(null)
      const [showCmd, setShowCmd] = useState(false)
      const [cmd, setCmd] = useState(null)
      const [mirrorMode, setMirrorMode] = useState('auto')
      const timer = useRef(null)

      const load = async () => {
        setErr(null)
        try { setEnv(await getJSON(withLang('/dsh-cad/api/env', lang))) }
        catch (e) { setErr(tr(lang, `读取环境失败：${e.message}（插件可能刚更新，请刷新页面）`, `Failed to read the environment: ${e.message} (the plugin may have just updated; try refreshing the page)`)) }
      }
      useEffect(() => { load() }, [lang])

      useEffect(() => {
        if (!job || job.state !== 'running') {
          if (timer.current) { clearInterval(timer.current); timer.current = null }
          return undefined
        }
        timer.current = setInterval(async () => {
          try {
            const j = await getJSON(withDir('/dsh-cad/api/install/status'))
            setJob(j)
            if (j.state !== 'running') { clearInterval(timer.current); timer.current = null; load() }
          } catch { /* keep polling */ }
        }, 1000)
        return () => { if (timer.current) { clearInterval(timer.current); timer.current = null } }
      }, [job])

      const running = job && job.state === 'running'
      const network = env && env.network
      const mirrorAdvice = mirrorHintText(mirrorMode, network, lang)

      return h('div', { style: S.card },
        h('div', { style: S.h2 }, tr(lang, '建模环境', 'Modeling environment')),
        h('div', { style: S.sub }, tr(lang, 'Python + OpenCascade。缺哪项都会标出来。', 'Python + OpenCascade. Anything missing is flagged.')),
        err ? h('div', { style: { color: C.bad, fontSize: '12px', marginBottom: '8px' } }, err) : null,
        !env ? h('div', { style: S.empty }, tr(lang, '正在读取…', 'Loading…')) : h('div', null,
          h('div', { style: S.row }, Dot(env.python && env.python.found), h('span', { style: S.name }, 'Python'), h('span', { style: S.val }, (env.python && (env.python.version || env.python.reason)) || tr(lang, '未找到', 'Not found'))),
          h('div', { style: S.row }, Dot(env.ocp && env.ocp.ok), h('span', { style: S.name }, 'OCP'), h('span', { style: S.val }, (env.ocp && (env.ocp.ok ? env.ocp.version : (env.ocp.reason || tr(lang, '未安装', 'Not installed')))) || '—')),
          h('div', { style: S.row }, Dot(env.numpy && env.numpy.ok), h('span', { style: S.name }, 'numpy'), h('span', { style: S.val }, (env.numpy && (env.numpy.ok ? env.numpy.version : tr(lang, '未安装（只影响出图）', 'Not installed (rendering only)'))) || '—')),
          h('div', { style: S.row }, Dot(env.pymupdf && env.pymupdf.ok), h('span', { style: S.name }, 'pymupdf'), h('span', { style: S.val }, (env.pymupdf && (env.pymupdf.ok ? tr(lang, '已安装', 'Installed') : tr(lang, '未安装（只影响 PDF 抽取）', 'Not installed (PDF extraction only)'))) || '—')),
          h('div', { style: { marginTop: '10px', padding: '7px 10px', borderRadius: '6px', fontSize: '12.5px', background: C.bg2, color: env.ready ? C.ok : C.warn } },
            env.ready ? tr(lang, '可以开始建模', 'Ready to model') : tr(lang, '缺少 OCP 内核，建议点「一键安装」', 'The OCP kernel is missing. Click “One-click install”.')),
        ),
        h('div', { style: { ...S.row, marginTop: '12px', gap: '8px' } },
          h('span', { style: { fontSize: '12.5px', color: C.dim, width: '56px', flex: 'none' } }, tr(lang, '下载源', 'Source')),
          h('select', {
            style: { ...S.input, flex: '0 1 300px', minWidth: '230px', padding: '5px 8px', opacity: (busy || running) ? 0.6 : 1 },
            value: mirrorMode,
            disabled: busy || running,
            onChange: (e) => { setMirrorMode(e.target.value); setCmd(null); setShowCmd(false) },
          },
            h('option', { value: 'auto' }, tr(lang, `自动推荐（当前：${autoMirrorLabel(network, lang)}）`, `Auto (recommended) · current: ${autoMirrorLabel(network, lang)}`)),
            h('option', { value: 'default' }, tr(lang, '默认 PyPI', 'Default PyPI')),
            h('option', { value: 'cn' }, tr(lang, '国内镜像（清华 TUNA）', 'China mirror (Tsinghua TUNA)')),
          ),
        ),
        mirrorAdvice ? h('div', { style: { ...S.sub, marginTop: '6px', marginBottom: 0, fontSize: '11.5px' } }, mirrorAdvice) : null,
        h('div', { style: S.toolbar },
          h('button', { style: { ...S.btn, ...(busy ? S.btnOff : {}) }, disabled: busy, onClick: async () => { setBusy(true); await load(); setBusy(false) } }, tr(lang, '重新检查', 'Check again')),
          h('button', { style: S.btn, onClick: async () => {
            if (showCmd) { setShowCmd(false); return }
            try {
              const base = withDir('/dsh-cad/api/commands')
              const withMirror = base + (base.includes('?') ? '&' : '?') + 'mirror=' + encodeURIComponent(mirrorMode)
              const url = withMirror + '&lang=' + encodeURIComponent(lang)
              setCmd(await getJSON(url)); setShowCmd(true)
            } catch (e) { setErr(tr(lang, `读取命令失败：${e.message}`, `Failed to read install commands: ${e.message}`)) }
          } }, showCmd ? tr(lang, '收起安装命令', 'Hide install commands') : tr(lang, '查看将执行的命令', 'Show install commands')),
          h('button', {
            style: { ...S.btnPrimary, ...((busy || running) ? S.btnOff : {}) },
            disabled: busy || running,
            onClick: async () => {
              const chosenMirror = mirrorMode === 'auto' ? (network && network.recommended ? network.recommended : 'cn') : mirrorMode
              const sourceLabel = chosenMirror === 'cn' ? tr(lang, '国内镜像（清华 TUNA）', 'China mirror (Tsinghua TUNA)') : tr(lang, '默认 PyPI', 'Default PyPI')
              const confirmText = tr(lang,
                `将在这个项目的 .cadkit/venv 下创建独立 Python 环境，从${sourceLabel}下载安装 cadquery-ocp、vtk、numpy、pymupdf 等（首次约 230 MB，装好约 0.8 GB）。不会改动系统 Python。继续？`,
                `Create an isolated Python environment under this project's .cadkit/venv and download cadquery-ocp, vtk, numpy, pymupdf and their dependencies from ${sourceLabel} (about 230 MB download, about 0.8 GB installed). System Python will not be modified. Continue?`)
              if (!window.confirm(confirmText)) return
              setBusy(true); setErr(null)
              try {
                const j = await postJSON(withDir('/dsh-cad/api/install/start'), { mirror: mirrorMode, lang })
                setJob(j.job || null)
                if (j.ok === false) setErr(j.reason || tr(lang, '已有安装任务在运行', 'An installation is already running'))
              } catch (e) { setErr(tr(lang, `启动安装失败：${e.message}`, `Failed to start installation: ${e.message}`)) }
              setBusy(false)
            },
          }, running ? tr(lang, '安装中…', 'Installing…') : tr(lang, '一键安装', 'One-click install')),
        ),
        showCmd && cmd ? h('pre', { style: S.pre }, [
          tr(lang, `下载源：${mirrorLabel(cmd.mirror, lang)}${cmd.estimate ? ` · 预计 ${fmtEstimate(cmd.estimate, lang)}` : ''}`,
            `Source: ${mirrorLabel(cmd.mirror, lang)}${cmd.estimate ? ` · estimated ${fmtEstimate(cmd.estimate, lang)}` : ''}`),
          ...(cmd.steps || []),
        ].join('\n')) : null,
        h(InstallProgress, { job, lang }),
        job ? h(InstallResult, { job, lang }) : null,
      )
    }

    // ---------- 2. 进化日志 ----------
    function LogCard({ snap, refresh, lang }) {
      const k = (snap && snap.kpi) || null
      const epochs = (snap && snap.epochs) || []
      const modeling = []
      for (const g of epochs) for (const e of g.items) if (e.domain !== 'engineering') modeling.push(e)
      const labels = labelsFor(lang)

      return h('div', { style: S.card },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' } },
          h('div', null,
            h('div', { style: S.h2 }, tr(lang, '建模能力进化日志', 'Modeling evolution log')),
            h('div', { style: S.sub }, tr(lang, '这个插件在建模上变强了多少 —— 每条都带量化对照，不是开发者的改动记录。', 'How much stronger this plugin has become at modeling — every entry comes with quantitative evidence, not a developer changelog.'))),
          h('button', { style: S.btn, onClick: refresh }, tr(lang, '刷新', 'Refresh'))),

        k ? h('div', { style: S.grid },
          h('div', { style: S.cell },
            h('div', { style: { ...S.num, color: k.bestP50 !== null ? C.ok : C.dim } }, k.bestP50 !== null ? `${k.bestP50} mm` : '—'),
            h('div', { style: S.lab }, tr(lang, '外形图精度（p50 最好值）', 'Shape accuracy (best p50)'))),
          h('div', { style: S.cell },
            h('div', { style: { ...S.num, color: k.bestCoverage !== null ? C.ok : C.dim } }, k.bestCoverage !== null ? `${k.bestCoverage}%` : '—'),
            h('div', { style: S.lab }, tr(lang, '参考覆盖率（最好值）', 'Reference coverage (best)'))),
          h('div', { style: S.cell },
            h('div', { style: S.num }, String(k.modelingTotal)),
            h('div', { style: S.lab }, tr(lang, `建模进化记录 · ${k.epochs} 个攻坚批次`, `Modeling entries · ${k.epochs} ${k.epochs === 1 ? 'epoch' : 'epochs'}`))),
          h('div', { style: S.cell },
            h('div', { style: S.num }, `${k.policies.active}/${k.policies.total}`),
            h('div', { style: S.lab }, tr(lang, `能力库启用 · ${k.policies.auto} 条已自动化`, `Policies enabled · ${k.policies.auto} automated`))),
        ) : null,

        modeling.length === 0 ? h('div', { style: S.empty }, tr(lang, '还没有进化记录。让图匠建一个模型、并在过程中纠正它，它就会自己记下这次学到的东西。',
          'No evolution entries yet. Build a model with Figurewright and correct it along the way; it will record what it learned.'))
          : epochs.map((g) => {
            const items = g.items.filter((e) => e.domain !== 'engineering')
            if (!items.length) return null
            const net = g.netDelta || []
            return h('div', { key: g.epoch || g.label },
              h('div', { style: S.epochHead },
                h('div', { style: S.epochTitle }, g.epoch ? `${g.label}` : g.label),
                net.length
                  ? h('div', { style: S.epochNet }, tr(lang, '净收益：', 'Net gain: ') + net.map((d) => `${d.metric} ${d.before}→${d.after}${d.unit}`).join('　'))
                  : h('div', { style: S.epochNet }, tr(lang, `${items.length} 条记录`, `${items.length} ${items.length === 1 ? 'entry' : 'entries'}`))),
              items.map((e) => h('div', { key: e.id, style: { ...S.entry, borderLeftColor: KIND_COLOR(e.kind) } },
                h('div', { style: { ...S.meta, color: KIND_COLOR(e.kind), fontWeight: 600 } },
                  `${labels.kind[e.kind] || e.kind} · ${labels.lane[e.lane] || e.lane}`),
                h('div', { style: S.entryTitle }, e.title),
                h('div', { style: S.meta },
                  [e.part && e.part.name, e.part && e.part.type !== 'other' ? pick('part', e.part.type, lang) : '', e.drawing && e.drawing.kind !== 'none' ? (labels.draw[e.drawing.kind] || e.drawing.kind) : ''].filter(Boolean).join(' · ')),
                e.problem && e.problem.symptom ? h('div', { style: S.line }, h('span', { style: S.label }, tr(lang, '现象', 'Symptom')), e.problem.symptom) : null,
                e.problem && e.problem.rootCause ? h('div', { style: S.line }, h('span', { style: S.label }, tr(lang, '根因', 'Root cause')), e.problem.rootCause) : null,
                e.change && e.change.to ? h('div', { style: S.line }, h('span', { style: S.label }, tr(lang, '改为', 'Changed to')), e.change.to) : null,
                (e.delta || []).length ? h('div', { style: S.deltaBox },
                  e.delta.map((d, i) => h('div', { key: i, style: S.deltaItem },
                    h('div', { style: S.deltaNum }, fmtDelta(d)),
                    h('div', { style: { fontSize: '10.5px', color: C.dim } }, d.metric)))) : null,
                e.measurement ? h('div', { style: { ...S.meta, fontFamily: mono, fontSize: '10.5px' } },
                  tr(lang, '怎么量的：', 'How measured: ') + `${(e.measurement && [e.measurement.tool, e.measurement.ref].filter(Boolean).join(' · ')) || '—'}`) : null,
                e.lesson ? h('div', { style: S.line }, h('span', { style: S.label }, tr(lang, '结论', 'Lesson')), e.lesson) : null,
                h('div', { style: { marginTop: '4px' } },
                  h('span', { style: S.tag }, tr(lang, `${e.evidence} 级`, `Level ${e.evidence}`)),
                  h('span', { style: S.tag }, e.attribution && e.attribution.by === 'engineer' ? tr(lang, '工程师纠正', 'Engineer correction') : tr(lang, '自发现', 'Self-discovered')),
                  (e.promotedTo || []).length ? h('span', { style: { ...S.tag, color: C.ok, borderColor: C.ok } }, tr(lang, `已沉淀 ${e.promotedTo.length} 条策略`, `Promoted ${e.promotedTo.length} ${e.promotedTo.length === 1 ? 'policy' : 'policies'}`)) : null,
                  (e.tags || []).map((t, i) => h('span', { key: i, style: S.tag }, t))),
              )),
            )
          }),

        k && k.engineeringTotal ? h('div', { style: { ...S.sub, marginTop: '12px', fontSize: '11px' } },
          tr(lang, `另有 ${k.engineeringTotal} 条插件自身的工程修补记录已隔离，不计入建模能力。`, `${k.engineeringTotal} plugin engineering entries are kept separate and not counted toward modeling capability.`)) : null,
      )
    }

    // ---------- 3. 能力库 ----------
    function PolicyCard({ snap, refresh, lang }) {
      const [q, setQ] = useState('')
      const [matched, setMatched] = useState(null)
      const policies = (snap && snap.policies) || []
      const labels = labelsFor(lang)

      const doSearch = async (text) => {
        if (!text) { setMatched(null); return }
        try {
          const r = await getJSON(withDir('/dsh-cad/api/evolution?q=' + encodeURIComponent(text)))
          setMatched((r.matched || []).map((x) => x.policy))
        } catch { setMatched([]) }
      }
      const list = matched !== null ? matched : policies.filter((p) => p.status === 'active')
      const byLane = {}
      for (const p of list) (byLane[p.lane] = byLane[p.lane] || []).push(p)

      return h('div', { style: S.card },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' } },
          h('div', null,
            h('div', { style: S.h2 }, tr(lang, '能力库', 'Policy library')),
            h('div', { style: S.sub }, tr(lang, '工程师纠正过的问题，沉淀成「这类零件该怎么做」的规则。下次开工前先查。',
              'Problems corrected by engineers become reusable rules for how to handle this kind of part. Check them before the next job.'))),
          h('button', { style: S.btn, onClick: refresh }, tr(lang, '刷新', 'Refresh'))),

        h('div', { style: { ...S.toolbar, marginTop: '6px' } },
          h('input', {
            style: S.input, value: q, placeholder: tr(lang, '按关键词或报错信息搜（如：solids、底座、卡扣）', 'Search by keyword or error (e.g. solids, base, clip)'),
            onChange: (e) => setQ(e.target.value),
            onKeyDown: (e) => { if (e.key === 'Enter') doSearch(q) },
          }),
          h('button', { style: S.btn, onClick: () => doSearch(q) }, tr(lang, '搜索', 'Search')),
          h('button', { style: S.btn, onClick: () => { setQ(''); setMatched(null) } }, tr(lang, '重置', 'Reset'))),

        !list.length ? h('div', { style: S.empty }, matched !== null
          ? tr(lang, '没找到相关的做法记录。换个词试试。', 'No matching modeling notes found. Try another keyword.')
          : tr(lang, '能力库还是空的。当你纠正图匠的做法时，它会把这次纠正记下来。', 'The policy library is empty. When you correct Figurewright, it records the correction here.'))
          : Object.entries(byLane).map(([lane, items]) => h('div', { key: lane },
            h('div', { style: { ...S.epochHead, marginTop: '12px' } },
              h('div', { style: S.epochTitle }, `${labels.lane[lane] || lane} (${items.length})`)),
            items.map((p) => h('div', { key: p.id, style: S.policy },
              h('div', { style: { ...S.meta, fontWeight: 600, color: p.checkId ? C.ok : C.dim } },
                `${pick('stage', p.applyAt, lang)} · ${pick('enforce', p.enforcement, lang)}${p.checkId ? tr(lang, ' · 已写进自动检查', ' · Added to automatic checks') : ''}`),
              h('div', { style: S.polTitle }, p.title),
              (p.scope.partTypes || []).length || (p.scope.drawingKinds || []).length
                ? h('div', { style: S.line }, h('span', { style: S.label }, tr(lang, '适用', 'Applies to')),
                  [...(p.scope.partTypes || []).map((v) => pick('part', v, lang)), ...(p.scope.drawingKinds || []).map((d) => labels.draw[d] || d)].join(tr(lang, '、', ', ')))
                : null,
              (p.action.steps || []).length ? h('div', null,
                (p.action.steps || []).map((s, i) => h('div', { key: i, style: { ...S.line, paddingLeft: '10px' } }, `${i + 1}) ${s}`))) : null,
              (p.action.forbidden || []).length ? h('div', { style: { ...S.line, color: C.bad } }, tr(lang, `禁止：${p.action.forbidden.join('；')}`, `Forbidden: ${p.action.forbidden.join('; ')}`)) : null,
              h('div', { style: S.line }, h('span', { style: S.label }, tr(lang, '怎么算做对了', 'Pass criteria')), p.verify.pass),
              h('div', { style: { marginTop: '4px' } },
                h('span', { style: S.tag }, tr(lang, `${p.confidence} 级`, `Level ${p.confidence}`)),
                h('span', { style: S.tag }, pick('origin', p.origin, lang)),
                p.stats && p.stats.applied ? h('span', { style: S.tag }, tr(lang, `命中 ${p.stats.applied} 次`, `Applied ${p.stats.applied} ${p.stats.applied === 1 ? 'time' : 'times'}`)) : null,
                (p.scope.exemplars || []).map((x, i) => h('span', { key: i, style: S.tag }, x))),
            )),
          )),
      )
    }

    // ---------- 4. 云同步 ----------
    const PROVIDER_OPTIONS = [
      { id: 'jianguoyun', label: '坚果云', labelEn: 'Jianguoyun (Nutstore)', url: 'https://dav.jianguoyun.com/dav/' },
      { id: 'nextcloud', label: 'Nextcloud', labelEn: 'Nextcloud', url: '' },
      { id: 'owncloud', label: 'ownCloud', labelEn: 'ownCloud', url: '' },
      { id: 'custom', label: '自定义 WebDAV', labelEn: 'Custom WebDAV', url: '' },
    ]
    const SYNC_ACTION_EN = { '保存配置': 'Save configuration', '测试连接': 'Test connection', '上传': 'Upload', '下载': 'Download' }

    function SyncCard({ onChanged, lang }) {
      const [st, setSt] = useState(null)
      const [form, setForm] = useState({ provider: 'jianguoyun', url: 'https://dav.jianguoyun.com/dav/', account: '', password: '', remoteDir: 'figurewright-sync' })
      const [busy, setBusy] = useState('')
      const [msg, setMsg] = useState(null)
      const [err, setErr] = useState(null)
      const [showPwd, setShowPwd] = useState(false)
      const act = (key) => tr(lang, key, SYNC_ACTION_EN[key] || key)

      const load = async () => {
        try {
          const s = await getJSON(withDir('/dsh-cad/api/sync'))
          setSt(s)
          setForm((f) => ({
            ...f,
            provider: s.provider || f.provider,
            url: s.url || f.url,
            account: s.account || '',
            password: '',                       // 永不回填，留空即保持原值
            remoteDir: s.remoteDir || f.remoteDir,
          }))
        } catch (e) { setErr(tr(lang, `读取同步状态失败：${e.message}`, `Failed to read sync status: ${e.message}`)) }
      }
      useEffect(() => { load() }, [])

      const post = async (path, payload) => {
        const r = await fetch(withDir(path), {
          method: 'POST',
          headers: { 'content-type': 'application/json', accept: 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify(payload || {}),
        })
        if (!r.ok) throw new Error(`HTTP ${r.status}`)
        return await r.json()
      }

      const run = async (label, fn) => {
        setBusy(label); setMsg(null); setErr(null)
        try { await fn() } catch (e) { setErr(tr(lang, `${label}失败：${e.message}`, `${act(label)} failed: ${e.message}`)) } finally { setBusy('') }
      }

      const doSave = () => run('保存配置', async () => {
        const r = await post('/dsh-cad/api/sync/config', form)
        if (!r.ok) { setErr(r.reason || tr(lang, '保存失败', 'Save failed')); return }
        setMsg(tr(lang, '配置已保存', 'Configuration saved'))
        await load()
      })

      const doTest = () => run('测试连接', async () => {
        const r = await post('/dsh-cad/api/sync/test', form)
        if (r.ok) setMsg(tr(lang, '连接正常', 'Connection OK') + (r.note ? `: ${r.note}` : ''))
        else setErr(r.reason + (r.hint ? `（${r.hint}）` : ''))
      })

      const doUpload = () => run('上传', async () => {
        if (!window.confirm(tr(lang, '用本地数据覆盖云端？覆盖前会在云端留一份带时间戳的备份。', 'Overwrite the cloud copy with local data? A timestamped backup will be kept in the cloud first.'))) return
        const r = await post('/dsh-cad/api/sync/upload', form)
        if (!r.ok) { setErr(r.reason || tr(lang, '上传失败', 'Upload failed')); return }
        setMsg(tr(lang, `已上传 ${Math.round((r.bytes || 0) / 1024)} KB${r.backup ? '（旧版本已备份）' : ''}`,
          `Uploaded ${Math.round((r.bytes || 0) / 1024)} KB${r.backup ? ' (previous version backed up)' : ''}`))
        await load(); onChanged && onChanged()
      })

      const doDownload = () => run('下载', async () => {
        const r = await post('/dsh-cad/api/sync/download', form)
        if (!r.ok) { setErr(r.reason || tr(lang, '下载失败', 'Download failed')); return }
        setMsg(tr(lang, `已合并：新增日志 ${r.addedLog} 条、新增策略 ${r.addedPol} 条、更新 ${r.updatedPol} 条。本地共 ${r.totals.log} 条日志 / ${r.totals.policies} 条策略。`,
          `Merged: ${r.addedLog} new log entries, ${r.addedPol} new policies, ${r.updatedPol} updated. Local total: ${r.totals.log} log entries / ${r.totals.policies} policies.`))
        await load(); onChanged && onChanged()
      })

      const pickProvider = (id) => {
        const p = PROVIDER_OPTIONS.find((x) => x.id === id)
        setForm((f) => ({ ...f, provider: id, url: p && p.url ? p.url : f.url }))
      }

      const lastAt = st && st.lastSyncAt ? new Date(st.lastSyncAt).toLocaleString(lang === 'en' ? 'en-US' : 'zh-CN') : tr(lang, '从未同步', 'Never')

      return h('div', { style: S.card },
        h('div', { style: S.h2 }, tr(lang, '云同步', 'Cloud sync')),
        h('div', { style: S.sub }, tr(lang, '把「建模能力进化日志」和「能力库」通过 WebDAV 同步到坚果云等服务，换机器也能接着用。',
          'Sync the modeling evolution log and policy library through WebDAV (Nutstore/Jianguoyun or any compatible service) so you can continue on another machine.')),
        err ? h('div', { style: { color: C.bad, fontSize: '12px', marginBottom: '8px' } }, err) : null,
        msg ? h('div', { style: { color: C.ok, fontSize: '12px', marginBottom: '8px' } }, msg) : null,

        h('div', { style: { display: 'grid', gridTemplateColumns: '110px 1fr', gap: '8px 10px', alignItems: 'center', maxWidth: '620px' } },
          h('span', { style: { fontSize: '12.5px', color: C.dim } }, tr(lang, '服务商', 'Provider')),
          h('select', {
            style: { ...S.input, minWidth: '200px' }, value: form.provider,
            onChange: (e) => pickProvider(e.target.value),
          }, PROVIDER_OPTIONS.map((o) => h('option', { key: o.id, value: o.id }, lang === 'en' ? o.labelEn : o.label))),

          h('span', { style: { fontSize: '12.5px', color: C.dim } }, tr(lang, '服务器地址', 'Server URL')),
          h('input', { style: S.input, value: form.url, placeholder: 'https://dav.jianguoyun.com/dav/',
            onChange: (e) => setForm((f) => ({ ...f, url: e.target.value })) }),

          h('span', { style: { fontSize: '12.5px', color: C.dim } }, tr(lang, '账户', 'Account')),
          h('input', { style: S.input, value: form.account, placeholder: tr(lang, '登录邮箱', 'Login email'),
            onChange: (e) => setForm((f) => ({ ...f, account: e.target.value })) }),

          h('span', { style: { fontSize: '12.5px', color: C.dim } }, tr(lang, '应用密码', 'App password')),
          h('div', { style: { display: 'flex', gap: '8px' } },
            h('input', { style: S.input, type: showPwd ? 'text' : 'password', value: form.password,
              placeholder: st && st.hasPassword
                ? tr(lang, '已保存，留空表示不修改', 'Saved; leave blank to keep it unchanged')
                : tr(lang, '坚果云要在「安全选项」里生成应用密码', 'In Nutstore, create an app password under Security options'),
              onChange: (e) => setForm((f) => ({ ...f, password: e.target.value })) }),
            h('button', { style: S.btn, onClick: () => setShowPwd((v) => !v) }, showPwd ? tr(lang, '隐藏', 'Hide') : tr(lang, '显示', 'Show'))),

          h('span', { style: { fontSize: '12.5px', color: C.dim } }, tr(lang, '远程目录', 'Remote folder')),
          h('input', { style: S.input, value: form.remoteDir, placeholder: 'figurewright-sync',
            onChange: (e) => setForm((f) => ({ ...f, remoteDir: e.target.value })) }),
        ),

        h('div', { style: { ...S.sub, marginTop: '10px', marginBottom: 0, fontSize: '11.5px' } },
          tr(lang,
            `上次同步：${lastAt}　本地：${st && st.localCounts ? `${st.localCounts.log} 条日志 / ${st.localCounts.policies} 条策略` : '还没有数据'}　配置文件：${(st && st.configFile) || '—'}`,
            `Last sync: ${lastAt} · Local: ${st && st.localCounts ? `${st.localCounts.log} log entries / ${st.localCounts.policies} policies` : 'no data yet'} · Config file: ${(st && st.configFile) || '—'}`)),

        h('div', { style: S.toolbar },
          h('button', { style: { ...S.btn, ...(busy ? S.btnOff : {}) }, disabled: !!busy, onClick: doTest }, busy === '测试连接' ? tr(lang, '测试中…', 'Testing…') : act('测试连接')),
          h('button', { style: { ...S.btn, ...(busy ? S.btnOff : {}) }, disabled: !!busy, onClick: doSave }, busy === '保存配置' ? tr(lang, '保存中…', 'Saving…') : act('保存配置')),
        ),
        h('div', { style: S.toolbar },
          h('button', { style: { ...S.btnPrimary, ...(busy ? S.btnOff : {}) }, disabled: !!busy, onClick: doUpload }, busy === '上传' ? tr(lang, '上传中…', 'Uploading…') : tr(lang, '上传到云端', 'Upload to cloud')),
          h('button', { style: { ...S.btn, ...(busy ? S.btnOff : {}) }, disabled: !!busy, onClick: doDownload }, busy === '下载' ? tr(lang, '下载中…', 'Downloading…') : tr(lang, '从云端下载（合并）', 'Download from cloud (merge)')),
        ),
        h('div', { style: { ...S.sub, marginTop: '8px', marginBottom: 0, fontSize: '11px' } },
          tr(lang,
            '上传＝用本地覆盖云端（覆盖前云端留一份带时间戳备份）；下载＝把云端**合并**进本地，不会丢你本地的记录。',
            'Upload overwrites the cloud copy (a timestamped cloud backup is made first). Download merges the cloud copy into local data and never discards local records.')),
      )
    }

    // ---------- 顶部：目录 + 新建会话 ----------
    function Header({ onStart, canStart, lang }) {
      const [dir, setDir] = useState(loadDir())
      const [dirty, setDirty] = useState(0)
      const apply = (v) => { setDir(v); saveDir(v); setDirty((x) => x + 1) }
      return h('div', { style: { ...S.card, padding: '12px 16px' } },
        h('div', { style: { display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' } },
          h('span', { style: { fontSize: '12.5px', color: C.dim } }, tr(lang, '项目目录', 'Project folder')),
          h('input', {
            style: { ...S.input, minWidth: '260px' }, value: dir,
            placeholder: tr(lang, '留空则用 DSH 进程目录；建议填你的项目绝对路径', 'Leave blank to use the DSH process directory; an absolute project path is recommended'),
            onChange: (e) => setDir(e.target.value),
            onKeyDown: (e) => { if (e.key === 'Enter') apply(dir) },
          }),
          h('button', { style: S.btn, onClick: () => apply(dir) }, tr(lang, '应用', 'Apply')),
          h('div', { style: { flex: 1 } }),
          h('button', {
            style: { ...S.btnPrimary, ...(canStart ? {} : S.btnOff) },
            disabled: !canStart,
            onClick: onStart,
            title: canStart ? tr(lang, '用「图匠」preset 新建一个只做建模的会话', 'Start a modeling-only session with the Figurewright preset') : tr(lang, '当前客户端不支持启动会话', 'This client cannot start sessions'),
          }, tr(lang, '新建图纸建模会话', 'New drawing session')),
        ),
        h('div', { style: { ...S.sub, marginTop: '6px', marginBottom: 0, fontSize: '11px' } },
          tr(lang,
            '环境装在 <项目>/.cadkit/venv；日志与能力库保存在数据根（Windows 默认 %LOCALAPPDATA%\\figurewright）。新建的会话只启用 CAD 工具，外部对话不受影响。',
            'The environment is installed under <project>/.cadkit/venv; logs and the policy library live in the data root (default %LOCALAPPDATA%\\figurewright on Windows). New sessions enable only CAD tools and do not affect other chats.')),
      )
    }

    // ---------- 页面 ----------
    function FigurewrightPage(props) {
      const startSession = props && props.startFigurewrightSession
      const [snap, setSnap] = useState(null)
      const [err, setErr] = useState(null)
      const [tab, setTab] = useState('log')
      const [rev, setRev] = useState(0)
      const [lang, setLangState] = useState(loadLang())
      const changeLang = (next) => { const v = next === 'en' ? 'en' : 'zh'; setLangState(v); saveLang(v) }

      const load = async () => {
        setErr(null)
        try { setSnap(await getJSON(withDir('/dsh-cad/api/evolution'))) }
        catch (e) { setErr(tr(lang, `读取失败：${e.message}（插件可能刚更新，请刷新页面）`, `Failed to load: ${e.message} (the plugin may have just updated; try refreshing the page)`)) }
      }
      useEffect(() => { load() }, [rev])
      useEffect(() => {
        const id = setInterval(() => setRev((x) => x + 1), 30000)
        return () => clearInterval(id)
      }, [])

      return h('div', { style: S.page },
        h('div', { style: S.pageInner },
        h('div', { style: { marginBottom: '14px', display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px', flexWrap: 'wrap' } },
          h('div', null,
            h('div', { style: S.h1 }, '图匠 Figurewright'),
            h('div', { style: { ...S.sub, marginBottom: 0 } }, tr(lang,
              '供应商只给图纸、不给模型时，按标注尺寸精确建模，无标注处按图片近似。',
              'When a supplier gives you drawings but no 3D model, model precisely from the dimensions and approximate unlabelled areas from the images.'))),
          h('label', { style: { display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', color: C.dim, flex: 'none' } },
            tr(lang, '界面语言', 'Language'),
            h('select', {
              value: lang, onChange: (e) => changeLang(e.target.value),
              style: { ...S.input, flex: 'none', minWidth: '96px', padding: '4px 8px', fontSize: '12px' },
            },
              h('option', { value: 'zh' }, '中文'),
              h('option', { value: 'en' }, 'English')))),

        err ? h('div', { style: { color: C.bad, fontSize: '12px', marginBottom: '10px' } }, err) : null,

        h(Header, { onStart: startSession, canStart: typeof startSession === 'function', lang }),

        h(EnvCard, { lang }),

        h('div', { style: S.tabs },
          h('button', { style: S.tab(tab === 'log'), onClick: () => setTab('log') }, tr(lang, '建模能力进化日志', 'Evolution log')),
          h('button', { style: S.tab(tab === 'lib'), onClick: () => setTab('lib') }, tr(lang, '能力库', 'Policy library')),
          h('button', { style: S.tab(tab === 'sync'), onClick: () => setTab('sync') }, tr(lang, '云同步', 'Cloud sync'))),

        tab !== 'sync' ? h('div', { style: { ...S.sub, marginTop: '-8px', marginBottom: '10px', fontSize: '11px' } },
          tr(lang,
            '新写入的进化日志与策略会跟随你和 Harness 对话时使用的语言；已有记录保持原文，不随界面语言翻译。',
            'New evolution-log and policy entries follow the language you use in your conversation with Harness; existing entries keep their original language and are not translated by the interface language.')) : null,

        tab === 'log'
          ? h(LogCard, { snap, refresh: () => setRev((x) => x + 1), lang })
          : tab === 'lib'
            ? h(PolicyCard, { snap, refresh: () => setRev((x) => x + 1), lang })
            : h(SyncCard, { onChanged: () => setRev((x) => x + 1), lang }),
        ),
      )
    }

    // ---------- 侧边栏图标 ----------
    function PanelIcon({ size = 18, active = false } = {}) {
      const s = Number(size) || 18
      return h('svg', {
        width: s, height: s, viewBox: '0 0 24 24', fill: 'none',
        stroke: 'currentColor', strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round',
        'aria-hidden': true, style: { opacity: active ? 1 : 0.72 },
      },
      h('path', { d: 'M3 5.5h7.5v13H3z' }),
      h('path', { d: 'M10.5 9.5h2.2l2.3-2.3h3.7v11h-8.2z' }),
      h('path', { d: 'M12.7 9.5v11' }),
      h('path', { d: 'M12.7 9.5l2.3-2.3' }))
    }

    return {
      inject: ['slots', 'uiWorkspace'],
      apply(ctx) {
        // 用「图匠」preset 启动会话；startSession 内部会切回对话面板
        const startFigurewrightSession = () => {
          try {
            ctx.uiWorkspace.startSession(undefined, { agentPreset: 'figurewright', clearPreviousDraft: false })
          } catch (e) {
            console.error('[figurewright] startSession failed', e)
          }
        }

        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main',
          key: PANEL_KEY,
          inject: () => ({ startFigurewrightSession }),
        }, FigurewrightPage))

        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist',
          id: PANEL_KEY,
          order: 20,
          label: () => (loadLang() === 'en' ? 'Figurewright' : '图匠'),
        }, PanelIcon))
      },
    }
  },
})

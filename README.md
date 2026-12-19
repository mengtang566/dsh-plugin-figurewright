# Figurewright (图匠)

[English](#english) | [简体中文](#简体中文)

<a id="english"></a>

## English

Figurewright is a drawing-to-3D reconstruction assistant for DeepSeek Harness that builds up modeling experience: it turns mechanical drawings into editable, validated STEP models, quantifies shape deviations against reference models, and turns engineer corrections and tested improvements into searchable, reusable modeling rules.

> Interface language: use the **Language** selector at the top-right of the plugin panel to switch between **中文 / English**. The choice is saved in the browser and only controls the plugin UI. UI labels, hints, install progress and command descriptions switch language. New evolution-log and policy entries are saved in the language you actually use in your conversation with Harness — for example, if you chat in Japanese while the panel is set to English, new entries are written in Japanese. Existing entries keep their original language and are not auto-translated.

![Figurewright plugin panel — English interface](docs/images/ui-en.png)

## Dependency list (what to prepare on another machine)

The JavaScript part of the plugin has **no npm dependencies**; it works as soon as DSH is installed.

The real requirements are in the local Python environment:

| Dependency | Version | Required | Purpose |
|---|---|---|---|
| Python | 3.12.x (tested with 3.12.14) | ✅ | Runs the modeling core |
| `cadquery-ocp` | `7.9.3.1.1` | ✅ | Provides the OpenCascade (OCP) kernel; the only hard dependency |
| `numpy` | any stable version | Optional | Mesh computation for rendering (can be omitted if you do not use `cad_render`) |
| `pymupdf` | any stable version | Optional | PDF drawing extraction (can be omitted if you do not use `cad_probe_pdf`) |

### One-time setup

```powershell
# 1) Prepare Python 3.12.x
#    Python bundled with DSH Desktop is detected automatically (it first reads DSH_PRIMARY_RUNTIME
#    and runtime.json, and works with runtime directory names from different DSH versions).
#    It does not need to be added to PATH, and no system Python is required.
#    The plugin never installs Python itself.

# 2) Create a virtual environment in the project directory
cd <your project directory>
python -m venv .cadkit/venv

# 3) Install the kernel (the only hard dependency)
.cadkit/venv/Scripts/python.exe -m pip install cadquery-ocp==7.9.3.1.1

# 4) Optional: PDF extraction and rendering
.cadkit/venv/Scripts/python.exe -m pip install numpy pymupdf

# 5) Tell the plugin which interpreter to use (three options, highest priority first)
#    a. Environment variable
setx CADKIT_PYTHON "C:\path\to\.cadkit\venv\Scripts\python.exe"
#    b. Write one line to python.path in the data root (recommended; only one line changes per machine)
#       %LOCALAPPDATA%\figurewright\python.path
#       content: C:\path\to\.cadkit\venv\Scripts\python.exe
#    c. Do nothing: keep the venv at .cadkit/venv under the project root
```

**Note**: the plugin has no configurable options (`Config` has been removed), so an interpreter can only be specified in the three ways above. Using `python.path` in the **data root** (not the plugin directory) is recommended: moving to another machine only changes that one line, and plugin upgrades or reinstalls will not overwrite it. `cad_env action=install` writes the path there automatically after installation.

**The plugin package contains code only, never runtime data.** The data root is:

| Platform | Default location |
|---|---|
| Windows | `%LOCALAPPDATA%\figurewright` |
| macOS | `~/Library/Application Support/figurewright` |
| Linux | `$XDG_DATA_HOME/figurewright` (default `~/.local/share/figurewright`) |

Override it with the `FIGUREWRIGHT_DATA` environment variable. The data root contains `python.path`, `evolution.v2.json` (modeling experience and policy library), `webdav.json` (cloud sync settings) and `out/` (default target for products built from inline specs).

Alternatively, put the venv directly at `.cadkit/venv/` under the project root — the plugin will find it automatically.

**The plugin does not install packages on its own.** `cad_setup` only checks; when dependencies are missing it returns copy-ready commands.

### One-click install: download source and progress

- The **Download source** selector on the page offers **Auto (recommended)**, **Default PyPI**, and **China mirror (Tsinghua TUNA)**.
- Auto rule: when a Clash/mihomo process, HTTP(S) proxy environment variables, or a Windows system proxy is detected, it uses Default PyPI; when none is found, it uses the China mirror. The page shows the detection result and a short hint.
- `cad_env action=commands|install` also accepts `mirror: auto | default | cn`.
- During installation the page shows a 7-step progress bar (Check Python → Create venv → Upgrade pip → Install OCP → numpy → pymupdf → Write settings), the current pip action, elapsed time, and an estimated remaining time. Estimates are only a guide; actual time depends on network speed. The first download is roughly 230 MB and the installed environment is roughly 0.8 GB.

## Install the plugin

**Only this one package is needed.** It provides both parts:

| Provided by | Content |
|---|---|
| `./cordis.patch.yml` | The plugin itself (9 tools + HTTP channel + sidebar panel) |
| `./presets/figurewright.patch.yml` | The "Figurewright" agent preset (only CAD tools + a dedicated prompt) |

The preset mounts this package again (`config.role: 'preset-window'`) to restrict its tools, so **there is no need to install a second package**.

The package name is `dsh-plugin-figurewright`; the bundle rows and client module use the same name.

## Install the plugin

Install this directory as a local bundle:

```
plugin_manager  action: install_bundle  target: <absolute path to this directory>
```

Or use the DSH UI: **Plugins** → **Add plugin** → select this directory.

After publishing to npm, install the published package with:

```
plugin_manager  action: install_bundle  target: dsh-plugin-figurewright
```

## Verify the installation

```
cad_setup
```

It should return `ok: true`, show the Python version, and show the read-back result for a 10 mm cube.

Then run a real sample:

```
cad_build  specPath: "<plugin directory>/python/params/prism-test.json"
```

Expected: `status: pass`, 7/7 checks passed.

> Note: this sample spec lives inside the plugin package, so its products are **redirected** to the data root `out/prism-test/` (the returned `note` explains this and `outDir` gives the actual path). Normally, put specs inside your project and products go to `<project root>/out/<name>/`.

**`cad_build` copies the spec to `outDir/<name>.spec.json`**, so a following `cad_validate` can use that path directly without remembering where the original spec was.

You can also pass an **inline spec** (no file needed; `schemaVersion` and `units` are filled automatically):

```
cad_build  spec: { "name": "plate", "primitives": [ { "type": "prism", "x": [-30,30], "y": [-20,20], "z": [0,6], "radius": 3 } ] }
```

Products from an inline spec go to the data root under `out/<name>/` — no longer outside the project in a temporary directory such as `%LOCALAPPDATA%\out\cad-inline-<timestamp>\` as in older versions.

### Restart requirement (important)

The plugin activates immediately after its first installation, but **later changes to `index.js` need a DSH restart** to load the new JS module generation. Changes under `python/` alone do not need a restart (every call starts a new process).

### Verify without restarting (for developers)

```powershell
node test_e2e.mjs     # run the full build → validate → compare chain
node test_plugin.mjs  # list registered tools only
```

`test_e2e.mjs` uses a fake ctx to simulate DSH; its parameters are built inside the script and do not depend on whether the plugin is loaded.

## Spec syntax (primitives)

```json
{"schemaVersion":"1.0","units":"mm","name":"plate","primitives":[...],"expect":{...}}
```

`primitives` are grouped by `phase`; within a group additions run before cuts, and groups execute in `phase` order (`phase` really takes effect).

| Type | Key fields | Description |
|---|---|---|
| `box` | `x` / `y` / `z`, each `[low, high]` | Regular box |
| `stack` | same as box plus `layers` / `gap` / `inset` | Equal-thickness layers separated by gaps; `inset` shrinks each successive layer and may be an array |
| `prism` | `x` / `y` / `z` + `radius` | Rectangle with 2D rounded corners, then extruded |
| `cylinder` | `x`/`y` center, `z` range, `diameter`, optional `diameter2` / `inner_diameter` / `axis` | **Cut by default**; `diameter2` makes a taper, `inner_diameter` makes an annular groove |
| `cone` | same as cylinder, `diameter2` required | Cone / conical frustum |
| `sphere` | `radius` (or `diameter`) + `center` | Sphere |
| `torus` | `radius` + `tube_radius` (optional `center` / `axis`) | Torus |
| `extrude` | `plane` / `axis` / `range` (or `z`) / `section` | Extrude a section; supports circular arcs and multiple loops |
| `loft` | `sections` (each with `plane` / `offset` / `section`) + `ruled` | True loft through at least two closed single-loop sections; smooth by default, `ruled:true` makes ruled surfaces |
| `revolve` | `plane` / `axis` / `angle` / `profile`, optional `center` | Rotate a profile around an in-plane axis, then translate to the given center |
| `pattern` | `mode` (polar/linear) / `count` / `source` + `step` or `center`+`angleStepDeg` | Array; set `operation:"cut"` when cutting holes |
| `slot` | `center` / `length` / `width` / `axis` | Obround slot (cut only) |
| `fillet` | `radius` plus optional `edges` / `onFailure` | Fillet all or selected edges; edges can be selected by axis/center/bbox/length; no match or failure is an error by default |

### Arc sections (true circles)

`bulge = tan(central angle / 4)`; a positive value goes counter-clockwise from the current point to the next. A loop needs at least 2 points.

```json
{"type":"extrude","plane":"xy","axis":"z","range":[0,3],
 "section":[[[56,0,1],[-56,0,1]], [[50.5,0,1],[-50.5,0,1]]]}
```

With two semicircular arcs (`bulge=1`) each for the outer and inner loop: a Φ112/Φ101 ring extruded 3 mm gives **5520.56 mm³**; the same dimensions using a 32-segment polyline give only 5485.16 mm³. Self-intersections report the specific segment number.

### Pattern-cut holes

```json
{"type":"pattern","mode":"polar","count":24,"center":[0,0],"angleStepDeg":15,
 "operation":"cut","source":{"type":"cylinder","x":52.5,"y":0,"z":[-1,4],"diameter":3}}
```

### expect (self-check)

| Key (and aliases) | Meaning |
|---|---|
| `volumeMm3` / `volume` | Volume; tolerances `volumeRelativeTolerance` / `volumeTol` (default 1e-6) |
| `boundsMm` / `bounds` | `{min:[x,y,z], max:[x,y,z]}`; tolerance `lengthToleranceMm` / `toleranceMm` |
| `solidCount` / `solids` | Number of solids |
| `faces` | Number of faces |
| `allowFreeform` | When false, any face other than Plane/Cylinder/Cone/Sphere/Torus fails |

Unrecognized keys are written to `warnings` (no longer silently ignored); a wrong numeric value always fails.

## Tools

| Tool | Purpose |
|---|---|
| `cad_setup` | Environment self-check (Python + OCP + STEP read-back) |
| `cad_env` | Per-item environment check + one-click install (project-local venv, never touches system Python) |
| `cad_evolve` | Modeling evolution log (with quantitative metrics; plugin-code fixes are rejected) |
| `cad_policy` | Policy library: typed, searchable, verifiable rules; consult before starting work |
| `cad_probe_pdf` | Inspect drawing PDFs: page statistics + dimension-page scoring + render selected pages to PNG (automatic conversion to avoid DLP) |
| `cad_build` | spec → STEP + self-check (supports inline specs) |
| `cad_validate` | Re-run self-checks on an existing STEP (optional `csvPath` outputs a dimension comparison CSV) |
| `cad_render` | STEP → view PNGs (Python produces JSON; PowerShell GDI+ writes the files to avoid DLP encryption) |
| `cad_compare` | Compare two STEP files with bidirectional surface deviation; acceptance via `maxMeanMm` / `maxP95Mm` / `minCoverage` / `maxBoundsDeltaMm`, full report via `reportPath` |

### Chinese, network, or transparently encrypted PDFs

Pass `pdfPath` directly first: the plugin prefers reading through Python; only if direct reading fails does it use the `b64Json` fallback. In some ESAFENET environments Python reads plaintext while PowerShell pre-reading returns ciphertext; in that case **do not** pre-convert to base64.

When a base64 fallback is really needed:

```powershell
$f = Get-ChildItem -LiteralPath 'Z:\模型训练' -File | Where-Object { $_.Name -like '*你的图纸*' } | Select-Object -First 1
$b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($f.FullName))
[IO.File]::WriteAllText("$env:TEMP\pdf-b64.json", '{"b64":"' + $b64 + '"}', (New-Object Text.UTF8Encoding($false)))
```

Then call `cad_probe_pdf  pdfPath: "<original path>"  b64Json: "$env:TEMP\pdf-b64.json"`.

### Three ways to give the interpreter path (highest priority first)

1. Environment variable `CADKIT_PYTHON`
2. `python.path` (one absolute path line) or `config.json` (`{"python": "..."}`) in the data root
3. `.cadkit/venv/Scripts/python.exe` under the project root

When moving to another machine only change item 2 (`python.path`); no code changes are needed. Older versions wrote `python.path` inside the plugin directory; it is still read for compatibility but **never written there anymore** — the plugin package holds code only.

## The "Modeling experience and policy library" tab on the plugin page

After installation the plugin page gains a tab with two areas:

- **Modeling environment**: per-item status for Python / OCP / numpy / pymupdf; preview the commands first, then click one-click install
- **Modeling experience library**: accumulates each pitfall's "symptom / root cause / fix / evidence", searchable by part name

| Evolution log | Policy library |
|:---:|:---:|
| ![Modeling evolution log — English interface](docs/images/evolution-log-en.png) | ![Policy library — English interface](docs/images/policy-library-en.png) |

![Cloud sync — English interface](docs/images/cloud-sync-en.png)

Experience is stored in the data root at `evolution.v2.json` (`%LOCALAPPDATA%\figurewright\evolution.v2.json` on Windows).

Older versions stored it at `<project>/.cadkit/evolution.v2.json`. On first run, data from the old location is merged into the data root by id; the old file is kept in place as an archive — history from multiple projects and profiles is de-duplicated and merged automatically without losing entries.

## Verified samples

| spec | Part | Checks | Faces |
|---|---|---|---|
| `params/prism-test.json` | Rounded plate + hole (smoke test) | 7/7 | 26 |
| `params/fillet-test.json` | Plate + holes + 3D fillets | 6/6 | 29 |
| `params/extrude-clip-test.json` | DIN clip, 11-point polyline | 11/11 | 13 |
| `params/j22-271.json` | M22 panel switch (hex head + thread) | 5/5 | 16 |
| `params/dc10-v2.json` | 10.1-inch medical display | 15/15 | 33 |
| `params/mev-v3.json` | MEV-S-K03e square-tube fuse | 27/27 | 54 |
| `params/es206-v5.json` | ES206-2F switch (pure-spec reproduction) | 20/20 | 277 |
| `params/es206-v6.json` | Same plus complex all-edge fillets (explicit negative case; build must fail) | Negative case passed | 272 |
| `params/hfe-v16.json` | HFE88P-600 old baseline | 25/25 | 86 |
| **`params/hfe-v19.json`** | **HFE88P-600 continuous fillet sections + loft + revolved terminals** | **27/27** | **260** |
| **`params/nsp-v3.json`** | **NSP-320 sheet-metal bends, thin layers, fan and terminal structure** | **20/20** | **747** |

The `hfe-v16` baseline used a supplier STEP as reference with measured coverage around **67.90%**; `hfe-v19`, under the same comparison method, improved to **96.83%** (3000 samples), with bidirectional p95 of **0.2588 / 0.4609 mm**. NSP improved from a solid-baseline **33.70%** to **96.23%**, with bidirectional p95 of **0.7153 / 0.7773 mm**. Both final parameter tables are self-contained and can be rebuilt independently.

## Known limitations

1. `cylinder` axis semantics: when `axis != "z"`, the spec's `z` field is still a **range**, and the other two are coordinates (see `python/SPEC.md` 2.1)
2. Annular grooves must be expressed with multiple `phase` values; **a wrong `phase` order can make a later boss block a previously cut hole**
3. Threads are treated as plain holes
4. **Draft/taper** can be made with multi-section `loft`; simple trapezoidal sections can also use `extrude`
5. `fillet` may still fail on complex tangent/narrow edges; it errors by default. `onFailure:"warn"` keeps the model and records the failure, but the final status is still **fail** — it never claims an unexecuted fillet passed
6. The first version of `loft` supports a single loop per section; keep point/edge order consistent across sections for predictable correspondence. Cut holes explicitly after lofting

## Directory structure

```
dsh-plugin-figurewright/
├── package.json           # bundle manifest
├── cordis.patch.yml       # Loader patch (inserts this plugin row)
├── index.js               # Host: registers the tools
├── data-root.js           # Data-root resolution + "never write into the plugin package" guard
├── evolve.js              # Modeling experience / policy library storage
├── env.js                 # Environment check and installation
├── locale/{zh,en}.json    # Display titles and descriptions
├── icon.svg               # Icon
├── docs/DETAIL.md         # Plugin detail page (user-visible)
└── python/                # Modeling core (shipped with the plugin)
    ├── cadkit.py          # 13 primitives, loft/revolve and boolean operations
    ├── stepio.py          # STEP read/write and measuring (AP214/mm)
    ├── selfcheck.py       # Self-check (bbox/volume/solids/shells/cylinder axis)
    ├── views.py           # View projection
    ├── run.py             # Modeling entry point
    ├── compare.py         # Model comparison (including --outer-only)
    ├── probe_env.py       # Environment self-check
    ├── validate_cli.py    # Validation CLI (can write CSV)
    ├── pdf_cli.py         # PDF inspection and page rendering
    ├── render_cli.py      # Rendering entry point
    ├── render_shaded.py   # Shaded rendering
    ├── save_png.ps1       # PNG output (DLP avoidance)
    └── params/            # Verified specs (samples shipped with the package)

Runtime data is not stored in this directory; see the Data root table above.
```

## License

The `python/` code distributed with this plugin is original to this project. The icon is an original SVG. The repository is released under the MIT License; see `LICENSE`.

---

<a id="简体中文"></a>

## 简体中文

会积累建模经验的图纸三维重建助手：把机械图纸重建为可编辑、可检查的 STEP，量化参照模型外形偏差，并把工程师纠正和实测改进整理为可检索、可复用的建模规则。

> 界面语言：插件面板右上角可切换 **中文 / English**，选择保存在浏览器中。它只控制面板界面，界面标签、提示、安装进度和命令说明会随语言切换；之后新写入的进化日志/策略正文则跟随你和 Harness 当前对话所用的语言保存（例如对话用日语、面板用英文，新记录仍写日语）。已有记录保持原文，不自动翻译。

![图匠插件面板中文界面](docs/images/ui-zh.png)

## 依赖清单（换电脑时按这个准备）

插件本身的 JS 部分**没有任何 npm 依赖**，随 DSH 安装即可。

真正需要准备的是本机 Python 环境：

| 依赖 | 版本 | 必需 | 用途 |
|---|---|---|---|
| Python | 3.12.x（实测 3.12.14） | ✅ | 运行建模核心 |
| `cadquery-ocp` | `7.9.3.1.1` | ✅ | 提供 OpenCascade (OCP) 内核，唯一硬依赖 |
| `numpy` | 任意稳定版 | 可选 | 渲染网格计算（不用 `cad_render` 时可省） |
| `pymupdf` | 任意稳定版 | 可选 | PDF 图纸抽取（不用 `cad_probe_pdf` 时可省） |

### 准备步骤（一次性）

```powershell
# 1) 准备 Python 3.12.x
#    DSH 桌面端自带的 Python 会被插件自动识别（优先读 DSH_PRIMARY_RUNTIME 和 runtime.json，
#    并兼容不同版本的运行时目录名），不需要加进 PATH，也不需要另外安装系统 Python。
#    插件不会自己安装 Python 本体。

# 2) 在项目目录建虚拟环境
cd <你的项目目录>
python -m venv .cadkit/venv

# 3) 装内核（唯一硬依赖）
.cadkit/venv/Scripts/python.exe -m pip install cadquery-ocp==7.9.3.1.1

# 4) 可选：装 PDF 与渲染依赖
.cadkit/venv/Scripts/python.exe -m pip install numpy pymupdf

# 5) 把解释器路径告诉插件（三选一，优先级从上到下）
#    a. 环境变量
setx CADKIT_PYTHON "C:\path\to\.cadkit\venv\Scripts\python.exe"
#    b. 在数据根写一行 python.path（推荐，换机器只改这一行）
#       %LOCALAPPDATA%\figurewright\python.path
#       内容：C:\path\to\.cadkit\venv\Scripts\python.exe
#    c. 什么都不做，直接把 venv 放在项目根的 .cadkit/venv/
```

**注意**：插件没有可配置项（`Config` 已移除），所以只能通过上面三种方式指定解释器。推荐用 `python.path`——它放在**数据根**（不在插件目录），换机器只改这一行，插件升级重装也不会被覆盖。`cad_env action=install` 装完会自动把路径写进去。

**插件包只放代码，不放运行期数据。** 数据根位置：

| 平台 | 默认位置 |
|---|---|
| Windows | `%LOCALAPPDATA%\figurewright` |
| macOS | `~/Library/Application Support/figurewright` |
| Linux | `$XDG_DATA_HOME/figurewright`（默认 `~/.local/share/figurewright`） |

可用环境变量 `FIGUREWRIGHT_DATA` 覆盖。数据根下存放：`python.path`、`evolution.v2.json`（建模经验与能力库）、`webdav.json`（云同步配置）、`out/`（内联 spec 的默认产物）。

或者直接把 venv 放在项目根的 `.cadkit/venv/`——插件会自动找到它。

**插件不会自动安装任何包。** `cad_setup` 只做检测；缺依赖时返回逐条可复制的命令。

### 一键安装：下载源与进度

- 页面「下载源」可选：**自动推荐**（默认）、**默认 PyPI**、**国内镜像（清华 TUNA）**。
- 自动规则：检测到 Clash/mihomo 进程、HTTP(S) 代理环境变量或 Windows 系统代理时走默认 PyPI；都没有则用国内镜像。页面会显示当前检测结果和简单提示。
- `cad_env action=commands|install` 也支持 `mirror: auto | default | cn`。
- 安装时显示 7 步进度条（检查 Python → 创建 venv → 升级 pip → 安装 OCP → numpy → pymupdf → 写入配置）、当前 pip 动作、已用时间和预估剩余时间。预估只是参考，实际取决于网速。首次下载约 230 MB，装好后约 0.8 GB。

## 安装插件

**只需安装这一个包。** 它同时提供两部分：

| 由 `dsh.bundle.patch` 里哪一行提供 | 内容 |
|---|---|
| `./cordis.patch.yml` | 插件本体（9 个工具 + HTTP 通道 + 侧边栏面板） |
| `./presets/figurewright.patch.yml` | 「图匠」agent preset（只启用 CAD 工具 + 专用提示词） |

preset 会再挂一次本包（`config.role: 'preset-window'`）来做工具裁剪，所以**不需要单独装第二个包**。

包名是 `dsh-plugin-figurewright`；bundle 的插件行和客户端模块都使用这个包名。

## 安装插件

把本目录作为本地 bundle 安装：

```
plugin_manager  action: install_bundle  target: <本目录绝对路径>
```

或通过 DSH 界面：**Plugins** → **Add plugin** → 选择本目录。

发布到 npm 之后，安装已发布的包：

```
plugin_manager  action: install_bundle  target: dsh-plugin-figurewright
```

## 验证安装

```
cad_setup
```

期望返回 `ok: true`，并显示 Python 版本与 10mm 立方体的回读结果。

再跑一个真实样本：

```
cad_build  specPath: "<插件目录>/python/params/prism-test.json"
```

期望 `status: pass`、7/7 检查通过。

> 注意这个 sample 的 spec 在插件包内，产物会被**改道**到数据根 `out/prism-test/`（返回里 `note` 会说明，`outDir` 字段给出实际路径）。平时把 spec 放在项目里，产物就落 `<项目根>/out/<名>/`。

**`cad_build` 会把 spec 复制一份到 `outDir/<name>.spec.json`**，所以后续 `cad_validate` 直接用这个路径即可，不必再记住原 spec 在哪。

也可以传**内联 spec**（免去写文件；会自动补 `schemaVersion` 与 `units`）：

```
cad_build  spec: { "name": "plate", "primitives": [ { "type": "prism", "x": [-30,30], "y": [-20,20], "z": [0,6], "radius": 3 } ] }
```

内联 spec 的产物落数据根 `out/<name>/`——不再像旧版那样跑到 `%LOCALAPPDATA%\out\cad-inline-<时间戳>\` 这种临时目录外面。

### 重启要求（重要）

插件第一次安装后会立即激活；但**之后修改 `index.js` 需要重启 DSH** 才能加载新的 JS 模块代。只改 `python/` 下的脚本不需要重启（每次调用都是新进程）。

### 不重启也能验证（开发者用）

```powershell
node test_e2e.mjs     # 跑 build → validate → compare 全链路
node test_plugin.mjs  # 只列出注册的工具
```

`test_e2e.mjs` 用假的 ctx 模拟 DSH，参数在脚本内构造，不依赖插件是否已加载。

## spec 语法（图元）

```json
{"schemaVersion":"1.0","units":"mm","name":"plate","primitives":[...],"expect":{...}}
```

`primitives` 按 `phase` 分组、组内先加料后切除、按 phase 顺序执行（`phase` 真的生效）。

| 类型 | 关键字段 | 说明 |
|---|---|---|
| `box` | `x`/`y`/`z` 各 `[下限, 上限]` | 规则块 |
| `stack` | 同 box + `layers`/`gap`/`inset` | 等厚分层（层间分离）；`inset` 逐层内缩，可给数组 |
| `prism` | `x`/`y`/`z` + `radius` | 矩形四角 2D 圆角后拉伸 |
| `cylinder` | `x`/`y` 圆心、`z` 区间、`diameter`，可选 `diameter2`/`inner_diameter`/`axis` | **默认切除**；`diameter2` = 锥度，`inner_diameter` = 环形槽 |
| `cone` | 同 cylinder，必须给 `diameter2` | 圆锥 / 圆锥台 |
| `sphere` | `radius`（或 `diameter`）+ `center` | 球 |
| `torus` | `radius` + `tube_radius`（可选 `center`/`axis`） | 圆环 |
| `extrude` | `plane`/`axis`/`range`（或 `z`）/`section` | 截面拉伸，支持圆弧与多环 |
| `loft` | `sections`（每项 `plane`/`offset`/`section`）+ `ruled` | 至少两个闭合单环截面的真实放样；默认平滑，`ruled:true` 为直纹 |
| `revolve` | `plane`/`axis`/`angle`/`profile` + 可选 `center` | 剖面绕平面内轴旋转，再平移到指定中心 |
| `pattern` | `mode`（polar/linear）/`count`/`source` + `step` 或 `center`+`angleStepDeg` | 阵列；切孔时写 `operation:"cut"` |
| `slot` | `center`/`length`/`width`/`axis` | 腰形槽（只切） |
| `fillet` | `radius` + 可选 `edges`/`onFailure` | 全部或选择性圆角；可按轴/中心/包围盒/长度选边，无匹配或失败默认报错 |

### 圆弧截面（真圆）

`bulge = tan(圆心角/4)`，正值表示从本点逆时针到下一个点；一个环最少 2 个点。

```json
{"type":"extrude","plane":"xy","axis":"z","range":[0,3],
 "section":[[[56,0,1],[-56,0,1]], [[50.5,0,1],[-50.5,0,1]]]}
```

外环/内环各用两段半圆弧（`bulge=1`）：Φ112/Φ101 圆环拉 3mm → **5520.56 mm³**；
同样尺寸用 32 段折线只有 5485.16 mm³。自交会报出具体段号。

### 阵列切孔

```json
{"type":"pattern","mode":"polar","count":24,"center":[0,0],"angleStepDeg":15,
 "operation":"cut","source":{"type":"cylinder","x":52.5,"y":0,"z":[-1,4],"diameter":3}}
```

### expect（自检）

| 键（及别名） | 含义 |
|---|---|
| `volumeMm3` / `volume` | 体积；容差 `volumeRelativeTolerance` / `volumeTol`（默认 1e-6） |
| `boundsMm` / `bounds` | `{min:[x,y,z], max:[x,y,z]}`；容差 `lengthToleranceMm` / `toleranceMm` |
| `solidCount` / `solids` | 实体数 |
| `faces` | 面数 |
| `allowFreeform` | 置 false 时出现非 Plane/Cylinder/Cone/Sphere/Torus 面即失败 |

未识别的键会写进 `warnings`（不再静默忽略），写错数值一定 fail。

## 工具一览

| 工具 | 作用 |
|---|---|
| `cad_setup` | 环境自检（Python + OCP + STEP 回读） |
| `cad_env` | 逐项环境检查 + 一键安装（项目内独立 venv，不碰系统 Python） |
| `cad_evolve` | 建模能力进化日志（带量化度量，插件代码修补会被拒收） |
| `cad_policy` | 能力库：类型策略，可检索可验证，开工前先查 |
| `cad_probe_pdf` | 探测图纸 PDF：页面统计 + 尺寸页打分排序 + 渲染指定页为 PNG（自动转，规避 DLP） |
| `cad_build` | spec → STEP + 自检（支持内联 spec） |
| `cad_validate` | 对已有 STEP 重跑自检（可给 `csvPath` 输出尺寸对照表） |
| `cad_render` | STEP → 视图 PNG（Python 出 JSON，PowerShell GDI+ 落盘以规避 DLP 加密） |
| `cad_compare` | 两个 STEP 比对双向表面偏差；可用 `maxMeanMm`/`maxP95Mm`/`minCoverage`/`maxBoundsDeltaMm` 验收，`reportPath` 保存完整报告 |

### 中文、网络路径或透明加密 PDF

先直接传 `pdfPath`，插件会优先用 Python 直读；直读失败才使用 `b64Json` 回退。某些 ESAFENET 环境中，Python 读到的是明文而 PowerShell 预读的是密文，此时**不要**预先转 base64。

确需 base64 回退时：

```powershell
$f = Get-ChildItem -LiteralPath 'Z:\模型训练' -File | Where-Object { $_.Name -like '*你的图纸*' } | Select-Object -First 1
$b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($f.FullName))
[IO.File]::WriteAllText("$env:TEMP\pdf-b64.json", '{"b64":"' + $b64 + '"}', (New-Object Text.UTF8Encoding($false)))
```

然后 `cad_probe_pdf  pdfPath: "<原路径>"  b64Json: "$env:TEMP\pdf-b64.json"`。

### 解释器路径的三种给法（优先级从上到下）

1. 环境变量 `CADKIT_PYTHON`
2. 数据根下的 `python.path`（一行绝对路径）或 `config.json`（`{"python": "..."}`）
3. 项目根的 `.cadkit/venv/Scripts/python.exe`

换机器时只需改第 2 项的 `python.path`，不用动代码。旧版本把 `python.path` 写在插件目录，现在仍兼容读取，但**不再往里写**——插件包只放代码。

## 插件页的「建模经验与能力库」标签页

插件装好后，插件页会多一个标签，内容两块：

- **建模环境**：Python / OCP / numpy / pymupdf 逐项状态；可先看将执行的命令，再点一键安装
- **建模经验库**：每次踩坑的「现象 / 根因 / 解法 / 证据」累积在这里，可按零件名搜索

| 建模能力进化日志 | 能力库 |
|:---:|:---:|
| ![建模能力进化日志中文界面](docs/images/evolution-log-zh.png) | ![能力库中文界面](docs/images/policy-library-zh.png) |

![云同步中文界面](docs/images/cloud-sync-zh.png)

经验存在数据根的 `evolution.v2.json`（Windows 下是 `%LOCALAPPDATA%\figurewright\evolution.v2.json`）。

旧版本存在 `<项目>/.cadkit/evolution.v2.json`。首次运行会把老位置的数据按 id 合并搬进数据根，老文件原地留档不删——多项目、多 profile 的历史数据会自动去重合并，不会丢条目。

## 已验证样本

| spec | 零件 | 检查项 | 面数 |
|---|---|---|---|
| `params/prism-test.json` | 圆角板 + 孔（冒烟） | 7/7 | 26 |
| `params/fillet-test.json` | 板 + 孔 + 3D 圆角 | 6/6 | 29 |
| `params/extrude-clip-test.json` | DIN 卡扣 11 点折线 | 11/11 | 13 |
| `params/j22-271.json` | M22 面板开关（六角头 + 螺纹） | 5/5 | 16 |
| `params/dc10-v2.json` | 10.1 寸医用显示屏 | 15/15 | 33 |
| `params/mev-v3.json` | MEV-S-K03e 方管熔断器 | 27/27 | 54 |
| `params/es206-v5.json` | ES206-2F 交换机（纯 spec 复现） | 20/20 | 277 |
| `params/es206-v6.json` | 同上 + 复杂全边圆角（显式负例，构建必须 fail） | 负例通过 | 272 |
| `params/hfe-v16.json` | HFE88P-600 旧基线 | 25/25 | 86 |
| **`params/hfe-v19.json`** | **HFE88P-600 连续圆角截面 + 放样 + 旋转端子** | **27/27** | **260** |
| **`params/nsp-v3.json`** | **NSP-320 钣金折弯、薄层、风扇与端子结构** | **20/20** | **747** |

`hfe-v16` 基线有供应商 STEP 作参照，实测 coverage 约 **67.90%**；`hfe-v19` 使用相同比对口径提升至 **96.83%**（3000 点），双向 p95 为 **0.2588 / 0.4609 mm**。NSP 从实心基线的 **33.70%** 提升至 **96.23%**，双向 p95 为 **0.7153 / 0.7773 mm**。两份最终参数表均自包含，可独立重建。

## 已知限制

1. `cylinder` 的轴语义：`axis != "z"` 时 spec 的 `z` 字段仍是**区间**，另两个才是坐标（详见 `python/SPEC.md` 2.1）
2. 环形凹槽需拆成多个 `phase` 表达；**`phase` 顺序错了会让后填的凸台堵住先前挖的孔**
3. 螺纹按光孔处理
4. **拔模/收分**可用 `loft` 的多截面放样；简单梯形截面也可用 `extrude`
5. `fillet` 对复杂相切边/窄边仍可能失败；默认直接报错，`onFailure:"warn"` 仅保留模型并记录，但最终状态仍是 **fail**，不会把未执行的圆角说成通过
6. `loft` 初版每截面只支持单环；为获得可预测的对应关系，应保持各截面点序/边序一致。孔洞请放样后显式切除

## 目录结构

```
dsh-plugin-figurewright/
├── package.json           # bundle 清单
├── cordis.patch.yml       # Loader 补丁（插入本插件行）
├── index.js               # Host：注册这些 tool
├── data-root.js           # 数据根解析 + 「禁止写进插件包」守卫
├── evolve.js              # 建模经验 / 能力库存取
├── env.js                 # 环境检查与安装
├── locale/{zh,en}.json    # 显示标题与描述
├── icon.svg               # 图标
├── docs/DETAIL.md         # 插件详情页（用户可见）
└── python/                # 建模核心（随插件分发）
    ├── cadkit.py          # 13 种图元、放样/旋转与布尔运算
    ├── stepio.py          # STEP 读写与度量（AP214/mm）
    ├── selfcheck.py       # 自检（包围盒/体积/实体/壳/圆柱轴）
    ├── views.py           # 视图投影
    ├── run.py             # 建模入口
    ├── compare.py         # 模型比对（含 --outer-only）
    ├── probe_env.py       # 环境自检
    ├── validate_cli.py    # 校验 CLI（可出 CSV）
    ├── pdf_cli.py         # PDF 探测与页面渲染
    ├── render_cli.py      # 渲染入口
    ├── render_shaded.py   # 着色渲染
    ├── save_png.ps1       # PNG 落盘（DLP 规避）
    └── params/            # 已验证 spec（随包分发的样例）

运行期数据不在这个目录里，见上文「数据根」表格。
```

## 许可

随本插件分发的 `python/` 代码为本项目原创。图标为原创 SVG。仓库采用 MIT 许可证，详见 `LICENSE`。

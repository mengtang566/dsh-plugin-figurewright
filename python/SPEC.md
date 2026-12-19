# cadkit 接口契约（SPEC）

固化的目标：把「关键尺寸 + 分层结构」的零件建模流程变成可复用工具，不再每个零件重写脚本。

约束：
- 只读复用 `C:\Users\22399\.cc-switch\skills\pdf-to-step-ocp\templates\step_export.py`（`read_step`），**不修改技能目录**。
- 解释器：`C:\Users\22399\Documents\Codex\2026-11-23\new-chat\.cadkit\venv\Scripts\python.exe`
- 所有 Python 入口必须 `sys.dont_write_bytecode = True`，运行加 `-B`。
- 出图必须「Python 出数据 → PowerShell GDI+ 画 PNG」，因为本机 DLP 会把 Python 直写的 PNG 加密。

## 目录

```
cadkit\
  SPEC.md         本文件（lead）
  cadkit.py       建模库 + 导出（lead）
  run.py          唯一入口 CLI（lead）
  selfcheck.py    无图纸自检（A）
  views.py        STEP → 4 视图数据（B）
  draw.ps1        视图数据 → PNG（B）
  params\         参数 JSON（lead 提供样例）
  out\            运行输出（生成，不入库）
  README.md       用法（lead）
```

## 1. 参数 JSON（`params/*.json`）

```json
{
  "schemaVersion": "1.0",
  "name": "softbusbar_140x50x6",
  "units": "mm",
  "note": "可选说明",
  "primitives": [
    { "type": "box", "name": "hard_left", "kind": "hard",
      "x": [-70, -35], "y": [-25, 25], "z": [-3, 3] },

    { "type": "stack", "name": "foil", "kind": "foil",
      "x": [-35, 35], "y": [-25, 25], "z": [-3, 3],
      "layers": 12, "gap": 0.11,
      "inset": [0, 0.25, 0.55, 0.15, 0.7, 0.35, 0.05, 0.45, 0.6, 0.2, 0.8, 0.3] },

    { "type": "cylinder", "name": "hole_left", "kind": "hole",
      "axis": "z", "x": -30, "y": 0, "z": [-4, 4],
      "diameter": 12, "operation": "cut" },

    { "type": "slot", "name": "slot_a", "kind": "slot",
      "axis": "x", "center": [0, 10], "length": 40, "width": 12,
      "z": [-4, 4], "operation": "cut" },

    { "type": "prism", "name": "shell", "kind": "hard",
      "x": [-52, 52], "y": [-38, 38], "z": [0, 105],
      "radius": 4.0, "operation": "add" }
  ],
  "expect": {
    "boundsMm": { "min": [-70, -25, -3], "max": [70, 25, 3] },
    "volumeMm3": 37589.367,
    "solidCount": 14,
    "lengthToleranceMm": 0.005,
    "volumeRelativeTolerance": 1e-6
  }
}
```

字段规则：
- `x/y/z` 一律 `[下限, 上限]`，单位 mm。
- `prism`：矩形截面 + 可选 `radius`（四角 2D 圆角）沿 Z 拉伸，**默认 `operation=add`**（与 `cylinder` 默认 `cut` 相反）。用于平板、底座、带圆角主体这类最常见形体。
- `extrude`：**任意闭合折线**截面沿指定轴拉伸，用于异形轮廓（DIN 卡扣、45° 斜切等）。字段：
  - `section`: `[[u, v], ...]` 闭合点列（≥3 点，按 `plane` 解释，勿自交）
  - `plane`: `xz` / `xy` / `yz`（默认 `xz`），决定 u/v 映射到哪两个真实轴
  - `axis`: 拉伸方向 `x`/`y`/`z`，不能与 `plane` 的两个轴重叠
  - `range`: `[下限, 上限]` 沿 `axis` 的区间
  - 默认 `operation=add`
  - 示例（ES206 的 DIN 卡扣，XZ 截面沿 Y 拉伸）：
    ```json
    { "type": "extrude", "name": "din_clip", "plane": "xz", "axis": "y",
      "range": [-14.095, 14.095],
      "section": [[49,22.7],[56,22.7],[56,20.5],[54.8,20.5],[54.8,21.5],
                  [51.2,21.5],[51.2,-14],[55.6,-14],[56.4,-14.8],[51.2,-23.5],[49,-23.5]] }
    ```
- `loft`：至少两个闭合单环截面的真实放样，用 OCP `BRepOffsetAPI_ThruSections` 生成实体。字段：
  - `sections`: `[{"plane":"xy", "offset":0, "section":[[u,v,bulge?],...]}, ...]`，至少 2 项；每个截面独立声明平面和法向坐标。
  - `ruled`: 布尔，默认 `false`（平滑放样）；`true` 为直纹放样。
  - 初版每个截面只支持单环，孔环会明确拒绝，不会静默丢弃。为获得可预测对应关系，应保持各截面点数和边序一致。
  - 截面不足、自交、退化、非唯一正体积实体或 B-Rep 无效均直接报错。
- `revolve` 额外支持 `center:[x,y,z]`：先绕全局轴旋转，再平移到指定中心；缺省为零向量，兼容旧参数。
- `phase`（整数，默认 0）：**分组顺序执行**。每个 phase 内先 fuse 该 phase 的所有 add，再施加该 phase 的所有 cut；跨 phase 累积。
  - 用途：表达"先挖槽、再填凸台"这类必须有序的操作。例：
    ```
    phase 0: 主体 prism（add）
    phase 1: 环槽 cylinder（cut）
    phase 2: 中心凸盘 cylinder（add）
    phase 3: 孔 cylinder（cut）
    ```
  - `stack` 的每一层始终独立，不受 phase 影响。
  - 只写一个 phase 时行为与旧版一致（先全部 add、再全部 cut）。

### 2.1 cylinder 的轴语义（易错，务必按此写）

`cylinder` 的参数是 `(x, y, z)`，但 **`axis` 对应的那个方向才是区间，另外两个是坐标**，且坐标到真实轴的映射随 `axis` 变化：

| axis | spec `x` | spec `y` | spec `z` |
|---|---|---|---|
| `z`（默认） | X 坐标 | Y 坐标 | **Z 区间** |
| `y` | X 坐标 | **Z 坐标** | **Y 区间** |
| `x` | **Y 坐标** | **Z 坐标** | **X 区间** |

红线：**`axis != "z"` 时，`z` 字段永远是区间**（沿轴），不要按字面把 `z` 写成坐标。

`selfcheck` 的 `hole_axis_*` 已按此表做真实映射（比较真实 XYZ 的对应分量），实测熔断器 16 个孔的偏差均为 0。

## 3. 已知限制

| 项 | 限制 | 影响 |
|---|---|---|
| 环形凹槽 | `prism`/`box`/`cylinder` 表达不了"挖环形槽再填中心盘"的环槽（HFE 凹盘） | 需拆成 phase: 挖 Ø外径 → 填 Ø内径 |
| 螺纹牙型 | 全部按光孔处理 | 不影响外形与包络 |
| 任意多边形截面 | `extrude` 已支持；`prism` 只支持矩形 + 四角圆角 | — |
| 拔模斜面 | 可用 `loft` 多截面放样；简单梯形截面也可用 `extrude` | 收分件优先保持各截面点数/边序一致 |
| 非 Z 轴孔的区间 | `axis != z` 时 `z` 是区间 | 见 2.1 表 |
| **3D 圆角（fillet）** | 对"相切边 / 窄面 / 布尔打断的棱"敏感 | 见下方 3.1 |

### 3.1 fillet 的实测行为

```json
{ "type": "fillet", "name": "round_all", "phase": 9, "radius": 3.0 }
```

默认对当前实体的**全部棱边**倒 3D 圆角；也可用 `edges` 对象按 `axis/center/tolerance/bbox/minLength/maxLength` 选边。`axis` 只匹配具有明确方向的直线边，不猜测曲线边轴向。

| 场景 | 实测结果 |
|---|---|
| 简单件（板 + 孔） | ✅ 成功，29 面，体积 30282 → 28198 |
| 单边选择（10 mm 立方体） | ✅ 仅选中 1/12 条边，7 面，体积 997.853981634，与解析值一致 |
| 复杂件（ES206，655 条边） | ⚠️ 全边 R2.42 失败；显式 `onFailure:"warn"` 保留原形，但最终构建状态为 **fail** |

**关键**：无匹配或圆角构造失败默认直接报错。`onFailure:"warn"` 只用于显式负例：保留模型并写 `warnings` 和结构化 `operations`，但最终状态仍为 **fail**，不能把未执行的圆角冒充通过。

复杂件可先在简单实体上倒圆角再 fuse，或用选择器只处理目标边；复杂相切/窄边仍可能被 OCC 拒绝。布尔切除失败或完全不去除材料也默认报错，确属有意空操作时须逐项写 `allowNoOp:true`。

### 3.1b 自检能查什么、不能查什么（实测边界）

用 `prism-test`（2 个孔）做的有效性验证：

| 故意做的错 | 自检结果 |
|---|---|
| 原样 | 7/7 通过 ✓ |
| **孔径放大 2 倍** | **检出 2 项失败** ✓ |
| **孔位移 20 mm** | **检出 2 项失败** ✓ |

所以"孔轴位置 + 半径"这一组检查是**真的在读 STEP 几何**，不是走过场。

#### 两个已确认的盲区

| 盲区 | 表现 | 为什么 |
|---|---|---|
| **不检测 spec 未声明的多余特征** | 在模型上多切一个 Ø5 孔，自检仍 23/23 通过 | 检查项按 spec 里的 `primitives` 逐条生成，spec 没说的一概不看 |
| **不检查体积（默认）** | 把底座高度从 51 改成 45，自检仍通过 | 体积只在 `expect.volumeMm3` 存在时才比；包围盒没变就发现不了 |

#### 怎么补

**补盲区 1**：在 `expect` 里加 `"faces": N`（面数）。多切一个孔会让面数变化：

```json
"expect": { "solidCount": 1, "faces": 86 }
```

实测（hfe-v16 多切一个 Ø5 孔）：面数 86 → 89，`faces` 检查**准确报失败**。
（注：`faces` 检查是在 2026-12-10 补上的——在此之前文档写了但代码没实现。）

**补盲区 2**：在 `expect` 里加 `"volumeMm3"`，并配 **`volumeRelativeTolerance`**（相对容差，不是绝对值）。

```json
"expect": { "volumeMm3": 555389.2, "volumeRelativeTolerance": 1e-4 }
```

**注意字段名**：`selfcheck` 认的是 `volumeRelativeTolerance`，默认 `1e-6`。
对 28197 mm³ 的件，`1e-6` 只有 0.028 mm³ 余量，实测两次构件的浮点差就有 0.03 →
会误判失败。**建议显式写 `1e-4`**（万分之一，即 28197 mm³ 的件有 2.8 mm³ 余量）。

实测验证（hfe-v16，底座高 51→45）：

| expect 内容 | 结果 |
|---|---|
| 只有 bounds | 23/23 通过（**漏检**） |
| + `volumeMm3` + `volumeRelativeTolerance: 1e-4` | 24/24 中 `volume` **失败**（正确检出） |

**这两个都是可选的**——不写就只做包围盒与孔轴检查，够用但不严密。**定版时建议都写上。**

### 3.2 凸台/立柱必须与实体有体积重叠（实测陷阱）

`BRepAlgoAPI_Fuse` 只合并**有体积重叠**的实体。以下情况会静默产出多实体：

| 情况 | 结果 | 表现 |
|---|---|---|
| 凸台完全落在空气里 | 独立实体 | `solids` 增加，`status=fail` |
| 两体只面接触（边界恰好重合） | 不合并 | `solids` 增加 |

**HFE v10 的实测案例**：把凹盘中心凸台放在 `z 106.4..109.4`，而主体顶面只到 `87.9`——凸台几乎全在空气里，融合后 `solids=3`。

**正确做法**：凸台起点要**下探到实体内部 2~4 mm**，不能贴着面放。

```json
// 错：贴着顶面放，重叠不足
{ "type": "cylinder", "z": [106.4, 109.4], "diameter": 23.5, "operation": "add" }

// 对：下探到实体内部，保证有体积重叠
{ "type": "cylinder", "z": [85.9, 89.4], "diameter": 23.5, "operation": "add" }
```

**自检方法**：看 `solids`。`==1` 才算真正融合；`>1` 说明有零件悬空或只面接触，去查该零件的 z/y 区间与相邻实体的重叠量。

### 3.3 结构复杂 ≠ 更接近参照，但要按"离群坐标"逐步补（HFE 实测）

同一零件做了多个方向的重建，同条件（samples=1200）比对：

| 版本 | 做法 | forward mean | p50 | coverage |
|---|---|---|---|---|
| v5 | 图纸直接量取（底座 51 + 中央块 72×51，Python） | 2.849 | 0.864 | 48.33% |
| v10 | 从供应商实体二维网格一次性反推四层细分 | 3.102 | 2.500 | 24.92% |
| v11 | 图纸量取 + 修 body 宽度 + 补凹盘（纯 spec） | 2.907 | 0.602 | 48.58% |
| v12 | v11 + 两侧翼板（x 40..52, y ±22, z 40..88） | 2.451 | 0.375 | 57.50% |
| v13 | v12 + 底座前边界 y −38→−32（6 mm） | 1.863 | 0.162 | 66.42% |
| v14 | v13 + 翼板前边界 y −22→−19（3 mm） | 1.615 | 0.103 | 66.42% |
| v15 | v14 + 底座圆角 R4→R6 | 1.665 | 0.078 | 66.42% |
| **v16** | **v15 + 翼板 y −19..22→−17..32** | **1.720** | **0.075** | **67.00%** |

**两条经验并存**：

1. **"一次性从实体反推完整结构"会变差**（v10 比 v5 差一倍）——因为细分层错位会同时增加双向距离
2. **"按离群坐标逐步补单个特征"会变好**（v11→v12→v13 连涨 18 点）——因为每次只动一处，能确认收益

**区别在于：前者的依据是"我认为结构应该怎样"，后者的依据是"比对报告说这里差"。**

v13 那个改动只有 6 mm，却让 coverage 涨 9 个点、p50 从 0.375 降到 0.162。这完全无法从渲染图上看出来。
- `stack`：`layers` 层沿 z 叠，层厚 `t = (z1-z0-(layers-1)*gap)/layers`；`inset` 可为数组（按层循环）、单个数或 `null`；inset 对每层 x 两端**同时内缩**。
- `expect` 全部可选；给了才校验。`expect` 缺省时仍做「自洽性检查」（见 §3）。
- `rotationDeg`（可选，0/90/180/270）保留字段，第一版不实现，遇到即报「未支持」。

## 2. cadkit.py 公开 API（lead 实现）

```python
def load_spec(path: Path) -> dict            # 读 JSON 并做结构性校验，抛 ValueError
def build(spec: dict) -> BuildResult          # 建 TopoDS_Compound
def export(shape, step_path: Path, lock_path: Path) -> dict   # 导出 + 回读 evidence
def optimal_bounds(shape) -> dict             # {"min":[3],"max":[3]}，必须用 BRepBndLib.AddOptimal_s
def theoretical_volume(spec: dict) -> float   # 按图元累加（含 stack 层厚/间隙）
```

`BuildResult`：
```python
{
  "shape": TopoDS_Shape,
  "parts": [ {"name","kind","box":[x0,x1,y0,y1,z0,z1],"layerIndex": int|None} ],
  "warnings": [str],
  "theoreticalVolume": float
}
```

`export` 返回的 evidence 字段固定为：
```json
{"valid": bool, "volumeMm3": float,
 "boundsMm": {"min": [3], "max": [3]},
 "solids": int, "faces": int, "shellCount": int, "allShellsClosed": bool}
```

## 3. selfcheck.py（子智能体 A）

CLI：
```
<python> selfcheck.py --step <step> --spec <params.json> [--report <json>]
```
- 退出码：`0` 全过 / `1` 有失败项 / `2` 执行错误（读不到文件、STEP 无效等）。
- 必须**独立实现**（不 import cadkit.py），只可 import 技能 `templates/step_export.py` 的 `read_step`。
- 输出 JSON 结构：

```json
{
  "status": "pass|fail|error",
  "step": "…",
  "checks": [
    {"id": "bounds_min_0", "pass": true, "actual": -70.0000001,
     "expected": -70, "deviation": 0.0000001, "unit": "mm", "note": ""}
  ],
  "failedCount": 0,
  "evidence": { …同 §2 evidence… },
  "warnings": []
}
```

必须包含的检查项（id 固定）：

| id | 条件 | 判定 |
|---|---|---|
| `brep_valid` | 总是 | `BRepCheck_Analyzer` |
| `closed_shells` | 总是 | 每个 shell `BRep_Tool.IsClosed_s` |
| `positive_volume` | 总是 | volume > 0 |
| `solid_count` | `expect.solidCount` 存在 | 相等 |
| `bounds_min_{0,1,2}` / `bounds_max_{0,1,2}` | `expect.boundsMm` 存在 | 绝对差 ≤ `lengthToleranceMm` |
| `volume` | `expect.volumeMm3` 存在 | 相对差 ≤ `volumeRelativeTolerance` |
| `faces` | `expect.faces` 存在 | 面数必须**完全相等** |
| `stack_consistency_{name}` | spec 含 `stack` | `layers*t + (layers-1)*gap` 与 `z1-z0` 差 ≤ 1e-6 |
| `surface_types` | 总是 | 统计 `GeomAbs_*` 面类型分布；若非 `Plane`/`Cylinder` 的面数 > 0，`pass=true` 但写入 `warnings`（第一版只报告不失败） |
| `hole_axis_{name}` | spec 含 `cylinder` 且 `operation=cut` | 反读该半径的圆柱面轴线位置，与 spec 的 `x/y` 比对，差 ≤ 0.02 mm |

关键实现要求：
- **bounds 必须用 `BRepBndLib.AddOptimal_s` + `Bnd_Box.SetGap(0)`**，禁止用 `Add_s`（实测对斜孔虚胖 4.33 mm）。
- 孔位必须反算轴线坐标，不得用 `BRepClass3d_SolidClassifier` 的 IN/OUT 代替。
- 所有检查项无论 pass/fail 都要输出 `actual` 与 `expected`，便于人工核对。

同时提供 `tests/test_selfcheck.py`（pytest，可用 `-p no:cacheprovider` 跑）：
- 用例 1：正确 STEP 全过
- 用例 2：把 expect.volumeMm3 改错 → `volume` 必 fail
- 用例 3：把 expect.solidCount 改错 → `solid_count` 必 fail

### 3.4 构建的确定性（实测）

同一个 spec 连续构建 3 次：

| 项 | 结果 |
|---|---|
| status / solids / faces / volume / bounds | **逐位相同**（vol=551969.409） |
| STEP 文件字节哈希 | 3 次各不相同 |

**几何是确定的，字节不是**——STEP 文件头含生成时间戳，属正常现象。做回归时比较 `summary.json` 里的几何量，不要比 STEP 文件哈希。

## 4. views.py + draw.ps1（子智能体 B）

### views.py

```
<python> views.py --step <step> [--spec <params.json>] --out <views.json>
```
输出：
```json
{
  "views": {
    "top":   {"segments": [[x1,y1,x2,y2], …], "extentMm": [w,h]},
    "front": {"segments": […], "extentMm": [w,h]},
    "end":   {"segments": […], "extentMm": [w,h]},
    "iso":   {"segments": […], "extentMm": [w,h]}
  },
  "parts": [ {"name","kind","box":[x0,x1,y0,y1,z0,z1]} ],
  "extras": { "title": "…", "footer": "…" }
}
```
规则：
- 从 STEP 反读所有边（去重），直线取两端点即可；曲线按 20 段离散。
- 四视图投影：`top`=(x,y)、`front`=(x,z)、`end`=(y,z)、`iso`=等轴测（绕 Z 转 30°、抬 18°，见参考实现）。
- 每个视图独立归一化到 `[0,1]` 并**保持长宽比**（居中留白）。
- `parts`：给了 `--spec` 时按 spec 的 primitives 输出（带 `kind`）；没给 spec 时按 STEP 的 solid 反读 bbox，`kind` 用启发式（z 跨度 > 1 mm 记 `hard`，否则 `foil`）。
- `extras.footer` 由 spec 的 `expect`/`name` 拼出，例如「140 x 50 x 6 mm｜12 层 x 0.399 mm，层间 0.11 mm｜14 个实体」。

参考实现见 `C:\Users\22399\Documents\deepseek-harness\default-workspace\softbusbar\`（`build_softbusbar.py` 的 `views()`、`draw_views.ps1`），可直接改造，但**要支持任意 STEP**。

### draw.ps1

```
<pwsh> -Command "& '<path>\draw.ps1' -Views '<views.json>' -Out '<png>' [-Title '<s>']"
```
- 4 宫格：俯视 / 正视 / 端视 / 等轴测。
- 有 `parts` 时按 bbox 填充（`hard` 银灰、`foil` 铜色交替）；否则画线框。
- 正视与端视的 Z 方向放大（各 6× / 8×），并在标题注明「Z 方向放大」。
- 俯视/正视画 35/70/35 之类的分段虚线**仅在 spec 提供 segment 标注时**；第一版可省略，不阻塞。
- 必须用 `System.Drawing`（GDI+），不得引入额外依赖。

## 5. run.py（lead 实现）

```
<python> run.py <params.json> --out <outdir> [--no-draw] [--keep-views]
```
流程：读 spec → `cadkit.build` → `cadkit.export` → `selfcheck`（子进程，同解释器）→ `views`（子进程）→ `draw.ps1` → 打印摘要。
退出码：`0` 全过 / `1` 自检有失败 / `2` 执行错误。

## 6. 测试与验收（任何人改动后必须跑）

```powershell
$py = 'C:\Users\22399\Documents\Codex\2026-11-23\new-chat\.cadkit\venv\Scripts\python.exe'
$env:PYTHONDONTWRITEBYTECODE='1'
& $py -B run.py params\softbusbar_140.json --out out\softbusbar_140
```
期望：`status=pass`、`failedCount=0`、包围盒 140.000×50.000×6.000、体积 37589.367、14 实体、生成 `.step / .report.json / .views.json / .png`。

负向用例（必须 fail，退出码 1）：
- 把 `expect.volumeMm3` 改成明显错的值
- 把 `expect.boundsMm.max[0]` 改成 71

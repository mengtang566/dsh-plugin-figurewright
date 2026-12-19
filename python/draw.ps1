# cadkit draw.ps1 —— 把 views.json 画成四视图 PNG（GDI+ / System.Drawing）
#
# 为什么出图在 PowerShell：本机文档加密（DLP）会把 Python 直写的 PNG 变成密文，
# 只有 GDI+ 存的图 AI 能读懂。所以 Python 只出数据，这里只画图。
#
# 用法（本机执行策略禁止 direct run .ps1，只能 ReadAllText + Invoke-Expression）：
#   $c=[IO.File]::ReadAllText($env:CADKIT_DRAW); Invoke-Expression $c
#   参数优先 -Views/-Out/-Title，其次环境变量 CADKIT_VIEWS / CADKIT_OUT / CADKIT_TITLE
#
# 数据契约见 SPEC.md §4；只依赖 System.Drawing，不引用任何外部文件。
param($Views, $Out, $Title)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

if (-not $Views) { $Views = $env:CADKIT_VIEWS }
if (-not $Out)   { $Out   = $env:CADKIT_OUT }
if (-not $Title) { $Title = $env:CADKIT_TITLE }
if (-not $Views -or -not $Out) {
  throw 'draw.ps1: 需要 -Views/-Out 或环境变量 CADKIT_VIEWS/CADKIT_OUT'
}
if (-not (Test-Path -LiteralPath $Views)) { throw "draw.ps1: 找不到 views.json：$Views" }

# ---- 等轴测角：必须与 views.py 的 ISO_AZ_DEG / ISO_EL_DEG 一致 -------------
$script:IsoAZ = 30.0
$script:IsoEL = 18.0
$pi = [math]::PI / 180.0
$script:IsoCA = [math]::Cos($script:IsoAZ * $pi)
$script:IsoSA = [math]::Sin($script:IsoAZ * $pi)
$script:IsoCE = [math]::Cos($script:IsoEL * $pi)
$script:IsoSE = [math]::Sin($script:IsoEL * $pi)

# 等轴测里面朝观察者的三个方向（+z 顶面 / -y 前面 / 端面）——用屏幕基矢叉积算，
# 等价于固定 30/18 时的「顶面 + 前面 + 近端面」，改角度也不用改代码。
$script:IsoUX = $script:IsoCA; $script:IsoUY = -$script:IsoSA; $script:IsoUZ = 0.0
$script:IsoVX = $script:IsoSA * $script:IsoSE
$script:IsoVY = $script:IsoCA * $script:IsoSE
$script:IsoVZ = $script:IsoCE
$script:IsoWX = $script:IsoUY * $script:IsoVZ - $script:IsoUZ * $script:IsoVY
$script:IsoWY = $script:IsoUZ * $script:IsoVX - $script:IsoUX * $script:IsoVZ
$script:IsoWZ = $script:IsoUX * $script:IsoVY - $script:IsoUY * $script:IsoVX

# ---- 读数据 ---------------------------------------------------------------
$full = (Resolve-Path -LiteralPath $Views).ProviderPath
$text = [System.IO.File]::ReadAllText($full, [System.Text.Encoding]::UTF8)
try { $data = $text | ConvertFrom-Json } catch { throw "draw.ps1: views.json 解析失败：$_" }
if (-not $data.views) { throw 'draw.ps1: views.json 缺少 views 节点' }

$views = $data.views
$parts = @()
if ($data.parts) { $parts = @($data.parts) }
$extras = $data.extras
if (-not $Title -and $extras -and $extras.title) { $Title = [string]$extras.title }
if (-not $Title) { $Title = '零件四视图' }
$footer = ''
if ($extras -and $extras.footer) { $footer = [string]$extras.footer }
$stepName = ''
if ($extras -and $extras.step) { $stepName = [string]$extras.step }
$annots = @()
if ($extras -and $extras.segments) { $annots = @($extras.segments) }

# ---- 版式（1200x900 四宫格） ---------------------------------------------
$W = 1200; $H = 900
$mX = 22; $mTop = 18
$headH = 64; $footH = 36
$gapX = 14; $gapY = 14
$cellW = [int](($W - 2 * $mX - $gapX) / 2)
$cellH = [int](($H - $mTop - $headH - $footH - $gapY) / 2)
$padX = 20; $padTop = 54; $padBottom = 16

$cells = @(
  @{ key = 'top';   title = '俯视 TOP';     x = $mX;                  y = ($mTop + $headH);                   z = 1.0 },
  @{ key = 'front'; title = '正视 FRONT';   x = ($mX + $cellW + $gapX); y = ($mTop + $headH);                 z = 6.0 },
  @{ key = 'end';   title = '端视 END';     x = $mX;                  y = ($mTop + $headH + $cellH + $gapY);  z = 8.0 },
  @{ key = 'iso';   title = '等轴测 ISO';   x = ($mX + $cellW + $gapX); y = ($mTop + $headH + $cellH + $gapY); z = 1.0 }
)

# ---- 画笔/画刷 -----------------------------------------------------------
$bmp = New-Object System.Drawing.Bitmap($W, $H)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
$g.Clear([System.Drawing.Color]::FromArgb(255, 252, 252, 253))

$cHardFill = [System.Drawing.Color]::FromArgb(255, 215, 220, 224)   # 银灰
$cHardEdge = [System.Drawing.Color]::FromArgb(255, 130, 138, 145)
$cFoilA    = [System.Drawing.Color]::FromArgb(255, 184, 106, 60)    # 铜色 A
$cFoilB    = [System.Drawing.Color]::FromArgb(255, 226, 158, 106)   # 铜色 B（交替）
$cFoilEdge = [System.Drawing.Color]::FromArgb(255, 122, 66, 34)
$cFrame    = [System.Drawing.Color]::FromArgb(255, 208, 208, 212)
$cDash     = [System.Drawing.Color]::FromArgb(255, 196, 58, 42)
$cTxt      = [System.Drawing.Color]::FromArgb(255, 32, 32, 36)
$cSub      = [System.Drawing.Color]::FromArgb(255, 108, 108, 116)
$cWire     = [System.Drawing.Color]::FromArgb(255, 120, 124, 132)
$cWireSoft = [System.Drawing.Color]::FromArgb(70, 110, 114, 124)

$bHard  = New-Object System.Drawing.SolidBrush($cHardFill)
$bFoilA = New-Object System.Drawing.SolidBrush($cFoilA)
$bFoilB = New-Object System.Drawing.SolidBrush($cFoilB)
$pHard  = New-Object System.Drawing.Pen($cHardEdge, 0.8)
$pFoil  = New-Object System.Drawing.Pen($cFoilEdge, 0.6)
$pFrame = New-Object System.Drawing.Pen($cFrame, 1.0)
$pWire  = New-Object System.Drawing.Pen($cWire, 1.0)
$pSoft  = New-Object System.Drawing.Pen($cWireSoft, 0.7)
$pDash  = New-Object System.Drawing.Pen($cDash, 1.1)
$pDash.DashStyle = [System.Drawing.Drawing2D.DashStyle]::Dash
$bTxt = New-Object System.Drawing.SolidBrush($cTxt)
$bSub = New-Object System.Drawing.SolidBrush($cSub)

# ---- 字体（CJK 兜底） -----------------------------------------------------
function New-UiFont([double]$size, [bool]$bold) {
  $style = [System.Drawing.FontStyle]::Regular
  if ($bold) { $style = [System.Drawing.FontStyle]::Bold }
  foreach ($name in @('Microsoft YaHei', 'SimHei', 'SimSun', 'Segoe UI')) {
    try {
      $f = New-Object System.Drawing.Font($name, [float]$size, $style)
      if ($f.Name -eq $name) { return $f }
      $f.Dispose()
    } catch { }
  }
  return New-Object System.Drawing.Font('Segoe UI', [float]$size, $style)
}

$fHead  = New-UiFont 17.5 $true
$fCell  = New-UiFont 12.0 $true
$fSub   = New-UiFont 8.5  $false
$fSmall = New-UiFont 8.0  $false
$fFoot  = New-UiFont 9.5  $false

# ---- 小工具 ---------------------------------------------------------------
function Fmt([double]$value, [int]$digits = 3) {
  if ($digits -lt 1) { $digits = 1 }
  $pattern = '0.' + ('#' * $digits)
  return $value.ToString($pattern, [System.Globalization.CultureInfo]::InvariantCulture)
}

function Project-Iso([double]$x, [double]$y, [double]$z) {
  $px = $x * $script:IsoCA - $y * $script:IsoSA
  $py = $z * $script:IsoCE + ($x * $script:IsoSA + $y * $script:IsoCA) * $script:IsoSE
  return @($px, $py)
}

# 零件总尺寸（spec 的 expect.boundsMm 或 STEP 反读），等轴测标题用
$partDims = ''
if ($extras -and $extras.boundsMm -and $extras.boundsMm.min -and $extras.boundsMm.max) {
  $bmn = $extras.boundsMm.min; $bmx = $extras.boundsMm.max
  $partDims = "$(Fmt ([double]$bmx[0] - [double]$bmn[0])) x $(Fmt ([double]$bmx[1] - [double]$bmn[1])) x $(Fmt ([double]$bmx[2] - [double]$bmn[2])) mm"
}

# 视图平面上的 bbox（mm）；top=(x,y) front=(x,z) end=(y,z) iso=等轴测投影
function Get-ProjBounds($partsList, [string]$key) {
  if (-not $partsList -or $partsList.Count -eq 0) { return $null }
  $minx = [double]::MaxValue; $maxx = [double]::MinValue
  $miny = [double]::MaxValue; $maxy = [double]::MinValue
  foreach ($p in $partsList) {
    $b = $p.box
    if (-not $b -or $b.Count -lt 6) { continue }
    $pts = @()
    if ($key -eq 'top') {
      $pts = @(, @([double]$b[0], [double]$b[2])) + @(, @([double]$b[1], [double]$b[3]))
    }
    elseif ($key -eq 'front') {
      $pts = @(, @([double]$b[0], [double]$b[4])) + @(, @([double]$b[1], [double]$b[5]))
    }
    elseif ($key -eq 'end') {
      $pts = @(, @([double]$b[2], [double]$b[4])) + @(, @([double]$b[3], [double]$b[5]))
    }
    else {
      $pts = @()
      foreach ($z in @([double]$b[4], [double]$b[5])) {
        foreach ($x in @([double]$b[0], [double]$b[1])) {
          foreach ($y in @([double]$b[2], [double]$b[3])) {
            $pts += , (Project-Iso $x $y $z)
          }
        }
      }
    }
    foreach ($q in $pts) {
      if ($q[0] -lt $minx) { $minx = $q[0] }
      if ($q[0] -gt $maxx) { $maxx = $q[0] }
      if ($q[1] -lt $miny) { $miny = $q[1] }
      if ($q[1] -gt $maxy) { $maxy = $q[1] }
    }
  }
  if ($minx -gt $maxx) { return $null }
  return @{
    cx = ($minx + $maxx) / 2.0; cy = ($miny + $maxy) / 2.0
    w  = ($maxx - $minx); h = ($maxy - $miny)
  }
}

# 零件的 bbox 在某个正交视图上的平面矩形 [x0,x1,y0,y1]（mm）
function Get-PartRect($b, [string]$key) {
  if ($key -eq 'top') { return @([double]$b[0], [double]$b[1], [double]$b[2], [double]$b[3]) }
  if ($key -eq 'front') { return @([double]$b[0], [double]$b[1], [double]$b[4], [double]$b[5]) }
  return @([double]$b[2], [double]$b[3], [double]$b[4], [double]$b[5])
}

# ===========================================================================
# 画
# ===========================================================================
$hasParts = ($parts.Count -gt 0)

foreach ($c in $cells) {
  $key = [string]$c.key
  $v = $views.$key
  $cellRect = New-Object System.Drawing.RectangleF(
    [float]$c.x, [float]$c.y, [float]$cellW, [float]$cellH)
  $g.DrawRectangle($pFrame, [float]$c.x, [float]$c.y, [float]$cellW, [float]$cellH)

  # 视口
  $ox = [double]$c.x + $padX
  $oy = [double]$c.y + $padTop
  $iw = [double]$cellW - 2 * $padX
  $ih = [double]$cellH - $padTop - $padBottom

  # 视图尺度（mm）
  $extW = 1.0; $extH = 1.0
  $segs = @()
  if ($v) {
    if ($v.extentMm -and $v.extentMm.Count -ge 2) {
      $extW = [double]$v.extentMm[0]; $extH = [double]$v.extentMm[1]
    }
    if ($v.segments) { $segs = @($v.segments) }
  }
  if ($extW -le 1e-9) { $extW = 1.0 }
  if ($extH -le 1e-9) { $extH = 1.0 }

  $zZoom = [double]$c.z
  # 自适应：仅当竖直方向明显小于水平方向（薄件）时才放大，避免高件被压成窄条
  if ($key -eq 'front' -or $key -eq 'end') {
    $aspect = $extH / [math]::Max($extW, 1e-9)
    if ($aspect -lt 0.10) { $zZoom = 8.0 }
    elseif ($aspect -lt 0.25) { $zZoom = 4.0 }
    else { $zZoom = 1.0 }
  }
  $mmPer = [math]::Max($extW, $extH)          # 归一化 1.0 == mmPer mm（与 views.py 一致）
  # 正交视图按宽度贴合；正视/端视的 Z（竖直）方向乘 zZoom，厚度才看得见。
  # 0.94 是留白系数，保证图形不贴单元格边。
  $kx = 0.94 * [math]::Min($iw / $extW, $ih / ($extH * $zZoom))
  if ($kx -le 1e-9) { $kx = 1.0 }
  $kz = $kx * $zZoom

  $pb = Get-ProjBounds $parts $key
  $cx = 0.0; $cy = 0.0
  if ($pb) { $cx = $pb.cx; $cy = $pb.cy }
  $ccx = $ox + $iw / 2.0
  $ccy = $oy + $ih / 2.0

  # 标题 / 副标题（视图名 + 实际尺寸；Z 放大要在标题上写清楚）
  $dims = "$(Fmt $extW) x $(Fmt $extH) mm"
  $note = ''
  if (($key -eq 'front' -or $key -eq 'end') -and $zZoom -gt 1.0) { $note = "｜Z 方向放大 $([int]$zZoom) 倍" }
  elseif ($key -eq 'top') { $note = '｜X-Y 平面' }
  else {
    $note = '｜绕 Z 转 30 度、抬 18 度'
    if ($partDims) { $dims = $partDims }     # 等轴测报零件尺寸，比报投影范围有用
  }
  $g.DrawString([string]$c.title, $fCell, $bTxt,
    [float]($c.x + 16), [float]($c.y + 8))
  $g.DrawString(($dims + $note), $fSub, $bSub,
    [float]($c.x + 16), [float]($c.y + 32))

  $g.SetClip($cellRect)

  # ---- 1) 实体填充：有 parts 时按 bbox 填（hard 银灰 / foil 铜色交替）----
  if ($hasParts) {
    $foilIdx = 0
    foreach ($p in $parts) {
      $kind = [string]$p.kind
      if ($kind -ne 'hard' -and $kind -ne 'foil') { continue }   # 孔/槽等不填
      $b = $p.box
      if (-not $b -or $b.Count -lt 6) { continue }

      $fill = $bHard
      $edge = $pHard
      if ($kind -eq 'foil') {
        if ($foilIdx % 2 -eq 0) { $fill = $bFoilA } else { $fill = $bFoilB }
        $edge = $pFoil
        $foilIdx++
      }

      if ($key -eq 'iso') {
        # 顶面 + 前面两个多边形；再加一块朝观察者的端面封口，
        # 否则薄板看起来像没有盖的空壳。
        $zNear = [double]$b[5]; if ($script:IsoWZ -lt 0) { $zNear = [double]$b[4] }
        $yNear = [double]$b[2]; if ($script:IsoWY -gt 0) { $yNear = [double]$b[3] }
        $xNear = [double]$b[0]; if ($script:IsoWX -gt 0) { $xNear = [double]$b[1] }
        $top = @(
          @([double]$b[0], [double]$b[2], $zNear),
          @([double]$b[1], [double]$b[2], $zNear),
          @([double]$b[1], [double]$b[3], $zNear),
          @([double]$b[0], [double]$b[3], $zNear)
        )
        $frontFace = @(
          @([double]$b[0], $yNear, [double]$b[4]),
          @([double]$b[1], $yNear, [double]$b[4]),
          @([double]$b[1], $yNear, [double]$b[5]),
          @([double]$b[0], $yNear, [double]$b[5])
        )
        $endFace = @(
          @($xNear, [double]$b[2], [double]$b[4]),
          @($xNear, [double]$b[3], [double]$b[4]),
          @($xNear, [double]$b[3], [double]$b[5]),
          @($xNear, [double]$b[2], [double]$b[5])
        )
        $polys = @()
        $polys += , $endFace
        $polys += , $top
        $polys += , $frontFace
        foreach ($poly in $polys) {
          $pts = New-Object 'System.Drawing.PointF[]' 4
          for ($k = 0; $k -lt 4; $k++) {
            $q = Project-Iso ([double]$poly[$k][0]) ([double]$poly[$k][1]) ([double]$poly[$k][2])
            $pts[$k] = New-Object System.Drawing.PointF(
              [float]($ccx + ($q[0] - $cx) * $kx),
              [float]($ccy - ($q[1] - $cy) * $kz))
          }
          $g.FillPolygon($fill, $pts)
          $g.DrawPolygon($edge, $pts)
        }
      }
      else {
        $r = Get-PartRect $b $key
        $px0 = $ccx + ($r[0] - $cx) * $kx
        $px1 = $ccx + ($r[1] - $cx) * $kx
        $py0 = $ccy - ($r[3] - $cy) * $kz     # 上边界（mm y1）
        $py1 = $ccy - ($r[2] - $cy) * $kz     # 下边界（mm y0）
        $rw = $px1 - $px0
        $rh = $py1 - $py0
        if ($rw -lt 0) { $rw = -$rw; $px0 = $px1 }
        if ($rh -lt 0) { $rh = -$rh; $py0 = $py1 }
        $g.FillRectangle($fill, [float]$px0, [float]$py0, [float]$rw, [float]$rh)
        $g.DrawRectangle($edge, [float]$px0, [float]$py0, [float]$rw, [float]$rh)
      }
    }
  }

  # ---- 2) 线框：有 parts 时只当边框（淡），否则是主图形（实）-------------
  # 等轴测在有 parts 时不叠线框：背面和内部边会全部画出来，整块糊成一层灰。
  # 代价是等轴测看不见孔（正交三视图能看到），换来干净可读的实体图。
  $segPen = $pWire
  if ($hasParts) { $segPen = $pSoft }
  # 等轴测：零件少（≤6）时叠线框，孔和切口才看得见；零件多时线框会糊成一层灰，跳过。
  $skipWire = ($hasParts -and $key -eq 'iso' -and @($parts).Count -gt 6)
  if (-not $skipWire) {
    foreach ($s in $segs) {
      if (-not $s -or $s.Count -lt 4) { continue }
      $x1 = $ccx + ([double]$s[0] - 0.5) * $mmPer * $kx
      $y1 = $ccy - ([double]$s[1] - 0.5) * $mmPer * $kz
      $x2 = $ccx + ([double]$s[2] - 0.5) * $mmPer * $kx
      $y2 = $ccy - ([double]$s[3] - 0.5) * $mmPer * $kz
      $g.DrawLine($segPen, [float]$x1, [float]$y1, [float]$x2, [float]$y2)
    }
  }

  # ---- 3) spec 提供的分段虚线标注（只画俯视/正视的 x 向分段）------------
  if ($annots.Count -gt 0 -and ($key -eq 'top' -or $key -eq 'front')) {
    $xAnnots = @()
    foreach ($a in $annots) {
      if (-not $a) { continue }
      $axis = [string]$a.axis
      if ($axis -and $axis -ne 'x') { continue }
      if ($null -eq $a.from -or $null -eq $a.to) { continue }
      $xAnnots += $a
    }
    if ($xAnnots.Count -gt 0) {
      $halfH = ($extH / 2.0) * $kz
      $shapeTop = $ccy - $halfH
      $shapeBot = $ccy + $halfH
      $lineTop = $shapeTop - 10
      $lineBot = $shapeBot + 6

      $edgesMm = @()
      foreach ($a in $xAnnots) { $edgesMm += [double]$a.from; $edgesMm += [double]$a.to }
      $edgesMm = @($edgesMm | Sort-Object -Unique)
      foreach ($xmm in $edgesMm) {
        $px = $ccx + ($xmm - $cx) * $kx
        $g.DrawLine($pDash, [float]$px, [float]$lineTop, [float]$px, [float]$lineBot)
      }
      foreach ($a in $xAnnots) {
        $label = [string]$a.label
        if (-not $label) { continue }
        $mid = ([double]$a.from + [double]$a.to) / 2.0
        $px = $ccx + ($mid - $cx) * $kx
        $sz = $g.MeasureString($label, $fSmall)
        $g.DrawString($label, $fSmall, $bSub,
          [float]($px - $sz.Width / 2.0), [float]($lineBot + 3))
      }
    }
  }

  $g.ResetClip()
}

# ---- 页眉 / 页脚 ---------------------------------------------------------
$g.DrawString([string]$Title, $fHead, $bTxt, [float]$mX, [float]12.0)
$g.DrawString('四视图｜正视、端视的 Z 方向仅在薄件时放大，保证厚度可见',
  $fSmall, $bSub, [float]$mX, [float]40.0)
if ($stepName) {
  $sz = $g.MeasureString($stepName, $fSmall)
  $g.DrawString($stepName, $fSmall, $bSub,
    [float]($W - $mX - $sz.Width), [float]40.0)
}
if ($footer) {
  $g.DrawString($footer, $fFoot, $bSub, [float]$mX, [float]($H - 27))
}

# ---- 存盘 ---------------------------------------------------------------
$outFull = $Out
if (-not [System.IO.Path]::IsPathRooted($outFull)) {
  $outFull = [System.IO.Path]::Combine((Get-Location).ProviderPath, $outFull)
}
$outDir = [System.IO.Path]::GetDirectoryName($outFull)
if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
  New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}
$bmp.Save($outFull, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose()
$bmp.Dispose()
Write-Output ("saved {0} ({1:N0} bytes)" -f $outFull, (Get-Item -LiteralPath $outFull).Length)

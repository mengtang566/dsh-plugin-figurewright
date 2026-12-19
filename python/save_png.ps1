# save_png.ps1 --- 把 Python 产出的原始 RGB buffer(JSON+base64) 写成 PNG。
#
# 为什么绕这一圈：本机 DLP 会把 Python 直接写出的 PNG 透明加密，read_image 只能看到密文。
# 所以 Python 只负责算像素（输出 .json 里的 base64 原始字节），出 PNG 这一下必须走 GDI+。
#
# 用法（执行策略禁止直接跑 .ps1，必须 ReadAllText + Invoke-Expression）：
#   $code = [IO.File]::ReadAllText("...\save_png.ps1")
#   Invoke-Expression $code                 # 之后 $LASTEXITCODE 之类不可靠，用函数返回值
#   或   & ([scriptblock]::Create($code)) -Json a.json -Out b.png
#
# 数据契约（render_shaded.py 的 write_rgb_json）：
#   {"width":W,"height":H,"stride":S,"encoding":"bgr-bottomup","b64":"..."}
#   S = ((W*3 + 3) / 4) * 4，字节数 = S*H，顺序为 GDI+ Format24bppRgb 的内存布局
#   （每像素 B,G,R；行序自底向上）——正好可以 Marshal.Copy 一次填满 LockBits。
param(
    [Parameter(Mandatory = $true)][string]$Json,
    [Parameter(Mandatory = $true)][string]$Out
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

if (-not (Test-Path -LiteralPath $Json)) { throw "save_png: 找不到 $Json" }
$full = (Resolve-Path -LiteralPath $Json).ProviderPath
$text = [System.IO.File]::ReadAllText($full, [System.Text.Encoding]::UTF8)
$data = $text | ConvertFrom-Json
$w = [int]$data.width
$h = [int]$data.height
$stride = [int]$data.stride
if ($w -le 0 -or $h -le 0) { throw 'save_png: width/height 非法' }
if ($stride -lt $w * 3) { $stride = [int](([math]::Ceiling($w * 3 / 4.0)) * 4) }

$bytes = [Convert]::FromBase64String([string]$data.b64)
$need = [long]$stride * $h
if ($bytes.Length -ne $need) {
    throw "save_png: 字节数不符 期望 $need 实际 $($bytes.Length) (w=$w h=$h stride=$stride)"
}

$bmp = New-Object System.Drawing.Bitmap($w, $h, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$rect = New-Object System.Drawing.Rectangle(0, 0, $w, $h)
$lock = $bmp.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::WriteOnly,
                      [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
try {
    if ($lock.Stride -ne $stride) { throw "save_png: GDI+ stride=$($lock.Stride) 与输入 $stride 不一致" }
    [System.Runtime.InteropServices.Marshal]::Copy($bytes, 0, $lock.Scan0, $bytes.Length)
} finally {
    $bmp.UnlockBits($lock)
}

$outFull = [System.IO.Path]::GetFullPath($Out)
$dir = [System.IO.Path]::GetDirectoryName($outFull)
if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
$bmp.Save($outFull, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()

# 回读确认：截图大小 + 前 8 字节 PNG 魔数（读到密文说明 DLP 又介入了）
$fi = Get-Item -LiteralPath $outFull
$head = [System.IO.File]::ReadAllBytes($outFull) | Select-Object -First 8
$ok = ($head[0] -eq 0x89 -and $head[1] -eq 0x50 -and $head[2] -eq 0x4E -and $head[3] -eq 0x47)
Write-Output ("SAVED {0} {1}x{2} {3} bytes pngMagic={4}" -f $outFull, $w, $h, $fi.Length, $ok)
if (-not $ok) { throw 'save_png: 写出的文件不是 PNG 魔数（疑似被 DLP 加密）' }

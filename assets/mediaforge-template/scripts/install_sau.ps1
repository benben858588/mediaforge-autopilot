# 安装发布器 social-auto-upload（一次性）
# 作用：把 GitHub 上 1.2 万星的 social-auto-upload 装进 tools/，提供 sau CLI
# 用法：右键"使用 PowerShell 运行"，或在项目根目录执行 .\scripts\install_sau.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$sauDir = Join-Path $root "tools\social-auto-upload"
New-Item -ItemType Directory -Force -Path (Join-Path $root "tools") | Out-Null

if (Test-Path $sauDir) {
    Write-Host "[1/4] 仓库已存在，拉取最新版…"
    Push-Location $sauDir
    & git pull --ff-only
    Pop-Location
} else {
    Write-Host "[1/4] 克隆 social-auto-upload…"
    & git clone --depth 1 https://github.com/dreammis/social-auto-upload.git $sauDir
}

# 用它自己的虚拟环境，避免污染主程序依赖
# 挑一个 3.10+ 的解释器：优先环境变量指定的，其次 PATH 里的 python
$py = $env:MEDIAFORGE_PYTHON
if (-not $py -or -not (Test-Path $py)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $py = $cmd.Source } else { $py = "python" }
}
Write-Host "  使用解释器：$py"

$venv = Join-Path $sauDir ".venv"
if (-not (Test-Path $venv)) {
    Write-Host "[2/4] 建虚拟环境…"
    & $py -m venv $venv
}

$vpy = Join-Path $venv "Scripts\python.exe"
Write-Host "[3/4] 安装依赖（首次约 3-5 分钟）…"
& $vpy -m pip install --upgrade pip -q
& $vpy -m pip install -e $sauDir -q

# 上游把 conf.py 当运行时配置，仓库里只给模板；不复制这一步 sau 必报 No module named 'conf'
$confPy = Join-Path $sauDir "conf.py"
if (-not (Test-Path $confPy)) {
    Write-Host "  复制 conf.example.py → conf.py"
    Copy-Item -LiteralPath (Join-Path $sauDir "conf.example.py") -Destination $confPy
}

Write-Host "[4/4] 装 patchright 浏览器内核…"
# 实测：npmmirror 镜像下载会 Download failure(code=1)，必须走官方源
Remove-Item Env:\PLAYWRIGHT_DOWNLOAD_HOST -ErrorAction SilentlyContinue
& $vpy -m patchright install chromium

Write-Host ""
Write-Host "完成。验证："
& (Join-Path $venv "Scripts\sau.exe") --help
Write-Host ""
Write-Host "下一步：.\scripts\login.ps1 扫码登录小红书/抖音"

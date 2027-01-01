# ============================================================
# bootstrap.ps1 —— 一条命令把 MediaForge 落到本机
#
# 做什么：复制模板 → 建主虚拟环境 → 装发布器 social-auto-upload → 体检
# 用法（在技能目录或任意位置执行）：
#   powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1 -Target D:\work\mediaforge
#
# 幂等：重复执行只补缺失部分，不会覆盖你改过的 config.yaml / .env
# ============================================================
param(
    [string]$Target = "$PWD\mediaforge",
    [switch]$SkipSau,          # 只建骨架，不装发布器（离线/网络差时用）
    [switch]$WithTasks         # 装完直接注册计划任务（建议先手动跑通一轮再加）
)

$ErrorActionPreference = "Stop"
$skillRoot = Split-Path -Parent $PSScriptRoot
$tpl = Join-Path $skillRoot "assets\mediaforge-template"

if (-not (Test-Path -LiteralPath $tpl)) {
    Write-Host "找不到模板目录：$tpl" -ForegroundColor Red
    Write-Host "确认技能包完整（assets\mediaforge-template 应该随技能一起分发）。"
    exit 1
}

Write-Host "=== 1/5 复制骨架 → $Target ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $Target | Out-Null
# Copy-Item 递归复制：已存在的同名文件跳过，避免覆盖用户已填的 .env / config.yaml
$copied = 0; $skipped = 0
Get-ChildItem -LiteralPath $tpl -Recurse -File | ForEach-Object {
    $rel = $_.FullName.Substring($tpl.Length).TrimStart('\')
    $dest = Join-Path $Target $rel
    if (Test-Path -LiteralPath $dest) { $skipped++; return }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath $_.FullName -Destination $dest
    $copied++
}
Write-Host "新复制 $copied 个文件，跳过已存在 $skipped 个"

if (-not (Test-Path -LiteralPath (Join-Path $Target "config\.env"))) {
    Copy-Item -LiteralPath (Join-Path $Target "config\.env.example") `
              -Destination (Join-Path $Target "config\.env")
    Write-Host "已生成 config\.env（空值，待填）"
}

Write-Host "=== 2/5 主虚拟环境 + 依赖 ===" -ForegroundColor Cyan
Set-Location $Target
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pyCmd) { Write-Host "PATH 里找不到 python，先装 Python 3.10+ 再来" -ForegroundColor Red; exit 1 }
if (-not (Test-Path -LiteralPath ".venv")) { & $pyCmd.Source -m venv .venv }
$vpy = ".venv\Scripts\python.exe"
& $vpy -m pip install --upgrade pip -q
& $vpy -m pip install -r requirements.txt -q

Write-Host "=== 3/5 发布器（social-auto-upload，含 patchright chromium）===" -ForegroundColor Cyan
if ($SkipSau) {
    Write-Host "已跳过。稍后手动执行 .\scripts\install_sau.ps1"
} else {
    Write-Host "首次约 3-8 分钟；浏览器内核必须走官方源，别设 PLAYWRIGHT_DOWNLOAD_HOST 镜像"
    & powershell -ExecutionPolicy Bypass -File ".\scripts\install_sau.ps1"
}

Write-Host "=== 4/5 体检 ===" -ForegroundColor Cyan
& $vpy -m app.cli doctor

Write-Host "=== 5/5 接下来你要做的三件事（只有这三件需要人）===" -ForegroundColor Green
@"
1) 填密钥     notepad "$Target\config\.env"     （ARK_API_KEY 必填，其余可选）
2) 定方向     notepad "$Target\config\config.yaml"  （把【填】的账号/赛道/连载线换成你的）
3) 扫码登录   powershell -File "$Target\scripts\login.ps1" -Platform xiaohongshu
              powershell -File "$Target\scripts\login.ps1" -Platform douyin

跑通验证（默认 dry_run，不会真发）：
   cd $Target
   .\.venv\Scripts\python.exe -m app.cli cycle --platform xiaohongshu --count 2
满意后把 config.yaml 的 pacing.dry_run 改成 false，再挂无人值守：
   powershell -File "$Target\scripts\schedule_install.ps1"
"@ | Write-Host

if ($WithTasks) {
    Write-Host "`n-WithTasks 已指定，注册计划任务…" -ForegroundColor Cyan
    & powershell -ExecutionPolicy Bypass -File ".\scripts\schedule_install.ps1"
}

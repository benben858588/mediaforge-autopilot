# 账号登录（需要你本人配合的唯一环节）
# 每个平台/账号弹一次浏览器，用手机 App 扫码，登录态会存成 cookie 文件，
# 之后 30-60 天内工厂可以无人值守发布；过期时工厂会告警并提示重跑本脚本。
# 用法：.\scripts\login.ps1            登录全部启用账号
#       .\scripts\login.ps1 xiaohongshu 只登录小红书

param([string]$Platform = "")

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$sau = Join-Path $root "tools\social-auto-upload\.venv\Scripts\sau.exe"
if (-not (Test-Path $sau)) { throw "还没装发布器，先跑 scripts\install_sau.ps1" }

$targets = @(
    @{ platform = "xiaohongshu"; account = "main" },
    @{ platform = "douyin";      account = "main" }
)

foreach ($t in $targets) {
    if ($Platform -and $t.platform -ne $Platform) { continue }
    Write-Host ""
    Write-Host "=== 登录 $($t.platform)/$($t.account) ==="
    Write-Host "浏览器窗口会弹出来，请用手机 App 扫码。登录后自动保存并校验一次。"
    & $sau $t.platform login --account $t.account --headed
    & $sau $t.platform check --account $t.account
}

Write-Host ""
Write-Host "全部完成。跑 .\.venv\Scripts\python.exe -m app.cli doctor 复查状态。"

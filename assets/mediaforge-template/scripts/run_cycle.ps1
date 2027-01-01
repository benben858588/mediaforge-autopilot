# 跑一轮闭环：出稿 → 发布 → （可选）回采数据 → 复盘调权
# 计划任务和手动都用这个入口，保证行为一致。
# 用法：.\scripts\run_cycle.ps1                正常一轮（优先消耗库存）
#       .\scripts\run_cycle.ps1 -Live          真发（忽略 dry_run）
#       .\scripts\run_cycle.ps1 -Full          一轮 + 回采 + 学习
#       .\scripts\run_cycle.ps1 -Stock 6       只备货不发

param(
    [switch]$Live,
    [switch]$Full,
    [int]$Stock = 0,
    [string]$Platform = ""
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# 统一编码。计划任务走 powershell.exe(5.1)，控制台默认 GBK：
# python 输出的 UTF-8 中文经 Tee 落盘会变乱码，无人值守唯一的排障通道就成了天书。
try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch { }
try { $OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch { }
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "主程序虚拟环境缺失：$py" }

$logDir = Join-Path $root "data\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("cycle-" + (Get-Date -Format "yyyyMMdd") + ".log")

function Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $msg
    $line | Tee-Object -FilePath $log -Append | Out-Host
}

Log "=== 开始 ==="

# 备货模式：只补库存，不投放
if ($Stock -gt 0) {
    $stockArgs = @("-m", "app.cli", "stock", "--count", "$Stock")
    if ($Platform) { $stockArgs += @("--platform", $Platform) }
    & $py @stockArgs 2>&1 | Tee-Object -FilePath $log -Append | Out-Host
    Log "=== 结束（备货） ==="
    return
}

$cycleArgs = @("-m", "app.cli", "cycle")
if ($Platform) { $cycleArgs += @("--platform", $Platform) }
if ($Live) { $cycleArgs += "--live" }
& $py @cycleArgs 2>&1 | Tee-Object -FilePath $log -Append | Out-Host

if ($Full) {
    Log "--- 数据回采 ---"
    & $py -m app.cli metrics 2>&1 | Tee-Object -FilePath $log -Append | Out-Host

    Log "--- 复盘学习 ---"
    & $py -m app.cli learn 2>&1 | Tee-Object -FilePath $log -Append | Out-Host
}

Log "=== 结束 ==="

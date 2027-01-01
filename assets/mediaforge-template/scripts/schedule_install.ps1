# 注册无人值守计划任务
# 每天 4 个发布窗口各跑一次（跟着 strategy.yaml 的时段走），夜里跑一次回采+学习。
# 用法：.\scripts\schedule_install.ps1            注册
#       .\scripts\schedule_install.ps1 -Remove    取消

param([switch]$Remove)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$runCycle = Join-Path $root "scripts\run_cycle.ps1"

$tasks = @(
    # 早间备货：把库存补回上限，白天投放只从库里取，不现赶稿
    @{ Name = "MediaForge-Stock"; At = "06:30"; Args = @("-Stock", "4") },
    @{ Name = "MediaForge-0830"; At = "08:30"; Args = @("-Full") },
    @{ Name = "MediaForge-1230"; At = "12:30"; Args = @() },
    @{ Name = "MediaForge-1845"; At = "18:45"; Args = @() },
    @{ Name = "MediaForge-2115"; At = "21:15"; Args = @() },
    @{ Name = "MediaForge-Nightly"; At = "23:40"; Args = @("-Full") }
)

if ($Remove) {
    foreach ($t in $tasks) {
        Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "已删除 $($t.Name)"
    }
    return
}

foreach ($t in $tasks) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`" {1}" -f $runCycle, ($t.Args -join " ")) `
        -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -Daily -At $t.At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2)

    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger `
        -Settings $settings -Description "MediaForge 自媒体流水线（$($t.At)）" -Force | Out-Null
    Write-Host "已注册 $($t.Name) → 每天 $($t.At)"
}

Write-Host ""
Write-Host "提醒：机器休眠时任务不会跑。控制面板→电源选项→把「睡眠」设为「从不」。"
Write-Host "查看运行结果：Get-ScheduledTaskInfo -TaskName MediaForge-0830"

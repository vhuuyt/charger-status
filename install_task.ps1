@echo off
REM ============================================================
REM  联横充电桩空闲状态 —— 每 3 分钟自动更新
REM
REM  用法（管理员 PowerShell 运行一次即可）：
REM    powershell -ExecutionPolicy Bypass -File .\install_task.ps1
REM
REM  之后 Windows 任务计划程序会每 3 分钟自动执行 update_task.cmd
REM ============================================================

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$taskName = "charger-status-update"

Write-Host "注册计划任务：$taskName" -ForegroundColor Cyan
Write-Host "目录：$dir"

$action = New-ScheduledTaskAction `
    -Execute "cmd.exe" `
    -Argument "/c `"$dir\update_task.cmd`"" `
    -WorkingDirectory $dir

# 每 3 分钟执行一次
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Minutes 3)

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "每 3 分钟抓取联横充电桩空闲状态并推送到 GitHub Pages" `
    -Force | Out-Null

Write-Host ""
Write-Host "✓ 注册成功" -ForegroundColor Green
Write-Host "  任务名：$taskName"
Write-Host "  频率  ：每 3 分钟"
Write-Host ""
Write-Host "常用命令："
Write-Host "  立即手动跑一次 : Start-ScheduledTask -TaskName $taskName"
Write-Host "  查看状态      : Get-ScheduledTask -TaskName $taskName | Get-ScheduledTaskInfo"
Write-Host "  停止          : Stop-ScheduledTask -TaskName $taskName"
Write-Host "  卸载          : Unregister-ScheduledTask -TaskName $taskName -Confirm:`$false"

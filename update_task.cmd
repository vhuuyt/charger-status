@echo off
REM ============================================================
REM  联横充电桩空闲状态 —— 定时任务实际执行脚本
REM  由 Windows 任务计划程序每 3 分钟调用一次
REM ============================================================

cd /d "%~dp0"

REM 静默执行，日志写到 update.log
python auto_update.py >> update.log 2>&1

REM 只保留最近 200 行日志，避免无限增长
if exist update.log (
    powershell -NoProfile -Command ^
      "Get-Content 'update.log' -Tail 200 | Set-Content 'update.log'"
)

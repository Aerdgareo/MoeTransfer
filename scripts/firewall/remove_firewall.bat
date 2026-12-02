@echo off
chcp 65001 >nul
REM 删除 MoeTransfer 添加的防火墙规则（需要管理员权限）

echo.
echo === 删除 MoeTransfer 防火墙规则 ===
echo.

net session >nul 2>&1
if errorlevel 1 (
    echo [错误] 需要管理员权限。请右键本文件 - 以管理员身份运行。
    pause
    exit /b 1
)

netsh advfirewall firewall delete rule name="MoeTransfer" >nul 2>&1
netsh advfirewall firewall delete rule name="MoeTransfer (UDP)" >nul 2>&1

echo [完成] 规则已删除。
echo.
pause

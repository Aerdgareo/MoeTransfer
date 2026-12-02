@echo off
chcp 65001 >nul
REM MoeTransfer 防火墙规则配置（需要管理员权限）
REM
REM 应用启动时会自己尝试添加规则；权限不足时（没有管理员）会失败，
REM 这时手机就连不进来。手动以管理员身份运行本脚本可以补上。
REM
REM TCP 8787 是传输与页面端口，UDP 8788 是设备发现端口，两个都要放行。

set RULE_NAME=MoeTransfer
set TCP_PORT=8787
set UDP_PORT=8788

echo.
echo === MoeTransfer 防火墙配置 ===
echo   规则名称: %RULE_NAME%
echo   TCP 端口: %TCP_PORT%  (传输与页面)
echo   UDP 端口: %UDP_PORT%  (设备发现)
echo.

net session >nul 2>&1
if errorlevel 1 (
    echo [错误] 需要管理员权限。请右键本文件 - 以管理员身份运行。
    pause
    exit /b 1
)

netsh advfirewall firewall delete rule name="%RULE_NAME%" >nul 2>&1
netsh advfirewall firewall add rule name="%RULE_NAME%" dir=in action=allow protocol=TCP localport=%TCP_PORT% description="MoeTransfer 局域网互传" profile=any >nul
if errorlevel 1 (
    echo [失败] 添加 TCP 规则失败。
    pause
    exit /b 1
)
netsh advfirewall firewall add rule name="%RULE_NAME% (UDP)" dir=in action=allow protocol=UDP localport=%UDP_PORT% description="MoeTransfer 设备发现" profile=any >nul

echo [完成] 规则已添加。现在手机应该能在同一个 WiFi 下发现这台电脑。
echo 如需撤销，运行 remove_firewall.bat
echo.
pause

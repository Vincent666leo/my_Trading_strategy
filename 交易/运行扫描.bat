@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 ashare_pattern_scanner.py %*
) else (
    python ashare_pattern_scanner.py %*
)
if errorlevel 1 (
    echo.
    echo 扫描失败，请确认电脑能联网，并已安装依赖。
    echo 安装依赖命令：python -m pip install requests openpyxl
    echo PyCharm请使用同一Python解释器安装上述依赖。
)
echo.
pause

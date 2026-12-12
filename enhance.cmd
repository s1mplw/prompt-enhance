@echo off
rem 本文件是 GBK 字节，必须配 936 代码页；改成 65001 会让脚本内中文变乱码。
chcp 936 >nul
setlocal
set "PYTHONIOENCODING=gbk"
set "PY=C:\Users\Administrator\AppData\Local\Programs\Python\Python314\python.exe"
if not exist "%PY%" set "PY=python"
set "SCRIPT=%~dp0prompt_enhance.py"

rem ============================================================
rem  prompt-enhance 启动器
rem  双击        -> 读剪贴板，增强后写回剪贴板
rem  拖文件上来  -> 增强该文件，结果存为 <原名>.enhanced.txt
rem ============================================================

if not exist "%SCRIPT%" (
  echo [错误] 找不到 prompt_enhance.py，请确认与本脚本同目录。
  pause
  exit /b 2
)

if "%~1"=="" goto CLIPBOARD

rem ---- 拖入文件的场景 ----
set "SRC=%~1"
set "OUT=%~dpn1.enhanced.txt"
echo 正在增强：%SRC%
"%PY%" "%SCRIPT%" -f "%SRC%" -o "%OUT%"
if errorlevel 1 (
  echo.
  echo [失败] 增强未完成，原文件未改动。
) else (
  echo.
  echo [完成] 已输出：%OUT%
)
echo.
pause
exit /b

:CLIPBOARD
echo 正在增强剪贴板内容...
"%PY%" "%SCRIPT%" --clipboard
if errorlevel 1 (
  echo.
  echo [失败] 增强未成功，剪贴板保持原样。
) else (
  echo.
  echo [完成] 结果已写回剪贴板，直接 Ctrl+V 粘贴即可。
)
echo.
pause
exit /b 0

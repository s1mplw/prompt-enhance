#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_launchers.py — 生成 Windows 批处理入口（唯一可信来源）

为什么用生成器而不是直接写 .cmd：
  cmd 按 ANSI(936/GBK) 解码脚本，且解析依赖 CRLF。用编辑器直接存 UTF-8/LF
  会让批处理跑崩（拆行、乱码）。这里统一 >> GBK + CRLF << 落盘，并断言复验。

产物：
  enhance.cmd     双击=剪贴板增强；拖文件=增强该文件并输出 <原名>.enhanced.txt
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

BODY = r"""@echo off
rem 本文件是 GBK 字节，必须配 936 代码页；改成 65001 会让脚本内中文变乱码。
chcp 936 >nul
setlocal
set "PYTHONIOENCODING=gbk"
set "PY=@@PY@@"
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
"""


def main() -> None:
    # 用生成时正在跑的解释器，别把某个人的绝对路径写死进产物
    interpreter = os.environ.get("PE_PYTHON") or sys.executable
    target = HERE / "enhance.cmd"
    body = BODY.replace("@@PY@@", interpreter)
    normalized = body.replace("\r\n", "\n").replace("\n", "\r\n")
    target.write_bytes(normalized.encode("gbk"))

    raw = target.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "不应有 BOM"
    assert raw.count(b"\n") - raw.count(b"\r\n") == 0, "存在孤立 LF"
    assert b"prompt_enhance.py" in raw
    assert b"--clipboard" in raw
    assert b"@@PY@@" not in raw, "占位符没被替换"
    raw.decode("gbk")  # GBK 可解码
    print(f"OK {target}  bytes={len(raw)}")
    print(f"   解释器：{interpreter}")


if __name__ == "__main__":
    main()

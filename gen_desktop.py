"""生成桌面入口 增强提示词.cmd。

批处理必须是 GBK + CRLF，否则 cmd 解析会碎行、中文变乱码。
用代码生成是唯一可靠的方式，不要手动用编辑器存。
"""

import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
TOOL = HERE / "prompt_enhance.py"

# 托管 runtime 优先，缺失时回退 PATH 里的 python
# 用生成时正在跑的解释器；也可以用环境变量 PE_PYTHON 指定
PREFERRED_PY = os.environ.get("PE_PYTHON") or sys.executable

DESKTOP_CANDIDATES = [
    pathlib.Path.home() / "Desktop",
    pathlib.Path(os.environ.get("OneDrive") or pathlib.Path.home()) / "Desktop",
]

BODY = r"""@echo off
chcp 936 >nul
setlocal
title 增强提示词 - 本机 WorkBuddy
set "PYTHONIOENCODING=gbk"

set "PY=@@PY@@"
set "TOOL=@@TOOL@@"

if not exist "%PY%" set "PY=python"
if not exist "%TOOL%" (
  echo [错误] 找不到主程序：
  echo   %TOOL%
  echo 请确认 tools\prompt-enhance 目录还在。
  echo.
  pause
  exit /b 1
)

echo.
echo  ==================================================
echo    增强提示词  ·  走本机 WorkBuddy，不填 key
echo  ==================================================
echo.

if not "%~1"=="" goto filemode
goto clipmode

:filemode
echo  文件模式：%~nx1
echo.
"%PY%" "%TOOL%" -f "%~1" -o "%~dpn1.enhanced.txt" --provider workbuddy -v
if errorlevel 3 goto failbackend
if errorlevel 1 goto failinput
echo.
echo  完成。结果已写入：
echo    %~dpn1.enhanced.txt
goto done

:clipmode
echo  读取剪贴板，增强后写回剪贴板 ...
echo.
"%PY%" "%TOOL%" --clipboard --provider workbuddy -v
if errorlevel 3 goto failbackend
if errorlevel 1 goto failinput
echo.
echo  完成。直接 Ctrl+V 粘贴即可。
goto done

:failinput
echo.
echo  --------------------------------------------------
echo  剪贴板是空的，或者没有可用的输入。
echo  先把草稿复制到剪贴板，再双击这个文件。
echo  也可以把 .txt 文件直接拖到本文件图标上。
echo  --------------------------------------------------
goto end_pause

:failbackend
echo.
echo  --------------------------------------------------
echo  后端没连上。按以下顺序检查：
echo.
echo   1. WorkBuddy 桌面端是否在运行（必须开着）
echo   2. 能否用命令行看到 sidecar：
echo        python prompt_enhance.py --check
echo.
echo  想完全离线、不依赖 WorkBuddy：
echo    右键本文件 - 编辑，把 --provider workbuddy 改成 --provider ollama
echo  --------------------------------------------------
goto end_pause

:done
echo.

:end_pause
echo  按任意键关闭窗口。
pause >nul
exit /b 0
"""


def pick_desktop() -> pathlib.Path:
    for d in DESKTOP_CANDIDATES:
        if d.is_dir():
            return d
    raise SystemExit("找不到桌面目录")


def render(body: str, *, py: str, tool: str) -> str:
    # 替换顺序无关，占位符互不为前缀
    return body.replace("@@PY@@", py).replace("@@TOOL@@", tool)


def write_gbk_crlf(path: pathlib.Path, text: str) -> None:
    body = text.replace("\r\n", "\n").replace("\n", "\r\n")
    raw = body.encode("gbk")
    path.write_bytes(raw)


def verify(path: pathlib.Path, must_contain: list[str]) -> None:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "不应有 UTF-8 BOM"
    lone_lf = raw.count(b"\n") - raw.count(b"\r\n")
    assert lone_lf == 0, f"存在 {lone_lf} 个孤立 LF，cmd 会碎行"
    assert raw.count(b"\r\n") > 10, "行数异常"
    text = raw.decode("gbk")
    for key in must_contain:
        assert key in text, f"关键行缺失：{key}"
    # 中文必须能在 GBK 下正常解出，不能是替换字符
    assert "\ufffd" not in text, "GBK 解码出现替换字符"


def main() -> int:
    if not TOOL.is_file():
        print(f"主程序不存在：{TOOL}", file=sys.stderr)
        return 1

    py = PREFERRED_PY if pathlib.Path(PREFERRED_PY).is_file() else "python"
    desktop = pick_desktop()
    target = desktop / "增强提示词.cmd"

    text = render(BODY, py=py, tool=str(TOOL))
    write_gbk_crlf(target, text)

    verify(target, [
        'chcp 936',
        '--provider workbuddy',
        f'set "PY={py}"',
        f'set "TOOL={TOOL}"',
        ':clipmode',
        ':filemode',
    ])

    print(f"已生成：{target}")
    print(f"  解释器：{py}")
    print(f"  主程序：{TOOL}")
    print(f"  字节数：{target.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

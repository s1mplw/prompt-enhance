"""一键打包 exe（onedir）。

必须用装了 tkinter 和 PyInstaller 的解释器跑，例如：
    python build_exe.py

托管式精简 runtime 通常不带 tkinter，跑不了这个脚本。
"""

import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "增强提示词"


def main() -> int:
    try:
        import tkinter  # noqa: F401
    except Exception:
        print("当前解释器没有 tkinter，换一个带 tkinter 的 Python 再跑这个脚本。", file=sys.stderr)
        print("Windows 官方安装包默认自带 tkinter；一些精简/嵌入式 runtime 不带。", file=sys.stderr)
        return 1

    icon = HERE / "icon.ico"
    if not icon.is_file():
        print("图标不存在，先生成 …")
        subprocess.run([sys.executable, str(HERE / "gen_icon.py")], check=True)

    # onedir 而不是 onefile：onefile 每次启动都要解压自己到临时目录，
    # 实测 2.4–3.6s；onedir 只要 0.75–1.8s。桌面放快捷方式，程序装在
    # %LOCALAPPDATA%\Programs，见 deploy.py。
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onedir",
        "--windowed",
        "--noconfirm",
        "--icon", str(icon),
        "--name", NAME,
        "--distpath", str(HERE / "dist"),
        "--workpath", str(HERE / "build"),
        "--specpath", str(HERE / "build"),
        str(HERE / "prompt_enhance_gui.py"),
    ]
    print("打包中 …")
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    tail = (proc.stdout or "")[-1500:]
    print(tail)
    if proc.returncode != 0:
        print((proc.stderr or "")[-2000:], file=sys.stderr)
        return proc.returncode

    out_dir = HERE / "dist" / NAME
    exe = out_dir / f"{NAME}.exe"
    if not exe.is_file():
        print(f"打包结束但产物不存在：{exe}", file=sys.stderr)
        return 1

    size_mb = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file()) / 1024 / 1024
    print(f"\n产物：{out_dir}")
    print(f"主程序：{exe}  ({exe.stat().st_size / 1024 / 1024:.1f} MB)")
    print(f"整个目录：{size_mb:.1f} MB")
    print("\n下一步：python deploy.py  （安装到本地并刷新桌面快捷方式）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

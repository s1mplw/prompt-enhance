"""一键部署：把打包好的 onedir 装进本地程序目录，并在桌面建快捷方式。

为什么不直接把 onefile 丢桌面：
  onefile 每次启动都要把自己解压到临时目录，实测启动 2.4–3.6s；
  同一个程序 onedir 只要 0.75–1.8s。桌面放快捷方式，程序装在标准位置，
  这才是 Windows 软件的常规形态，也省掉了每次启动的解压。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "增强提示词"
# 默认用 dist/增强提示词；也可以传一个目录：python deploy.py ./dist2/增强提示词
DIST = (Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE / "dist" / NAME)
TARGET_ROOT = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs"
TARGET = TARGET_ROOT / NAME

PS_SCRIPT = r"""$ErrorActionPreference = 'Stop'
$target = '@@TARGET@@'
if (-not (Test-Path -LiteralPath $target)) {
    Write-Output 'MISSING_TARGET'
    exit 1
}
$desktop = [Environment]::GetFolderPath('Desktop')
$lnk = Join-Path $desktop '@@NAME@@.lnk'
$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($lnk)
$sc.TargetPath = $target
$sc.WorkingDirectory = (Split-Path -LiteralPath $target)
$sc.IconLocation = "$target,0"
$sc.Description = '@@DESC@@'
$sc.WindowStyle = 1
$sc.Save()
if (Test-Path -LiteralPath $lnk) { Write-Output 'LNK_OK' } else {
    Write-Output 'LNK_FAIL'
    exit 1
}
"""


def make_shortcut() -> bool:
    exe = TARGET / f"{NAME}.exe"
    body = (PS_SCRIPT
            .replace("@@TARGET@@", str(exe).replace("'", "''"))
            .replace("@@NAME@@", NAME)
            .replace("@@DESC@@", "提示词增强 走本机 WorkBuddy"))
    # PowerShell 5.1 读 .ps1 时若无 BOM 会按 ANSI 解码，中文路径会烂掉
    tmp = HERE / "_deploy.ps1"
    tmp.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp)],
            capture_output=True, text=True, encoding="gbk", errors="replace")
        out = (r.stdout or "") + (r.stderr or "")
        print(out.strip()[:500])
        return "LNK_OK" in out
    finally:
        tmp.unlink(missing_ok=True)


def main() -> int:
    exe_src = DIST / f"{NAME}.exe"
    if not exe_src.is_file():
        print(f"没有打包产物：{exe_src}\n先跑 build_exe.py", file=sys.stderr)
        return 1

    TARGET_ROOT.mkdir(parents=True, exist_ok=True)
    if TARGET.exists():
        shutil.rmtree(TARGET)
    shutil.copytree(DIST, TARGET)
    size_mb = sum(f.stat().st_size for f in TARGET.rglob("*") if f.is_file()) / 1024 / 1024
    print(f"已安装：{TARGET}  ({size_mb:.1f} MB)")

    if not make_shortcut():
        print("快捷方式创建失败", file=sys.stderr)
        return 1
    print("桌面快捷方式：已创建")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

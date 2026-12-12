#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键把本仓库发布到 GitHub：建远端仓库 + 推 main + 打印地址。

零第三方依赖，只用标准库。

令牌来源（按优先级）：
    1. --token 参数
    2. 环境变量 GH_TOKEN / GITHUB_TOKEN
    3. Git Credential Manager 里已保存的 github.com 凭据（本机常见）

用法：
    python push_github.py                      # 默认公开仓库，名字 = 目录名
    python push_github.py --name hbm-enhance   # 指定仓库名
    python push_github.py --private            # 私有仓库
    python push_github.py --proxy http://127.0.0.1:7890   # 走代理（GitHub 被墙时必须）
    python push_github.py --check              # 只测连通与鉴权，不建仓不推送

注意：默认**不使用**系统环境里的 HTTP(S)_PROXY —— 本机那玩意儿常常是 IDE 内部
服务代理，走它会拿到 000/SSL 错误。要代理就显式给 --proxy。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
HERE = Path(__file__).resolve().parent
DEFAULT_TIMEOUT = 20.0


# ---------------------------------------------------------------- 输出

def say(msg: str) -> None:
    print(msg, flush=True)


def warn(msg: str) -> None:
    print("[!] " + msg, flush=True)


# ---------------------------------------------------------------- 网络

def build_opener(proxy: str | None) -> urllib.request.OpenerDirector:
    """proxy 为空则强制直连（忽略环境变量里的代理）。"""
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler)


def api(opener, method: str, path: str, token: str,
        payload: dict | None = None, timeout: float = DEFAULT_TIMEOUT):
    """返回 (status, parsed_json_or_text)。4xx 不抛异常，交给调用方判断。"""
    url = path if path.startswith("http") else API + path
    data = None
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "prompt-enhance-publisher",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        status = e.code
    except urllib.error.URLError as e:
        raise SystemExit(
            f"[x] 连不上 GitHub：{e.reason}\n"
            f"    这台机器到 github.com / api.github.com 的 TCP 直连是被丢弃的"
            f"（DNS 污染 + IP 层阻断）。\n"
            f"    先开梯子/Watt Toolkit 的 GitHub 加速，再带 --proxy 重跑，例如：\n"
            f"      python push_github.py --proxy http://127.0.0.1:7890"
        ) from None

    try:
        parsed = json.loads(body) if body else None
    except json.JSONDecodeError:
        parsed = body
    return status, parsed


# ---------------------------------------------------------------- 令牌

def token_from_gcm() -> str:
    """从 Git Credential Manager 取出 github.com 的密码字段。"""
    candidates = [
        str(HERE / "git-credential-manager.exe"),
        "git-credential-manager",
        "git-credential-manager-core",
    ]
    payload = b"protocol=https\nhost=github.com\n\n"
    for exe in candidates:
        try:
            out = subprocess.run(
                [exe, "get"], input=payload, capture_output=True,
                timeout=25, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        text = out.stdout.decode("utf-8", "replace")
        for line in text.splitlines():
            if line.startswith("password="):
                tok = line[len("password="):].strip()
                if tok:
                    return tok
    return ""


def resolve_token(explicit: str | None) -> str:
    if explicit:
        return explicit.strip()
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        val = (os.environ.get(key) or "").strip()
        if val:
            say(f"[i] 令牌来源：环境变量 {key}")
            return val
    tok = token_from_gcm()
    if tok:
        say(f"[i] 令牌来源：Git Credential Manager（{tok[:4]}…，{len(tok)} 字符）")
        return tok
    raise SystemExit(
        "[x] 找不到 GitHub 令牌。任选一种：\n"
        "    a) gh auth login\n"
        "    b) set GH_TOKEN=ghp_xxx 后重跑\n"
        "    c) python push_github.py --token ghp_xxx"
    )


# ---------------------------------------------------------------- git

def git(*args: str, capture: bool = True) -> subprocess.CompletedProcess:
    """在仓库目录跑 git；关掉凭据助手，避免把令牌写进 credential store。"""
    cmd = ["git", "-C", str(HERE), "-c", "credential.helper=", *args]
    return subprocess.run(cmd, capture_output=capture, text=True, check=False)


def ensure_repo_ready() -> str:
    if not (HERE / ".git").exists():
        raise SystemExit(f"[x] {HERE} 不是 git 仓库，先 git init")
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch in ("", "HEAD"):
        raise SystemExit("[x] 还没有任何提交，先 git commit")
    if branch != "main":
        warn(f"当前分支是 {branch}，推送时会推到 main 这个名字上（GitHub 默认分支名）")
    dirty = git("status", "--porcelain").stdout.strip()
    if dirty:
        warn("工作区有未提交改动，推送的只是已提交的内容：\n" + dirty)
    return branch if branch and branch != "HEAD" else "main"


def push(login: str, name: str, token: str, branch: str, proxy: str | None) -> None:
    url_clean = f"https://github.com/{login}/{name}.git"

    existing = git("remote", "get-url", "origin")
    if existing.returncode == 0:
        git("remote", "set-url", "origin", url_clean)
    else:
        git("remote", "add", "origin", url_clean)
    say(f"[i] origin -> {url_clean}")

    # 用 extraheader 带令牌：不进 remote url、不落盘、不写入凭据库
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    args = ["-c", f"http.extraheader=Authorization: Basic {basic}"]
    if proxy:
        args += ["-c", f"http.proxy={proxy}", "-c", f"https.proxy={proxy}"]
    say(f"[i] git push origin {branch} …")
    res = git(*args, "push", "-u", "origin", branch, capture=True)
    if res.returncode != 0:
        tail = (res.stderr or res.stdout or "").strip().splitlines()
        raise SystemExit("[x] 推送失败：\n" + "\n".join("    " + l for l in tail[-15:]))
    for line in (res.stderr or "").splitlines():
        if line.strip() and not line.startswith("remote:"):
            say("    " + line)


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="把当前目录发布成 GitHub 仓库（建仓 + 推送 main）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--name", help="仓库名（默认取目录名，非法字符会被替换）")
    ap.add_argument("--private", action="store_true", help="建成私有仓库（默认公开）")
    ap.add_argument("--token", help="GitHub 令牌，默认自动找")
    ap.add_argument("--proxy", help="代理地址，如 http://127.0.0.1:7890")
    ap.add_argument("--description", default="",
                    help="仓库简介，默认用 README 第一段")
    ap.add_argument("--check", action="store_true", help="只测连通与鉴权，不建仓")
    ap.add_argument("--no-push", action="store_true", help="只建仓，不推送")
    args = ap.parse_args(argv)

    name = args.name or HERE.name
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._") or "repo"
    if args.name and name != args.name:
        warn(f"仓库名被规范化为 {name!r}（GitHub 只允许字母数字 . _ -）")

    token = resolve_token(args.token)
    opener = build_opener(args.proxy)
    if args.proxy:
        say(f"[i] 走代理：{args.proxy}")
    else:
        say("[i] 直连（忽略环境变量里的代理）")

    # 1. 鉴权
    status, body = api(opener, "GET", "/user", token)
    if status == 401:
        raise SystemExit("[x] 令牌无效或已过期（401）。重新 gh auth login，或换一个 PAT。")
    if status != 200 or not isinstance(body, dict):
        raise SystemExit(f"[x] GET /user 返回 {status}：{body}")
    login = body.get("login") or ""
    say(f"[✓] 账号：{login}")

    scopes = ""
    try:
        req = urllib.request.Request(
            API + "/user",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "pe"},
        )
        with opener.open(req, timeout=10) as resp:
            scopes = resp.headers.get("X-OAuth-Scopes", "") or ""
    except Exception:
        pass
    if scopes:
        say(f"[i] 令牌权限：{scopes}")
    elif token.startswith("gho_"):
        warn("这是 Git Credential Manager 的 OAuth 令牌，通常带 repo 权限；"
             "若建仓报 403 说明权限不够，换 PAT 再来")

    # 2. 仓库是否已存在
    status, body = api(opener, "GET", f"/repos/{login}/{name}", token)
    created = False
    if status == 200 and isinstance(body, dict):
        say(f"[i] 仓库已存在，直接推送：{body.get('html_url')}")
        full_name = body.get("full_name") or f"{login}/{name}"
    elif status == 404:
        if args.check:
            say(f"[i] 仓库 {login}/{name} 尚未创建（--check 模式，不建）")
            return 0
        desc = args.description
        if not desc:
            readme = HERE / "README.md"
            if readme.exists():
                for line in readme.read_text("utf-8", "replace").splitlines():
                    s = line.strip().lstrip("#").strip()
                    if s and not s.startswith(("![", "[!", ">", "|")):
                        desc = s[:200]
                        break
        status, body = api(opener, "POST", "/user/repos", token, {
            "name": name,
            "description": desc,
            "private": bool(args.private),
            "has_issues": True,
            "has_wiki": False,
            "has_projects": False,
            "auto_init": False,
        })
        if status not in (201, 200) or not isinstance(body, dict):
            raise SystemExit(f"[x] 建仓失败 {status}：{body}")
        created = True
        full_name = body.get("full_name") or f"{login}/{name}"
        say(f"[✓] 已建仓：{body.get('html_url')}")
    else:
        raise SystemExit(f"[x] 查询仓库返回 {status}：{body}")

    if args.check:
        say("[i] --check 结束，未推送")
        return 0
    if args.no_push:
        say("[i] --no-push 结束，未推送")
        return 0

    # 3. 推送
    branch = ensure_repo_ready()
    push(login, name, token, branch, args.proxy)

    say("")
    say(f"[✓] 完成：https://github.com/{full_name}")
    say("    origin 已设为无令牌的干净地址，之后可直接 git push。")
    if created:
        say("    建议顺手做：仓库 Settings 里加 topics（prompt、tkinter、llm、workbuddy），"
            "并把 About 的 description 改成一句话。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

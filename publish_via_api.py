#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""不依赖 github.com，纯走 api.github.com 把本地仓库发布到 GitHub。

为什么需要它：这台机器到 github.com 的 TCP 是被丢包的（DNS 污染 + IP 阻断），
`git push` 走不通；但 **api.github.com** 有可用中转（steam302 的 ghapi 节点），
于是改用 GitHub 的 Git Data API 逐层重建提交树：blob → tree → commit → ref。
效果等价于 push，只是历史由 API 重建。

零第三方依赖。

用法：
    python publish_via_api.py --check                 # 只验通道与鉴权
    python publish_via_api.py                         # 默认：完整历史，公开仓库
    python publish_via_api.py --squash                # 只推 HEAD 一个根提交
    python publish_via_api.py --via direct            # 直连 api.github.com（有梯子时）
    python publish_via_api.py --via 3                 # 指定 3.ghapi.steam302.xyz
    python publish_via_api.py --private --name foo
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CANONICAL_HOST = "api.github.com"
RELAY_HOSTS = [f"{i}.ghapi.steam302.xyz" for i in (1, 2, 3, 4)]
DEFAULT_TIMEOUT = 45.0


def say(m: str) -> None:
    print(m, flush=True)


def warn(m: str) -> None:
    print("[!] " + m, flush=True)


# ---------------------------------------------------------------- git

def git(*args: str) -> str:
    res = subprocess.run(["git", "-C", str(HERE), *args],
                         capture_output=True, check=False)
    if res.returncode != 0:
        raise SystemExit("[x] git " + " ".join(args) + " 失败：\n"
                         + res.stderr.decode("utf-8", "replace"))
    return res.stdout


def git_text(*args: str) -> str:
    return git(*args).decode("utf-8", "replace")


def git_blob(sha: str) -> bytes:
    return git("cat-file", "blob", sha)


def parse_ls_tree(commit: str) -> list[dict]:
    """git ls-tree -r -z <commit> -> [{path, mode, type, sha}]"""
    raw = git("ls-tree", "-r", "-z", commit)
    entries: list[dict] = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, _, path = item.partition(b"\t")
        mode, otype, sha = meta.decode().split()
        entries.append({
            "path": path.decode("utf-8", "surrogateescape"),
            "mode": mode,
            "type": otype,
            "sha": sha,
        })
    return entries


def commit_meta(commit: str, override: dict | None = None) -> dict:
    fmt = "%an%x00%ae%x00%aI%x00%cn%x00%ce%x00%cI%x00%B"
    parts = git_text("log", "-1", "--format=" + fmt, commit).split("\0")
    while len(parts) < 7:
        parts.append("")
    meta = {
        "message": parts[6].rstrip("\n"),
        "author": {"name": parts[0], "email": parts[1], "date": parts[2]},
        "committer": {"name": parts[3], "email": parts[4], "date": parts[5]},
    }
    if override:
        for role in ("author", "committer"):
            meta[role]["name"] = override["name"]
            meta[role]["email"] = override["email"]
    return meta


def parse_identity(text: str | None) -> dict | None:
    """"Name <email>" -> {name, email}；不合法直接报错，别静默忽略。"""
    if not text:
        return None
    m = re.match(r"^\s*(.+?)\s*<([^<>\s]+@[^<>\s]+)>\s*$", text)
    if not m:
        raise SystemExit("[x] --author 要写成 \"名字 <邮箱>\"")
    return {"name": m.group(1), "email": m.group(2)}



# ---------------------------------------------------------------- 通道

class Channel:
    """一个能说 GitHub API 的 HTTPS 端点。

    relay 模式下：连接的是中转域名，但 Host 头写成 api.github.com；
    证书是 GitHub 的，所以必须跳过校验（这是用户自己的 302 通道，非公网中间人）。
    """

    def __init__(self, base: str, host_header: str, insecure: bool):
        self.base = base.rstrip("/")
        self.host_header = host_header
        self.insecure = insecure
        ctx = None
        if insecure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        self.ctx = ctx

    def call(self, method: str, path: str, token: str,
             payload: dict | None = None, timeout: float = DEFAULT_TIMEOUT):
        data = None
        headers = {
            "Host": self.host_header,
            "Accept": "application/vnd.github+json",
            "User-Agent": "prompt-enhance-publisher",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data,
                                     headers=headers, method=method)
        opener = (urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=self.ctx)) if self.ctx
            else urllib.request.build_opener(urllib.request.ProxyHandler({})))
        try:
            with opener.open(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
                return resp.status, (json.loads(body) if body else None)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(body) if body else None
            except json.JSONDecodeError:
                return e.code, body


def candidates(via: str) -> list[Channel]:
    if via == "direct":
        return [Channel("https://" + CANONICAL_HOST, CANONICAL_HOST, False)]
    if via.isdigit():
        h = f"{via}.ghapi.steam302.xyz"
        return [Channel("https://" + h, CANONICAL_HOST, True)]
    if via != "auto":
        return [Channel("https://" + via, CANONICAL_HOST, True)]
    out = [Channel("https://" + CANONICAL_HOST, CANONICAL_HOST, False)]
    out += [Channel("https://" + h, CANONICAL_HOST, True) for h in RELAY_HOSTS]
    return out


def pick_channel(token: str, via: str) -> tuple[Channel, dict]:
    last = ""
    for ch in candidates(via):
        label = ch.base.replace("https://", "") + ("" if not ch.insecure else " (中转,跳过证书校验)")
        try:
            status, body = ch.call("GET", "/user", token, timeout=15)
        except (urllib.error.URLError, OSError, ssl.SSLError) as e:
            last = f"{label}: {e}"
            say(f"    × {label} 不可达")
            continue
        if status == 200 and isinstance(body, dict):
            say(f"[✓] 通道：{label}")
            return ch, body
        if status == 401:
            raise SystemExit("[x] 令牌无效或已过期（401）。换 PAT 或重新 gh auth login。")
        last = f"{label}: HTTP {status}"
        say(f"    × {label} 返回 {status}")
    raise SystemExit("[x] 没有可用通道：\n    " + last)


# ---------------------------------------------------------------- 令牌

def token_from_gcm() -> str:
    payload = b"protocol=https\nhost=github.com\n\n"
    for exe in (str(HERE / "git-credential-manager.exe"),
                "git-credential-manager", "git-credential-manager-core"):
        try:
            out = subprocess.run([exe, "get"], input=payload,
                                 capture_output=True, timeout=25, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in out.stdout.decode("utf-8", "replace").splitlines():
            if line.startswith("password="):
                tok = line[len("password="):].strip()
                if tok:
                    return tok
    return ""


def resolve_token(explicit: str | None) -> str:
    if explicit:
        return explicit.strip()
    for k in ("GH_TOKEN", "GITHUB_TOKEN"):
        v = (os.environ.get(k) or "").strip()
        if v:
            say(f"[i] 令牌来源：环境变量 {k}")
            return v
    tok = token_from_gcm()
    if tok:
        say(f"[i] 令牌来源：Git Credential Manager（{tok[:4]}…，{len(tok)} 字符）")
        return tok
    raise SystemExit("[x] 找不到令牌：用 --token / GH_TOKEN，先 gh auth login 也行")


# ---------------------------------------------------------------- 发布

def readme_desc() -> str:
    readme = HERE / "README.md"
    if not readme.exists():
        return ""
    for line in readme.read_text("utf-8", "replace").splitlines():
        s = line.strip()
        if s.startswith("# "):
            continue          # 跳过标题（通常就是仓库名，拿来当描述没意义）
        s = s.lstrip("#").strip()
        if not s or s.startswith(("![", "[!", ">", "|", "---")):
            continue
        return s.replace("**", "")[:200]
    return ""


def ensure_repo(ch: Channel, token: str, login: str, name: str,
                private: bool) -> tuple[str, bool]:
    """返回 (owner, 是否刚创建)。"""
    status, body = ch.call("GET", f"/repos/{login}/{name}", token)
    if status == 200:
        say(f"[i] 仓库已存在：{body.get('html_url')}")
        return body.get("owner", {}).get("login") or login, False
    if status != 404:
        raise SystemExit(f"[x] 查询仓库失败 {status}：{body}")

    status, body = ch.call("POST", "/user/repos", token, {
        "name": name,
        "description": readme_desc(),
        "private": bool(private),
        "has_issues": True,
        "has_wiki": False,
        "has_projects": False,
        "auto_init": False,
    })
    if status not in (200, 201) or not isinstance(body, dict):
        raise SystemExit(f"[x] 建仓失败 {status}：{body}")
    say(f"[✓] 已建仓：{body.get('html_url')}")
    return body.get("owner", {}).get("login") or login, True


def ensure_blob_ready(ch: Channel, token: str, owner: str, name: str) -> None:
    """空仓库（新建的，或上次建到一半）不能建 blob，先探测一次并按需唤醒。"""
    probe = base64.b64encode(b"probe").decode()
    status, body = ch.call("POST", f"/repos/{owner}/{name}/git/blobs", token,
                           {"content": probe, "encoding": "base64"})
    if status in (200, 201):
        return
    if status == 409:
        seed_empty_repo(ch, token, owner, name)
        return
    raise SystemExit(f"[x] 仓库不可写 {status}：{body}")


def seed_empty_repo(ch: Channel, token: str, owner: str, name: str) -> None:
    """GitHub 的空仓库不允许创建 blob（409 Git Repository is empty）。

    先用 Contents API 放一个 README.md 把对象库唤醒。这个提交之后会变成
    孤儿（我们的第一个提交是根提交），仓库页面上看不到。
    """
    readme = HERE / "README.md"
    data = readme.read_bytes() if readme.exists() else b"# " + name.encode() + b"\n"
    status, body = ch.call("PUT", f"/repos/{owner}/{name}/contents/README.md", token, {
        "message": "seed",
        "content": base64.b64encode(data).decode(),
    })
    if status not in (200, 201):
        raise SystemExit(f"[x] 初始化空仓库失败 {status}：{body}")
    say("[i] 空仓库已用 README 唤醒（该提交会成为孤儿，不出现在历史里）")



def upload_blobs(ch: Channel, token: str, owner: str, name: str,
                 entries: list[dict], cache: dict[str, str]) -> None:
    todo = [e for e in entries if e["sha"] not in cache]
    for i, e in enumerate(todo, 1):
        content = base64.b64encode(git_blob(e["sha"])).decode()
        status, body = ch.call("POST", f"/repos/{owner}/{name}/git/blobs", token,
                               {"content": content, "encoding": "base64"})
        if status not in (200, 201) or not isinstance(body, dict):
            raise SystemExit(f"[x] 上传 blob 失败（{e['path']}）{status}：{body}")
        cache[e["sha"]] = body["sha"]
        if i % 5 == 0 or i == len(todo):
            say(f"    blob {i}/{len(todo)}")


def publish(ch: Channel, token: str, owner: str, name: str,
            squash: bool, identity: dict | None = None) -> tuple[str, int]:
    commits = git_text("rev-list", "--reverse", "HEAD").split()
    if squash:
        commits = commits[-1:]
        say(f"[i] --squash：只推 {commits[0][:7]}")
    else:
        say(f"[i] 重建 {len(commits)} 个提交：{commits[0][:7]} … {commits[-1][:7]}")

    cache: dict[str, str] = {}
    parent: str | None = None
    for idx, sha in enumerate(commits, 1):
        entries = parse_ls_tree(sha)
        upload_blobs(ch, token, owner, name, entries, cache)
        tree = [{"path": e["path"], "mode": e["mode"], "type": "blob",
                 "sha": cache[e["sha"]]} for e in entries]
        status, body = ch.call("POST", f"/repos/{owner}/{name}/git/trees", token,
                               {"tree": tree})
        if status not in (200, 201) or not isinstance(body, dict):
            raise SystemExit(f"[x] 建 tree 失败 {status}：{body}")
        tree_sha = body["sha"]

        meta = commit_meta(sha, identity)
        payload = {
            "message": meta["message"] or f"import {sha[:7]}",
            "tree": tree_sha,
            "parents": [parent] if parent else [],
            "author": meta["author"],
            "committer": meta["committer"],
        }
        status, body = ch.call("POST", f"/repos/{owner}/{name}/git/commits", token, payload)
        if status not in (200, 201) or not isinstance(body, dict):
            raise SystemExit(f"[x] 建 commit 失败 {status}：{body}")
        parent = body["sha"]
        say(f"[✓] 提交 {idx}/{len(commits)}：{parent[:7]} "
            f"{entries[0]['path'] if entries else ''}… {len(entries)} 文件")
    return parent, len(cache)


def point_branch(ch: Channel, token: str, owner: str, name: str,
                 commit_sha: str, branch: str = "main") -> None:
    status, body = ch.call("GET", f"/repos/{owner}/{name}/git/ref/heads/{branch}", token)
    if status == 200 and isinstance(body, dict):
        status, body = ch.call("PATCH", f"/repos/{owner}/{name}/git/refs/heads/{branch}",
                               token, {"sha": commit_sha, "force": True})
        if status not in (200, 201):
            raise SystemExit(f"[x] 更新分支失败 {status}：{body}")
    else:
        status, body = ch.call("POST", f"/repos/{owner}/{name}/git/refs", token,
                               {"ref": f"refs/heads/{branch}", "sha": commit_sha})
        if status not in (200, 201):
            raise SystemExit(f"[x] 创建分支失败 {status}：{body}")
    say(f"[✓] {branch} -> {commit_sha[:7]}")
    # 空仓库第一个 ref 通常已是默认分支，仍显式设一次，避免默认分支是 master
    ch.call("PATCH", f"/repos/{owner}/{name}", token, {"default_branch": branch})


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="用 Git Data API 发布到 GitHub（不依赖 github.com 的 git 通道）",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--name", help="仓库名，默认取当前目录名")
    ap.add_argument("--private", action="store_true")
    ap.add_argument("--token")
    ap.add_argument("--via", default="auto",
                    help="auto | direct | 1..4 | 自定义中转域名（默认 auto）")
    ap.add_argument("--squash", action="store_true", help="只推 HEAD，合并成一个根提交")
    ap.add_argument("--check", action="store_true", help="只验通道与鉴权")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--author", help="改写提交身份，格式 \"名字 <邮箱>\"；"
                                    "用 ID+login@users.noreply.github.com 能关联到账号")
    ap.add_argument("--topics", default="", help="逗号分隔的仓库 topics")
    ap.add_argument("--description", default="", help="仓库简介，默认取 README 第一段")
    args = ap.parse_args(argv)

    name = re.sub(r"[^A-Za-z0-9._-]+", "-", args.name or HERE.name).strip("-._") or "repo"
    if not (HERE / ".git").exists():
        raise SystemExit(f"[x] {HERE} 不是 git 仓库")
    dirty = git_text("status", "--porcelain").strip()
    if dirty:
        warn("工作区有未提交改动；推的是 **已提交** 的内容：\n" + dirty)

    token = resolve_token(args.token)
    ch, user = pick_channel(token, args.via)
    login = user.get("login") or ""
    say(f"[✓] 账号：{login}")

    if args.check:
        status, body = ch.call("GET", f"/repos/{login}/{name}", token)
        say(f"[i] {login}/{name} -> {status}"
            f"{'（已存在）' if status == 200 else '（未创建）'}")
        return 0

    owner, created = ensure_repo(ch, token, login, name, args.private)
    ensure_blob_ready(ch, token, owner, name)
    identity = parse_identity(args.author)
    head, nblob = publish(ch, token, owner, name, args.squash, identity)
    point_branch(ch, token, owner, name, head, args.branch)

    topics = [t.strip() for t in args.topics.split(",") if t.strip()]
    if topics:
        status, body = ch.call("PUT", f"/repos/{owner}/{name}/topics", token,
                               {"names": topics})
        say(f"[{'✓' if status in (200, 201) else '!'}] topics {status}：{topics}")

    desc = args.description or readme_desc()
    if desc:
        status, body = ch.call("PATCH", f"/repos/{owner}/{name}", token,
                               {"description": desc})
        say(f"[{'✓' if status == 200 else '!'}] 描述 {status}：{desc}")

    say("")
    say(f"[✓] 完成：https://github.com/{owner}/{name}  （{nblob} 个 blob）")
    say("    打开 github.com 若被墙，用 302 工具的浏览器加速或改 hosts 指向 127.0.0.1:10610。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

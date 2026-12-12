#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest.py — 离线自检，不需要 API Key、不访问外网。

覆盖：
  1. 模板完整性（与 WorkBuddy 原版一致）
  2. {input} 渲染
  3. 引号清洗（含中文弯引号）
  4. OpenAI endpoint 归一化
  5. mock OpenAI 兼容接口的完整链路
  6. mock WorkBuddy sidecar 的完整链路（payload 形状 + 免 key）
  7. auto 回退链（workbuddy 挂了 -> openai）
  8. 空输入 / 缺 key 的错误码
  9. 配置优先级（命令行 > 环境变量 > config.json）
 10. 本地地址判定（决定是否绕过系统代理）

跑法：
  python selftest.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import prompt_enhance as pe

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


# ---------------------------------------------------------------------------
# mock 服务
# ---------------------------------------------------------------------------


class MockOpenAI(BaseHTTPRequestHandler):
    """模拟 OpenAI 兼容 /v1/chat/completions。"""

    received: dict = {}

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        MockOpenAI.received = {
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "model": body.get("model"),
            "sys": body["messages"][0]["content"],
            "usr": body["messages"][1]["content"],
        }
        payload = {"choices": [{"message": {"content": '"\u6574\u7406\u5e76\u8f93\u51fa\u6e05\u5355"'}}]}
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a: object) -> None:
        pass


class MockWorkBuddy(BaseHTTPRequestHandler):
    """模拟 WorkBuddy sidecar 的 /api/v1/llm/completions。"""

    received: dict = {}

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}
        MockWorkBuddy.received = {
            "path": self.path,
            "raw": raw,
            "auth": self.headers.get("Authorization"),
            "body": body,
        }
        # 空 payload 走 WorkBuddy 真实的参数校验分支：不调用模型，立即返回
        if not body.get("systemPrompt"):
            payload = {"text": "", "success": False, "error": "eA is not iterable"}
        else:
            payload = {"text": '"用哈希扫描目录，输出重复清单"', "success": True}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a: object) -> None:
        pass


def _serve(handler: type[BaseHTTPRequestHandler]) -> tuple[HTTPServer, int]:
    srv = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


# ---------------------------------------------------------------------------
# 用例
# ---------------------------------------------------------------------------


def test_templates() -> None:
    print("\n[1] 模板完整性")
    check("system 含语言最高优先级", "Language matching is the highest priority" in pe.SYSTEM_TEMPLATE)
    check("system 含 800 字符上限", "around 800 characters" in pe.SYSTEM_TEMPLATE)
    check("user 含语言一致性段", "CRITICAL PRIORITY - LANGUAGE CONSISTENCY" in pe.USER_TEMPLATE)
    check("user 含 {input} 占位", "{input}" in pe.USER_TEMPLATE)

    print("\n[2] 渲染")
    rendered = pe.render_user_prompt("帮我整理下载文件夹")
    check("占位符被替换", "{input}" not in rendered)
    check("草稿被注入", "帮我整理下载文件夹" in rendered)


def test_strip() -> None:
    print("\n[3] 引号清洗")
    cases = [
        ('"abc"', "abc"),
        ("'abc'", "abc"),
        ("\u201cabc\u201d", "abc"),
        ("\u2018abc\u2019", "abc"),
        ("abc", "abc"),
        ('  " a "  ', " a "),
        ('""', ""),
    ]
    for src, want in cases:
        got = pe.strip_wrapping_quotes(src)
        check(f"{src!r} -> {want!r}", got == want, f"实际 {got!r}")


def test_endpoint() -> None:
    print("\n[4] endpoint 归一化")
    check("补 /v1",
          pe.Config(base_url="https://api.deepseek.com").endpoint
          == "https://api.deepseek.com/v1/chat/completions")
    check("已有 /v1 不重复",
          pe.Config(base_url="https://x.com/v1").endpoint
          == "https://x.com/v1/chat/completions")
    check("完整 URL 原样",
          pe.Config(base_url="https://x.com/v1/chat/completions").endpoint
          == "https://x.com/v1/chat/completions")
    check("本地端口",
          pe.Config(base_url="http://localhost:11434").endpoint
          == "http://localhost:11434/v1/chat/completions")


def test_openai_roundtrip() -> None:
    print("\n[5] mock OpenAI 链路")
    srv, port = _serve(MockOpenAI)
    try:
        cfg = pe.Config(provider=pe.PROVIDER_OPENAI,
                        base_url=f"http://127.0.0.1:{port}",
                        api_key="k-123456789", model="mock", retries=0)
        out, backend = pe.enhance("帮我整理下载文件夹", cfg)
        r = MockOpenAI.received
        check("后端标记", backend == "openai", f"实际 {backend}")
        check("请求路径正确", r.get("path") == "/v1/chat/completions", f"实际 {r.get('path')}")
        check("Bearer 头正确", r.get("auth") == "Bearer k-123456789")
        check("模型透传", r.get("model") == "mock")
        check("system 已发送", str(r.get("sys", "")).startswith("You are a Prompt Engineering Expert"))
        check("草稿注入 user", "帮我整理下载文件夹" in str(r.get("usr", "")))
        check("结果去引号", out == "整理并输出清单", f"实际 {out!r}")
    finally:
        srv.shutdown()


def test_workbuddy_roundtrip() -> None:
    print("\n[6] mock WorkBuddy sidecar 链路")
    srv, port = _serve(MockWorkBuddy)
    try:
        cfg = pe.Config(provider=pe.PROVIDER_WORKBUDDY,
                        workbuddy_url=f"http://127.0.0.1:{port}", retries=0)
        out, backend = pe.enhance("写个脚本清理重复图片", cfg)
        r = MockWorkBuddy.received
        body = r.get("body") or {}
        check("后端标记", backend == "workbuddy", f"实际 {backend}")
        check("路径正确", r.get("path") == pe.WB_COMPLETIONS_PATH, f"实际 {r.get('path')}")
        check("不带 Authorization", r.get("auth") is None, f"实际 {r.get('auth')}")
        check("systemPrompt 字段", str(body.get("systemPrompt", "")).startswith("You are a Prompt Engineering Expert"))
        check("userPrompt 注入草稿", "写个脚本清理重复图片" in str(body.get("userPrompt", "")))
        check("maxTurns=1", body.get("maxTurns") == 1, f"实际 {body.get('maxTurns')}")
        check("agentName 正确", body.get("agentName") == "enhance-prompt", f"实际 {body.get('agentName')}")
        check("model 留空时不传", "model" not in body, f"实际 {body.get('model')}")
        check("结果去引号", out == "用哈希扫描目录，输出重复清单", f"实际 {out!r}")

        # 显式指定 model 时应透传
        cfg2 = pe.Config(provider=pe.PROVIDER_WORKBUDDY,
                         workbuddy_url=f"http://127.0.0.1:{port}",
                         model="glm-4", retries=0)
        pe.enhance("测试", cfg2)
        check("显式 model 透传", (MockWorkBuddy.received.get("body") or {}).get("model") == "glm-4")

        # 空 payload 探测：应命中且不报错
        check("探测函数识别本服务", pe._probe_workbuddy(f"http://127.0.0.1:{port}"))
    finally:
        srv.shutdown()

    print("\n[6b] 探测函数对非服务端口应返回 False")
    check("死端口不误判", not pe._probe_workbuddy("http://127.0.0.1:1", timeout=0.5))


def test_auto_fallback() -> None:
    print("\n[7] auto 回退链：workbuddy 不可用 -> openai")
    srv, port = _serve(MockOpenAI)
    try:
        cfg = pe.Config(
            provider=pe.PROVIDER_AUTO,
            workbuddy_url="http://127.0.0.1:1",   # 死端口，workbuddy 必失败
            base_url=f"http://127.0.0.1:{port}",
            api_key="k-fallback",
            model="mock",
            retries=0,
            timeout=3,
        )
        out, backend = pe.enhance("回退测试", cfg)
        check("回退到 openai", backend == "openai", f"实际 {backend}")
        check("回退结果有效", bool(out.strip()), f"实际 {out!r}")
    finally:
        srv.shutdown()

    print("\n[7b] 显式 provider 不偷偷换后端")
    try:
        pe.enhance("x", pe.Config(provider=pe.PROVIDER_WORKBUDDY,
                                  workbuddy_url="http://127.0.0.1:1",
                                  retries=0, timeout=2))
        check("显式 workbuddy 失败应抛错", False)
    except pe.EnhanceError as exc:
        check("显式 workbuddy 失败抛错", exc.code in ("network_error", "provider_unavailable"),
              f"实际 {exc.code}")


def test_errors() -> None:
    print("\n[8] 错误分支")
    try:
        pe.enhance("   ", pe.Config())
        check("空输入应抛错", False)
    except pe.EnhanceError as exc:
        check("空输入错误码", exc.code == "empty_input", f"实际 {exc.code}")

    try:
        pe.enhance("x", pe.Config(provider=pe.PROVIDER_OPENAI, api_key=""))
        check("缺 key 应抛错", False)
    except pe.EnhanceError as exc:
        check("缺 key 错误码", exc.code == "config_error", f"实际 {exc.code}")

    # 本地地址不该被要求 key（Ollama 常见）
    check("本地地址免 key 校验通过", "127.0.0.1" in pe.Config(
        provider=pe.PROVIDER_OPENAI, base_url="http://127.0.0.1:11434").base_url)


def test_config_priority() -> None:
    print("\n[9] 配置优先级")
    with tempfile.TemporaryDirectory() as td:
        cfg_path = Path(td) / "config.json"
        cfg_path.write_text(json.dumps({
            "provider": "ollama",
            "base_url": "https://from-file.example",
            "api_key": "file-key",
            "model": "file-model",
            "workbuddy_url": "http://127.0.0.1:9999",
        }), encoding="utf-8")

        class Args:
            config = str(cfg_path)
            provider = "openai"
            base_url = None
            api_key = None
            model = "cli-model"
            workbuddy_url = None
            timeout = None

        keys = ("PE_PROVIDER", "PE_BASE_URL", "PE_API_KEY", "PE_MODEL", "PE_WORKBUDDY_URL")
        old = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["PE_BASE_URL"] = "https://from-env.example"
            os.environ["PE_PROVIDER"] = "auto"
            for k in ("PE_API_KEY", "PE_MODEL", "PE_WORKBUDDY_URL"):
                os.environ.pop(k, None)
            cfg = pe.resolve_config(Args())
            check("命令行 provider 覆盖 env", cfg.provider == "openai", f"实际 {cfg.provider}")
            check("env 覆盖文件 base_url", cfg.base_url == "https://from-env.example")
            check("文件提供 api_key", cfg.api_key == "file-key")
            check("命令行覆盖文件 model", cfg.model == "cli-model")
            check("文件提供 workbuddy_url", cfg.workbuddy_url == "http://127.0.0.1:9999")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_local_host() -> None:
    print("\n[10] 本地地址判定（决定是否绕过代理）")
    for host in ("127.0.0.1", "localhost", "127.0.0.5", "::1"):
        check(f"{host} 判定为本地", pe._is_local_host(host))
    for host in ("api.deepseek.com", "example.org", None):
        check(f"{host} 判定为非本地", not pe._is_local_host(host))

    check("本地 URL 用禁代理 opener",
          type(pe._opener_for("http://127.0.0.1:1/")).__name__ == "OpenerDirector")


def main() -> int:
    print("prompt-enhance 自检（离线，无外网请求）")
    test_templates()
    test_strip()
    test_endpoint()
    test_openai_roundtrip()
    test_workbuddy_roundtrip()
    test_auto_fallback()
    test_errors()
    test_config_priority()
    test_local_host()
    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

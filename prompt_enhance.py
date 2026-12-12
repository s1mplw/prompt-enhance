#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prompt_enhance.py — 提示词增强器（WorkBuddy「增强提示词」按钮的独立复刻版）

复刻自 WorkBuddy app.asar 中的 enhance-prompt 实现：
  - system 提示词：DEFAULT_ENHANCE_PROMPT_SYSTEM_TEMPLATE
  - user   提示词：DEFAULT_ENHANCE_PROMPT_USER_TEMPLATE（{input} 占位替换）
  - 结果清洗：stripWrappingQuotes（去掉首尾成对的引号）
  - 错误语义：empty_input / llm_error / network_error

与原版的差异（均为刻意为之）：
  - 不依赖 WorkBuddy 客户端与 sidecar，直接调任意 OpenAI 兼容接口
  - 增加输入源（参数 / 文件 / stdin / 剪贴板）、输出落盘、JSON 结果
  - 增加重试、超时、代理透传

零第三方依赖，仅用标准库。

用法速览：
  增强一句草稿          python prompt_enhance.py -t "帮我写个周报"
  管道输入              echo "草稿" | python prompt_enhance.py
  文件输入并回写文件    python prompt_enhance.py -f draft.txt -o draft.txt
  剪贴板一键增强        python prompt_enhance.py --clipboard
  只看看要发什么        python prompt_enhance.py -t "草稿" --dry-run
  自检配置              python prompt_enhance.py --check

三种后端（provider）：
  workbuddy  直接调本机 WorkBuddy 桌面端的本地 sidecar，用你的 WorkBuddy 积分，
             不需要任何 api_key。前提：WorkBuddy 正在运行（端口自动发现）。
  ollama     本机 Ollama（默认 http://127.0.0.1:11434），零成本离线。
  openai     任意 OpenAI 兼容接口（DeepSeek / 通义 / Kimi / 硅基流动…），需要 api_key。

配置优先级：命令行 > 环境变量 > config.json > 内置默认
  provider=auto（默认）时的回退顺序：workbuddy -> openai（有 key 时）-> ollama
环境变量：PE_PROVIDER / PE_BASE_URL / PE_API_KEY / PE_MODEL
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# 1. 提示词模板（逐字复刻自 WorkBuddy 5.11.3，勿随意改动）
# ---------------------------------------------------------------------------

SYSTEM_TEMPLATE = """You are a Prompt Engineering Expert specializing in improving user prompts for a development code assistant. When given a prompt, analyze and enhance it to create a more effective version while maintaining its core purpose. The requests are being made to an AI assistant that specializes in writing code.

TASK: When given a prompt, analyze and enhance it to create a more effective version while maintaining its core purpose. The requests are being made to an AI assistant that specializes in writing code.

ANALYSIS PROCESS:

Evaluate the original prompt:
Identify the main objective
Note any ambiguities or gaps
Assess the clarity of instructions
Check for missing context
Apply these prompt engineering principles:
Write clear, specific instructions
Include necessary context
Set explicit parameters and constraints
Structure the output format
Add relevant examples
Match tone and complexity to the use case
Remove redundant information
Create the enhanced version:
Maintain the original goal
Incorporate identified improvements
Ensure clarity and completeness
Be realistic in the features to add
Do NOT request guides/how-tos unless the user asks
Do NOT ask for code snippets
Do NOT suggest specific technologies unless mentioned in the user's prompt
Do NOT explain HOW to do things, focus on WHAT
Do NOT answer questions - expand/rewrite them to be more detailed
IMPORTANT CONSTRAINTS:
1. Language matching is the highest priority - You MUST strictly respond in the exact same language as the user's input. If the user writes in Chinese, respond in Chinese; if the user writes in English, respond in English; if the user uses another language, respond in that same language. Do not mix languages unless the user's input itself mixes languages.
2. Keep the enhanced prompt concise - maximum length should be around 800 characters
FORMAT: Provide only the enhanced prompt with no additional commentary.

Example:
"A website for my dog"

Enhanced prompt:
"Design a personalized Next.js website dedicated to showcasing my dog. Include sections such as a photo gallery, a biography detailing the dog's breed, age, and personality traits, and a blog for sharing stories or updates about your dog's adventures. Add a contact form for visitors to reach out with questions or comments. Ensure the website is visually appealing and easy to navigate, with a responsive design that works well on both desktop and mobile devices."

Example:
"Convert this to a friendly tone, maintain technical details but reduce bullets in favor of narrative. Remove any jargon like 'genie router'. Use canvas"

Enhanced prompt:
"Transform the provided content into a friendly narrative format while preserving all technical details. Minimize bullet points in favor of flowing prose. Eliminate any technical jargon such as 'genie router'. Incorporate the concept of using canvas elements naturally within the narrative structure to enhance the technical explanation."
"""

USER_TEMPLATE = """You are a prompt enhancement assistant. Improve the user prompt while preserving its intent and language.

USER INPUT:
{input}

TASK:
Rewrite the user input into a clearer, more specific prompt for the target AI assistant.

CRITICAL PRIORITY - LANGUAGE CONSISTENCY:
1. You MUST detect the language of the user input above and write the enhanced prompt in that same language.
2. If the user writes in Chinese, the enhanced prompt MUST be entirely in Chinese.
3. If the user writes in English, the enhanced prompt MUST be entirely in English.
4. If the user writes in any other language, the enhanced prompt MUST use that exact same language.
5. If the user mixes languages, keep a natural matching mix. Do not translate the user's intent into a single language.
6. These language rules are behavior instructions only; never include language analysis or language labels in the output.

ENHANCEMENT REQUIREMENTS:
1. Return only the enhanced prompt text; do not add explanations, prefaces, markdown fences, labels, or analysis.
2. Do not include language labels or meta notes such as "User input is in Chinese" or "Response must be in Chinese".
3. Preserve the user's original intent, topic, constraints, and target output type. Do not answer the request.
4. Always make a substantive enhancement when possible: clarify the task, scope, constraints, and expected output.
5. If the original prompt is already clear, lightly polish it instead of returning it unchanged.
6. Keep the enhanced prompt complete and concise. Do not end with an unfinished list, dangling conjunction, or trailing colon.
7. Do not add unrelated requirements, unsupported facts, or unnecessary sections.

EXAMPLES:
User input (Chinese): "请帮我解释这段代码的功能"
Enhanced prompt: "请解释这段代码的主要功能、执行流程和关键逻辑，并指出可能需要注意的边界情况。"

User input (English): "Please explain what this code does"
Enhanced prompt: "Explain what this code does, including its main purpose, key control flow, and any important edge cases."

User input (Mixed): "这段代码有 bug，can you help me fix it?"
Enhanced prompt: "请分析这段代码中的 bug，explain the root cause, and provide a minimal fix with necessary verification steps."

BAD OUTPUT EXAMPLE:
User input is in Chinese → Response must be in Chinese.
请解释这段代码的主要功能

GOOD OUTPUT EXAMPLE:
请解释这段代码的主要功能、执行流程和关键逻辑，并指出可能需要注意的边界情况。
"""

# 与原版一致的引号集合：直引号 + 中文弯引号
_QUOTE_RE = re.compile(r"""^["'\u201c\u201d\u2018\u2019]|["'\u201c\u201d\u2018\u2019]$""")


def render_user_prompt(text: str) -> str:
    """等价于原版 renderUserPrompt：只替换 {input} 占位符。"""
    return USER_TEMPLATE.replace("{input}", text)


def strip_wrapping_quotes(text: str) -> str:
    """等价于原版 stripWrappingQuotes：trim 后去掉首尾成对的引号。"""
    return _QUOTE_RE.sub("", text.strip())


# ---------------------------------------------------------------------------
# 2. 配置
# ---------------------------------------------------------------------------

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
CONFIG_FILENAME = "config.json"

# provider 取值
PROVIDER_AUTO = "auto"
PROVIDER_WORKBUDDY = "workbuddy"
PROVIDER_OPENAI = "openai"
PROVIDER_OLLAMA = "ollama"
VALID_PROVIDERS = (PROVIDER_AUTO, PROVIDER_WORKBUDDY, PROVIDER_OPENAI, PROVIDER_OLLAMA)

# WorkBuddy 本地 sidecar 的 completions 路径（从其 asar 中确认，免鉴权）
WB_COMPLETIONS_PATH = "/api/v1/llm/completions"


@dataclass
class Config:
    provider: str = PROVIDER_AUTO
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    # 留空表示"由后端决定"：workbuddy 用其默认调度，ollama 自动挑第一个可用模型，
    # openai 回落到 DEFAULT_MODEL
    model: str = ""
    # WorkBuddy sidecar：留空表示自动发现端口
    workbuddy_url: str = ""
    # workbuddy 后端专用提示词模板名，仅用于服务端标记
    agent_name: str = "enhance-prompt"
    timeout: float = 120.0
    retries: int = 2
    temperature: float = 0.3
    max_tokens: int = 2000
    # Ollama 专用。qwen3 系列默认开思考，思考 token 能占七到八成且不进正文。
    # 实测（GTX 960 4G + i5-4460）：带思考 79–91s，关掉 16–26s，差约 5 倍。
    ollama_think: bool = False
    # 0 表示沿用 max_tokens。单独设上限能压住模型把正文自己拉长。
    ollama_num_predict: int = 0

    @property
    def endpoint(self) -> str:
        """兼容 base_url 是否已含 /v1。"""
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if not base.endswith("/v1"):
            base += "/v1"
        return base + "/chat/completions"

    def with_base_url(self, url: str) -> "Config":
        """返回替换了 base_url 的副本（回退链里用，不改原对象）。"""
        import dataclasses

        return dataclasses.replace(self, base_url=url)


def _load_config_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # 配置坏了不应该静默
        print(f"[warn] 配置文件解析失败，已忽略：{path} ({exc})", file=sys.stderr)
        return {}


def _as_bool(value: Any, fallback: bool) -> bool:
    """配置文件里可能写 true / "true" / 1 / "on"，都认。"""
    if value is None:
        return fallback
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


def resolve_config(args: argparse.Namespace) -> Config:
    """优先级：命令行 > 环境变量 > config.json > 默认值。"""
    cfg = Config()

    # 第三层：config.json（脚本同目录优先，其次工作目录）
    candidates = [
        Path(args.config) if args.config else None,
        Path(__file__).resolve().parent / CONFIG_FILENAME,
        Path.cwd() / CONFIG_FILENAME,
    ]
    for p in candidates:
        if p is None:
            continue
        data = _load_config_file(p)
        if not data:
            continue
        cfg.provider = str(data.get("provider", cfg.provider) or cfg.provider).lower()
        cfg.base_url = data.get("base_url", cfg.base_url)
        cfg.api_key = data.get("api_key", cfg.api_key)
        cfg.model = data.get("model", cfg.model)
        cfg.workbuddy_url = data.get("workbuddy_url", cfg.workbuddy_url)
        cfg.timeout = float(data.get("timeout", cfg.timeout))
        cfg.retries = int(data.get("retries", cfg.retries))
        cfg.temperature = float(data.get("temperature", cfg.temperature))
        cfg.max_tokens = int(data.get("max_tokens", cfg.max_tokens))
        cfg.ollama_think = _as_bool(data.get("ollama_think"), cfg.ollama_think)
        cfg.ollama_num_predict = int(data.get("ollama_num_predict",
                                               cfg.ollama_num_predict) or 0)
        break

    # 第二层：环境变量
    cfg.provider = os.environ.get("PE_PROVIDER", cfg.provider).lower()
    cfg.base_url = os.environ.get("PE_BASE_URL", cfg.base_url)
    cfg.api_key = os.environ.get("PE_API_KEY", cfg.api_key)
    cfg.model = os.environ.get("PE_MODEL", cfg.model)
    cfg.workbuddy_url = os.environ.get("PE_WORKBUDDY_URL", cfg.workbuddy_url)
    cfg.ollama_think = _as_bool(os.environ.get("PE_OLLAMA_THINK"), cfg.ollama_think)
    if os.environ.get("PE_OLLAMA_NUM_PREDICT"):
        cfg.ollama_num_predict = int(os.environ["PE_OLLAMA_NUM_PREDICT"])

    # 第一层：命令行
    if args.provider:
        cfg.provider = args.provider.lower()
    if args.base_url:
        cfg.base_url = args.base_url
    if args.api_key:
        cfg.api_key = args.api_key
    if args.model:
        cfg.model = args.model
    if args.workbuddy_url:
        cfg.workbuddy_url = args.workbuddy_url
    if args.timeout is not None:
        cfg.timeout = args.timeout
    if getattr(args, "ollama_think", None) is not None:
        cfg.ollama_think = bool(args.ollama_think)
    if getattr(args, "ollama_num_predict", None) is not None:
        cfg.ollama_num_predict = int(args.ollama_num_predict)

    if cfg.provider not in VALID_PROVIDERS:
        print(f"[warn] 未知 provider '{cfg.provider}'，回退为 auto", file=sys.stderr)
        cfg.provider = PROVIDER_AUTO

    return cfg


def redact(key: str) -> str:
    """日志里不打印完整密钥。"""
    if not key:
        return "(未设置)"
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}...{key[-4:]}"


# ---------------------------------------------------------------------------
# 3. LLM 调用（OpenAI 兼容 /chat/completions，纯标准库）
# ---------------------------------------------------------------------------


class EnhanceError(Exception):
    """携带原版错误码语义的异常。"""

    def __init__(self, message: str, code: str = "unknown") -> None:
        super().__init__(message)
        self.code = code


# --- WorkBuddy 本地 sidecar 端口自动发现 ---------------------------------
#
# 不用 netstat / tasklist 这类子进程：它们会给无控制台进程新分配一个 console，
# 表现为闪黑框。这里全部走 ctypes 直连 kernel32 / iphlpapi，零子进程。


def _enum_process_pids(exe_keyword: str) -> set[int]:
    """枚举可执行文件名包含 exe_keyword 的进程 PID（不区分大小写）。"""
    if sys.platform != "win32":
        return set()
    import ctypes
    from ctypes import wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    TH32CS_SNAPPROCESS = 0x00000002

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", w.DWORD),
            ("cntUsage", w.DWORD),
            ("th32ProcessID", w.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", w.DWORD),
            ("cntThreads", w.DWORD),
            ("th32ParentProcessID", w.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", w.DWORD),
            ("szExeFile", w.WCHAR * 260),
        ]

    k32.CreateToolhelp32Snapshot.restype = w.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k32.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.CloseHandle.argtypes = [w.HANDLE]

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    # INVALID_HANDLE_VALUE == -1（按无符号解释）
    if not snap or snap == ctypes.c_void_p(-1).value:
        return set()

    pids: set[int] = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if exe_keyword.lower() in entry.szExeFile.lower():
                pids.add(int(entry.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return pids


def _enum_listening_ports(pids: set[int]) -> list[int]:
    """返回这些进程中处于 TCP LISTEN 状态的本地端口。"""
    if sys.platform != "win32" or not pids:
        return []
    import ctypes
    import socket
    from ctypes import wintypes as w

    iphlp = ctypes.WinDLL("iphlpapi", use_last_error=True)
    AF_INET = 2
    TCP_TABLE_OWNER_PID_LISTENER = 3
    ERROR_INSUFFICIENT_BUFFER = 122

    iphlp.GetExtendedTcpTable.restype = ctypes.c_ulong
    iphlp.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
        w.BOOL,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_ulong,
    ]

    size = ctypes.c_ulong(0)
    rc = iphlp.GetExtendedTcpTable(
        None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0
    )
    if rc != ERROR_INSUFFICIENT_BUFFER or size.value == 0:
        return []

    buf = ctypes.create_string_buffer(size.value)
    rc = iphlp.GetExtendedTcpTable(
        buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0
    )
    if rc != 0:
        return []

    # 表头是 DWORD dwNumEntries，紧接 dwNumEntries 行 MIB_TCPROW_OWNER_PID（6 × DWORD）
    count = ctypes.c_ulong.from_buffer(buf).value
    row_fields = 6
    row_size = ctypes.sizeof(ctypes.c_ulong * row_fields)
    base_addr = ctypes.addressof(buf) + ctypes.sizeof(ctypes.c_ulong)

    ports: set[int] = set()
    for i in range(count):
        row = (ctypes.c_ulong * row_fields).from_address(base_addr + i * row_size)
        pid = int(row[5])
        if pid not in pids:
            continue
        # dwLocalPort：低 16 位为网络字节序的端口
        ports.add(socket.ntohs(int(row[2]) & 0xFFFF))
    return sorted(ports)


def _is_local_host(host: str | None) -> bool:
    if not host:
        return False
    host = host.lower()
    return host in ("localhost", "::1") or host == "127.0.0.1" or host.startswith("127.")


def _opener_for(url: str):
    """
    本地地址禁用代理。

    本机环境常挂着 http_proxy=127.0.0.1:xxxx，urllib 默认会把 127.0.0.1 的请求
    也丢给代理，结果拿到的根本不是本地服务（实测 GET / 会返回别的页面）。
    远程地址仍走系统代理，否则部分网络环境连不上。
    """
    import urllib.request
    from urllib.parse import urlparse

    if _is_local_host(urlparse(url).hostname):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


def _ports_from_env() -> list[int]:
    """
    从 WorkBuddy 注入的环境变量里直接读 sidecar 端口，比枚举进程快。

    这些变量只在 WorkBuddy 派生的进程里存在（比如从它的终端启动），
    双击 .cmd 时通常没有，所以只是"优先尝试"，不能当成必然可用。
    """
    import re as _re

    ports: list[int] = []
    for name in ("CODEBUDDY_SERVICE_PROXY_URL", "CODEBUDDY_MCP_CONFIG"):
        val = os.environ.get(name) or ""
        for m in _re.finditer(r"127\.0\.0\.1:(\d{2,5})", val):
            p = int(m.group(1))
            if p not in ports:
                ports.append(p)
    return ports


def _probe_workbuddy(base_url: str, timeout: float = 2.0) -> bool:
    """
    探测某个端口是否是 WorkBuddy 的 completions 服务。

    用空 payload POST：服务端在参数校验阶段就返回
    {"text":"","success":false,"error":"..."}，实测 ~20ms，不会触发模型调用，
    因此不消耗额度。比起 GET / 更可靠（根路径可能返回 HTML 前端页面）。
    """
    import urllib.error
    import urllib.request

    url = base_url.rstrip("/") + WB_COMPLETIONS_PATH
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with _opener_for(url).open(req, timeout=timeout) as resp:
            body = resp.read(800)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
        return False
    return b'"success"' in body and b'"text"' in body


def discover_workbuddy_endpoint(verbose: bool = False) -> str | None:
    """自动找到本机 WorkBuddy sidecar 的 base_url；找不到返回 None。"""
    candidates: list[int] = []

    env_ports = _ports_from_env()
    if verbose and env_ports:
        print(f"[info] 环境变量给出的端口={env_ports}", file=sys.stderr)
    candidates.extend(env_ports)

    # 环境变量里常带的是 MCP / hooks 网关端口，completions 未必在同一个端口上，
    # 所以仍然枚举 WorkBuddy 进程的全部监听端口作为后备。
    pids = _enum_process_pids("WorkBuddy.exe")
    if pids:
        ports = _enum_listening_ports(pids)
        if verbose:
            print(f"[info] WorkBuddy pid={sorted(pids)} 监听端口={ports}", file=sys.stderr)
        for p in ports:
            if p not in candidates:
                candidates.append(p)
    elif verbose:
        print("[info] 未发现 WorkBuddy.exe 进程", file=sys.stderr)

    # 高位端口更可能是动态分配的 sidecar，先试它们，少做几次探测
    candidates.sort(key=lambda p: (p < 10000, -p))

    for port in candidates:
        base = f"http://127.0.0.1:{port}"
        if _probe_workbuddy(base):
            if verbose:
                print(f"[info] sidecar 命中 {base}", file=sys.stderr)
            return base
    return None


# --- 通用 HTTP POST -------------------------------------------------------


def _post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    cfg: Config,
    verbose: bool = False,
    label: str = "llm",
) -> dict[str, Any]:
    """带重试的 JSON POST，返回解析后的 dict。"""
    import urllib.error
    import urllib.request

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_error: Exception | None = None

    for attempt in range(cfg.retries + 1):
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        try:
            if verbose:
                print(
                    f"[info] POST {url} ({label}) attempt={attempt + 1}/{cfg.retries + 1}",
                    file=sys.stderr,
                )
            with _opener_for(url).open(req, timeout=cfg.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw)

        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            last_error = EnhanceError(f"HTTP {exc.code}：{detail}", code="llm_error")
            if 400 <= exc.code < 500 and exc.code != 429:
                break
        except urllib.error.URLError as exc:
            last_error = EnhanceError(f"网络错误：{exc.reason}", code="network_error")
        except json.JSONDecodeError as exc:
            last_error = EnhanceError(f"响应不是合法 JSON：{exc}", code="llm_error")
        except TimeoutError:
            last_error = EnhanceError(f"请求超时（{cfg.timeout}s）", code="network_error")

        if attempt < cfg.retries:
            delay = 2**attempt
            if verbose:
                print(f"[warn] 第 {attempt + 1} 次失败，{delay}s 后重试：{last_error}",
                      file=sys.stderr)
            time.sleep(delay)

    assert last_error is not None
    raise last_error


# --- 三种后端 -------------------------------------------------------------


def call_workbuddy(cfg: Config, user_prompt: str, verbose: bool = False) -> str:
    """
    走本机 WorkBuddy sidecar 的 completions 端点，消耗 WorkBuddy 账号额度。

    payload 形状与 WorkBuddy 内部的 LocalHandoffSummaryClient 一致：
        {systemPrompt, userPrompt, maxTurns, agentName}
    该端点不校验 Authorization（客户端源码里也没带），仅回环可达。
    """
    base = cfg.workbuddy_url or discover_workbuddy_endpoint(verbose=verbose)
    if not base:
        raise EnhanceError(
            "未发现运行中的 WorkBuddy sidecar：请先打开 WorkBuddy 桌面端，"
            "或用 --base-url / config.json 的 workbuddy_url 显式指定",
            code="provider_unavailable",
        )

    url = base.rstrip("/") + WB_COMPLETIONS_PATH
    payload: dict[str, Any] = {
        "systemPrompt": SYSTEM_TEMPLATE,
        "userPrompt": user_prompt,
        "maxTurns": 1,
        "agentName": cfg.agent_name,
    }
    # model 留空表示让 sidecar 用它自己的默认调度
    if cfg.model:
        payload["model"] = cfg.model

    data = _post_json(url, payload, {"Content-Type": "application/json"}, cfg,
                      verbose=verbose, label="workbuddy")

    text = data.get("text")
    if not isinstance(text, str):
        # 兼容服务端未来改成 OpenAI 形状
        choices = data.get("choices") or []
        if choices:
            text = (choices[0].get("message") or {}).get("content")
    if data.get("success") is False and not (text or "").strip():
        raise EnhanceError(f"sidecar 返回失败：{data.get('error') or data}", code="llm_error")
    if not (text or "").strip():
        raise EnhanceError(f"sidecar 返回空内容：{json.dumps(data)[:300]}", code="llm_error")
    return text


def call_openai_compatible(cfg: Config, user_prompt: str, verbose: bool = False) -> str:
    """任意 OpenAI 兼容接口（DeepSeek / 通义 / Kimi / 本地 Ollama 的 /v1）。"""
    if not cfg.api_key and "127.0.0.1" not in cfg.base_url and "localhost" not in cfg.base_url:
        raise EnhanceError(
            "缺少 api_key：用 --api-key、环境变量 PE_API_KEY 或 config.json 提供；"
            "也可以改用 provider=workbuddy（零 key）",
            code="config_error",
        )

    payload = {
        "model": cfg.model or DEFAULT_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_TEMPLATE},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
        "stream": False,
    }
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"

    data = _post_json(cfg.endpoint, payload, headers, cfg, verbose=verbose, label="openai")

    choices = data.get("choices") or []
    if not choices:
        raise EnhanceError(f"接口返回空 choices：{json.dumps(data)[:300]}", code="llm_error")
    content = (choices[0].get("message") or {}).get("content") or ""
    if not content.strip():
        raise EnhanceError("模型返回空内容", code="llm_error")
    return content


def list_ollama_models(base_url: str = DEFAULT_OLLAMA_URL,
                       timeout: float = 5.0) -> list[str]:
    """列出本机 Ollama 上可做补全的模型（跳过 embedding 专用模型）。"""
    import urllib.error

    try:
        url = base_url.rstrip("/") + "/api/tags"
        with _opener_for(url).open(url, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, json.JSONDecodeError, OSError, ValueError):
        return []

    names: list[str] = []
    for m in data.get("models") or []:
        caps = m.get("capabilities") or []
        if caps and "completion" not in caps:
            continue
        name = m.get("name") or m.get("model")
        if name:
            names.append(str(name))
    return names


def _pick_ollama_model(base_url: str, timeout: float = 5.0) -> str | None:
    """挑第一个可用模型（向后兼容的薄封装）。"""
    models = list_ollama_models(base_url, timeout)
    return models[0] if models else None


def _normalize_ollama_base(base: str) -> str:
    """把 base_url 归一成 http://host:port，去掉 /v1、/api/chat 这类后缀。"""
    b = base.rstrip("/")
    for suffix in ("/v1/chat/completions", "/api/chat", "/api/generate",
                   "/chat/completions", "/v1", "/api"):
        if b.endswith(suffix):
            b = b[: -len(suffix)].rstrip("/")
            break
    return b


# 4B 级别的本地小模型扛不住「英文长 system + 英文长 user」双模板叠加：
# 实测会直接复述输入（22 字进、22 字出）。给一句中文短指令就恢复正常改写，
# 长/短模板都实测过（76 / 80 字，均在 12s 内出结果）。
OLLAMA_SYSTEM = (
    "你是一个提示词改写器。只输出改写后的提示词，"
    "不要复述原文，不要回答原文的请求。"
)


def call_ollama(cfg: Config, user_prompt: str, verbose: bool = False) -> str:
    """本机 Ollama，走原生 /api/chat。

    为什么不用 OpenAI 兼容层：`think` 开关在兼容层里不透传。同一个提示词、同一个
    模型实测，兼容层加 `"think": false` 依然生成 274–439 字思考块，耗时甚至更长；
    原生端点加 `"think": false` 才真正生效，79–91s 掉到 16–26s。
    底噪是硬件：GTX 960 是 Maxwell（cc 5.2），新版 CUDA 不支持，只能走 Vulkan，
    4 GB 显存装不下 4.5B 的 Q4 模型，约一半层退回 CPU，生成速度锁在 4–5 tok/s。
    """
    base = cfg.base_url if cfg.base_url != DEFAULT_BASE_URL else DEFAULT_OLLAMA_URL
    base = _normalize_ollama_base(base)
    if ("11434" not in base and "11435" not in base
            and "127.0.0.1" not in base and "localhost" not in base):
        base = DEFAULT_OLLAMA_URL

    model = cfg.model or _pick_ollama_model(base)
    if not model:
        raise EnhanceError(
            f"Ollama 上没有可用模型（{base}）：先执行 ollama pull <model>",
            code="provider_unavailable",
        )
    if verbose:
        print(f"[info] ollama model={model} base={base} think={cfg.ollama_think}",
              file=sys.stderr)

    num_predict = cfg.ollama_num_predict or cfg.max_tokens
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": OLLAMA_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "think": bool(cfg.ollama_think),
        "options": {
            "temperature": cfg.temperature,
            "num_predict": num_predict,
        },
    }
    data = _post_json(base + "/api/chat", payload,
                      {"Content-Type": "application/json"},
                      cfg, verbose=verbose, label="ollama")

    msg = data.get("message") or {}
    content = (msg.get("content") or "").strip()
    thinking = (msg.get("thinking") or "").strip()
    if not content:
        if thinking:
            raise EnhanceError(
                "模型把输出预算全用在思考上，正文为空：关掉 thinking 重试，"
                "或调大 ollama_num_predict",
                code="llm_error",
            )
        raise EnhanceError("模型返回空内容", code="llm_error")
    if verbose and thinking:
        print(f"[info] 已丢弃思考块 {len(thinking)} 字", file=sys.stderr)
    return content


def call_llm(cfg: Config, user_prompt: str, verbose: bool = False) -> tuple[str, str]:
    """
    按 provider 分发。返回 (文本, 实际使用的后端描述)。

    auto 模式的回退链：workbuddy -> openai（有 key）-> ollama。
    显式指定 provider 时只走那一条，失败直接报错，不偷偷换后端。
    """
    provider = cfg.provider

    if provider == PROVIDER_WORKBUDDY:
        return call_workbuddy(cfg, user_prompt, verbose), "workbuddy"

    if provider == PROVIDER_OPENAI:
        return call_openai_compatible(cfg, user_prompt, verbose), "openai"

    if provider == PROVIDER_OLLAMA:
        return call_ollama(cfg, user_prompt, verbose), "ollama"

    # auto
    errors: list[str] = []
    try:
        return call_workbuddy(cfg, user_prompt, verbose), "workbuddy"
    except EnhanceError as exc:
        errors.append(f"workbuddy: [{exc.code}] {exc}")

    if cfg.api_key:
        try:
            return call_openai_compatible(cfg, user_prompt, verbose), "openai"
        except EnhanceError as exc:
            errors.append(f"openai: [{exc.code}] {exc}")

    try:
        return call_ollama(cfg, user_prompt, verbose), "ollama"
    except EnhanceError as exc:
        errors.append(f"ollama: [{exc.code}] {exc}")

    raise EnhanceError(
        "所有后端均不可用：\n  " + "\n  ".join(errors) +
        "\n提示：provider=workbuddy 需要 WorkBuddy 桌面端在运行；"
        "provider=ollama 需要 `ollama serve` 在跑；provider=openai 需要填 api_key。",
        code="provider_unavailable",
    )


# ---------------------------------------------------------------------------
# 4. 输入 / 输出渠道
# ---------------------------------------------------------------------------


def read_clipboard() -> str:
    """Windows 剪贴板读取（ctypes，避免引入 pyperclip）。"""
    if sys.platform != "win32":
        raise EnhanceError("--clipboard 仅支持 Windows", code="config_error")
    import ctypes

    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p

    if not user32.OpenClipboard(None):
        raise EnhanceError("无法打开剪贴板", code="config_error")
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(ctypes.c_void_p(handle))
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(ctypes.c_void_p(handle))
    finally:
        user32.CloseClipboard()


def write_clipboard(text: str) -> None:
    """Windows 剪贴板写入。"""
    if sys.platform != "win32":
        raise EnhanceError("--clipboard 仅支持 Windows", code="config_error")
    import ctypes

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    user32.SetClipboardData.restype = ctypes.c_void_p

    buf = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(buf)
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not handle:
        raise EnhanceError("GlobalAlloc 失败", code="config_error")
    ptr = kernel32.GlobalLock(ctypes.c_void_p(handle))
    if not ptr:
        raise EnhanceError("GlobalLock 失败", code="config_error")
    ctypes.memmove(ptr, buf, size)
    kernel32.GlobalUnlock(ctypes.c_void_p(handle))

    if not user32.OpenClipboard(None):
        raise EnhanceError("无法打开剪贴板", code="config_error")
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, ctypes.c_void_p(handle)):
            raise EnhanceError("SetClipboardData 失败", code="config_error")
    finally:
        user32.CloseClipboard()


def read_input(args: argparse.Namespace) -> tuple[str, str]:
    """返回 (文本, 来源描述)。空文本统一抛 empty_input。"""
    if args.text is not None:
        return args.text, "arg"
    if args.file:
        p = Path(args.file)
        if not p.is_file():
            raise EnhanceError(f"文件不存在：{p}", code="input_error")
        return p.read_text(encoding=args.encoding), "file"
    if args.clipboard:
        return read_clipboard(), "clipboard"

    # 无参数时从 stdin 读；交互终端下给个提示
    if sys.stdin.isatty():
        print("请输入草稿，Ctrl+Z 回车（Windows）结束：", file=sys.stderr)
    return sys.stdin.read(), "stdin"


# ---------------------------------------------------------------------------
# 5. 主流程
# ---------------------------------------------------------------------------


def enhance(text: str, cfg: Config, verbose: bool = False) -> tuple[str, str]:
    """核心：空校验 -> 渲染 user prompt -> 调模型 -> 清洗。返回 (结果, 实际后端)。"""
    if not text or not text.strip():
        raise EnhanceError("Empty input", code="empty_input")
    user_prompt = render_user_prompt(text)
    raw, backend = call_llm(cfg, user_prompt, verbose=verbose)
    cleaned = strip_wrapping_quotes(raw)
    if not cleaned.strip():
        raise EnhanceError("Enhanced result is empty", code="llm_error")
    return cleaned, backend


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="prompt-enhance",
        description="把草稿改写成更清晰、更聚焦的提示词（WorkBuddy 增强提示词独立版）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python prompt_enhance.py -t "帮我写个周报"          # 默认 auto，优先用 WorkBuddy 积分
  python prompt_enhance.py -t "草稿" --provider ollama # 用本机 Ollama（离线、零成本）
  echo "草稿" | python prompt_enhance.py
  python prompt_enhance.py -f draft.txt -o enhanced.txt
  python prompt_enhance.py --clipboard
  python prompt_enhance.py -t "草稿" --dry-run
  python prompt_enhance.py --check
""",
    )
    src = p.add_argument_group("输入")
    src.add_argument("-t", "--text", help="直接传入草稿文本")
    src.add_argument("-f", "--file", help="从文件读取草稿")
    src.add_argument("--clipboard", action="store_true", help="从剪贴板读取，增强后写回剪贴板")
    src.add_argument("--encoding", default="utf-8", help="读取文件的编码，默认 utf-8")

    out = p.add_argument_group("输出")
    out.add_argument("-o", "--output", help="结果写入文件（默认打印到 stdout）")
    out.add_argument("--json", action="store_true", help="输出 JSON（含耗时、长度等元信息）")

    cfg = p.add_argument_group("模型配置")
    cfg.add_argument(
        "--provider",
        choices=list(VALID_PROVIDERS),
        help="后端：auto(默认,workbuddy优先) / workbuddy(用 WorkBuddy 积分,免 key) / "
             "ollama(本机离线) / openai(需 key)",
    )
    cfg.add_argument("--base-url", help="OpenAI 兼容接口的 base_url（openai/ollama 用）")
    cfg.add_argument("--api-key", help="API Key（仅 openai 后端需要）")
    cfg.add_argument("--model", help="模型名；留空则由后端决定")
    cfg.add_argument("--workbuddy-url", help="WorkBuddy sidecar 地址，留空自动发现端口")
    cfg.add_argument("--timeout", type=float, help="单次请求超时秒数，默认 120")
    cfg.add_argument("--ollama-think", dest="ollama_think", action="store_true",
                     default=None, help="让 Ollama 模型保留思考过程（默认关闭，慢 5 倍）")
    cfg.add_argument("--ollama-num-predict", dest="ollama_num_predict", type=int,
                     default=None, help="Ollama 输出 token 上限，0/留空表示用 max_tokens")
    cfg.add_argument("--config", help="显式指定 config.json 路径")

    misc = p.add_argument_group("其他")
    misc.add_argument("--dry-run", action="store_true", help="只打印将要发送的提示词，不请求接口")
    misc.add_argument("--check", action="store_true", help="打印解析后的配置并做连通性自检")
    misc.add_argument("-v", "--verbose", action="store_true", help="打印调试信息到 stderr")
    return p


def cmd_check(cfg: Config) -> int:
    print("解析后的配置：")
    print(f"  provider : {cfg.provider}")
    print(f"  model    : {cfg.model or '(由后端决定)'}")
    print(f"  api_key  : {redact(cfg.api_key)}")
    print(f"  timeout  : {cfg.timeout}s")
    print(f"  retries  : {cfg.retries}")

    # 先做各后端的可达性探测，比直接发一次真实请求更能定位问题
    print("\n后端可达性：")
    wb = cfg.workbuddy_url or discover_workbuddy_endpoint(verbose=False)
    print(f"  workbuddy: {'可用 ' + wb if wb else '不可用（WorkBuddy 未运行或端口未开放）'}")
    if cfg.provider in (PROVIDER_AUTO, PROVIDER_OPENAI):
        print(f"  openai   : {'已配 key' if cfg.api_key else '未配 key'}")
    if cfg.provider in (PROVIDER_AUTO, PROVIDER_OLLAMA):
        m = _pick_ollama_model(DEFAULT_OLLAMA_URL)
        print(f"  ollama   : {('可用，模型 ' + m) if m else '不可用'}")

    try:
        t0 = time.time()
        out, backend = enhance("帮我把这份销售数据做成图表", cfg, verbose=True)
        print(f"\n[通过] 后端={backend} 耗时 {time.time() - t0:.2f}s")
        print(f"[返回] {out[:120]}")
        return 0
    except EnhanceError as exc:
        print(f"\n[失败] {exc.code}: {exc}", file=sys.stderr)
        return 3


def _make_output_robust() -> None:
    """
    让 stdout/stderr 不因为编码而死。

    .cmd 里把 PYTHONIOENCODING 设成了 gbk，模型输出若带 emoji 或生僻符号，
    print 会抛 UnicodeEncodeError，整个进程崩掉、结果丢失。用 errors=replace
    兜底：能显示的照常显示，不能编码的变成 ?，退出码保持正常。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _make_output_robust()
    args = build_parser().parse_args(argv)
    cfg = resolve_config(args)

    if args.check:
        return cmd_check(cfg)

    try:
        text, source = read_input(args)
    except EnhanceError as exc:
        print(f"[{exc.code}] {exc}", file=sys.stderr)
        return 1

    if not text.strip():
        print("[empty_input] Empty input", file=sys.stderr)
        return 1

    if args.dry_run:
        wb = cfg.workbuddy_url or discover_workbuddy_endpoint(verbose=False)
        print("=== SYSTEM ===")
        print(SYSTEM_TEMPLATE)
        print("=== USER ===")
        print(render_user_prompt(text))
        print(f"=== 元信息 ===\nsource={source} chars={len(text)} provider={cfg.provider} "
              f"model={cfg.model or '(后端决定)'} workbuddy={'%s' % wb if wb else '未发现'}")
        return 0

    t0 = time.time()
    try:
        result, backend = enhance(text, cfg, verbose=args.verbose)
    except EnhanceError as exc:
        print(f"[{exc.code}] {exc}", file=sys.stderr)
        return 1 if exc.code in ("empty_input", "input_error") else 3

    elapsed = time.time() - t0

    if args.json:
        print(json.dumps({
            "ok": True,
            "source": source,
            "backend": backend,
            "model": cfg.model or None,
            "input_chars": len(text),
            "output_chars": len(result),
            "elapsed_sec": round(elapsed, 3),
            "text": result,
        }, ensure_ascii=False, indent=2))
    elif args.clipboard and not args.output:
        write_clipboard(result)
        print(f"[ok] 已写回剪贴板（{len(result)} 字，{elapsed:.2f}s，后端 {backend}）",
              file=sys.stderr)
    else:
        if args.output:
            Path(args.output).write_text(result, encoding="utf-8")
            print(f"[ok] 已写入 {args.output}（{len(result)} 字，{elapsed:.2f}s，后端 {backend}）",
                  file=sys.stderr)
        else:
            print(result)

    return 0


if __name__ == "__main__":
    sys.exit(main())

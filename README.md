# prompt-enhance

WorkBuddy「增强提示词」按钮的独立复刻版。三种后端可选，**默认直接用你 WorkBuddy 账号的积分，不需要填任何 API Key**。

---

## 最省事的用法（桌面快捷方式）

桌面上的 **`增强提示词`** 快捷方式双击即开。不用装 Python，不用命令行，不用填任何 key。

1. 粘贴草稿到输入框（或点「粘贴」）
2. 点「增强提示词」，或按 `Ctrl+Enter`
3. 结果**原地替换**输入框内容；不满意点「恢复原文」回到原稿

前提只有一个：**WorkBuddy 桌面端正在运行**。右上角绿点亮着、旁边写着端口号，就说明已连上本机。

程序本体装在 `%LOCALAPPDATA%\Programs\增强提示词\`，桌面只放快捷方式。

实测：启动到可输入约 **1.5s**，一次增强 **1.2–2.3s**（大头是模型响应，客户端自身开销约 30ms）。

### 为什么不是「单个 exe 丢桌面」

试过。onefile 每次启动都要把自己解压到临时目录，实测启动 **2.4–3.6s**；同一个程序 onedir 只要 **0.75–1.8s**。
桌面放快捷方式、程序装到标准位置，既快又是 Windows 软件的常规形态。

### 界面上的东西

| 元素 | 作用 |
|---|---|
| 右上圆点 + 端口 | 绿=已连上本机，黄=没连上；点一下或按 `F5` 重新探测 |
| 后端下拉 | 「本机 WorkBuddy」（默认）/「本机 Ollama」 |
| 模型下拉 | 只在选 Ollama 时出现，列出本机可用模型 |
| 恢复原文 | 增强后可用；如果你在结果上又改了字，它会自动置灰，防止覆盖你的手动修改 |
| 复制结果 | 结果写入剪贴板 |
| Ctrl+Enter | 触发增强 |

窗口大小、位置、上次用的后端和模型都会记住（存在 `%APPDATA%\prompt-enhance\ui_state.json`，不污染桌面）。

### 命令行版（保留）

`enhance.cmd` 仍在，适合脚本调用或没有桌面环境时：

```
复制草稿  →  双击 enhance.cmd  →  结果回到剪贴板  →  Ctrl+V
```

文件拖到 `enhance.cmd` 上则是：增强该文件，输出同目录下 `<原名>.enhanced.txt`，原文件不动。

---

## 三种后端（provider）

| provider | 消耗什么 | 前提 | 本机实测耗时 | 质量 |
|---|---|---|---|---|
| `workbuddy` | WorkBuddy 账号额度/积分 | WorkBuddy 桌面端在运行 | **1.3–1.7s** | 最好 |
| `ollama` | 不花钱，吃本机算力 | `ollama serve` 在跑 + 至少一个补全模型 | 关思考 7–12s；冷加载或显存被挤时可达数分钟 | 一般（小模型偶发照抄原文） |
| `openai` | 服务商按 token 计费 | 填 `api_key` | 取决于服务商 | 取决于模型 |

`provider` 留空或写 `auto` 时，按 **workbuddy → openai（有 key 才试）→ ollama** 的顺序自动回退。

显式指定某个 provider 时**不会偷偷换后端**：workbuddy 挂了就直接报错，不会静默改用你花钱的 key。

```bash
python prompt_enhance.py -t "草稿"                      # auto，优先 WorkBuddy 积分
python prompt_enhance.py -t "草稿" --provider workbuddy  # 只用 WorkBuddy
python prompt_enhance.py -t "草稿" --provider ollama     # 只用本机 Ollama
python prompt_enhance.py -t "草稿" --provider openai     # 只用 API Key
```

---

## 为什么 WorkBuddy 能免 Key

WorkBuddy 桌面端运行时会起一个**本地 sidecar HTTP 服务**，暴露 `POST /api/v1/llm/completions`。这个端点**不校验 Authorization**——WorkBuddy 自己的 `LocalHandoffSummaryClient` 调用它时也只带 `Content-Type`。请求落到本地 sidecar，由已经登录的 WorkBuddy 账号去调度模型并计费，所以走的是你的 WorkBuddy 额度，不是第三方 key。

请求体形状（与 WorkBuddy 内部实现一致）：

```json
{
  "systemPrompt": "<模板>",
  "userPrompt":   "<模板，{input} 已替换>",
  "maxTurns":     1,
  "agentName":    "enhance-prompt"
}
```

返回：

```json
{ "text": "增强后的提示词", "success": true }
```

### 端口不固定，所以自动发现

sidecar 端口是动态分配的（本次环境同时看到过 `2595`、`2548`、`1766`）。工具不写死端口，而是：

1. 先读环境变量 `CODEBUDDY_SERVICE_PROXY_URL` / `CODEBUDDY_MCP_CONFIG` 里的端口（WorkBuddy 派生的进程才有）；
2. 再用 `ctypes` 直连 `kernel32` + `iphlpapi`，枚举 `WorkBuddy.exe` 的所有 TCP LISTEN 端口；
3. 对每个候选端口 `POST {}` 到 `/api/v1/llm/completions`，看是否返回含 `text` / `success` 的 JSON。

第 3 步用的是**空 payload**：服务端在参数校验阶段就返回 `{"text":"","success":false,"error":"eA is not iterable"}`，耗时约 20ms，**不会触发模型调用，因此不扣积分**。整个发现过程约 0.16 秒。

不用 `netstat` / `tasklist` 子进程，因为无控制台进程会因此闪一下黑框。

### 关于 Trae

**Trae 的积分用不了。** 实测 Trae CN 也在本地开了端口（`17788`），但 `/api/v1/llm/completions`、`/v1/chat/completions`、`/api/chat` 全部返回 404。它的 AI 能力不走本地 HTTP，积分只能通过它自己的界面使用，没有可被外部程序调用的等价入口。

---

## 配置

`config.json` 默认全空即可工作：

```json
{
  "provider": "auto",
  "base_url": "https://api.deepseek.com",
  "api_key": "",
  "model": "",
  "workbuddy_url": "",
  "timeout": 120,
  "retries": 2,
  "temperature": 0.3,
  "max_tokens": 2000
}
```

`model` 留空的含义是「由后端决定」：

- workbuddy → 不传 model，用 WorkBuddy 自己的默认调度
- ollama → 自动挑第一个支持补全的本地模型（跳过 embedding 专用模型）
- openai → 回落到 `deepseek-chat`

想强制某个模型就填上，workbuddy 与 openai/ollama 都会透传。

优先级：**命令行 > 环境变量 > config.json > 内置默认**

环境变量：`PE_PROVIDER` / `PE_BASE_URL` / `PE_API_KEY` / `PE_MODEL` / `PE_WORKBUDDY_URL`

---

## 输入与输出

| 输入方式 | 命令 |
|---|---|
| 直接给文本 | `python prompt_enhance.py -t "帮我写个周报"` |
| 文件 | `python prompt_enhance.py -f draft.txt -o draft.txt` |
| stdin 管道 | `echo "草稿" \| python prompt_enhance.py` |
| 剪贴板 | `python prompt_enhance.py --clipboard`（读→增强→写回） |

| 输出方式 | 说明 |
|---|---|
| 默认 | 打印到 stdout，可直接接管道 |
| `-o FILE` | 写入文件 |
| `--json` | 结构化结果：`backend`、`elapsed_sec`、`input_chars`、`output_chars`、`text` |
| `--clipboard` | 写回剪贴板，终端只输出一行状态（stderr） |
| `--dry-run` | 只打印将要发送的 system/user 提示词，不发请求、不花钱 |

退出码：`0` 成功 / `1` 输入问题（空输入、文件不存在）/ `3` 调用失败（无可用后端、网络错误、HTTP 错误）。

自检：`python prompt_enhance.py --check` 会先列出三个后端的可达性，再发一次真实请求验证。

---

## 核心逻辑保留情况

以下三处逐字复刻自你本机 WorkBuddy（`E:\workbuddy\resources\app.asar`）：

- `SYSTEM_TEMPLATE` —— 原版 enhance-prompt 的 system 提示词
- `USER_TEMPLATE` + `{input}` 替换 —— 原版 user 提示词
- `strip_wrapping_quotes` —— 去首尾成对引号，含中文弯引号 `“”‘’`

错误码语义也保持一致：`empty_input` / `llm_error`。

**没有搬运**原版那套 `AbortController` + `pendingApply/seq` 竞态保护——那是为了「异步回填输入框」不打架而设计的，命令行是同步返回，不存在这个场景。这是按场景裁剪，不是简化实现。

---

## 自检

```bash
python selftest.py
```

55 项，全部离线（起本地 mock 服务，不发外网请求、不碰真实剪贴板、不消耗任何额度）。覆盖模板完整性、引号清洗、endpoint 归一化、OpenAI 与 WorkBuddy 两条完整链路、auto 回退、错误码、配置优先级、本地代理绕过判定。

改代码后跑一遍就知道有没有破坏原有行为。

---

## 已知限制

**1. 系统代理陷阱**

本机环境常见 `HTTP_PROXY=http://127.0.0.1:1792`。Python 的 `urllib` 默认会把 `127.0.0.1` 的请求也丢给代理，拿回来的根本不是本地服务（实测 `GET http://127.0.0.1:1766/` 会返回一个 HTML 页面而不是 sidecar 的 JSON）。工具对本地地址自动构建禁用代理的 opener，远程地址仍走系统代理。

**2. WorkBuddy 关掉就没有 workbuddy 后端**

`provider=auto` 会自动往下回退。但如果三个后端都不可用，会报 `provider_unavailable` 并列出每个后端各自的失败原因。

**3. Ollama 慢**

慢的原因不在代码，在硬件和模型本身。这台机器（GTX 960 4 GB + i5-4460 4 核）上实测：

| 配置 | 耗时 | 说明 |
|---|---|---|
| 带思考（默认） | 79–91 s | 思考块占 276–342 token，只有 1/5 是正文 |
| **关思考**（默认已关） | **7–12 s** | 最有效的一刀 |
| 冷加载 / 显存被别的程序挤掉 | 296 s | 模型要重新从磁盘装回显存 |
| WorkBuddy sidecar 对照 | 1.3–1.7 s | 快 10 倍且质量更稳 |

Ollama 日志会明说为什么快不起来：

```
skipping CUDA device — compute capability not in compiled architectures
  device="NVIDIA GeForce GTX 960" cc=520 archs="[750 800 860 890 1000 1200]"
```

GTX 960 是 Maxwell（cc 5.2），新版 CUDA 已不编译它，只能走 Vulkan 兜底；
4 GB 显存装不下 3.66 GB 的 4B 模型（`ollama ps` 显示只有 54% 在显存里），
一半层退回 CPU，生成速度锁在 4–5 tok/s。这是硬件天花板，换同级别的模型不会更快。

工具这边已经做的两件事：

- 默认关思考（`think: false`，原生 `/api/chat` 才生效；OpenAI 兼容层不透传这个字段，实测加了也照样生成思考块）；
- Ollama 后端用单独的精简 system 提示词。原来「英文长 system + 英文长 user」双模板叠加会让 4B 直接复述输入（22 字进、22 字出）。

想再快只能换后端。同级别的本地模型在这块显卡上不会更快；`qwen2.5:1.5b` 这类更小的模型能整个装进 4 GB 显存、
不必回退 CPU，但 4B 关思考后已经出现过「把原文原样抄回来」的情况，更小的模型只会更频繁。
日常使用建议选 WorkBuddy 后端（1.3–1.7s，质量也最稳），Ollama 留作没有网络时的备选。

配置开关（`config.json` 或命令行）：

```jsonc
{
  "ollama_think": false,        // 打开会慢约 5 倍
  "ollama_num_predict": 600     // 输出上限，0 表示用 max_tokens
}
```

```bash
python prompt_enhance.py --provider ollama --ollama-think          # 保留思考（调试用）
python prompt_enhance.py --provider ollama --ollama-num-predict 400 # 压输出长度
```

**4. 中途取消不退额度**

和原版一致：服务端请求发出去了就算消耗。别反复点。

---

## 卸载

纯新增，没有改动既有配置、注册表、系统服务。

```bash
# 1) 删程序本体（默认安装位置）
rm -rf "%LOCALAPPDATA%\Programs\增强提示词"

# 2) 删桌面快捷方式
rm -f "%USERPROFILE%\Desktop\增强提示词.lnk"

# 3) 删运行时状态（窗口位置、上次选的模型）
rm -rf "%APPDATA%\prompt-enhance"

# 4) 想连源码一起删，就删掉这个目录
```

唯一含敏感信息的是 `config.json`（如果填了 key），已在 `.gitignore` 里排除。默认配置里 `api_key` 是空的，不填也能用。

---

## 文件清单

| 文件 | 作用 |
|---|---|
| `deploy.py` | **一键部署**：装到 `%LOCALAPPDATA%\Programs` 并刷新桌面快捷方式 |
| `build_exe.py` | 一键打包（onedir）。必须用系统 Python 跑，托管 runtime 没有 tkinter |
| `prompt_enhance_gui.py` | 图形界面，tkinter 标准库实现 |
| `prompt_enhance.py` | 核心逻辑，零第三方依赖（GUI 和 CLI 共用） |
| `gen_icon.py` | 生成 `icon.ico` |
| `selftest.py` | 55 项离线自检 |
| `enhance.cmd` | 命令行双击入口（GBK + CRLF） |
| `gen_launchers.py` | `.cmd` 的唯一可信生成器（改入口改这里，别直接编辑 .cmd） |
| `gen_desktop.py` | 可选：生成 `.cmd` 版桌面入口（不想要 GUI 时用） |
| `push_github.py` | 一键发布到 GitHub：建仓 + 推 `main` + 打印地址 |
| `dist/增强提示词/` | 打包产物目录 |
| `config.json` | 当前配置，默认 auto + 空 key |
| `config.example.json` | 配置模板 |

### 重新打包 + 部署

```bash
cd prompt-enhance
python build_exe.py
python deploy.py
```

打包和跑 GUI 都需要一个**带 tkinter 的 Python**（Windows 官方安装包默认就有；精简/嵌入式 runtime 通常没有，会报 `ModuleNotFoundError: No module named 'tkinter'`）。

验证（不弹窗，跑一次真实请求并写回执，含各阶段启动耗时）：

```bash
"./dist/增强提示词/增强提示词.exe" --selfcheck && cat "./dist/增强提示词/selfcheck.ok"
```

自检回执长这样——`ui`/`enhance` 都 ok 才算真的能用：

```
ui: ok
enhance: ok backend=workbuddy chars=85
import: 0ms
tk_init: 201ms
build_ui: 316ms
first_idle: 345ms
enhance: 1420ms
```

---

## 发布到 GitHub

两个脚本，按网络情况选一个。都只用标准库，令牌自动从 `--token` → `GH_TOKEN`/`GITHUB_TOKEN` → Git Credential Manager 里保存的 `github.com` 凭据（Windows 装了 Git for Windows 通常就已经有）里取。

| 脚本 | 走什么 | 什么时候用 |
|---|---|---|
| `push_github.py` | 真正的 `git push`（github.com） | GitHub 直连正常时，最快，历史原样 |
| `publish_via_api.py` | GitHub Git Data API（api.github.com） | `github.com` 被丢包、`git push` 连不上时；用 blob → tree → commit → ref 重建提交 |

### push_github.py

```bash
python push_github.py --check                 # 只验连通和鉴权，不动仓库
python push_github.py                         # 公开仓库，名字取当前目录
python push_github.py --name my-tool --private
python push_github.py --proxy http://127.0.0.1:7890    # 直连不通时走代理
```

- **默认忽略环境变量里的 `HTTP(S)_PROXY`**。桌面端 IDE 常把 `HTTP_PROXY` 指向自己的内部服务代理，走它连 GitHub 会拿到 `000` 或 TLS 报错。要代理就显式写 `--proxy`。
- **令牌不进 remote url、不落盘**。推送时用 `git -c http.extraheader` 临时带一次，推完 `origin` 是干净的 `https://github.com/<user>/<repo>.git`，同时 `-c credential.helper=` 关掉凭据助手。

### publish_via_api.py

```bash
python publish_via_api.py --check                     # 验通道 + 仓库状态
python publish_via_api.py --squash                    # 只推 HEAD 一个根提交
python publish_via_api.py --via direct                # 走真 api.github.com（有梯子时）
python publish_via_api.py --via 3                     # 指定 3.ghapi.steam302.xyz
python publish_via_api.py --via auto \
    --author "you <123456+you@users.noreply.github.com>" \
    --topics "prompt-engineering,tkinter,llm" --description "一句话简介"
```

`--via auto`（默认）先试 `api.github.com`，不通再依次试 `1..4.ghapi.steam302.xyz`——连中转地址、但把 `Host` 头写成 `api.github.com`、跳过证书校验。

几个实测出来的要点：

- 上传的是本地 **已提交** 的内容；工作区脏只警告、不阻断。
- 远端 blob 与本地 `git ls-tree` 的 sha **逐字节一致**，含 GBK+CRLF 的 `enhance.cmd`（行尾/编码不会被改写）。
- 重复跑幂等：同一段本地历史 + 同一个 `--author` → 同一组 commit sha，`main` 被 force 指回同一位置。
- 但 **换掉 `--author` 就会改写全部 commit sha**，所以要固定同一句，别这次带下次不带。
- 空仓库不能直接建 blob（`409 Git Repository is empty`），脚本会自动用 README 唤醒一次；那个提交是孤儿，不进历史。
- `--author` 写成 `名字 <ID+login@users.noreply.github.com>` 能让提交归属到该账号（邮箱得是 GitHub 认的 noreply 形式）。

想看正常启动的分阶段耗时，设 `PE_STARTUP_LOG=1` 启动，结果写到 `%APPDATA%\prompt-enhance\startup.log`。

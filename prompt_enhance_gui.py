"""增强提示词 · 图形界面。

复刻 WorkBuddy 那个按钮的交互：草稿进、增强稿原地替换、可一键恢复原文。
底层逻辑全部复用 prompt_enhance.py —— 模板、去引号、provider 分发都不在这里重写。

默认接本机 WorkBuddy sidecar（不填 key，消耗 WorkBuddy 额度）。
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import prompt_enhance as pe

# --- 配色（浅色、扁平，与系统窗口一致）--------------------------------------

BG = "#FFFFFF"
BG_SOFT = "#F6F8FA"
BORDER = "#E3E6EA"
BORDER_STRONG = "#D0D7DE"
TEXT = "#1F2328"
TEXT_MUTED = "#6E7781"
# 占位符必须和白底有 4.5:1，原来的 #9AA4AE 只有 2.5:1
PLACEHOLDER_FG = "#6E7781"
PAINT_TIP = "#8C959F"
ACCENT = "#185FA5"
ACCENT_HOVER = "#0C447C"
ACCENT_PRESSED = "#0A3A63"
ACCENT_LIGHT = "#E6F1FB"
ACCENT_DISABLED = "#B5D4F4"
OK_GREEN = "#1D9E75"
ERR_RED = "#C0392B"
WARN_AMBER = "#B7791F"

PROVIDERS = [
    ("本机 WorkBuddy", pe.PROVIDER_WORKBUDDY),
    ("本机 Ollama", pe.PROVIDER_OLLAMA),
]
PROVIDER_LABEL = {
    pe.PROVIDER_WORKBUDDY: "本机 WorkBuddy",
    pe.PROVIDER_OPENAI: "自定义接口",
    pe.PROVIDER_OLLAMA: "本机 Ollama",
    pe.PROVIDER_AUTO: "自动",
}

PLACEHOLDER = "在这里粘贴或输入你的草稿，然后点下面的「增强提示词」。\n\nCtrl+Enter 也可以直接触发。"


def _enable_dpi() -> None:
    """高分屏下不要糊。要在创建 Tk 之前调用。"""
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _pick_font(root: tk.Misc) -> str:
    """取系统 UI 字体。

    不要用 tkfont.families() 枚举：Windows 上要遍历所有已安装字体，
    实测多花 200–400ms；而 TkDefaultFont 本来就是系统选好的中文 UI 字体，
    直接读它的 family 就够了。
    """
    try:
        family = str(tkfont.nametofont("TkDefaultFont").actual()["family"])
        if family:
            return family
    except Exception:
        pass
    return "Segoe UI"


def runtime_dir() -> Path:
    """打包成 exe 后 __file__ 在临时解压目录，配置要跟着 exe 走。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def state_path() -> Path:
    """窗口位置、上次选的模型存在这里。放 APPDATA，别弄脏桌面。"""
    base = os.environ.get("APPDATA") or str(Path.home())
    d = Path(base) / "prompt-enhance"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return runtime_dir() / "ui_state.json"
    return d / "ui_state.json"


def read_state() -> dict:
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(data: dict) -> None:
    try:
        state_path().write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    except OSError:
        pass


def _clamp_int(value, lo: int, hi: int, fallback) -> int:
    """记住的几何值可能来自另一块屏幕，越界就退回默认，别让窗口跑到屏外。"""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return int(fallback)
    if hi < lo:
        return int(fallback)
    return max(lo, min(hi, v))


def load_config() -> pe.Config:
    """exe 旁边的 config.json 存在就吃，不存在就用内置默认。"""
    cfg_path = runtime_dir() / "config.json"
    if cfg_path.is_file():
        try:
            args = pe.build_parser().parse_args(["--config", str(cfg_path)])
            return pe.resolve_config(args)
        except SystemExit:
            pass
    return pe.Config()


class RoundedButton(tk.Canvas):
    """自绘圆角按钮。

    ttk 在 clam 主题下按钮是直角的、边框不可控，主按钮放上去像半成品。
    这里用 Canvas 画真正的圆角矩形，自己处理 hover / 按下 / 禁用 / 焦点，
    这样主操作区才有该有的分量。
    """

    def __init__(self, master, text: str, command, font_family: str,
                 font_size: int = 12, height: int = 46, radius: int = 10,
                 fill: str = ACCENT, hover: str = ACCENT_HOVER,
                 pressed: str = ACCENT_PRESSED, disabled_fill: str = ACCENT_DISABLED,
                 fg: str = "#FFFFFF", parent_bg: str = BG) -> None:
        super().__init__(master, height=height, highlightthickness=0, bd=0,
                         bg=parent_bg, cursor="hand2", takefocus=0)
        self._text = text
        self._command = command
        self._font = (font_family, font_size, "bold")
        self._radius = radius
        self._fill = fill
        self._hover = hover
        self._pressed = pressed
        self._disabled_fill = disabled_fill
        self._fg = fg
        self._enabled = True
        self._state = "idle"

        self.bind("<Configure>", lambda e: self._redraw())
        self.bind("<Enter>", lambda e: self._set_state("hover"))
        self.bind("<Leave>", lambda e: self._set_state("idle"))
        self.bind("<ButtonPress-1>", lambda e: self._set_state("pressed"))
        self.bind("<ButtonRelease-1>", self._on_release)

    def _round_rect(self, x1: float, y1: float, x2: float, y2: float,
                    r: float, fill: str) -> None:
        d = r * 2
        self.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline="")
        self.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill, outline="")
        for cx, cy in ((x1, y1), (x2 - d, y1), (x1, y2 - d), (x2 - d, y2 - d)):
            self.create_oval(cx, cy, cx + d, cy + d, fill=fill, outline="")

    def _redraw(self) -> None:
        self.delete("all")
        w = max(self.winfo_width(), 2)
        h = max(self.winfo_height(), 2)
        if not self._enabled:
            fill = self._disabled_fill
        elif self._state == "pressed":
            fill = self._pressed
        elif self._state == "hover":
            fill = self._hover
        else:
            fill = self._fill
        self._round_rect(1, 1, w - 1, h - 1, self._radius, fill)
        self.create_text(w / 2, h / 2 + 1, text=self._text,
                         fill=self._fg if self._enabled else "#FFFFFF",
                         font=self._font)

    def _set_state(self, state: str) -> None:
        if not self._enabled:
            return
        if self._state != state:
            self._state = state
            self._redraw()

    def _on_release(self, event) -> None:
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._set_state("hover" if inside else "idle")
        if inside and self._enabled and self._command:
            self._command()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self._state = "idle"
        self.configure(cursor="hand2" if enabled else "arrow")
        self._redraw()

    def set_text(self, text: str) -> None:
        self._text = text
        self._redraw()


class EnhanceApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.cfg = load_config()
        self.state = read_state()
        self.busy = False
        self.backup: str | None = None
        self.after_text: str | None = None
        self._placeholder_on = False
        self._suspend_modified = False
        self._probe_generation = 0
        self._model_generation = 0
        # 工作线程不碰 tkinter，结果一律经队列回主线程。
        # 直接在子线程里调 root.after() 在 mainloop 未运行时是致命的。
        self._q: queue.Queue = queue.Queue()

        self.font_family = _pick_font(root)
        self._setup_window()
        self._setup_style()
        self._build_ui()
        self._set_text("")
        self._restore_last_selection()
        self._probe_async()
        self._drain_queue()

    # --- 窗口 --------------------------------------------------------------

    def _setup_window(self) -> None:
        self.root.title("增强提示词")
        self.root.configure(bg=BG)
        self.root.minsize(600, 460)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w = _clamp_int(self.state.get("w"), 600, sw, 780)
        h = _clamp_int(self.state.get("h"), 460, sh, 640)
        x = _clamp_int(self.state.get("x"), 0, max(0, sw - w), (sw - w) // 2)
        y = _clamp_int(self.state.get("y"), 0, max(0, sh - h), (sh - h) // 2 - 20)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

        if self.state.get("maximized"):
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _setup_style(self) -> None:
        f = self.font_family
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(".", font=(f, 10), background=BG, foreground=TEXT)
        style.configure("TFrame", background=BG)

        style.configure("TButton", font=(f, 10), padding=(14, 7),
                        background=BG_SOFT, foreground=TEXT,
                        bordercolor=BORDER, relief="flat", focusthickness=0)
        style.map("TButton",
                  background=[("pressed", ACCENT_LIGHT), ("active", "#FFFFFF"),
                              ("disabled", "#FAFBFC")],
                  foreground=[("disabled", "#B0B8BF")],
                  bordercolor=[("active", BORDER_STRONG)])

        style.configure("TCombobox", font=(f, 10), padding=(8, 5), arrowsize=12)
        style.map("TCombobox",
                  fieldbackground=[("readonly", "#FFFFFF")],
                  bordercolor=[("focus", ACCENT), ("active", BORDER_STRONG)])

        # 默认滚动条是抢眼的深灰方块，压窄并调成中性灰，让它退到背景里
        style.configure("Vertical.TScrollbar", width=8, arrowsize=8,
                        background="#D8DEE4", troughcolor=BG,
                        bordercolor=BG, arrowcolor="#8C959F", relief="flat")
        style.map("Vertical.TScrollbar",
                  background=[("active", "#C2CAD2")])

        style.configure("TProgressbar", thickness=4, background=ACCENT,
                        troughcolor=BG_SOFT, bordercolor=BG_SOFT,
                        lightcolor=ACCENT, darkcolor=ACCENT)

    def _build_ui(self) -> None:
        f = self.font_family
        outer = ttk.Frame(self.root, padding=(24, 18, 24, 14))
        outer.pack(fill="both", expand=True)

        # --- 顶栏：标题在左，连接状态和后端选择在右
        head = ttk.Frame(outer)
        head.pack(fill="x")

        tk.Label(head, text="增强提示词", font=(f, 15, "bold"),
                 bg=BG, fg=TEXT).pack(side="left")

        self.provider_box = ttk.Combobox(
            head, state="readonly", width=14,
            values=[name for name, _ in PROVIDERS])
        self.provider_box.current(0)
        self.provider_box.pack(side="right")
        self.provider_box.bind("<<ComboboxSelected>>", self._on_provider_change)

        # 模型下拉只在本机 Ollama 下出现；其它后端由后端自己决定模型
        self.model_box = ttk.Combobox(head, state="readonly", width=16, values=[])
        self.model_box.bind("<<ComboboxSelected>>", self._on_model_change)

        self.dot = tk.Canvas(head, width=9, height=9, bg=BG,
                             highlightthickness=0, bd=0, cursor="hand2")
        self._dot_id = self.dot.create_oval(1, 1, 8, 8, fill=TEXT_MUTED, outline="")

        self.conn_label = tk.Label(head, text="检测中", font=(f, 9),
                                   bg=BG, fg=TEXT_MUTED, cursor="hand2")

        # pack(side="right") 是先摆的在最右边，所以顺序要反过来才会是「点 + 文字 + 下拉」
        self.conn_label.pack(side="right", padx=(8, 6))
        self.dot.pack(side="right", pady=(3, 0))

        # 点状态区 / F5 = 重新探测。WorkBuddy 刚打开时不用重启工具。
        for widget in (self.dot, self.conn_label):
            widget.bind("<Button-1>", lambda e: self._probe_async())
        self.root.bind("<F5>", lambda e: self._probe_async())

        tk.Frame(outer, height=1, bg=BORDER).pack(fill="x", pady=(14, 12))

        # --- 编辑器
        # 不在这里 pack：expand=True 的部件必须最后摆放，否则它先吃掉整个剩余
        # 空间，把后面的按钮挤成 0 高度（踩过一次：窗口打开只有输入框）。
        # 边框由外层 frame 的 1px padding 画出来——比 Text 自带的 highlight 均匀，
        # Windows 上 highlight 只会在某一边显色。聚焦时整圈换成 accent 色。
        editor_wrap = tk.Frame(outer, bg=BORDER, padx=1, pady=1, highlightthickness=0)
        self.editor_wrap = editor_wrap
        self.text = tk.Text(
            editor_wrap, wrap="word", undo=True, maxundo=100,
            font=(f, 11), bg=BG, fg=TEXT, relief="flat",
            padx=14, pady=12, insertbackground=TEXT,
            selectbackground=ACCENT_LIGHT, selectforeground=TEXT,
            spacing1=1, spacing3=3, bd=0, highlightthickness=0,
        )
        sb = ttk.Scrollbar(editor_wrap, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)

        self.text.bind("<<Modified>>", self._on_modified)
        self.text.bind("<FocusIn>", self._on_focus_in)
        self.text.bind("<FocusOut>", self._on_focus_out)
        self.text.bind("<Control-Return>", lambda e: (self._run_enhance(), "break")[1])
        self.text.bind("<Control-KP_Enter>", lambda e: (self._run_enhance(), "break")[1])

        # 固定高度的部件从底部往上摆（先 pack 的在最下面），
        # 顺序必须是 底栏 → 主按钮 → 工具行，视觉顺序才是 工具行/主按钮/底栏。

        # 底栏
        footer = ttk.Frame(outer)
        self.status = tk.Label(footer, text="就绪 · Ctrl+Enter 快速增强", font=(f, 9),
                               bg=BG, fg=TEXT_MUTED, anchor="w")
        self.status.pack(side="left")

        ttk.Button(footer, text="复制结果", command=self._copy).pack(side="right")

        self.count = tk.Label(footer, text="0 字", font=(f, 9),
                              bg=BG, fg=TEXT_MUTED)
        self.count.pack(side="right", padx=(0, 12))
        footer.pack(side="bottom", fill="x", pady=(14, 0))

        # 主按钮（自绘圆角，ttk 在 clam 下只能画直角）
        self.run_btn = RoundedButton(
            outer, "增强提示词", self._run_enhance,
            font_family=f, font_size=12, height=48,
            fill=ACCENT, hover=ACCENT_HOVER, pressed=ACCENT_PRESSED,
            disabled_fill=ACCENT_DISABLED, parent_bg=BG)
        self.run_btn.pack(side="bottom", fill="x", pady=(16, 0))

        self.progress = ttk.Progressbar(outer, mode="indeterminate")

        # 工具行
        tools = ttk.Frame(outer)
        ttk.Button(tools, text="粘贴", command=self._paste).pack(side="left")
        ttk.Button(tools, text="清空", command=self._clear).pack(side="left", padx=(8, 0))

        self.restore_btn = ttk.Button(tools, text="恢复原文", command=self._restore)
        self.restore_btn.pack(side="right")
        self.restore_btn.state(["disabled"])
        tools.pack(side="bottom", fill="x", pady=(12, 0))

        # 编辑器最后摆放，吃掉剩余空间
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y", padx=(3, 0))
        editor_wrap.pack(side="top", fill="both", expand=True)
        editor_wrap.pack(side="top", fill="both", expand=True)

    # --- 文本与状态 ---------------------------------------------------------

    def _set_text(self, value: str) -> None:
        self._suspend_modified = True
        self.text.delete("1.0", "end")
        if value:
            self.text.insert("1.0", value)
            self.text.configure(fg=TEXT)
            self._placeholder_on = False
        else:
            self._show_placeholder()
        self.text.edit_reset()
        self.text.edit_modified(False)
        self._suspend_modified = False
        self._refresh_count()

    def _show_placeholder(self) -> None:
        self.text.insert("1.0", PLACEHOLDER)
        self.text.configure(fg=PLACEHOLDER_FG)
        self._placeholder_on = True

    def _on_focus_in(self, _event=None) -> None:
        self.editor_wrap.configure(bg=ACCENT)
        if self._placeholder_on:
            self._suspend_modified = True
            self.text.delete("1.0", "end")
            self.text.configure(fg=TEXT)
            self._placeholder_on = False
            self.text.edit_modified(False)
            self._suspend_modified = False

    def _on_focus_out(self, _event=None) -> None:
        self.editor_wrap.configure(bg=BORDER)
        if not self.text.get("1.0", "end-1c").strip():
            self._suspend_modified = True
            self.text.delete("1.0", "end")
            self._show_placeholder()
            self.text.edit_modified(False)
            self._suspend_modified = False

    def get_text(self) -> str:
        if self._placeholder_on:
            return ""
        return self.text.get("1.0", "end-1c")

    def _refresh_count(self) -> None:
        n = len(self.get_text().strip())
        self.count.configure(text=f"{n} 字")

    def _on_modified(self, _event=None) -> None:
        if self._suspend_modified:
            self.text.edit_modified(False)
            return
        if self.text.edit_modified():
            self.text.edit_modified(False)
            self._refresh_count()
            # 用户在增强结果上又改了字，就不再允许"恢复原文"——
            # 否则会把他当前的手动修改顶掉（对应原版 onContentDiverged）
            if self.after_text is not None and self.get_text() != self.after_text:
                self.restore_btn.state(["disabled"])
                self.after_text = None

    def _status(self, msg: str, color: str = TEXT_MUTED) -> None:
        self.status.configure(text=msg, fg=color)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        if busy:
            self.run_btn.set_enabled(False)
            self.run_btn.set_text("正在增强…")
            self.progress.pack(fill="x", pady=(10, 0), before=self.run_btn)
            self.progress.start(12)
            self._status("正在请求模型…")
        else:
            self.run_btn.set_enabled(True)
            self.run_btn.set_text("增强提示词")
            self.progress.stop()
            self.progress.pack_forget()

    # --- 跨线程投递 ---------------------------------------------------------

    def _post(self, fn) -> None:
        """工作线程唯一的出口：把回调塞进队列，由主线程执行。"""
        self._q.put(fn)

    def _drain_queue(self) -> None:
        while True:
            try:
                fn = self._q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:  # 回调异常不能杀死轮询
                import traceback

                traceback.print_exc()
        self.root.after(40, self._drain_queue)

    # --- 后端探测 -----------------------------------------------------------

    def current_provider(self) -> str:
        idx = self.provider_box.current()
        if 0 <= idx < len(PROVIDERS):
            return PROVIDERS[idx][1]
        return pe.PROVIDER_WORKBUDDY

    def _set_dot(self, color: str) -> None:
        self.dot.itemconfigure(self._dot_id, fill=color)

    def _on_provider_change(self, _event=None) -> None:
        if self.current_provider() == pe.PROVIDER_OLLAMA:
            self._show_model_box()
            self._load_models_async()
        else:
            self._hide_model_box()
        self._probe_async()

    def _on_model_change(self, _event=None) -> None:
        name = self.model_box.get()
        if name and name not in ("加载中…", "无可用模型"):
            self._status(f"已选模型 {name}")

    def _show_model_box(self) -> None:
        if not self.model_box.winfo_ismapped():
            self.model_box.pack(side="right", padx=(0, 8))

    def _hide_model_box(self) -> None:
        self.model_box.pack_forget()

    def _load_models_async(self) -> None:
        self._model_generation += 1
        gen = self._model_generation
        if not self.model_box["values"]:
            self.model_box["values"] = ["加载中…"]
            self.model_box.set("加载中…")

        def work() -> None:
            try:
                models = pe.list_ollama_models()
            except Exception:
                models = []
            self._post(lambda: self._apply_models(gen, models))

        threading.Thread(target=work, daemon=True).start()

    def _apply_models(self, gen: int, models: list[str]) -> None:
        if gen != self._model_generation:
            return
        if not models:
            self.model_box["values"] = []
            self.model_box.set("无可用模型")
            return
        self.model_box["values"] = models
        last = self.state.get("ollama_model")
        self.model_box.set(last if last in models else models[0])

    def _restore_last_selection(self) -> None:
        """恢复上次用过的后端与模型。"""
        ids = [pid for _, pid in PROVIDERS]
        want = self.state.get("provider")
        if want in ids:
            self.provider_box.current(ids.index(want))
            if want == pe.PROVIDER_OLLAMA:
                self._show_model_box()
                self._load_models_async()

    def _on_close(self) -> None:
        data = dict(self.state)
        provider = self.current_provider()
        data["provider"] = provider
        if provider == pe.PROVIDER_OLLAMA:
            m = self.model_box.get()
            if m and m not in ("加载中…", "无可用模型"):
                data["ollama_model"] = m
        try:
            if self.root.state() == "zoomed":
                data["maximized"] = True
            else:
                data["maximized"] = False
                self.root.update_idletasks()
                data["w"] = self.root.winfo_width()
                data["h"] = self.root.winfo_height()
                data["x"] = self.root.winfo_x()
                data["y"] = self.root.winfo_y()
        except tk.TclError:
            pass
        write_state(data)
        self.root.destroy()

    def _probe_async(self) -> None:
        self._probe_generation += 1
        gen = self._probe_generation
        provider = self.current_provider()
        self._set_dot(TEXT_MUTED)
        self.conn_label.configure(text="检测中…")

        def work() -> None:
            detail, ok = "", False
            try:
                if provider == pe.PROVIDER_WORKBUDDY:
                    base = self.cfg.workbuddy_url or pe.discover_workbuddy_endpoint()
                    ok = bool(base)
                    detail = ("本机 · " + base.rsplit(":", 1)[-1]) if base else "未连接"
                elif provider == pe.PROVIDER_OLLAMA:
                    m = pe._pick_ollama_model(pe.DEFAULT_OLLAMA_URL)
                    ok = bool(m)
                    detail = "本机 · Ollama" if ok else "Ollama 未运行"
                else:
                    ok = bool(self.cfg.api_key)
                    detail = "自定义接口" if ok else "缺少 key"
            except Exception as exc:  # 探测失败不该影响主流程
                detail = f"探测失败：{exc}"
            self._post(lambda: self._apply_probe(gen, provider, ok, detail))

        threading.Thread(target=work, daemon=True).start()

    def _apply_probe(self, gen: int, provider: str, ok: bool, detail: str) -> None:
        if gen != self._probe_generation:
            return
        if ok:
            self._set_dot(OK_GREEN)
            self.conn_label.configure(text=detail, fg=TEXT_MUTED)
        else:
            self._set_dot(WARN_AMBER)
            self.conn_label.configure(text=detail, fg=WARN_AMBER)
        self._status("就绪 · Ctrl+Enter 快速增强" if ok else detail,
                     TEXT_MUTED if ok else WARN_AMBER)

    # --- 主流程 -------------------------------------------------------------

    def _make_cfg(self) -> pe.Config:
        import dataclasses

        cfg = dataclasses.replace(self.cfg, provider=self.current_provider())
        if cfg.provider == pe.PROVIDER_OLLAMA:
            m = self.model_box.get()
            if m and m not in ("加载中…", "无可用模型"):
                cfg = dataclasses.replace(cfg, model=m)
        return cfg

    def _run_enhance(self) -> None:
        if self.busy:
            return
        text = self.get_text()
        if not text.strip():
            self._status("先输入或粘贴一段草稿", WARN_AMBER)
            self.text.focus_set()
            return

        self._set_busy(True)
        cfg = self._make_cfg()
        t0 = time.time()

        def work() -> None:
            try:
                result, backend = pe.enhance(text, cfg)
                self._post(lambda: self._on_ok(text, result, backend, time.time() - t0))
            except pe.EnhanceError as exc:
                err = exc
                self._post(lambda: self._on_err(err))
            except Exception as exc:  # 兜底，绝不让窗口静默卡住
                err = pe.EnhanceError(f"{type(exc).__name__}: {exc}", "unknown")
                self._post(lambda: self._on_err(err))

        threading.Thread(target=work, daemon=True).start()

    def _on_ok(self, original: str, result: str, backend: str, elapsed: float) -> None:
        self._set_busy(False)
        self.backup = original
        self.after_text = result
        self._set_text(result)
        self.after_text = result  # _set_text 会重置，再写一次
        self.restore_btn.state(["!disabled"])
        name = PROVIDER_LABEL.get(backend, backend)
        self._status(
            f"完成 · {name} · {elapsed:.2f}s · {len(original)} 字 → {len(result)} 字",
            OK_GREEN)
        self.text.focus_set()
        self.text.mark_set("insert", "1.0")

    def _on_err(self, exc: pe.EnhanceError) -> None:
        self._set_busy(False)
        if exc.code == "provider_unavailable":
            msg = "后端没连上：确认 WorkBuddy 桌面端开着（或 Ollama 已启动）"
        elif exc.code == "empty_input":
            msg = "输入是空的"
        elif exc.code == "llm_error":
            msg = f"模型返回异常：{exc}"
        else:
            msg = f"[{exc.code}] {exc}"
        self._status(msg, ERR_RED)

    # --- 工具动作 -----------------------------------------------------------

    def _restore(self) -> None:
        if self.backup is None:
            return
        self._set_text(self.backup)
        self.backup = None
        self.after_text = None
        self.restore_btn.state(["disabled"])
        self._status("已恢复原文", TEXT_MUTED)

    def _copy(self) -> None:
        text = self.get_text()
        if not text.strip():
            self._status("没有内容可复制", WARN_AMBER)
            return
        try:
            pe.write_clipboard(text)
            self._status(f"已复制到剪贴板 · {len(text)} 字", OK_GREEN)
        except Exception as exc:
            self._status(f"复制失败：{exc}", ERR_RED)

    def _paste(self) -> None:
        try:
            text = pe.read_clipboard()
        except Exception as exc:
            self._status(f"读取剪贴板失败：{exc}", ERR_RED)
            return
        if not text.strip():
            self._status("剪贴板是空的", WARN_AMBER)
            return
        self._set_text(text)
        self.restore_btn.state(["disabled"])
        self.backup = None
        self.after_text = None
        self._status(f"已从剪贴板粘贴 · {len(text)} 字")
        self.text.focus_set()

    def _clear(self) -> None:
        self._set_text("")
        self.backup = None
        self.after_text = None
        self.restore_btn.state(["disabled"])
        self._status("就绪")
        # 不抢焦点：抢了会触发 FocusIn，把刚铺上的占位提示清掉
        # （FocusIn 里清除占位符是留给用户点进输入框时的行为）


_T0 = time.perf_counter()


def main() -> int:
    marks: list[tuple[str, float]] = [("import", time.perf_counter() - _T0)]

    def mark(label: str) -> None:
        marks.append((label, time.perf_counter() - _T0))

    _enable_dpi()
    mark("dpi_aware")
    root = tk.Tk()
    mark("tk_init")

    def build() -> "EnhanceApp":
        app = EnhanceApp(root)
        mark("build_ui")
        root.update_idletasks()
        mark("first_idle")
        return app

    if "--selfcheck" in sys.argv:
        # 打包验证用：不显示窗口，构建完整界面 + 跑一次真实请求，然后留回执
        root.withdraw()
        lines: list[str] = []
        try:
            app = build()
            root.update()
            lines.append("ui: ok")
            try:
                out, backend = pe.enhance("帮我整理下载文件夹", app._make_cfg())
                lines.append(f"enhance: ok backend={backend} chars={len(out)}")
                mark("enhance")
            except Exception as exc:
                lines.append(f"enhance: FAIL {type(exc).__name__}: {exc}")
            lines.extend(f"{label}: {ms * 1000:.0f}ms" for label, ms in marks)
            (runtime_dir() / "selfcheck.ok").write_text(
                "\n".join(lines) + "\n", encoding="utf-8")
            return 0
        except Exception:
            import traceback

            traceback.print_exc()
            (runtime_dir() / "selfcheck.fail").write_text(
                traceback.format_exc(), encoding="utf-8")
            return 1
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    build()
    if os.environ.get("PE_STARTUP_LOG"):
        try:
            state_path().with_name("startup.log").write_text(
                "\n".join(f"{label:<12}{ms * 1000:8.1f} ms" for label, ms in marks) + "\n",
                encoding="utf-8")
        except OSError:
            pass
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

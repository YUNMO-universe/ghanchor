"""GHAanchor 桌面图形界面（tkinter / 标准库）。

打包为 Windows 独立软件时的主界面：一键优选、健康体检、hosts 还原、
本地中继开关、Git 代理开关与后台自启，全部在窗口内完成。
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import Dict, List, Optional

from . import __version__, config, hosts, service as svc
from .engine import Engine
from .gitcfg import current_proxy, disable as git_disable, enable as git_enable, git_available
from .relay import Mapping, RelayServer, probe_port_free

# ---------------------------------------------------------------- palette
BG = "#F2F4F7"
CARD = "#FFFFFF"
BORDER = "#DDE2E8"
TEXT = "#1F2328"
MUTED = "#636C76"
PRIMARY = "#1F6FEB"
PRIMARY_HOVER = "#1A5FD0"
PRIMARY_DISABLED = "#9CC2F7"
SUCCESS = "#1A7F37"
SUCCESS_BG = "#DAFBE1"
DANGER = "#CF222E"
DANGER_BG = "#FFEBE9"
WARN = "#9A6700"
WARN_BG = "#FFF8C5"
INFO_BG = "#DDF4FF"
SOFT_BTN = "#EAEEF3"
SOFT_BTN_HOVER = "#DDE3EA"
LOG_BG = "#0D1117"
LOG_FG = "#C9D1D9"

RELAY_HOST = "127.0.0.1"
RELAY_PORT = 17890


def _enable_windows_dpi() -> None:
    """在 Windows 上声明 DPI 感知并设置 AppUserModelID（任务栏图标分组）。"""
    if not config.IS_WINDOWS:
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GHAanchor.Desktop")
    except Exception:
        pass


def _is_admin() -> bool:
    if config.IS_WINDOWS:
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _elevate() -> bool:
    """Windows 下以管理员身份重新启动当前程序。"""
    if not config.IS_WINDOWS:
        return False
    try:
        import ctypes

        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = " ".join(sys.argv[1:])
        else:
            exe = sys.executable
            params = f"-m ghanchor gui " + " ".join(sys.argv[1:])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
        return rc > 32
    except Exception:
        return False


def _resource_path(relative: str) -> str:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, relative)
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), relative)


def _pick_font(root: tk.Misc) -> str:
    families = set(tkfont.families(root))
    for name in (
        "Microsoft YaHei UI",
        "Microsoft YaHei",
        "PingFang SC",
        "Hiragino Sans GB",
        "Noto Sans CJK SC",
        "WenQuanYi Micro Hei",
        "DejaVu Sans",
    ):
        if name in families:
            return name
    return "TkDefaultFont"


def _pick_mono(root: tk.Misc) -> str:
    families = set(tkfont.families(root))
    for name in ("Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono", "Courier New"):
        if name in families:
            return name
    return "TkFixedFont"


def _round_points(x1: float, y1: float, x2: float, y2: float, r: float) -> List[float]:
    return [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]


class Pill(tk.Canvas):
    """圆角状态胶囊。"""

    def __init__(self, master, font: tkfont.Font) -> None:
        super().__init__(master, height=32, width=120, bg=CARD, highlightthickness=0, bd=0)
        self._font = font
        self.set("未启用", "idle")

    def set(self, text: str, kind: str = "idle") -> None:
        palette = {
            "idle": (MUTED, "#EEF1F4"),
            "ok": (SUCCESS, SUCCESS_BG),
            "busy": (PRIMARY, INFO_BG),
            "err": (DANGER, DANGER_BG),
            "warn": (WARN, WARN_BG),
        }
        fg, bg = palette.get(kind, palette["idle"])
        width = self._font.measure(text) + 44
        self.configure(width=width, height=32)
        self.delete("all")
        self.create_polygon(_round_points(0, 1, width, 31, 15), smooth=True, fill=bg, outline=bg)
        self.create_oval(13, 12, 21, 20, fill=fg, outline=fg)
        self.create_text(28, 16, text=text, anchor="w", fill=fg, font=self._font)


class StatCard(tk.Frame):
    def __init__(self, master, title: str, value: str, sub: str, fonts: dict) -> None:
        super().__init__(master, bg=CARD, highlightthickness=1, highlightbackground=BORDER, bd=0)
        inner = tk.Frame(self, bg=CARD)
        inner.pack(fill="both", expand=True, padx=18, pady=12)
        tk.Label(inner, text=title, bg=CARD, fg=MUTED, font=fonts["small"]).pack(anchor="w")
        self.value_label = tk.Label(inner, text=value, bg=CARD, fg=TEXT, font=fonts["stat"])
        self.value_label.pack(anchor="w", pady=(2, 0))
        self.sub_label = tk.Label(inner, text=sub, bg=CARD, fg=MUTED, font=fonts["tiny"])
        self.sub_label.pack(anchor="w")

    def set(self, value: str, sub: Optional[str] = None) -> None:
        self.value_label.configure(text=value)
        if sub is not None:
            self.sub_label.configure(text=sub)


class GhanchorApp(tk.Tk):
    def __init__(self, demo: bool = False) -> None:
        super().__init__()
        self._demo = demo
        self._closed = False
        self._busy = False
        self._checking = False
        self._queue: "queue.Queue[tuple]" = queue.Queue()
        self._relay_server: Optional[RelayServer] = None
        self._relay_holder: Optional[Mapping] = None
        self._relay_refresh_stop = threading.Event()
        self._stop_event = threading.Event()
        self._git_ok = git_available() if not demo else True
        self._admin = _is_admin() if not demo else True
        self._avg_latency: Optional[float] = None
        self._mapping: Dict[str, str] = {}

        self.title("GHAanchor · GitHub 直连助手")
        self.geometry("1140x880")
        self.minsize(1060, 820)
        self.configure(bg=BG)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._family = _pick_font(self)
        self._mono_family = _pick_mono(self)
        self._fonts = {
            "title": (self._family, 19, "bold"),
            "subtitle": (self._family, 10),
            "body": (self._family, 10),
            "body_bold": (self._family, 10, "bold"),
            "small": (self._family, 9),
            "tiny": (self._family, 8),
            "stat": (self._family, 20, "bold"),
            "button": (self._family, 10, "bold"),
            "button_soft": (self._family, 9),
            "pill": (self._family, 9, "bold"),
            "log": (self._mono_family, 9),
        }

        self._build_styles()
        self._build_ui()
        self._bind_state()

        if self._demo:
            self._fill_demo()
        else:
            self.engine = Engine()
            self._load_initial()
            self.after(350, self._startup_tasks)
            self.after(60000, self._guardian_tick)
        self.after(100, self._drain_queue)

    # ------------------------------------------------------------ styles
    def _build_styles(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Ghanchor.Treeview",
            background=CARD,
            fieldbackground=CARD,
            foreground=TEXT,
            font=self._fonts["body"],
            rowheight=34,
            borderwidth=0,
            relief="flat",
        )
        style.layout("Ghanchor.Treeview", [("Ghanchor.Treeview.treearea", {"sticky": "nswe"})])
        style.configure(
            "Ghanchor.Treeview.Heading",
            background="#F6F8FA",
            foreground=MUTED,
            font=self._fonts["small"],
            relief="flat",
            borderwidth=0,
            padding=(10, 8),
        )
        style.map("Ghanchor.Treeview.Heading", background=[("active", "#F6F8FA")])
        style.map(
            "Ghanchor.Treeview",
            background=[("selected", "#E8F1FE")],
            foreground=[("selected", TEXT)],
        )
        style.configure(
            "Ghanchor.Vertical.TScrollbar",
            background="#D0D7DE",
            troughcolor=CARD,
            bordercolor=CARD,
            arrowcolor=MUTED,
            lightcolor="#D0D7DE",
            darkcolor="#D0D7DE",
            width=10,
        )

    # ------------------------------------------------------------ widgets
    def _make_button(self, parent, text, command, *, kind="soft") -> tk.Button:
        if kind == "primary":
            bg, fg, hover, active_bg = PRIMARY, "#FFFFFF", PRIMARY_HOVER, "#154EA8"
            font = self._fonts["button"]
            padx, pady = 20, 11
        elif kind == "danger":
            bg, fg, hover, active_bg = CARD, DANGER, DANGER_BG, DANGER_BG
            font = self._fonts["body"]
            padx, pady = 14, 9
        else:
            bg, fg, hover, active_bg = SOFT_BTN, TEXT, SOFT_BTN_HOVER, "#CBD3DD"
            font = self._fonts["body"]
            padx, pady = 14, 9
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            font=font,
            bg=bg,
            fg=fg,
            activebackground=active_bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            highlightthickness=1 if kind != "primary" else 0,
            highlightbackground=BORDER,
            cursor="hand2",
            padx=padx,
            pady=pady,
            disabledforeground="#FFFFFF" if kind == "primary" else "#9AA4AF",
        )
        if kind == "primary":
            btn.bind("<Map>", lambda _e: None)

        def on_enter(_e):
            if str(btn["state"]) != "disabled":
                btn.configure(bg=hover)

        def on_leave(_e):
            if str(btn["state"]) != "disabled":
                btn.configure(bg=bg)

        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)
        btn._default_bg = bg  # type: ignore[attr-defined]
        btn._hover_bg = hover  # type: ignore[attr-defined]
        return btn

    def _build_ui(self) -> None:
        # ------------------------------ header
        header = tk.Frame(self, bg=CARD)
        header.pack(fill="x")
        header_inner = tk.Frame(header, bg=CARD)
        header_inner.pack(fill="x", padx=24, pady=14)

        logo_frame = tk.Frame(header_inner, bg=CARD, width=48, height=48)
        logo_frame.pack(side="left")
        logo_frame.pack_propagate(False)
        self._logo_img = None
        for rel, shrink in (("assets/icon.png", 18), ("assets/icon.ico", 18)):
            path = _resource_path(rel)
            if os.path.exists(path):
                try:
                    img = tk.PhotoImage(file=path)
                    factor = max(1, img.width() // 48)
                    self._logo_img = img.subsample(factor, factor)
                    self._icon_photo = self._logo_img
                    break
                except tk.TclError:
                    continue
        if self._logo_img is not None:
            tk.Label(logo_frame, image=self._logo_img, bg=CARD).place(relx=0.5, rely=0.5, anchor="center")
            try:
                self.iconphoto(True, self._logo_img)
            except tk.TclError:
                pass
        else:
            fallback = tk.Canvas(logo_frame, width=48, height=48, bg=CARD, highlightthickness=0)
            fallback.pack()
            fallback.create_oval(1, 1, 47, 47, fill=PRIMARY, outline=PRIMARY)
            fallback.create_text(24, 25, text="G", fill="white", font=(self._family, 20, "bold"))

        title_box = tk.Frame(header_inner, bg=CARD)
        title_box.pack(side="left", padx=(12, 0))
        tk.Label(title_box, text="GHAanchor", bg=CARD, fg=TEXT, font=self._fonts["title"]).pack(anchor="w")
        tk.Label(
            title_box,
            text="GitHub 直连助手 · 不挂代理，自动寻找最快节点",
            bg=CARD,
            fg=MUTED,
            font=self._fonts["subtitle"],
        ).pack(anchor="w")

        self.pill = Pill(header_inner, tkfont.Font(family=self._family, size=9, weight="bold"))
        self.pill.pack(side="right")

        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")

        # ------------------------------ body
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)

        if not self._admin:
            banner = tk.Frame(body, bg=WARN_BG, highlightthickness=1, highlightbackground="#E8D27A")
            banner.pack(fill="x", padx=24, pady=(14, 0))
            tk.Label(
                banner,
                text="当前不是管理员身份：写入 hosts 与开机自启可能失败。建议右键「以管理员身份运行」。",
                bg=WARN_BG,
                fg=WARN,
                font=self._fonts["small"],
            ).pack(side="left", padx=12, pady=8)
            if config.IS_WINDOWS:
                tk.Button(
                    banner,
                    text="以管理员身份重启",
                    command=self._on_elevate,
                    bg=WARN,
                    fg="white",
                    activebackground="#7A5200",
                    activeforeground="white",
                    relief="flat",
                    bd=0,
                    cursor="hand2",
                    font=self._fonts["small"],
                    padx=10,
                    pady=4,
                ).pack(side="right", padx=10, pady=6)

        # stats
        stats = tk.Frame(body, bg=BG)
        stats.pack(fill="x", padx=24, pady=(18, 12))
        for i in range(3):
            stats.columnconfigure(i, weight=1, uniform="stat")
        self.stat_domains = StatCard(stats, "可用域名", "0 / 0", "hosts 尚未加速", self._fonts)
        self.stat_latency = StatCard(stats, "平均延迟", "— ms", "TLS 握手与首包", self._fonts)
        self.stat_pool = StatCard(stats, "候选 IP", "0 个", "自进化候选池", self._fonts)
        self.stat_domains.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.stat_latency.grid(row=0, column=1, sticky="nsew", padx=6)
        self.stat_pool.grid(row=0, column=2, sticky="nsew", padx=(6, 0))

        # toolbar
        toolbar = tk.Frame(body, bg=BG)
        toolbar.pack(fill="x", padx=24, pady=(2, 12))
        self.btn_accel = self._make_button(toolbar, "一键优选并加速", self._on_accelerate, kind="primary")
        self.btn_accel.pack(side="left")
        self.btn_check = self._make_button(toolbar, "体检并修复", self._on_check)
        self.btn_check.pack(side="left", padx=(10, 0))
        self.btn_restore = self._make_button(toolbar, "还原系统", self._on_restore, kind="danger")
        self.btn_restore.pack(side="left", padx=(10, 0))

        self.btn_autostart = self._make_button(toolbar, "开机自启：—", self._on_toggle_autostart)
        self.btn_autostart.pack(side="right")
        self.btn_git = self._make_button(toolbar, "Git 代理：—", self._on_toggle_git)
        self.btn_git.pack(side="right", padx=(0, 10))
        self.btn_relay = self._make_button(toolbar, "本地中继：—", self._on_toggle_relay)
        self.btn_relay.pack(side="right", padx=(0, 10))

        # progress strip (4px, animated while busy)
        self.progress_canvas = tk.Canvas(body, height=4, bg=BG, highlightthickness=0)
        self.progress_canvas.pack(fill="x", padx=24, pady=(0, 8))
        self._progress_x = 0.0
        self._progress_running = False

        # table card
        table_card = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        table_card.pack(fill="both", expand=True, padx=24, pady=(0, 12))
        table_head = tk.Frame(table_card, bg=CARD)
        table_head.pack(fill="x", padx=16, pady=(12, 8))
        tk.Label(table_head, text="加速域名", bg=CARD, fg=TEXT, font=self._fonts["body_bold"]).pack(side="left")
        tk.Label(
            table_head,
            text="hosts 受管记录 · 实时连通状态",
            bg=CARD,
            fg=MUTED,
            font=self._fonts["small"],
        ).pack(side="left", padx=(10, 0))

        tree_wrap = tk.Frame(table_card, bg=CARD)
        tree_wrap.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        columns = ("domain", "ip", "latency", "status")
        self.tree = ttk.Treeview(
            tree_wrap,
            columns=columns,
            show="headings",
            style="Ghanchor.Treeview",
            height=8,
            selectmode="browse",
        )
        self.tree.heading("domain", text="域名", anchor="w")
        self.tree.heading("ip", text="当前 IP", anchor="center")
        self.tree.heading("latency", text="延迟", anchor="center")
        self.tree.heading("status", text="状态", anchor="center")
        self.tree.column("domain", width=360, minwidth=240, anchor="w", stretch=True)
        self.tree.column("ip", width=170, minwidth=140, anchor="center", stretch=False)
        self.tree.column("latency", width=110, minwidth=90, anchor="center", stretch=False)
        self.tree.column("status", width=130, minwidth=110, anchor="center", stretch=False)
        scrollbar = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview, style="Ghanchor.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        for row_tag, bg in (("row-even", CARD), ("row-odd", "#FAFBFC")):
            self.tree.tag_configure(row_tag, background=bg)
        self.tree.tag_configure("st-ok", foreground=SUCCESS)
        self.tree.tag_configure("st-bad", foreground=DANGER)
        self.tree.tag_configure("st-pending", foreground=MUTED)

        # log card
        log_card = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        log_card.pack(fill="x", padx=24, pady=(0, 12))
        log_head = tk.Frame(log_card, bg=CARD)
        log_head.pack(fill="x", padx=16, pady=(10, 6))
        tk.Label(log_head, text="运行日志", bg=CARD, fg=TEXT, font=self._fonts["body_bold"]).pack(side="left")
        clear_btn = tk.Label(log_head, text="清空", bg=CARD, fg=MUTED, font=self._fonts["small"], cursor="hand2")
        clear_btn.pack(side="right")
        clear_btn.bind("<Button-1>", lambda _e: self._clear_log())

        log_wrap = tk.Frame(log_card, bg=LOG_BG)
        log_wrap.pack(fill="x", padx=12, pady=(0, 12))
        self.log_text = tk.Text(
            log_wrap,
            height=5,
            bg=LOG_BG,
            fg=LOG_FG,
            font=self._fonts["log"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap="word",
            padx=12,
            pady=8,
            state="disabled",
            cursor="arrow",
        )
        log_scroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_text.yview, style="Ghanchor.Vertical.TScrollbar")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="x", expand=True)
        log_scroll.pack(side="right", fill="y")
        self.log_text.tag_configure("info", foreground=LOG_FG)
        self.log_text.tag_configure("ok", foreground="#3FB950")
        self.log_text.tag_configure("warn", foreground="#D29922")
        self.log_text.tag_configure("error", foreground="#F85149")
        self.log_text.tag_configure("muted", foreground="#8B949E")
        self.log_text.tag_configure("time", foreground="#6E7681")

        # footer
        footer = tk.Frame(body, bg=BG)
        footer.pack(fill="x", padx=24, pady=(0, 10))
        self._config_label = tk.Label(
            footer,
            text=f"配置目录：{config.config_dir()}",
            bg=BG,
            fg=MUTED,
            font=self._fonts["tiny"],
        )
        self._config_label.pack(side="left")
        tk.Label(footer, text=f"v{__version__} · 桌面独立版", bg=BG, fg=MUTED, font=self._fonts["tiny"]).pack(side="right")

    def _bind_state(self) -> None:
        self.btn_relay.configure(text="● 本地中继：关闭")
        self.btn_git.configure(text="● Git 代理：关闭" if self._git_ok else "● Git 代理：不可用")
        self.btn_autostart.configure(text="● 开机自启：未启用")
        if not self._git_ok:
            self.btn_git.configure(state="disabled")

    # ------------------------------------------------------------ log
    def _log(self, level: str, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] ", "time")
        self.log_text.insert("end", message + "\n", level if level in ("info", "ok", "warn", "error", "muted") else "info")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------ state render
    def _set_rows(self, rows: List[tuple]) -> None:
        self.tree.delete(*self.tree.get_children())
        icons = {"ok": "● 可用", "bad": "● 不可用", "pending": "● 检测中"}
        for i, (domain, ip, latency, state) in enumerate(rows):
            tag_row = "row-even" if i % 2 == 0 else "row-odd"
            tag_state = {"ok": "st-ok", "bad": "st-bad", "pending": "st-pending"}.get(state, "st-pending")
            self.tree.insert(
                "",
                "end",
                values=(domain, ip, latency, icons.get(state, "● 检测中")),
                tags=(tag_row, tag_state),
            )
        ok = sum(1 for r in rows if r[3] == "ok")
        total = len(rows)
        self.stat_domains.set(f"{ok} / {total}", "hosts 受管记录" if total else "hosts 尚未加速")
        self._mapping = {r[0]: r[1] for r in rows}

    def _set_busy(self, busy: bool, label: str = "") -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.btn_accel.configure(state=state, text="正在探测…" if busy else "一键优选并加速")
        self.btn_check.configure(state=state)
        self.btn_restore.configure(state=state)
        if busy:
            self._start_progress()
        else:
            self._stop_progress()

    def _start_progress(self) -> None:
        self._progress_running = True
        self._progress_x = -0.25
        self._animate_progress()

    def _stop_progress(self) -> None:
        self._progress_running = False
        self.progress_canvas.delete("all")

    def _animate_progress(self) -> None:
        if not self._progress_running or self._closed:
            return
        canvas = self.progress_canvas
        canvas.delete("all")
        w = max(canvas.winfo_width(), 1)
        seg = w * 0.28
        x = self._progress_x * w
        canvas.create_rectangle(0, 1, w, 3, fill="#E3E8EF", outline="#E3E8EF")
        canvas.create_rectangle(x, 1, x + seg, 3, fill=PRIMARY, outline=PRIMARY)
        self._progress_x += 0.035
        if self._progress_x > 1.0:
            self._progress_x = -0.3
        self.after(30, self._animate_progress)

    def _update_relay_button(self, on: bool) -> None:
        self.btn_relay.configure(
            text="● 本地中继：运行中" if on else "● 本地中继：关闭",
            bg=INFO_BG if on else SOFT_BTN,
            fg=PRIMARY if on else TEXT,
            activebackground=INFO_BG if on else SOFT_BTN_HOVER,
        )

    def _update_git_button(self, on: bool) -> None:
        self.btn_git.configure(
            text="● Git 代理：已开启" if on else "● Git 代理：关闭",
            bg=INFO_BG if on else SOFT_BTN,
            fg=PRIMARY if on else TEXT,
            activebackground=INFO_BG if on else SOFT_BTN_HOVER,
        )

    def _update_autostart_button(self, on: bool) -> None:
        self.btn_autostart.configure(
            text="● 开机自启：已启用" if on else "● 开机自启：未启用",
            bg=INFO_BG if on else SOFT_BTN,
            fg=PRIMARY if on else TEXT,
            activebackground=INFO_BG if on else SOFT_BTN_HOVER,
        )

    # ------------------------------------------------------------ queue
    def _post(self, kind: str, *args) -> None:
        self._queue.put((kind, *args))

    def _drain_queue(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, *args = self._queue.get_nowait()
                self._handle_event(kind, args)
        except queue.Empty:
            pass
        self.after(80, self._drain_queue)

    def _handle_event(self, kind: str, args: list) -> None:
        if kind == "log":
            self._log(args[0], args[1])
        elif kind == "busy":
            self._set_busy(args[0], args[1] if len(args) > 1 else "")
        elif kind == "rows":
            self._set_rows(args[0])
        elif kind == "pill":
            self.pill.set(args[0], args[1])
        elif kind == "stat_latency":
            self.stat_latency.set(args[0], args[1] if len(args) > 1 else None)
        elif kind == "stat_pool":
            self.stat_pool.set(args[0], args[1] if len(args) > 1 else None)
        elif kind == "relay":
            self._update_relay_button(args[0])
        elif kind == "git":
            self._update_git_button(args[0])
        elif kind == "autostart":
            self._update_autostart_button(args[0])
        elif kind == "dialog":
            level, title, message = args
            if level == "error":
                messagebox.showerror(title, message, parent=self)
            elif level == "warn":
                messagebox.showwarning(title, message, parent=self)
            else:
                messagebox.showinfo(title, message, parent=self)

    # ------------------------------------------------------------ initial state
    def _load_initial(self) -> None:
        mapping = hosts.parse_block() or dict(self.engine.state.get("mapping") or {})
        if mapping:
            self._apply_mapping_rows(mapping, checks=None)
            self.pill.set(f"已加速 · {len(mapping)} 个域名", "ok")
        else:
            self._set_rows([])
            self.stat_latency.set("— ms")
            self.pill.set("未启用", "idle")
        pool_count = sum(len(v) for v in self.engine.pool.data.domains.values())
        self.stat_pool.set(f"{pool_count} 个", "自进化候选池" if pool_count else "完成一次探测后自动填充")

    def _apply_mapping_rows(self, mapping: Dict[str, str], checks: Optional[dict]) -> List[tuple]:
        rows = []
        for domain in sorted(mapping):
            ip = mapping[domain]
            if checks is None:
                rows.append((domain, ip, "…", "pending"))
                continue
            res = checks.get(domain)
            if res is not None and res.ok:
                rows.append((domain, ip, f"{res.latency_ms:.0f} ms", "ok"))
            elif res is not None:
                rows.append((domain, ip, "—", "bad"))
            else:
                rows.append((domain, ip, "—", "pending"))
        return rows

    def _startup_tasks(self) -> None:
        if self._closed:
            return
        self._log("info", "GHAanchor 已就绪，开始检查系统状态…")
        self._post("stat_pool", f"{sum(len(v) for v in self.engine.pool.data.domains.values())} 个")
        threading.Thread(target=self._probe_integrations, daemon=True).start()
        mapping = hosts.parse_block()
        if mapping:
            self._do_health(silent=True, heal=False, reason="启动体检")
        else:
            self._log("warn", "尚未启用加速，点击「一键优选并加速」写入最优 IP。")

    def _probe_integrations(self) -> None:
        try:
            if git_available():
                self._post("git", bool(current_proxy()))
        except Exception:
            pass
        try:
            ok, _ = svc.status()
            self._post("autostart", bool(ok))
        except Exception:
            pass

    # ------------------------------------------------------------ background helpers
    def _require_mapping(self) -> bool:
        mapping = hosts.parse_block() or dict(self.engine.state.get("mapping") or {})
        if not mapping:
            messagebox.showwarning("尚未加速", "请先点击「一键优选并加速」生成可用的 IP 映射。", parent=self)
            return False
        return True

    def _do_health(self, silent: bool = False, heal: bool = False, reason: str = "健康体检") -> None:
        if self._busy or self._checking:
            return
        mapping = hosts.parse_block()
        if not mapping:
            return
        self._checking = True
        if not silent:
            self._set_busy(True, reason)
        self._post("log", "info", f"{reason}：检查 {len(mapping)} 个域名的实时连通性…")

        def work():
            try:
                if heal:
                    out = self.engine.watch_once(quiet=True, log=lambda m: self._post("log", "info", m))
                    if out.get("healed"):
                        self._post("log", "ok", f"已自动修复 {out.get('healed')} 个失效域名")
                current = hosts.parse_block()
                checks = self.engine.health_check(current, timeout=3.0)
                rows = self._apply_mapping_rows(current, checks)
                ok = sum(1 for r in rows if r[3] == "ok")
                latencies = [r.latency_ms for r in checks.values() if r.ok and r.latency_ms is not None]
                self._post("rows", rows)
                if latencies:
                    self._post("stat_latency", f"{sum(latencies) / len(latencies):.0f} ms")
                if ok == len(rows) and rows:
                    self._post("pill", f"已加速 · {len(rows)} 个域名", "ok")
                    self._post("log", "ok", f"体检通过：{ok}/{len(rows)} 个域名可用")
                elif rows:
                    self._post("pill", f"异常 · {ok}/{len(rows)} 可用", "warn" if ok else "err")
                    self._post("log", "warn", f"体检结果：{ok}/{len(rows)} 个域名可用")
                    if not heal:
                        self._post("log", "warn", "可点击「体检并修复」重新选优失效域名。")
            except PermissionError as exc:
                self._post("log", "error", f"写入 hosts 失败：{exc}")
                self._post("pill", "写入失败 · 需要管理员", "err")
            except Exception as exc:
                self._post("log", "error", f"{reason}出错：{exc}")
            finally:
                self._checking = False
                if not silent:
                    self._post("busy", False)

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ actions
    def _on_accelerate(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.pill.set("正在探测最优线路…", "busy")

        def work():
            try:
                self._post("log", "info", "开始 DoH 防污染解析 → 候选 IP 探测 → TLS 证书校验…")
                results, changed = self.engine.apply_hosts(
                    progress=lambda m: self._post("log", "muted", m),
                )
                mapping = hosts.parse_block()
                rows = []
                latencies = []
                ok_count = 0
                for domain in sorted(mapping):
                    opt = results.get(domain)
                    if opt is not None and opt.best is not None:
                        rows.append((domain, mapping[domain], f"{opt.best.latency_ms:.0f} ms", "ok"))
                        latencies.append(opt.best.latency_ms)
                        ok_count += 1
                    elif opt is not None:
                        rows.append((domain, mapping[domain], "—", "bad"))
                    else:
                        rows.append((domain, mapping[domain], "…", "ok"))
                        ok_count += 1
                if not mapping:
                    self._post("log", "error", "所有候选 IP 均未通过校验，未能写入 hosts。可点击「体检并修复」重试。")
                    self._post("pill", "未找到可用线路", "err")
                    return
                self._post("rows", rows)
                if latencies:
                    avg = sum(latencies) / len(latencies)
                    self._post("stat_latency", f"{avg:.0f} ms")
                pool_count = sum(len(v) for v in self.engine.pool.data.domains.values())
                self._post("stat_pool", f"{pool_count} 个")
                if self._relay_holder is not None and mapping:
                    self._relay_holder.update(mapping)
                self._post("pill", f"已加速 · {len(mapping)} 个域名", "ok")
                self._post(
                    "log",
                    "ok",
                    f"优选完成：{len(mapping)} 个域名可用，hosts {'已更新' if changed else '无需改动'}，"
                    f"已刷新 DNS 缓存。",
                )
                if not self._admin:
                    self._post("log", "warn", "当前非管理员身份，如写入失败请以管理员身份运行本软件。")
            except PermissionError as exc:
                self._post("log", "error", f"写入 hosts 失败：{exc}")
                self._post("pill", "写入失败 · 需要管理员", "err")
            except Exception as exc:
                self._post("log", "error", f"优选失败：{exc}")
                self._post("pill", "操作失败", "err")
            finally:
                self._post("busy", False)

        threading.Thread(target=work, daemon=True).start()

    def _on_check(self) -> None:
        if self._busy:
            return
        if not self._require_mapping():
            return
        self._do_health(silent=False, heal=True, reason="体检并修复")

    def _on_restore(self) -> None:
        if self._busy:
            return
        if not hosts.has_block() and not hosts.parse_block():
            messagebox.showinfo("无需还原", "hosts 中当前没有 ghanchor 写入的记录。", parent=self)
            return
        if not messagebox.askyesno(
            "还原系统 hosts",
            "将移除 ghanchor 写入 hosts 的全部记录，恢复系统原有解析。\n确定继续？",
            parent=self,
        ):
            return

        def work():
            try:
                changed = hosts.remove()
                hosts.flush_dns()
                self._post("rows", [])
                self._post("stat_latency", "— ms")
                self._post("pill", "未启用", "idle")
                self._post("log", "ok", "已还原 hosts，系统恢复原有 DNS 解析。" if changed else "未发现需要移除的记录。")
                if self._relay_holder is not None:
                    self._relay_holder.update({})
            except Exception as exc:
                self._post("log", "error", f"还原失败：{exc}")
                self._post("pill", "还原失败", "err")

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ relay
    def _start_relay(self) -> bool:
        if self._relay_server is not None:
            return True
        mapping = hosts.parse_block() or dict(self.engine.state.get("mapping") or {})
        if not mapping:
            messagebox.showwarning("尚未加速", "请先点击「一键优选并加速」生成 IP 映射，再开启本地中继。", parent=self)
            return False
        if not probe_port_free(RELAY_HOST, RELAY_PORT):
            messagebox.showerror("端口被占用", f"{RELAY_HOST}:{RELAY_PORT} 已被其他程序占用。", parent=self)
            return False
        holder = Mapping(mapping)
        try:
            server = RelayServer(
                host=RELAY_HOST,
                port=RELAY_PORT,
                mapping=holder,
                log=lambda m: self._post("log", "muted", f"[中继] {m}"),
            )
            server.start_background()
        except OSError as exc:
            messagebox.showerror("启动中继失败", str(exc), parent=self)
            return False
        self._relay_server = server
        self._relay_holder = holder
        self._relay_refresh_stop.clear()
        threading.Thread(target=self._relay_refresh_loop, daemon=True).start()
        self._post("relay", True)
        self._post("log", "ok", f"本地中继已启动：http://{RELAY_HOST}:{RELAY_PORT}（仅本机，退出即失效）")
        return True

    def _stop_relay(self) -> None:
        self._relay_refresh_stop.set()
        server = self._relay_server
        self._relay_server = None
        self._relay_holder = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
            self._post("relay", False)
            self._post("log", "info", "本地中继已停止。")

    def _relay_refresh_loop(self) -> None:
        while not self._relay_refresh_stop.wait(300):
            if self._relay_holder is None or self._closed:
                return
            try:
                from .cli import _refresh_mapping

                _refresh_mapping(self.engine, self._relay_holder, lambda m: self._post("log", "info", m))
            except Exception as exc:
                self._post("log", "warn", f"中继映射刷新失败：{exc}")

    def _on_toggle_relay(self) -> None:
        if self._relay_server is not None:
            self._stop_relay()
        else:
            self._start_relay()

    # ------------------------------------------------------------ git / autostart
    def _on_toggle_git(self) -> None:
        if not self._git_ok:
            messagebox.showwarning("未找到 Git", "本机未安装 Git，无法配置 Git 专属代理。", parent=self)
            return
        try:
            if current_proxy():
                git_disable()
                self._post("git", False)
                self._post("log", "ok", "已关闭 Git 代理配置，Git 恢复直连。")
            else:
                if self._relay_server is None:
                    if not messagebox.askyesno(
                        "需要本地中继",
                        "Git 代理指向本地中继 127.0.0.1:17890，将同时启动本地中继。\n是否继续？",
                        parent=self,
                    ):
                        return
                    if not self._start_relay():
                        return
                git_enable(port=RELAY_PORT, host=RELAY_HOST)
                self._post("git", True)
                self._post("log", "ok", "已开启 Git 代理（仅作用于 github.com 相关域名，不修改仓库 origin）。")
        except Exception as exc:
            self._post("log", "error", f"Git 代理设置失败：{exc}")

    def _on_toggle_autostart(self) -> None:
        try:
            enabled, _ = svc.status()
        except Exception:
            enabled = False
        try:
            if enabled:
                ok, msg = svc.uninstall()
                self._post("log", "ok" if ok else "warn", msg)
                self._post("autostart", False if ok else True)
            else:
                ok, msg = svc.install(interval_minutes=5)
                self._post("log", "ok" if ok else "error", msg)
                self._post("autostart", True if ok else False)
                if not ok:
                    messagebox.showerror("无法开启开机自启", msg, parent=self)
        except Exception as exc:
            self._post("log", "error", f"设置开机自启失败：{exc}")
            messagebox.showerror("无法开启开机自启", str(exc), parent=self)

    def _on_elevate(self) -> None:
        if _elevate():
            self._on_close()
        else:
            messagebox.showinfo("无法自动提权", "请关闭本窗口，右键程序选择「以管理员身份运行」。", parent=self)

    # ------------------------------------------------------------ guardian
    def _guardian_tick(self) -> None:
        if self._closed:
            return
        if not self._busy and not self._checking:
            mapping = hosts.parse_block()
            if mapping:
                self._do_health(silent=True, heal=True, reason="后台守护")
        self.after(60000, self._guardian_tick)

    # ------------------------------------------------------------ demo
    def _fill_demo(self) -> None:
        rows = [
            ("github.com", "20.205.243.166", "128 ms", "ok"),
            ("www.github.com", "20.205.243.166", "131 ms", "ok"),
            ("api.github.com", "20.205.243.168", "142 ms", "ok"),
            ("codeload.github.com", "20.205.243.165", "156 ms", "ok"),
            ("raw.githubusercontent.com", "185.199.108.133", "168 ms", "ok"),
            ("objects.githubusercontent.com", "185.199.109.133", "174 ms", "ok"),
            ("release-assets.githubusercontent.com", "185.199.110.133", "181 ms", "ok"),
            ("gist.github.com", "20.205.243.166", "—", "bad"),
            ("github.githubassets.com", "185.199.108.215", "205 ms", "ok"),
        ]
        self._set_rows(rows)
        self._config_label.configure(text="配置目录：%APPDATA%\\ghanchor")
        self.stat_latency.set("161 ms")
        self.stat_pool.set("37 个")
        self.pill.set("已加速 · 8 个域名", "ok")
        self._update_git_button(False)
        self._update_autostart_button(True)
        self._log("info", "GHAanchor 已就绪，开始检查系统状态…")
        self._log("muted", "DoH 解析：阿里 / 腾讯 / Cloudflare / Google / Quad9")
        self._log("info", "候选 github.com：8 个，api.github.com：7 个，raw.githubusercontent.com：5 个")
        self._log("ok", "优选完成：8 个域名可用，hosts 已更新，已刷新 DNS 缓存。")
        self._log("info", "体检通过：8/9 个域名可用")
        self._log("warn", "gist.github.com 当前不可用，可点击「体检并修复」重试。")

    # ------------------------------------------------------------ close
    def _on_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop_event.set()
        self._relay_refresh_stop.set()
        if self._relay_server is not None:
            try:
                self._relay_server.shutdown()
                self._relay_server.server_close()
            except Exception:
                pass
        if self._relay_server is not None and git_available():
            try:
                if current_proxy():
                    git_disable()
            except Exception:
                pass
        self.destroy()


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="ghanchor-gui", description="GHAanchor 桌面界面")
    parser.add_argument("--smoke", action="store_true", help="仅创建窗口并退出（构建自检用）")
    parser.add_argument("--demo", action="store_true", help="使用示例数据展示界面")
    args = parser.parse_args(argv)

    _enable_windows_dpi()
    try:
        app = GhanchorApp(demo=args.demo)
    except tk.TclError as exc:
        print(f"无法启动图形界面：{exc}", file=sys.stderr)
        return 1
    if args.smoke:
        app.update_idletasks()
        app.update()
        app.destroy()
        return 0
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""注册/移除后台保活任务：Windows 计划任务、systemd 用户服务、macOS LaunchAgent。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Tuple

from . import config

TASK_NAME = "GHAanchorWatch"
LAUNCHD_LABEL = "com.ghanchor.watch"


def _watch_command(once: bool = True) -> list:
    if config.IS_WINDOWS:
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.exists():
            exe = pythonw
        args = [str(exe), "-m", "ghanchor", "watch", "--quiet"]
    else:
        args = [sys.executable, "-m", "ghanchor", "watch", "--quiet"]
    if once:
        args.append("--once")
    return args


def install(interval_minutes: int = 5) -> Tuple[bool, str]:
    if config.IS_WINDOWS:
        return _install_windows(interval_minutes)
    if config.IS_MACOS:
        return _install_macos(interval_minutes)
    return _install_systemd(interval_minutes)


def uninstall() -> Tuple[bool, str]:
    if config.IS_WINDOWS:
        proc = subprocess.run(
            ["schtasks", "/Delete", "/F", "/TN", TASK_NAME],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        return proc.returncode == 0, (proc.stdout + proc.stderr).strip()
    if config.IS_MACOS:
        plist = _macos_plist_path()
        subprocess.run(["launchctl", "unload", str(plist)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if plist.exists():
            plist.unlink()
        return True, f"已移除 {plist}"
    return _uninstall_systemd()


def status() -> Tuple[bool, str]:
    if config.IS_WINDOWS:
        proc = subprocess.run(
            ["schtasks", "/Query", "/TN", TASK_NAME],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        return proc.returncode == 0, (proc.stdout or proc.stderr).strip()
    if config.IS_MACOS:
        plist = _macos_plist_path()
        return plist.exists(), str(plist)
    unit = _systemd_unit_path()
    enabled = False
    if unit.exists():
        proc = subprocess.run(
            ["systemctl", "--user", "is-enabled", "ghanchor.service"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        enabled = proc.stdout.strip() in ("enabled", "static")
    return enabled, str(unit)


# ---------- Windows ----------
def _install_windows(interval_minutes: int) -> Tuple[bool, str]:
    cmd = _watch_command(once=True)
    tr = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    args = [
        "schtasks", "/Create", "/F", "/RL", "HIGHEST",
        "/SC", "MINUTE", "/MO", str(interval_minutes),
        "/TN", TASK_NAME, "/TR", tr,
    ]
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        return False, (
            "注册计划任务失败（通常需要管理员权限）。"
            f"\n请以管理员身份打开 PowerShell 后重试。\n原始信息：{(proc.stdout + proc.stderr).strip()}"
        )
    return True, f"已注册 Windows 计划任务 {TASK_NAME}，每 {interval_minutes} 分钟执行一次健康检查。"


# ---------- Linux / systemd ----------
def _systemd_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def _systemd_unit_path() -> Path:
    return _systemd_dir() / "ghanchor.service"


def _install_systemd(interval_minutes: int) -> Tuple[bool, str]:
    unit_dir = _systemd_dir()
    unit_dir.mkdir(parents=True, exist_ok=True)
    import shlex

    exe = shlex.join(_watch_command(once=False))
    unit = f"""[Unit]
Description=GHAanchor - keep GitHub reachable without a proxy
After=network-online.target

[Service]
Type=simple
ExecStart={exe} --interval {int(interval_minutes * 60)}
Restart=on-failure
RestartSec=20

[Install]
WantedBy=default.target
"""
    path = _systemd_unit_path()
    path.write_text(unit, encoding="utf-8")
    if not _has_systemctl():
        return False, f"已生成 {path}，但当前环境没有 systemctl。可手动运行：{exe}"
    subprocess.run(["systemctl", "--user", "daemon-reload"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc = subprocess.run(
        ["systemctl", "--user", "enable", "--now", "ghanchor.service"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if proc.returncode != 0:
        return False, f"已写入 {path}，但启用失败：{(proc.stdout + proc.stderr).strip()}"
    return True, f"已启用 systemd 用户服务 ghanchor.service（{path}）"


def _uninstall_systemd() -> Tuple[bool, str]:
    if _has_systemctl():
        subprocess.run(["systemctl", "--user", "disable", "--now", "ghanchor.service"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    path = _systemd_unit_path()
    if path.exists():
        path.unlink()
    if _has_systemctl():
        subprocess.run(["systemctl", "--user", "daemon-reload"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return True, "已移除 systemd 用户服务 ghanchor.service"


def _has_systemctl() -> bool:
    import shutil

    return shutil.which("systemctl") is not None


# ---------- macOS ----------
def _macos_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _install_macos(interval_minutes: int) -> Tuple[bool, str]:
    import plistlib

    path = _macos_plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": _watch_command(once=True),
        "StartInterval": int(interval_minutes * 60),
        "RunAtLoad": True,
        "StandardOutPath": str(config.log_file()),
        "StandardErrorPath": str(config.log_file()),
    }
    with open(path, "wb") as fh:
        plistlib.dump(payload, fh)
    proc = subprocess.run(["launchctl", "load", "-w", str(path)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        return False, f"已写入 {path}，但 launchctl 加载失败：{proc.stderr.strip()}"
    return True, f"已启用 macOS LaunchAgent（每 {interval_minutes} 分钟检查一次）"

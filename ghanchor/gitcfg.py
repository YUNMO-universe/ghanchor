"""Git 本机配置优化：让 Git 的 HTTPS 请求走本地中继（仅作用于本机，不改仓库 origin）。

使用 git 的 per-URL 配置：
    http.https://github.com/.proxy = http://127.0.0.1:17890
    http.https://*.github.com/.proxy = http://127.0.0.1:17890

关闭时逐项移除，不触碰其他 Git 配置。
"""

from __future__ import annotations

import json
import subprocess
from typing import List, Optional

from . import config

HOST_KEYS = (
    "https://github.com/",
    "https://*.github.com/",
    "https://raw.githubusercontent.com/",
    "https://objects.githubusercontent.com/",
)
STATE_KEY = "ghanchor_git_proxy"


def _git(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "config", "--global", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
    )


def git_available() -> bool:
    try:
        proc = subprocess.run(
            ["git", "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10
        )
        return proc.returncode == 0
    except Exception:
        return False


def current_proxy() -> List[str]:
    values = []
    for key in HOST_KEYS:
        proc = _git("--get", f"http.{key}.proxy")
        if proc.returncode == 0 and proc.stdout.strip():
            values.append(f"http.{key}.proxy = {proc.stdout.strip()}")
    return values


def enable(port: int = 17890, host: str = "127.0.0.1") -> List[str]:
    """写入 GitHub 专属代理配置，返回修改的键列表。"""
    proxy = f"http://{host}:{port}"
    changed = []
    for key in HOST_KEYS:
        full = f"http.{key}.proxy"
        proc = _git(full, proxy)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "git config 失败")
        changed.append(full)
    return changed


def disable() -> List[str]:
    removed = []
    for key in HOST_KEYS:
        full = f"http.{key}.proxy"
        proc = _git("--unset-all", full)
        if proc.returncode == 0:
            removed.append(full)
    return removed


def config_snippet(port: int = 17890, host: str = "127.0.0.1") -> str:
    proxy = f"http://{host}:{port}"
    return "\n".join(f"git config --global http.{key}.proxy {proxy}" for key in HOST_KEYS)

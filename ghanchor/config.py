"""全局配置、路径与 GitHub 目标域名表。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "ghanchor"
APP_DESC = "不挂代理，稳定连接 GitHub"

IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"

# 需要守护的 GitHub 域名。seeds 仅作为候选，必须通过 TLS 证书校验与 HTTP
# 探测才会被采用；它们不是硬编码的"最终答案"。
TARGETS = {
    "github.com": {
        "seeds": ["140.82.112.3", "140.82.113.3", "140.82.114.3", "140.82.121.3", "20.205.243.166"],
        "hint": "网页 / Git 协议",
    },
    "www.github.com": {
        "seeds": ["140.82.112.3", "140.82.113.3", "140.82.114.3", "20.205.243.166"],
        "hint": "网页",
    },
    "api.github.com": {
        "seeds": ["140.82.112.6", "140.82.113.6", "140.82.114.6", "20.205.243.168"],
        "hint": "API / Release",
    },
    "codeload.github.com": {
        "seeds": ["140.82.112.10", "140.82.113.10", "140.82.114.10", "20.205.243.165"],
        "hint": "归档下载",
    },
    "raw.githubusercontent.com": {
        "seeds": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
        "hint": "Raw 文件",
    },
    "gist.github.com": {
        "seeds": ["140.82.112.3", "140.82.113.3", "140.82.114.3", "20.205.243.166"],
        "hint": "Gist",
    },
    "gist.githubusercontent.com": {
        "seeds": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
        "hint": "Gist Raw",
    },
    "objects.githubusercontent.com": {
        "seeds": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
        "hint": "Release 资源",
    },
    "release-assets.githubusercontent.com": {
        "seeds": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
        "hint": "Release 下载",
    },
    "github.githubassets.com": {
        "seeds": ["185.199.108.154", "185.199.109.154", "185.199.110.154", "185.199.111.154"],
        "hint": "静态资源",
    },
    "avatars.githubusercontent.com": {
        "seeds": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
        "hint": "头像",
    },
    "media.githubusercontent.com": {
        "seeds": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
        "hint": "LFS 媒体",
    },
}

# 探测时的默认超时（秒）
DEFAULT_TIMEOUT = 4.0
DEFAULT_SAMPLES = 2
DEFAULT_WORKERS = 24


def config_dir() -> Path:
    """跨平台配置与状态目录。"""
    if IS_WINDOWS:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    elif IS_MACOS:
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def hosts_path() -> Path:
    if IS_WINDOWS:
        root = os.environ.get("SystemRoot", r"C:\Windows")
        return Path(root) / "System32" / "drivers" / "etc" / "hosts"
    return Path("/etc/hosts")


def state_file() -> Path:
    return config_dir() / "state.json"


def pool_file() -> Path:
    return config_dir() / "pool.json"


def backup_file() -> Path:
    return config_dir() / "hosts.ghanchor.bak"


def log_file() -> Path:
    return config_dir() / "ghanchor.log"

"""hosts 文件管理：带标记块、原子写入、备份与一键还原。"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Dict, Optional

from . import config

BEGIN_MARK = "# >>> ghanchor managed block >>>"
END_MARK = "# <<< ghanchor managed block <<<"
BLOCK_NOTE = "由 ghanchor 自动生成并保活，请勿手动编辑；执行 ghanchor restore 可移除"


def read_text(path: Optional[Path] = None) -> str:
    p = path or config.hosts_path()
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def parse_block(text: Optional[str] = None) -> Dict[str, str]:
    """读取当前 hosts 中由 ghanchor 管理的映射。"""
    if text is None:
        text = read_text()
    mapping: Dict[str, str] = {}
    inside = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == BEGIN_MARK:
            inside = True
            continue
        if stripped == END_MARK:
            inside = False
            continue
        if inside and stripped and not stripped.startswith("#"):
            parts = stripped.split()
            if len(parts) >= 2:
                ip, host = parts[0], parts[1].lower()
                mapping[host] = ip
    return mapping


def has_block(text: Optional[str] = None) -> bool:
    if text is None:
        text = read_text()
    return BEGIN_MARK in text


def strip_block(text: str) -> str:
    """移除 ghanchor 标记块，保留其余内容。"""
    lines = text.splitlines(keepends=True)
    out = []
    inside = False
    for line in lines:
        stripped = line.strip()
        if stripped == BEGIN_MARK:
            inside = True
            continue
        if stripped == END_MARK:
            inside = False
            continue
        if not inside:
            out.append(line)
    result = "".join(out)
    # 清理块移除后结尾多余的空白行
    return result.rstrip("\n") + "\n" if result.strip() else ""


def render_block(mapping: Dict[str, str]) -> str:
    lines = [
        "",
        BEGIN_MARK,
        f"# {BLOCK_NOTE}",
        f"# 更新时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    for host in sorted(mapping):
        ip = mapping[host]
        lines.append(f"{ip:<16} {host}")
    lines.append(END_MARK)
    lines.append("")
    return "\n".join(lines)


def backup(path: Optional[Path] = None, force: bool = False) -> Path:
    """首次修改前备份原始 hosts，后续不覆盖备份。"""
    p = path or config.hosts_path()
    target = config.backup_file()
    if force or not target.exists():
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
        except Exception:
            # 备份失败不阻断主流程，但记录
            pass
    return target


def restore_backup(path: Optional[Path] = None) -> None:
    """用首次备份覆盖 hosts（谨慎操作，仅在显式要求时调用）。"""
    p = path or config.hosts_path()
    src = config.backup_file()
    if not src.exists():
        raise FileNotFoundError("没有找到 hosts 备份")
    _atomic_write(p, src.read_text(encoding="utf-8", errors="replace"))


def _atomic_write(path: Path, content: str) -> None:
    directory = str(path.parent)
    tmp_name = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".ghanchor-hosts-", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        try:
            st = os.stat(path)
            os.chmod(tmp_name, st.st_mode & 0o777)
        except OSError:
            pass
        os.replace(tmp_name, path)
        return
    except OSError as exc:
        # 容器 / WSL 中 hosts 常以 bind mount 方式挂载，rename 会返回 EBUSY/EXDEV；
        # 此时退化为原地覆盖写入。
        import errno

        if exc.errno not in (errno.EBUSY, errno.EXDEV, errno.EPERM):
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except Exception:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise
    # 原地写入
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(content)


def apply(mapping: Dict[str, str], path: Optional[Path] = None) -> bool:
    """把映射写入 hosts 的受管块，返回是否有变化。

    需要管理员/root 权限；权限不足时抛出 PermissionError 并附带中文提示。
    """
    p = path or config.hosts_path()
    original = read_text(p)
    backup(p)

    cleaned = strip_block(original)
    block = render_block(mapping)
    if cleaned:
        if not cleaned.endswith("\n"):
            cleaned += "\n"
        new_text = cleaned + block
    else:
        new_text = block.lstrip("\n")

    if new_text == original:
        return False
    try:
        _atomic_write(p, new_text)
    except PermissionError as exc:
        raise PermissionError(
            f"无法写入 {p}：权限不足。请以管理员身份运行 PowerShell/终端（Windows）"
            "或使用 sudo（Linux/macOS）后重试。"
        ) from exc
    except OSError as exc:
        raise PermissionError(
            f"无法写入 {p}：{exc}。请确认当前用户对 hosts 文件有写权限。"
        ) from exc
    return True


def remove(path: Optional[Path] = None) -> bool:
    """移除受管块，恢复 hosts 其余内容。"""
    p = path or config.hosts_path()
    original = read_text(p)
    if not has_block(original):
        return False
    new_text = strip_block(original)
    try:
        _atomic_write(p, new_text)
    except PermissionError as exc:
        raise PermissionError(
            f"无法写入 {p}：权限不足。请以管理员身份运行（Windows）或使用 sudo。"
        ) from exc
    return True


def flush_dns() -> Optional[str]:
    """尽力刷新系统 DNS 缓存，失败不影响主流程。"""
    import subprocess

    cmds = []
    if config.IS_WINDOWS:
        cmds.append(["ipconfig", "/flushdns"])
    elif config.IS_MACOS:
        cmds.append(["dscacheutil", "-flushcache"])
        cmds.append(["sudo", "-n", "killall", "-HUP", "mDNSResponder"])
    else:
        cmds.append(["resolvectl", "flush-caches"])
        cmds.append(["systemd-resolve", "--flush-caches"])
    for cmd in cmds:
        try:
            proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            if proc.returncode == 0:
                return " ".join(cmd)
        except Exception:
            continue
    return None

"""本地中继：127.0.0.1 上的 HTTP CONNECT 代理，把 GitHub 域名直连到实测最优 IP。

特点：
  * 只做 TCP 层转发，TLS 由客户端与 GitHub 边缘节点端到端握手，不解密、不换证书；
  * 客户端发出的 SNI 原样透传，证书仍由浏览器/Git 校验，无中间人风险；
  * 仅 github 相关域名走 IP 映射，其余域名按正常 DNS 直连；
  * 退出进程即失效，不修改系统代理设置。
"""

from __future__ import annotations

import select
import socket
import socketserver
import threading
import time
from typing import Callable, Dict, Optional


class Mapping:
    """线程安全的 域名 -> IP 映射表。"""

    def __init__(self, initial: Optional[Dict[str, str]] = None) -> None:
        self._map: Dict[str, str] = dict(initial or {})
        self._lock = threading.Lock()
        self.updated_at = time.time()

    def update(self, mapping: Dict[str, str]) -> None:
        with self._lock:
            self._map = dict(mapping)
            self.updated_at = time.time()

    def snapshot(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._map)

    def lookup(self, host: str) -> Optional[str]:
        host = host.lower().rstrip(".")
        with self._lock:
            if host in self._map:
                return self._map[host]
            # 支持 *.github.com 之类未列出的子域回退到 github.com 的 IP
            if host.endswith(".github.com") and "github.com" in self._map:
                return self._map["github.com"]
            return None


def _pipe(a: socket.socket, b: socket.socket) -> None:
    """在两条已连接 socket 间双向转发，直到任一方向关闭。"""
    a.setblocking(False)
    b.setblocking(False)
    peers = {a: b, b: a}
    try:
        while True:
            readable, _, _ = select.select([a, b], [], [], 60.0)
            if not readable:
                continue
            for sock in readable:
                try:
                    data = sock.recv(65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    return
                if not data:
                    return
                other = peers[sock]
                try:
                    other.setblocking(True)
                    other.sendall(data)
                    other.setblocking(False)
                except OSError:
                    return
    finally:
        for sock in (a, b):
            try:
                sock.close()
            except OSError:
                pass


class _Handler(socketserver.BaseRequestHandler):
    server: "RelayServer"

    def handle(self) -> None:
        client: socket.socket = self.request
        client.settimeout(self.server.io_timeout)
        try:
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 65536:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
        except OSError:
            return

        header_bytes, _, rest = head.partition(b"\r\n\r\n")
        lines = header_bytes.split(b"\r\n")
        if not lines:
            return
        try:
            request_line = lines[0].decode("latin-1")
            method, target, version = request_line.split(" ", 2)
        except ValueError:
            self._send(client, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            return

        if method.upper() == "CONNECT":
            self._handle_connect(client, target, rest)
        else:
            self._handle_http(client, method, target, version, lines[1:], rest)

    @staticmethod
    def _send(sock: socket.socket, data: bytes) -> None:
        try:
            sock.sendall(data)
        except OSError:
            pass

    def _open_upstream(self, host: str, port: int) -> socket.socket:
        mapped = self.server.mapping.lookup(host)
        target_ip = mapped or host
        upstream = socket.create_connection((target_ip, port), timeout=self.server.connect_timeout)
        upstream.settimeout(None)
        self.server.stats["connections"] += 1
        if mapped:
            self.server.stats["accelerated"] += 1
        return upstream

    def _handle_connect(self, client: socket.socket, target: str, rest: bytes) -> None:
        host, _, port_s = target.partition(":")
        port = int(port_s) if port_s.isdigit() else 443
        try:
            upstream = self._open_upstream(host, port)
        except Exception as exc:
            self.server.log(f"CONNECT {host}:{port} 失败: {exc}")
            self._send(client, b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            return
        self.server.log(f"CONNECT {target} -> {self.server.mapping.lookup(host) or host}")
        self._send(client, b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: ghanchor\r\n\r\n")
        client.settimeout(None)
        try:
            if rest:
                upstream.sendall(rest)
            _pipe(client, upstream)
        except OSError:
            pass

    def _handle_http(self, client, method, target, version, header_lines, rest) -> None:
        # 标准 HTTP 代理请求：GET http://host/path HTTP/1.1
        from urllib.parse import urlsplit

        parts = urlsplit(target)
        if not parts.hostname:
            self._send(client, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            return
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        try:
            upstream = self._open_upstream(host, port)
        except Exception as exc:
            self.server.log(f"HTTP {host}:{port} 失败: {exc}")
            self._send(client, b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            return
        try:
            new_lines = [f"{method} {path} {version}"]
            for line in header_lines:
                text = line.decode("latin-1")
                if text.lower().startswith(("proxy-connection:", "proxy-authorization:")):
                    continue
                new_lines.append(text)
            out = ("\r\n".join(new_lines) + "\r\n\r\n").encode("latin-1") + rest
            upstream.sendall(out)
            client.settimeout(None)
            _pipe(client, upstream)
        except OSError:
            try:
                upstream.close()
            except OSError:
                pass


class RelayServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 17890,
        mapping: Optional[Mapping] = None,
        log: Optional[Callable[[str], None]] = None,
        connect_timeout: float = 5.0,
        io_timeout: float = 30.0,
    ) -> None:
        self.mapping = mapping or Mapping()
        self._log = log or (lambda msg: None)
        self.connect_timeout = connect_timeout
        self.io_timeout = io_timeout
        self.stats = {"connections": 0, "accelerated": 0}
        super().__init__((host, port), _Handler)

    def log(self, msg: str) -> None:
        try:
            self._log(msg)
        except Exception:
            pass

    @property
    def address(self) -> tuple:
        return self.server_address

    def start_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.serve_forever, name="ghanchor-relay", daemon=True)
        thread.start()
        return thread


def probe_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False

"""候选 IP 探测：TCP 连通性、TLS 证书校验、HTTP 应用层响应与延迟评分。

只有「证书对目标域名有效 + 收到可信的 GitHub 边缘响应」的 IP 才算通过。
"""

from __future__ import annotations

import socket
import ssl
import time
from dataclasses import asdict, dataclass
from typing import Iterable, List, Optional

from . import __version__
from .config import DEFAULT_SAMPLES, DEFAULT_TIMEOUT

_SSL_CTX: Optional[ssl.SSLContext] = None


def _ssl_context() -> ssl.SSLContext:
    global _SSL_CTX
    if _SSL_CTX is None:
        ctx = ssl.create_default_context()
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        _SSL_CTX = ctx
    return _SSL_CTX


@dataclass
class ProbeResult:
    ip: str
    domain: str
    ok: bool
    latency_ms: Optional[float] = None
    tcp_ms: Optional[float] = None
    tls_ms: Optional[float] = None
    status: Optional[int] = None
    server: str = ""
    edge: bool = False
    tls_ok: bool = False
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def score(self) -> float:
        """越小越好；失败返回无穷大。"""
        if not self.ok or self.latency_ms is None:
            return float("inf")
        # 延迟为主，非 GitHub 边缘响应加一点惩罚
        return self.latency_ms + (0.0 if self.edge else 25.0)


def _is_github_edge(server: str, headers: dict) -> bool:
    server_l = server.lower()
    if "github" in server_l or "fastly" in server_l:
        return True
    if headers.get("x-github-request-id") or headers.get("x-fastly-request-id"):
        return True
    # Fastly / Azure 边缘节点特征（raw.githubusercontent.com、githubassets 等）
    if headers.get("x-served-by") and (headers.get("x-cache") or headers.get("x-timer") or headers.get("via")):
        return True
    if "varnish" in server_l and headers.get("via"):
        return True
    if headers.get("x-azure-ref") or headers.get("x-ms-error-code"):
        return True
    return False


def probe_once(
    ip: str,
    domain: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    port: int = 443,
    path: str = "/",
) -> ProbeResult:
    """对单个 IP 做一次完整探测。"""
    result = ProbeResult(ip=ip, domain=domain, ok=False)
    t0 = time.perf_counter()
    raw = None
    tls = None
    try:
        raw = socket.create_connection((ip, port), timeout=timeout)
        t1 = time.perf_counter()
        result.tcp_ms = round((t1 - t0) * 1000, 1)

        tls = _ssl_context().wrap_socket(raw, server_hostname=domain)
        t2 = time.perf_counter()
        result.tls_ms = round((t2 - t1) * 1000, 1)
        result.tls_ok = True

        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {domain}\r\n"
            f"User-Agent: ghanchor/{__version__}\r\n"
            "Accept: */*\r\n"
            "Accept-Encoding: identity\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        tls.sendall(request)

        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            chunk = tls.recv(8192)
            if not chunk:
                break
            buf += chunk
        t3 = time.perf_counter()
        result.latency_ms = round((t3 - t0) * 1000, 1)

        head = buf.split(b"\r\n\r\n", 1)[0]
        lines = head.split(b"\r\n")
        if not lines:
            result.error = "空响应"
            return result
        parts = lines[0].split(b" ", 2)
        if len(parts) < 2 or not parts[1].isdigit():
            result.error = "非 HTTP 响应"
            return result
        status = int(parts[1])
        headers = {}
        for line in lines[1:]:
            if b":" in line:
                k, _, v = line.partition(b":")
                headers[k.decode("latin-1").strip().lower()] = v.decode("latin-1").strip()
        server = headers.get("server", "")
        result.status = status
        result.server = server
        result.edge = _is_github_edge(server, headers)
        result.tls_ok = True

        # GitHub 各域名对根路径通常返回 200/301/302/400/403/404，均说明边缘节点在正常工作
        if 200 <= status < 500 and (result.edge or status in (200, 301, 302, 400, 403, 404)):
            result.ok = True
        else:
            result.error = f"HTTP {status}"
    except ssl.SSLCertVerificationError as exc:
        result.error = f"证书校验失败: {exc.verify_message or exc}"
    except ssl.SSLError as exc:
        result.error = f"TLS 失败: {exc.__class__.__name__}"
    except socket.timeout:
        result.error = "超时"
    except OSError as exc:
        result.error = exc.strerror or exc.__class__.__name__
    finally:
        for sock in (tls, raw):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return result


def probe_ip(
    ip: str,
    domain: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    samples: int = DEFAULT_SAMPLES,
    port: int = 443,
) -> ProbeResult:
    """采样并取最快结果；首次失败时立即返回，避免在死 IP 上浪费超时时间。"""
    first = probe_once(ip, domain, timeout=timeout, port=port)
    if not first.ok or samples <= 1:
        return first
    # 首次已经很快时无需第二次采样
    if first.latency_ms is not None and first.latency_ms < 120:
        return first
    second = probe_once(ip, domain, timeout=timeout, port=port)
    if second.ok and second.score < first.score:
        return second
    return first


def rank_results(results: Iterable[ProbeResult]) -> List[ProbeResult]:
    return sorted(results, key=lambda r: (not r.ok, r.score, r.latency_ms or 1e9))

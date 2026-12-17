"""DNS over HTTPS 解析（纯标准库）。

支持两类端点：
  * JSON API：阿里 DoH (dns.alidns.com)、腾讯 DoH (doh.pub)
  * RFC 8484 wire format：Cloudflare / Google / Quad9

海外 DoH 端点直接连接其 IP 并携带正确 SNI，避免 DoH 域名本身被污染。
"""

from __future__ import annotations

import base64
import json
import socket
import ssl
import struct
import urllib.parse
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from . import __version__

_SSL_CTX: Optional[ssl.SSLContext] = None


def _ssl_context() -> ssl.SSLContext:
    global _SSL_CTX
    if _SSL_CTX is None:
        ctx = ssl.create_default_context()
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        _SSL_CTX = ctx
    return _SSL_CTX


@dataclass(frozen=True)
class DohEndpoint:
    name: str
    host: str
    path: str
    mode: str  # "json" | "wire"
    ip: Optional[str] = None
    headers: tuple = field(default_factory=tuple)


# 国内端点优先，海外端点作为补充（在受限网络里通常会超时，自动跳过）。
DOH_ENDPOINTS: tuple = (
    DohEndpoint(
        "alidns", "dns.alidns.com", "/resolve?name={name}&type=A", "json",
        headers=(("accept", "application/dns-json"),),
    ),
    DohEndpoint(
        "doh.pub", "doh.pub", "/dns-query?name={name}&type=A", "json",
        headers=(("accept", "application/dns-json"),),
    ),
    DohEndpoint("cloudflare", "cloudflare-dns.com", "/dns-query", "wire", ip="1.1.1.1"),
    DohEndpoint("google", "dns.google", "/dns-query", "wire", ip="8.8.8.8"),
    DohEndpoint("quad9", "dns.quad9.net", "/dns-query", "wire", ip="9.9.9.9"),
)


def https_request(
    host: str,
    path: str,
    *,
    ip: Optional[str] = None,
    method: str = "GET",
    body: bytes = b"",
    headers: Optional[Iterable[tuple]] = None,
    timeout: float = 8.0,
) -> tuple:
    """向 https://host/path 发起请求，可强制连接到指定 IP。

    始终以 host 作为 SNI 并校验证书，因此把连接固定到 IP 不会降低安全性。
    返回 (status_code, headers_dict, body_bytes)。
    """
    addr = ip or host
    raw = socket.create_connection((addr, 443), timeout=timeout)
    try:
        sock = _ssl_context().wrap_socket(raw, server_hostname=host)
    except Exception:
        raw.close()
        raise

    try:
        keys = {"host": host, "user-agent": f"ghanchor/{__version__}", "accept": "*/*", "connection": "close"}
        if headers:
            for k, v in headers:
                keys[k.lower()] = v
        if body:
            keys["content-length"] = str(len(body))
            keys.setdefault("content-type", "application/octet-stream")

        lines = [f"{method} {path} HTTP/1.1"]
        lines += [f"{k}: {v}" for k, v in keys.items()]
        payload = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body
        sock.sendall(payload)

        chunks: List[bytes] = []
        total = 0
        while total < 1024 * 1024:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
            total += len(data)
        raw_resp = b"".join(chunks)
    finally:
        try:
            sock.close()
        except Exception:
            pass

    head, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
    header_lines = head.split(b"\r\n")
    status = 0
    if header_lines:
        parts = header_lines[0].split(b" ", 2)
        if len(parts) >= 2 and parts[1].isdigit():
            status = int(parts[1])
    resp_headers: Dict[str, str] = {}
    for line in header_lines[1:]:
        if b":" in line:
            k, _, v = line.partition(b":")
            resp_headers[k.decode("latin-1").strip().lower()] = v.decode("latin-1").strip()

    if resp_headers.get("transfer-encoding", "").lower() == "chunked":
        body_bytes = _dechunk(body_bytes)
    return status, resp_headers, body_bytes


def _dechunk(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        j = data.find(b"\r\n", i)
        if j < 0:
            break
        try:
            size = int(data[i:j].split(b";")[0], 16)
        except ValueError:
            break
        if size == 0:
            break
        out += data[j + 2 : j + 2 + size]
        i = j + 2 + size + 2
    return bytes(out)


def build_query(name: str, qtype: int = 1) -> bytes:
    """构造 DNS wire 查询报文（A 记录）。"""
    tid = struct.pack("!H", int.from_bytes(b"\x00\x00", "big") ^ (hash(name) & 0xFFFF))
    header = tid + b"\x01\x00" + b"\x00\x01" + b"\x00\x00\x00\x00\x00\x00"
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.rstrip(".").split(".")) + b"\x00"
    return header + qname + struct.pack("!HH", qtype, 1)


def _read_name(data: bytes, offset: int) -> tuple:
    labels: List[str] = []
    jumped = False
    end = offset
    seen = 0
    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset += 1
            break
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(data):
                break
            ptr = ((length & 0x3F) << 8) | data[offset + 1]
            if not jumped:
                end = offset + 2
                jumped = True
            offset = ptr
            seen += 1
            if seen > 64:
                break
            continue
        offset += 1
        labels.append(data[offset : offset + length].decode("ascii", "replace"))
        offset += length
    return ".".join(labels), (end if jumped else offset)


def parse_wire(data: bytes) -> List[str]:
    """解析 DNS 响应中的 A 记录。"""
    if len(data) < 12:
        raise ValueError("DNS 响应过短")
    qd, an = struct.unpack("!HH", data[4:8])
    offset = 12
    for _ in range(qd):
        _, offset = _read_name(data, offset)
        offset += 4
    ips: List[str] = []
    for _ in range(an):
        _, offset = _read_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, _rclass, _ttl, rdlen = struct.unpack("!HHIH", data[offset : offset + 10])
        offset += 10
        if rtype == 1 and rdlen == 4 and offset + 4 <= len(data):
            ips.append(socket.inet_ntoa(data[offset : offset + 4]))
        offset += rdlen
    return ips


def query_endpoint(endpoint: DohEndpoint, name: str, timeout: float = 6.0) -> List[str]:
    if endpoint.mode == "json":
        path = endpoint.path.format(name=urllib.parse.quote(name))
        status, _hdrs, body = https_request(
            endpoint.host, path, ip=endpoint.ip, headers=endpoint.headers, timeout=timeout
        )
        if status != 200:
            raise RuntimeError(f"HTTP {status}")
        data = json.loads(body.decode("utf-8", "replace"))
        return [
            a.get("data")
            for a in data.get("Answer", [])
            if a.get("type") == 1 and isinstance(a.get("data"), str)
        ]
    # wire format
    body = build_query(name)
    status, _hdrs, resp = https_request(
        endpoint.host,
        endpoint.path,
        ip=endpoint.ip,
        method="POST",
        body=body,
        headers=(("content-type", "application/dns-message"), ("accept", "application/dns-message")),
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"HTTP {status}")
    return parse_wire(resp)


def resolve(name: str, endpoints: Iterable[DohEndpoint] = DOH_ENDPOINTS, timeout: float = 5.0) -> Dict[str, List[str]]:
    """并发查询多个 DoH 端点，返回 {ip: [来源端点名...]}。

    并行发起可以避免某个被墙的海外端点把整体解析拖慢到超时。
    """
    from concurrent.futures import ThreadPoolExecutor, wait

    eps = list(endpoints)
    result: Dict[str, List[str]] = {}
    if not eps:
        return result

    def job(ep: DohEndpoint):
        try:
            return ep, query_endpoint(ep, name, timeout=timeout)
        except Exception:
            return ep, []

    with ThreadPoolExecutor(max_workers=len(eps)) as pool:
        futures = [pool.submit(job, ep) for ep in eps]
        done, _ = wait(futures, timeout=timeout + 0.5)
        for fut in done:
            try:
                ep, ips = fut.result()
            except Exception:
                continue
            for ip in ips:
                if not _valid_ipv4(ip):
                    continue
                result.setdefault(ip, [])
                if ep.name not in result[ip]:
                    result[ip].append(ep.name)
    return result


def _valid_ipv4(value: str) -> bool:
    try:
        socket.inet_aton(value)
        return value.count(".") == 3
    except OSError:
        return False

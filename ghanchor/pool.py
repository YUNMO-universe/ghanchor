"""候选池：自进化、持久化与探测调度。

候选来源：
  1. 系统 DoH 解析结果（阿里 / 腾讯 / Cloudflare / Google / Quad9）
  2. 上次验证通过的 IP 缓存
  3. 内置种子 IP（仍须通过 TLS 校验才会被采用）
  4. GitHub 官方 meta 接口公布的网段中抽样的邻居 IP（--evolve）
  5. 用户通过 --source 追加的外部 hosts 列表（可选）
"""

from __future__ import annotations

import json
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from . import config
from .dns import DOH_ENDPOINTS, https_request, resolve
from .probe import ProbeResult, probe_ip, rank_results

GITHUB_META_URL = "https://api.github.com/meta"


@dataclass
class PoolEntry:
    ip: str
    latency_ms: Optional[float] = None
    score: Optional[float] = None
    last_ok: float = 0.0
    last_try: float = 0.0
    fail_streak: int = 0
    source: str = "seed"

    @property
    def alive(self) -> bool:
        return self.last_ok > 0 and self.fail_streak < 3


@dataclass
class PoolData:
    version: int = 1
    updated: float = 0.0
    domains: Dict[str, Dict[str, PoolEntry]] = field(default_factory=dict)
    ranges_cache: Dict[str, object] = field(default_factory=dict)
    range_cache_time: float = 0.0

    def entries(self, domain: str) -> Dict[str, PoolEntry]:
        return self.domains.setdefault(domain, {})


class Pool:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or config.pool_file()
        self._lock = threading.Lock()
        self.data = self._load()

    # ---------- 持久化 ----------
    def _load(self) -> PoolData:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return PoolData()
        data = PoolData()
        data.updated = float(raw.get("updated", 0))
        data.range_cache_time = float(raw.get("range_cache_time", 0))
        data.ranges_cache = raw.get("ranges_cache", {}) or {}
        for domain, entries in (raw.get("domains") or {}).items():
            bucket: Dict[str, PoolEntry] = {}
            for ip, item in (entries or {}).items():
                try:
                    bucket[ip] = PoolEntry(
                        ip=ip,
                        latency_ms=item.get("latency_ms"),
                        score=item.get("score"),
                        last_ok=float(item.get("last_ok", 0)),
                        last_try=float(item.get("last_try", 0)),
                        fail_streak=int(item.get("fail_streak", 0)),
                        source=str(item.get("source", "pool")),
                    )
                except Exception:
                    continue
            data.domains[domain] = bucket
        return data

    def save(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "updated": self.data.updated,
                "range_cache_time": self.data.range_cache_time,
                "ranges_cache": self.data.ranges_cache,
                "domains": {
                    d: {ip: asdict(e) for ip, e in entries.items()}
                    for d, entries in self.data.domains.items()
                },
            }
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    # ---------- 候选收集 ----------
    def record(self, domain: str, result: ProbeResult, source: str = "probe") -> None:
        with self._lock:
            bucket = self.data.domains.setdefault(domain, {})
            entry = bucket.get(result.ip)
            now = time.time()
            if entry is None:
                entry = PoolEntry(ip=result.ip, source=source)
                bucket[result.ip] = entry
            entry.last_try = now
            if result.ok:
                entry.last_ok = now
                entry.fail_streak = 0
                entry.latency_ms = result.latency_ms
                entry.score = round(result.score, 2)
            else:
                entry.fail_streak = min(entry.fail_streak + 1, 99)
            self.data.updated = now

    def alive_ips(self, domain: str, min_score: float = 1e9) -> List[str]:
        bucket = self.data.domains.get(domain, {})
        items = [e for e in bucket.values() if e.alive and (e.score or 1e9) <= min_score]
        items.sort(key=lambda e: (e.score if e.score is not None else 1e9, -e.last_ok))
        return [e.ip for e in items]

    def add_candidate(self, domain: str, ip: str, source: str) -> None:
        bucket = self.data.domains.setdefault(domain, {})
        if ip not in bucket:
            bucket[ip] = PoolEntry(ip=ip, source=source)

    def fetch_meta_ranges(self, timeout: float = 8.0, ttl: float = 86400.0) -> Dict[str, List[str]]:
        """获取 GitHub 官方 meta 中的 IP 段（带 24h 缓存）。"""
        now = time.time()
        if self.data.ranges_cache and now - self.data.range_cache_time < ttl:
            return self.data.ranges_cache  # type: ignore[return-value]
        try:
            status, _h, body = https_request(
                "api.github.com", "/meta", headers=(("accept", "application/vnd.github+json"),), timeout=timeout
            )
            if status != 200:
                return self.data.ranges_cache or {}
            meta = json.loads(body.decode("utf-8"))
            ranges = {
                k: [r for r in meta.get(k, []) if isinstance(r, str)]
                for k in ("git", "api", "web", "hooks", "pages")
                if isinstance(meta.get(k), list)
            }
            self.data.ranges_cache = ranges
            self.data.range_cache_time = now
            self.save()
            return ranges
        except Exception:
            return self.data.ranges_cache or {}

    def evolution_candidates(self, domain: str, ranges: Dict[str, List[str]], limit: int = 24) -> List[str]:
        """从官方网段里抽样邻居 IP，用于发现新的可用边缘节点。

        规则：在网段覆盖的 /24 中取少量常见主机位（.3/.5/.6/.10/.133 等）与随机主机位。
        """
        import ipaddress

        key = "web" if domain in ("github.com", "www.github.com", "gist.github.com") else "git"
        if domain.endswith("githubusercontent.com") or "githubassets" in domain:
            key = "pages"
        cidrs = ranges.get(key) or ranges.get("web") or []
        candidates: List[str] = []
        rng = random.Random(f"{domain}-{int(time.time() // 86400)}")
        for cidr in cidrs:
            try:
                net = ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                continue
            if net.version != 4:
                continue
            subs = list(net.subnets(new_prefix=24)) if net.prefixlen <= 24 else [net]
            rng.shuffle(subs)
            for sub in subs[:8]:
                base = int(sub.network_address)
                offsets = [3, 6, 10, rng.randint(2, 250), rng.randint(2, 250)]
                for off in offsets:
                    ip = str(ipaddress.IPv4Address(base + off))
                    if ip not in candidates:
                        candidates.append(ip)
                    if len(candidates) >= limit:
                        return candidates
        return candidates

    def fetch_external_hosts(self, url: str, timeout: float = 8.0) -> Dict[str, List[str]]:
        """可选：从外部 hosts 列表提取 github 域名候选 IP。"""
        mapping: Dict[str, List[str]] = {}
        try:
            # 使用普通 https 请求（不固定 IP）
            import urllib.request

            req = urllib.request.Request(url, headers={"User-Agent": "ghanchor"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read(512 * 1024).decode("utf-8", "replace")
        except Exception:
            return mapping
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            ip, names = parts[0], parts[1:]
            for name in names:
                domain = name.strip().lower()
                if domain in config.TARGETS:
                    mapping.setdefault(domain, []).append(ip)
        return mapping

    # ---------- 探测 ----------
    def candidates_for(
        self,
        domain: str,
        *,
        use_doh: bool = True,
        evolve: bool = False,
        external: Optional[Dict[str, List[str]]] = None,
        limit: int = 12,
    ) -> Tuple[List[str], Dict[str, str]]:
        """汇总某域名的候选 IP 及来源说明。"""
        cands: List[str] = []
        sources: Dict[str, str] = {}

        def add(ip: str, src: str) -> None:
            if ip and ip not in sources:
                sources[ip] = src
                cands.append(ip)

        # 上次存活（按分数）
        for ip in self.alive_ips(domain):
            add(ip, "pool")

        # 内置种子
        for ip in config.TARGETS.get(domain, {}).get("seeds", []):
            add(ip, "seed")

        # 系统 DNS 结果（可能被污染，但必须通过 TLS 证书校验才会被采用）
        try:
            import socket as _socket

            for info in _socket.getaddrinfo(domain, 443, _socket.AF_INET, _socket.SOCK_STREAM):
                add(info[4][0], "system-dns")
        except OSError:
            pass

        # 父域名已存活的 IP（如 gist.github.com 复用 github.com 的边缘节点）
        if domain.count(".") >= 2:
            parent = domain.split(".", 1)[1]
            for ip in self.alive_ips(parent)[:3]:
                add(ip, f"parent:{parent}")

        # DoH 实时解析
        if use_doh:
            found = resolve(domain, endpoints=DOH_ENDPOINTS)
            for ip, who in sorted(found.items(), key=lambda kv: -len(kv[1])):
                add(ip, "doh:" + ",".join(who))

        if external:
            for ip in external.get(domain, []):
                add(ip, "external")

        if evolve:
            ranges = self.fetch_meta_ranges()
            for ip in self.evolution_candidates(domain, ranges):
                add(ip, "evolve")

        return cands[:limit], sources

    def probe_domain(
        self,
        domain: str,
        candidates: Iterable[str],
        *,
        timeout: float = config.DEFAULT_TIMEOUT,
        samples: int = config.DEFAULT_SAMPLES,
        workers: int = config.DEFAULT_WORKERS,
        sources: Optional[Dict[str, str]] = None,
    ) -> List[ProbeResult]:
        """并发探测候选 IP，结果写回候选池并排序返回。"""
        cand_list = list(dict.fromkeys(candidates))
        results: List[ProbeResult] = []
        if not cand_list:
            return results
        with ThreadPoolExecutor(max_workers=min(workers, len(cand_list))) as pool:
            futs = {
                pool.submit(probe_ip, ip, domain, timeout=timeout, samples=samples): ip
                for ip in cand_list
            }
            for fut in as_completed(futs):
                ip = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:  # pragma: no cover - 防御性
                    res = ProbeResult(ip=ip, domain=domain, ok=False, error=str(exc))
                results.append(res)
                self.record(domain, res, source=(sources or {}).get(ip, "probe"))
        self.save()
        return rank_results(results)

    def probe_many(
        self,
        domains: Iterable[str],
        *,
        timeout: float = config.DEFAULT_TIMEOUT,
        samples: int = config.DEFAULT_SAMPLES,
        workers: int = config.DEFAULT_WORKERS,
        use_doh: bool = True,
        evolve: bool = False,
        external_url: Optional[str] = None,
        limit: int = 12,
        progress=None,
    ) -> Dict[str, List[ProbeResult]]:
        """批量探测多个域名，返回每个域名的排序结果。"""
        domains = list(domains)
        external = self.fetch_external_hosts(external_url) if external_url else None
        # 并行做 DoH 解析（每个域名多端点）
        candidate_map: Dict[str, List[str]] = {}
        source_map: Dict[str, Dict[str, str]] = {}
        with ThreadPoolExecutor(max_workers=min(8, len(domains) or 1)) as pool:
            futs = {}
            for domain in domains:
                futs[
                    pool.submit(
                        self.candidates_for,
                        domain,
                        use_doh=use_doh,
                        evolve=evolve,
                        external=external,
                        limit=limit,
                    )
                ] = domain
            for fut in as_completed(futs):
                domain = futs[fut]
                try:
                    cands, sources = fut.result()
                except Exception:
                    cands, sources = [], {}
                candidate_map[domain] = cands
                source_map[domain] = sources
                if progress:
                    progress(f"候选 {domain}: {len(cands)} 个")

        out: Dict[str, List[ProbeResult]] = {}
        total_jobs = sum(len(v) for v in candidate_map.values()) or 1
        done = 0
        lock = threading.Lock()

        def probe_job(domain: str, ip: str) -> ProbeResult:
            return probe_ip(ip, domain, timeout=timeout, samples=samples)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {}
            for domain in domains:
                for ip in candidate_map.get(domain, []):
                    futs[pool.submit(probe_job, domain, ip)] = (domain, ip)
            for fut in as_completed(futs):
                domain, ip = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:
                    res = ProbeResult(ip=ip, domain=domain, ok=False, error=str(exc))
                self.record(domain, res, source=source_map.get(domain, {}).get(ip, "probe"))
                out.setdefault(domain, []).append(res)
                done += 1
                if progress and (done % 12 == 0 or done == total_jobs):
                    progress(f"探测进度 {done}/{total_jobs}")
        self.save()
        for domain in out:
            out[domain] = rank_results(out[domain])
        return out

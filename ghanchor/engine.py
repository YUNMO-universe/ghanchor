"""核心引擎：选优、落盘、健康检查与自动切换。"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional

from . import config, hosts
from .pool import Pool
from .probe import ProbeResult, probe_once


@dataclass
class OptResult:
    domain: str
    best: Optional[ProbeResult]
    results: List[ProbeResult]
    candidates: int = 0

    @property
    def ok(self) -> bool:
        return bool(self.best and self.best.ok)


def load_state() -> dict:
    try:
        return json.loads(config.state_file().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    try:
        tmp = config.state_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(config.state_file())
    except Exception:
        pass


class Engine:
    def __init__(self, pool: Optional[Pool] = None) -> None:
        self.pool = pool or Pool()
        self.state = load_state()

    # ---------- 选优 ----------
    def optimize(
        self,
        domains: Optional[Iterable[str]] = None,
        *,
        timeout: float = config.DEFAULT_TIMEOUT,
        samples: int = config.DEFAULT_SAMPLES,
        workers: int = config.DEFAULT_WORKERS,
        use_doh: bool = True,
        evolve: bool = False,
        external_url: Optional[str] = None,
        limit: int = 12,
        progress: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, OptResult]:
        domains = list(domains or config.TARGETS.keys())
        raw = self.pool.probe_many(
            domains,
            timeout=timeout,
            samples=samples,
            workers=workers,
            use_doh=use_doh,
            evolve=evolve,
            external_url=external_url,
            limit=limit,
            progress=progress,
        )
        out: Dict[str, OptResult] = {}
        for domain in domains:
            results = raw.get(domain, [])
            ok_results = [r for r in results if r.ok]
            out[domain] = OptResult(
                domain=domain,
                best=ok_results[0] if ok_results else None,
                results=results,
                candidates=len(results),
            )
        return out

    # ---------- 应用 ----------
    def apply_hosts(
        self,
        domains: Optional[Iterable[str]] = None,
        *,
        keep_previous: bool = True,
        **kwargs,
    ) -> tuple:
        """探测并把最优 IP 写入 hosts。返回 (OptResult 字典, 是否写入变化)。"""
        domains = list(domains or config.TARGETS.keys())
        results = self.optimize(domains, **kwargs)
        previous = hosts.parse_block() or {
            k: v for k, v in (self.state.get("mapping") or {}).items()
        }
        mapping: Dict[str, str] = {}
        for domain, opt in results.items():
            if opt.ok and opt.best is not None:
                mapping[domain] = opt.best.ip
            elif keep_previous and domain in previous and previous[domain]:
                mapping[domain] = previous[domain]
        # 未参与本轮探测的既有映射保留
        for domain, ip in previous.items():
            if domain not in results and ip:
                mapping.setdefault(domain, ip)
        changed = hosts.apply(mapping)
        self.state.update(
            {
                "mapping": mapping,
                "applied_at": time.time(),
                "mode": "hosts",
                "last_ok": time.time(),
            }
        )
        save_state(self.state)
        return results, changed

    # ---------- 健康检查 ----------
    def health_check(
        self,
        mapping: Optional[Dict[str, str]] = None,
        *,
        timeout: float = 3.0,
        workers: int = 12,
    ) -> Dict[str, ProbeResult]:
        mapping = dict(mapping if mapping is not None else hosts.parse_block())
        results: Dict[str, ProbeResult] = {}
        if not mapping:
            return results
        with ThreadPoolExecutor(max_workers=min(workers, len(mapping))) as pool:
            futs = {
                pool.submit(probe_once, ip, domain, timeout=timeout, path="/"): domain
                for domain, ip in mapping.items()
            }
            for fut in as_completed(futs):
                domain = futs[fut]
                try:
                    results[domain] = fut.result()
                except Exception as exc:
                    results[domain] = ProbeResult(ip=mapping[domain], domain=domain, ok=False, error=str(exc))
        return results

    # ---------- 守护 ----------
    def watch_once(
        self,
        *,
        timeout: float = 3.0,
        heal_timeout: float = config.DEFAULT_TIMEOUT,
        samples: int = config.DEFAULT_SAMPLES,
        evolve: bool = False,
        quiet: bool = False,
        log: Optional[Callable[[str], None]] = None,
    ) -> dict:
        """执行一次健康检查；发现失效域名时重新选优并更新 hosts。"""
        emit = log or (lambda msg: None)
        mapping = hosts.parse_block() or dict(self.state.get("mapping") or {})
        if not mapping:
            emit("hosts 中还没有 ghanchor 记录，先执行一次完整选优")
            results, changed = self.apply_hosts(evolve=evolve, samples=samples, timeout=heal_timeout)
            ok = sum(1 for r in results.values() if r.ok)
            return {"healed": True, "failed": [], "ok": ok, "total": len(results), "changed": changed}

        checks = self.health_check(mapping, timeout=timeout)
        failed = [d for d, r in checks.items() if not r.ok]
        now = time.time()
        self.state["last_check"] = now
        if not failed:
            self.state["last_ok"] = now
            save_state(self.state)
            if not quiet:
                emit(f"健康检查通过：{len(checks)}/{len(checks)} 个域名可用")
            return {"healed": False, "failed": [], "ok": len(checks), "total": len(checks), "changed": False}

        emit(f"发现 {len(failed)} 个域名不可用：{', '.join(failed)}，开始重新选优…")
        results, changed = self.apply_hosts(
            failed,
            timeout=heal_timeout,
            samples=samples,
            evolve=evolve,
            keep_previous=True,
        )
        healed = sum(1 for d in failed if results[d].ok)
        if healed:
            self.state["heal_count"] = int(self.state.get("heal_count", 0)) + 1
        save_state(self.state)
        emit(f"自动切换完成：{healed}/{len(failed)} 个域名恢复")
        return {
            "healed": healed > 0,
            "failed": failed,
            "ok": len(checks) - len(failed) + healed,
            "total": len(checks),
            "changed": changed,
        }

    def watch_loop(
        self,
        interval: float = 60.0,
        *,
        evolve: bool = False,
        quiet: bool = False,
        stop_event: Optional[threading.Event] = None,
        log: Optional[Callable[[str], None]] = None,
        max_rounds: Optional[int] = None,
    ) -> None:
        stop_event = stop_event or threading.Event()
        emit = log or (lambda msg: None)
        rounds = 0
        while not stop_event.is_set():
            try:
                self.watch_once(evolve=evolve, quiet=quiet, log=emit)
            except Exception as exc:
                emit(f"守护轮次出错：{exc}")
            rounds += 1
            if max_rounds is not None and rounds >= max_rounds:
                break
            stop_event.wait(interval)

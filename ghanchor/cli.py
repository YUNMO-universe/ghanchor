"""命令行入口：ghanchor <command>。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from . import __version__, config, hosts
from .dns import DOH_ENDPOINTS, query_endpoint
from .engine import Engine
from .gitcfg import config_snippet, current_proxy, disable as git_disable, enable as git_enable, git_available
from .pool import Pool
from .probe import probe_once
from .relay import Mapping, RelayServer, probe_port_free
from . import service as svc

_USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _color(code: str, text: str) -> str:
    if not _USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def green(t: str) -> str:
    return _color("32", t)


def red(t: str) -> str:
    return _color("31", t)


def yellow(t: str) -> str:
    return _color("33", t)


def cyan(t: str) -> str:
    return _color("36", t)


def bold(t: str) -> str:
    return _color("1", t)


def _logger(quiet: bool):
    log_path = config.log_file()

    def log(msg: str) -> None:
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass
        if not quiet:
            print(line, flush=True)

    return log


def _print_probe_table(results: Dict[str, list]) -> None:
    for domain, items in results.items():
        ok = [r for r in items if r.ok]
        best = ok[0] if ok else None
        head = f"\n{bold(domain)}"
        if best:
            head += f"  {green('✓ 最优 ' + best.ip)}  {best.latency_ms:.0f} ms"
        else:
            head += f"  {red('✗ 无可用 IP')}"
        print(head)
        shown = ok[:3]
        for r in shown:
            mark = green("✓") if r is not shown[0] else green("★")
            print(f"   {mark} {r.ip:<16} {str(r.latency_ms) + ' ms':<10} HTTP {r.status}  TLS ✓  {r.server or '-'}")
        if not ok:
            for r in items[:3]:
                print(f"   {red('✗')} {r.ip:<16} {r.error}")
        elif len(ok) > 3:
            print(f"   … 另有 {len(ok) - 3} 个可用候选已写入候选池")


def _add_probe_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("domains", nargs="*", help="要处理的域名（默认全部内置 GitHub 域名）")
    p.add_argument("--timeout", type=float, default=config.DEFAULT_TIMEOUT, help="单次探测超时秒数")
    p.add_argument("--samples", type=int, default=config.DEFAULT_SAMPLES, help="每个 IP 采样次数")
    p.add_argument("--workers", type=int, default=config.DEFAULT_WORKERS, help="并发探测线程数")
    p.add_argument("--limit", type=int, default=12, help="每个域名最多探测的候选数")
    p.add_argument("--no-doh", action="store_true", help="禁用 DoH 实时解析，仅用候选池")
    p.add_argument("--evolve", action="store_true", help="从 GitHub 官方网段抽样新 IP 扩展候选池")
    p.add_argument("--source", metavar="URL", help="附加一个外部 hosts 列表 URL 作为候选来源")
    p.add_argument("--json", action="store_true", help="以 JSON 输出结果")


# ------------------------------------------------------------------ commands
def cmd_probe(args) -> int:
    engine = Engine()
    domains = args.domains or list(config.TARGETS.keys())
    unknown = [d for d in domains if d not in config.TARGETS]
    if unknown:
        print(yellow(f"提示：{', '.join(unknown)} 不在内置域名表中，仍会尝试探测。"))
    results = engine.optimize(
        domains,
        timeout=args.timeout,
        samples=args.samples,
        workers=args.workers,
        use_doh=not args.no_doh,
        evolve=args.evolve,
        external_url=args.source,
        limit=args.limit,
        progress=lambda m: print("· " + m) if not args.json else None,
    )
    if args.json:
        payload = {
            d: [r.to_dict() for r in opt.results] for d, opt in results.items()
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_probe_table({d: opt.results for d, opt in results.items()})
        ok_total = sum(1 for opt in results.values() if opt.ok)
        print(f"\n完成：{ok_total}/{len(results)} 个域名找到可用 IP。结果已存入候选池 {config.pool_file()}")
    return 0 if any(opt.ok for opt in results.values()) else 2


def cmd_apply(args) -> int:
    engine = Engine()
    domains = args.domains or list(config.TARGETS.keys())
    if not args.json:
        print(f"正在探测 {len(domains)} 个 GitHub 域名（DoH → 候选 IP → TLS/HTTP 校验）…")
    try:
        results, changed = engine.apply_hosts(
            domains,
            timeout=args.timeout,
            samples=args.samples,
            workers=args.workers,
            use_doh=not args.no_doh,
            evolve=args.evolve,
            external_url=args.source,
            limit=args.limit,
            progress=None if args.json else (lambda m: print("· " + m)),
        )
    except PermissionError as exc:
        print(red(f"写入 hosts 失败：{exc}"))
        return 3
    if args.json:
        print(json.dumps({d: (opt.best.to_dict() if opt.best else None) for d, opt in results.items()},
                         ensure_ascii=False, indent=2))
    else:
        _print_probe_table({d: opt.results for d, opt in results.items()})
        mapping = hosts.parse_block()
        print()
        if mapping:
            print(green(f"✓ 已写入 {config.hosts_path()}（{len(mapping)} 条记录）"))
            for d in sorted(mapping):
                print(f"   {mapping[d]:<16} {d}")
            flushed = hosts.flush_dns()
            if flushed:
                print(f"   已刷新 DNS 缓存（{flushed}）")
            if changed:
                print("   变更已生效；如浏览器仍走旧连接，请重启浏览器。")
            else:
                print("   当前已是最优配置，无需改动。")
        else:
            print(red("✗ 所有候选 IP 均未通过校验，hosts 未改动。可尝试 --evolve 或检查网络。"))
    ok = sum(1 for opt in results.values() if opt.ok)
    return 0 if ok else 2


def cmd_restore(args) -> int:
    try:
        if args.from_backup:
            hosts.restore_backup()
            print(green(f"✓ 已用首次备份还原 {config.hosts_path()}"))
        else:
            changed = hosts.remove()
            if changed:
                print(green(f"✓ 已从 {config.hosts_path()} 移除 ghanchor 记录"))
            else:
                print("hosts 中没有 ghanchor 记录，无需还原。")
        hosts.flush_dns()
    except PermissionError as exc:
        print(red(str(exc)))
        return 3
    except Exception as exc:
        print(red(f"还原失败：{exc}"))
        return 1
    return 0


def cmd_status(args) -> int:
    mapping = hosts.parse_block()
    state = Engine().state
    if args.json:
        print(json.dumps({"mapping": mapping, "state": state, "hosts_path": str(config.hosts_path())},
                         ensure_ascii=False, indent=2))
        return 0
    print(bold("GHAanchor 状态"))
    print(f"  版本          : {__version__}")
    print(f"  hosts 文件    : {config.hosts_path()}")
    print(f"  受管记录      : {len(mapping)} 条" + (f"（上次更新 {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(state.get('applied_at', 0)))}）" if mapping else "（尚未启用）"))
    if mapping:
        checks = Engine().health_check(mapping, timeout=3.0)
        good = sum(1 for r in checks.values() if r.ok)
        print(f"  实时连通性    : {green(str(good)) if good == len(checks) else yellow(str(good))}/{len(checks)}")
        for domain in sorted(mapping):
            r = checks.get(domain)
            mark = green("✓") if r and r.ok else red("✗")
            latency = f"{r.latency_ms:.0f} ms" if r and r.latency_ms else (r.error if r else "-")
            print(f"   {mark} {mapping[domain]:<16} {domain:<32} {latency}")
    print(f"  候选池        : {config.pool_file()}")
    print(f"  后台任务      : {'已注册' if svc.status()[0] else '未注册'}")
    return 0


def cmd_watch(args) -> int:
    if args.once:
        quiet = args.quiet
    else:
        quiet = args.quiet
    engine = Engine()
    log = _logger(quiet)
    if args.once:
        out = engine.watch_once(evolve=args.evolve, quiet=quiet, log=log)
        return 0 if out["ok"] == out["total"] and out["total"] > 0 else 1
    print(bold(f"GHAanchor 守护已启动：每 {args.interval:.0f} 秒检查一次，Ctrl-C 退出"))
    stop = threading.Event()
    try:
        engine.watch_loop(interval=args.interval, evolve=args.evolve, quiet=quiet, stop_event=stop, log=log)
    except KeyboardInterrupt:
        stop.set()
        print("\n已退出守护（hosts 记录保留，可用 ghanchor restore 清除）。")
    return 0


def _relay_usage_lines(port: int) -> List[str]:
    return [
        "在其它终端中让 Git 走本地中继（任选其一）：",
        f"  {cyan('ghanchor git on --port ' + str(port))}   # 仅对 github.com 生效，不改仓库 origin",
        f"  {cyan('git -c http.proxy=http://127.0.0.1:' + str(port) + ' clone https://github.com/owner/repo.git')}",
        "浏览器 / 其它工具：把 HTTPS 代理设为 http://127.0.0.1:%d（无需安装任何证书）" % port,
    ]


def _refresh_mapping(engine: Engine, mapping_holder: Mapping, log, evolve: bool = False) -> None:
    """中继模式下刷新映射：只检查映射内域名，失败则重选优并更新映射。"""
    current = mapping_holder.snapshot()
    if not current:
        return
    checks = engine.health_check(current, timeout=3.0)
    failed = [d for d, r in checks.items() if not r.ok]
    if not failed:
        return
    log(f"中继映射健康检查：{len(failed)} 个域名失效（{', '.join(failed)}），重新选优…")
    results = engine.optimize(failed, evolve=evolve, progress=None)
    updated = dict(current)
    for domain in failed:
        opt = results.get(domain)
        if opt and opt.best:
            updated[domain] = opt.best.ip
    mapping_holder.update(updated)
    engine.state["mapping"] = updated
    engine.state["last_check"] = time.time()
    from .engine import save_state

    save_state(engine.state)
    # 如果系统 hosts 也由 ghanchor 管理，则同步更新
    if hosts.has_block() and not hosts.parse_block() == updated:
        try:
            hosts.apply(updated)
            log("已同步更新 hosts 受管块")
        except PermissionError as exc:
            log(f"同步 hosts 失败（忽略）：{exc}")


def cmd_relay(args) -> int:
    engine = Engine()
    mapping = hosts.parse_block() or dict(engine.state.get("mapping") or {})
    if not mapping:
        print("尚未生成 IP 映射，先执行一次选优…")
        results = engine.optimize(evolve=args.evolve)
        mapping = {d: opt.best.ip for d, opt in results.items() if opt.best}
        engine.state["mapping"] = mapping
        from .engine import save_state

        save_state(engine.state)
    if not mapping:
        print(red("没有可用的 GitHub IP，无法启动中继。请检查网络后重试。"))
        return 2
    if not probe_port_free(args.host, args.port):
        print(red(f"端口 {args.host}:{args.port} 已被占用，请用 --port 换一个。"))
        return 2

    log = _logger(False)
    holder = Mapping(mapping)
    server = RelayServer(host=args.host, port=args.port, mapping=holder, log=log)
    print(bold(f"本地中继已监听 http://{args.host}:{args.port}（仅转发 GitHub 域名到实测最优 IP）"))
    print(f"当前映射 {len(mapping)} 条：" + ", ".join(f"{d}→{mapping[d]}" for d in list(mapping)[:4]) + " …")
    for line in _relay_usage_lines(args.port):
        print("  " + line)
    print(yellow("按 Ctrl-C 停止，退出后不残留任何系统代理设置。"))

    stop = threading.Event()

    def refresher():
        while not stop.wait(max(10.0, args.refresh)):
            try:
                _refresh_mapping(engine, holder, log, evolve=args.evolve)
                log(f"映射刷新完成，当前 {len(holder.snapshot())} 条")
            except Exception as exc:
                log(f"刷新出错：{exc}")

    if args.refresh > 0:
        threading.Thread(target=refresher, daemon=True, name="ghanchor-refresh").start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止中继…")
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
        print(f"已停止。累计转发 {server.stats['connections']} 个连接，其中 {server.stats['accelerated']} 个命中加速映射。")
    return 0


def cmd_git(args) -> int:
    if not git_available():
        print(red("未找到 git 命令，请先安装 Git。"))
        return 2
    if args.action == "on":
        try:
            changed = git_enable(port=args.port, host=args.host)
        except Exception as exc:
            print(red(f"写入 git 配置失败：{exc}"))
            return 1
        print(green(f"✓ 已为 GitHub 域名启用本地中继代理（127.0.0.1:{args.port}）"))
        for item in changed:
            print(f"   {item}")
        print("  只影响本机 Git 配置，不会修改任何仓库的 origin。关闭：ghanchor git off")
    elif args.action == "off":
        removed = git_disable()
        if removed:
            print(green(f"✓ 已移除 {len(removed)} 项 GitHub 专属代理配置，Git 恢复直连。"))
        else:
            print("没有需要移除的 ghanchor Git 代理配置。")
    else:
        current = current_proxy()
        if current:
            print("当前由 ghanchor 设置的 Git 代理配置：")
            for line in current:
                print("   " + line)
        else:
            print("当前没有 ghanchor 设置的 Git 代理配置（Git 直连）。")
        print("\n手动配置方式：")
        for line in config_snippet(args.port, args.host).splitlines():
            print("   " + line)
    return 0


def cmd_up(args) -> int:
    """一键：hosts 选优 + 可选本地中继 + 持续守护。"""
    engine = Engine()
    print(bold("GHAanchor 一键启动"))
    results = {}
    try:
        results, _ = engine.apply_hosts(
            evolve=args.evolve,
            progress=lambda m: print("· " + m),
        )
    except PermissionError as exc:
        print(red(str(exc)))
        if not args.relay:
            return 3
        print(yellow("将以无 hosts 的本地中继模式继续。"))
        try:
            res = engine.optimize(evolve=args.evolve)
            engine.state["mapping"] = {d: o.best.ip for d, o in res.items() if o.best}
            results = res
        except Exception as exc2:
            print(red(f"选优失败：{exc2}"))
            return 2
    mapping = hosts.parse_block() or dict(engine.state.get("mapping") or {})
    ok = sum(1 for r in results.values() if r.ok)
    print(f"选优结果：{ok}/{len(results)} 个域名可用")
    if not mapping:
        print(red("没有可用的 GitHub IP，退出。"))
        return 2

    server = None
    holder = Mapping(mapping)
    if args.relay:
        if not probe_port_free("127.0.0.1", args.port):
            print(red(f"端口 {args.port} 被占用，无法启动中继；可加 --no-relay 仅用 hosts。"))
            return 2
        log = _logger(False)
        server = RelayServer(host="127.0.0.1", port=args.port, mapping=holder, log=log)
        server.start_background()
        if git_available():
            git_enable(port=args.port)
            print(green(f"✓ 本地中继已启动 http://127.0.0.1:{args.port}，并已为 Git 配置 GitHub 专属代理"))
        else:
            print(green(f"✓ 本地中继已启动 http://127.0.0.1:{args.port}（未检测到 Git，跳过 git 配置）"))
    else:
        print("仅 hosts 模式运行（未启动本地中继）。")

    stop = threading.Event()

    def refresher():
        while not stop.wait(max(10.0, args.refresh)):
            try:
                _refresh_mapping(engine, holder, log if args.relay else _logger(args.quiet), args.evolve)
            except Exception as exc:
                (_logger(args.quiet))(f"刷新出错：{exc}")

    if args.relay and args.refresh > 0:
        threading.Thread(target=refresher, daemon=True, name="ghanchor-refresh").start()

    print(bold(f"守护中：每 {args.interval:.0f} 秒做一次健康检查，失效自动切换。Ctrl-C 退出。"))
    try:
        engine.watch_loop(interval=args.interval, evolve=args.evolve, quiet=args.quiet,
                          stop_event=stop, log=_logger(args.quiet))
    except KeyboardInterrupt:
        stop.set()
        if server is not None:
            server.shutdown()
            server.server_close()
        if args.ephemeral:
            try:
                hosts.remove()
            except Exception:
                pass
            git_disable()
            print("\n已退出，并按 --ephemeral 要求还原 hosts 与 Git 配置。")
        else:
            if server is not None:
                git_disable()
            print("\n已退出守护。hosts 记录保留以维持加速；需要清理请执行 ghanchor restore。")
    return 0


def cmd_export_hosts(args) -> int:
    domains = args.domains or list(config.TARGETS.keys())
    mapping: Dict[str, str] = {}
    if args.live:
        engine = Engine()
        results = engine.optimize(
            domains,
            timeout=args.timeout,
            samples=args.samples,
            workers=args.workers,
            use_doh=not args.no_doh,
            evolve=args.evolve,
            limit=max(args.limit, 16),
            progress=lambda m: print("· " + m, file=sys.stderr) if not args.quiet else None,
        )
        for d, opt in results.items():
            if opt.best:
                mapping[d] = opt.best.ip
    else:
        engine = Engine()
        for d in domains:
            alive = engine.pool.alive_ips(d)
            if alive:
                mapping[d] = alive[0]
            else:
                seeds = config.TARGETS.get(d, {}).get("seeds") or []
                if seeds:
                    mapping[d] = seeds[0]

    if not mapping:
        print(red("没有可导出的映射（所有探测失败）。"), file=sys.stderr)
        return 2

    now = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    lines = [
        "# GitHub Hosts — 由 GHAanchor 自动生成",
        f"# 更新时间: {now}",
        "# 用法: 复制下方内容追加到系统 hosts 文件末尾",
        "#   Windows: C:\\Windows\\System32\\drivers\\etc\\hosts",
        "#   macOS/Linux: /etc/hosts",
        "",
    ]
    for host in sorted(mapping):
        lines.append(f"{mapping[host]:<16} {host}")
    content = "\n".join(lines) + "\n"

    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content, encoding="utf-8")
        print(f"已写入 {out}（{len(mapping)} 条记录）", file=sys.stderr)
    else:
        sys.stdout.write(content)
    return 0


def cmd_doctor(args) -> int:
    print(bold(f"GHAanchor 自检（v{__version__}）"))
    print(f"  系统          : {sys.platform} / Python {sys.version.split()[0]}")
    hp = config.hosts_path()
    writable = os.access(hp, os.W_OK) if hp.exists() else os.access(hp.parent, os.W_OK)
    print(f"  hosts 路径    : {hp}（{'可写' if writable else red('不可写，需要管理员/root')}）")
    print(f"  配置目录      : {config.config_dir()}")
    print(f"  Git           : {'已安装' if git_available() else red('未检测到')}")
    proxy_values = current_proxy() if git_available() else []
    print(f"  Git 代理配置  : {proxy_values[:1] if proxy_values else '无（直连）'}")

    print("\nDoH 端点测试：")
    for ep in DOH_ENDPOINTS:
        t0 = time.perf_counter()
        try:
            ips = query_endpoint(ep, "github.com", timeout=5.0)
            ms = (time.perf_counter() - t0) * 1000
            print(f"  {green('✓')} {ep.name:<12} {ms:6.0f} ms  → {', '.join(ips[:3]) or '无 A 记录'}")
        except Exception as exc:
            print(f"  {red('✗')} {ep.name:<12} {type(exc).__name__}: {str(exc)[:50]}")

    print("\n系统 DNS 测试：")
    import socket

    try:
        t0 = time.perf_counter()
        infos = socket.getaddrinfo("github.com", 443, socket.AF_INET, socket.SOCK_STREAM)
        ips = sorted({i[4][0] for i in infos})
        print(f"  {green('✓')} github.com → {', '.join(ips)}（{(time.perf_counter() - t0) * 1000:.0f} ms）")
        for ip in ips[:2]:
            r = probe_once(ip, "github.com", timeout=4.0)
            if r.ok:
                print(f"  {green('✓')} 直接探测 {ip}: {r.latency_ms:.0f} ms, HTTP {r.status}")
            else:
                print(f"  {red('✗')} 直接探测 {ip}: {r.error}")
    except Exception as exc:
        print(f"  {red('✗')} 系统 DNS 解析失败：{exc}")

    port_ok = probe_port_free("127.0.0.1", 17890)
    print(f"\n本地中继端口  : 17890 {'可用' if port_ok else yellow('被占用')}")
    mapping = hosts.parse_block()
    print(f"hosts 受管记录: {len(mapping)} 条" + ("（已启用）" if mapping else "（尚未执行 ghanchor apply）"))
    print("\n建议：")
    if not mapping:
        print("  1. 运行 ghanchor apply（Windows 需管理员终端）写入最优 IP")
    print("  2. 运行 ghanchor watch 做持续保活；或 ghanchor service install 注册后台任务")
    print("  3. 不想改 hosts 时可运行 ghanchor relay，再执行 ghanchor git on")
    return 0


def cmd_gui(args) -> int:
    try:
        from .gui import main as gui_main
    except Exception:
        print("当前版本未包含图形界面，请使用桌面版 GHAanchor，或继续使用命令行子命令。")
        return 2
    return gui_main([])


def cmd_service(args) -> int:
    if args.action == "install":
        ok, msg = svc.install(interval_minutes=args.every)
        print((green("✓ ") if ok else red("✗ ")) + msg)
        return 0 if ok else 1
    if args.action == "uninstall":
        ok, msg = svc.uninstall()
        print((green("✓ ") if ok else red("✗ ")) + msg)
        return 0 if ok else 1
    ok, msg = svc.status()
    print(("后台任务：已注册\n" if ok else "后台任务：未注册\n") + msg)
    return 0


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghanchor",
        description="GHAanchor — 不挂代理，通过 DoH + 真实 IP 探测 + hosts 保活稳定连接 GitHub",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    p = sub.add_parser("doctor", help="环境自检：DoH / DNS / hosts 权限 / Git")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("probe", help="只探测并展示候选 IP 排名，不修改系统")
    _add_probe_args(p)
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("apply", help="探测最优 IP 并写入 hosts")
    _add_probe_args(p)
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("restore", help="移除 hosts 中的 ghanchor 记录")
    p.add_argument("--from-backup", action="store_true", help="用首次备份完整还原 hosts")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("status", help="查看当前 hosts 映射与实时连通性")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("watch", help="守护：定时健康检查，IP 失效自动切换")
    p.add_argument("--interval", type=float, default=60.0, help="检查间隔秒数（默认 60）")
    p.add_argument("--once", action="store_true", help="只执行一轮检查后退出")
    p.add_argument("--evolve", action="store_true", help="失效时从官方网段抽样新 IP")
    p.add_argument("--quiet", action="store_true", help="不输出到终端（仍写日志文件）")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("relay", help="启动 127.0.0.1 本地中继（HTTP CONNECT 代理）")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=17890)
    p.add_argument("--refresh", type=float, default=300.0, help="映射刷新间隔秒数，0 表示不刷新")
    p.add_argument("--evolve", action="store_true")
    p.set_defaults(func=cmd_relay)

    p = sub.add_parser("git", help="开启/关闭 Git 的 GitHub 专属中继代理")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--port", type=int, default=17890)
    p.add_argument("--host", default="127.0.0.1")
    p.set_defaults(func=cmd_git)

    p = sub.add_parser("up", help="一键：选优写 hosts + 本地中继 + 持续守护")
    p.add_argument("--port", type=int, default=17890)
    p.add_argument("--interval", type=float, default=60.0)
    p.add_argument("--refresh", type=float, default=300.0)
    p.add_argument("--evolve", action="store_true")
    p.add_argument("--no-relay", dest="relay", action="store_false", help="不启动本地中继，仅用 hosts")
    p.add_argument("--ephemeral", action="store_true", help="退出时还原 hosts 与 Git 配置")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_up, relay=True)

    p = sub.add_parser("export-hosts", help="导出静态 hosts 列表（可配合每周自动更新）")
    p.add_argument("domains", nargs="*")
    p.add_argument("-o", "--output", help="输出文件路径（默认打印到标准输出）")
    p.add_argument("--live", action="store_true", help="实时探测后导出（推荐，CI 使用）")
    p.add_argument("--no-doh", action="store_true")
    p.add_argument("--evolve", action="store_true")
    p.add_argument("--timeout", type=float, default=config.DEFAULT_TIMEOUT)
    p.add_argument("--samples", type=int, default=config.DEFAULT_SAMPLES)
    p.add_argument("--workers", type=int, default=config.DEFAULT_WORKERS)
    p.add_argument("--limit", type=int, default=12)
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_export_hosts)

    p = sub.add_parser("gui", help="打开桌面图形界面（独立软件模式）")
    p.set_defaults(func=cmd_gui)

    p = sub.add_parser("service", help="注册/移除后台保活任务")
    p.add_argument("action", choices=["install", "uninstall", "status"])
    p.add_argument("--every", type=int, default=5, help="检查间隔分钟数（默认 5）")
    p.set_defaults(func=cmd_service)

    return parser


def _ensure_utf8_stdio() -> None:
    """Windows 管道/重定向输出默认使用本地代码页（如 cp1252），中文会编码失败。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n已取消。")
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

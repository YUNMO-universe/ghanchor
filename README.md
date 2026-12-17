# GHAanchor

> 不挂代理，让 GitHub 稳定连接。

**GHAanchor** 是一个零依赖（纯 Python 标准库）的跨平台工具，并提供 **Windows 桌面独立版（单文件 exe，免安装 Python）**。它把「防污染解析 → 真实 IP 探测 → hosts 保活 → 本地中继」串成一条完整链路：

- 用 **DoH** 绕过本地 DNS 污染，拿到 GitHub 域名的真实候选 IP；
- 对每个候选 IP 做 **TCP + TLS 证书校验 + HTTP 响应** 三重探测，只采用真正可信的 GitHub 边缘节点；
- 把最优 IP 写入系统 **hosts**（带标记块，可一键还原），并定时健康检查，**IP 失效自动切换**；
- 候选池会**自进化**：从 GitHub 官方 `meta` 网段抽样邻居 IP，好用的留下，失效的淘汰；
- 提供可选的 **本地中继**（`127.0.0.1:17890`），只转发 GitHub 域名到实测最优 IP，TLS 端到端透传、**不做中间人解密**；
- 自带 **Git 专属代理配置**、**Windows 计划任务 / systemd / LaunchAgent** 注册，以及 **每周自动更新的静态 hosts 文件**。

---

## 为什么不是「镜像 / 反向代理」

| 方案 | 流量是否经过第三方 | 私有仓库 / push | 需要装证书 | 退出是否残留 |
|---|---|---|---|---|
| 公共镜像站 / ghproxy | 是 | 不建议 | 否 | — |
| 传统代理 / VPN | 取决于服务商 | 可以 | 否 | 可能改系统代理 |
| **GHAanchor（hosts 模式）** | **否，直连 GitHub 边缘节点** | **可以** | **否** | 否，`restore` 即清除 |
| **GHAanchor（中继模式）** | **否，只在本机 127.0.0.1 转发** | **可以** | **否，TLS 端到端** | 否，退出进程即失效 |

GHAanchor 从不代理解密流量，也不把代码发给任何第三方节点。流量终点始终是证书校验通过的 GitHub 官方 IP。

---

## 工作原理

```
                 ┌─────────────────────────────────────────────────────────┐
                 │                     ghanchor 引擎                        │
                 │                                                         │
  本地 DNS 被污染 │  ① DoH 解析（阿里 / 腾讯 / Cloudflare / Google / Quad9） │
       ✗         │         并发查询，任一可用即可                            │
                 │                       ↓                                 │
                 │  ② 候选池（自进化）                                      │
                 │     上次存活 IP + 内置种子 + 系统 DNS + 官方 meta 网段抽样  │
                 │                       ↓                                 │
                 │  ③ 并发探测                                              │
                 │     TCP 连接 → TLS(SNI+证书校验) → HTTP 响应头校验         │
                 │     通过才计分：延迟越低越好，GitHub 边缘响应优先           │
                 │                       ↓                                 │
                 │  ④ 写入 hosts 受管块  /  更新本地中继映射                  │
                 │                       ↓                                 │
                 │  ⑤ 定时健康检查 → 失效域名重新选优 → 自动切换              │
                 └─────────────────────────────────────────────────────────┘
```

### 关键设计

1. **绝不跳过证书校验**  
   探测阶段使用 `ssl.create_default_context()` 并设置 `server_hostname=目标域名`。任何无法通过证书校验的 IP 一律淘汰，因此 DNS 污染、劫持页面、自签证书都无法进入 hosts。把连接固定到某个 IP 时仍然发送正确的 SNI，安全性不受影响。

2. **hosts 受管块**  
   只维护 `# >>> ghanchor managed block >>>` 到 `# <<< ghanchor managed block <<<` 之间的内容，不碰你的其他条目；首次写入前自动备份原文件；`ghanchor restore` 只移除自己的块，`--from-backup` 才做整文件还原。

3. **自进化候选池**  
   每次探测结果持久化在 `~/.config/ghanchor/pool.json`（Windows 为 `%APPDATA%\ghanchor\pool.json`）。存活 IP 按分数排序复用，连续失败 3 次自动淘汰；`--evolve` 会读取 GitHub 官方 `https://api.github.com/meta` 公布的网段，在 /24 内抽样常见主机位，发现新的可用边缘节点。

4. **本地中继不做 MITM**  
   `ghanchor relay` 是一个标准 HTTP CONNECT 代理，只把 TCP 连接的目标从「域名」换成「映射表里的 IP」，之后原样双向转发字节流。客户端发出的 SNI 不变、TLS 握手仍在客户端与 GitHub 之间完成，因此无需安装任何根证书。

5. **可审计、可还原**  
   所有改动集中在两个地方：hosts 的标记块、git 的 4 个 `http.<url>.proxy` 键。前者用 `restore` 清除，后者用 `git off` 清除；`up --ephemeral` 在退出时自动完成这两件事。

---

## 下载 Windows 独立软件（推荐）

前往 [Releases](https://github.com/YUNMO-universe/ghanchor/releases/latest) 下载，无需安装 Python：

| 文件 | 说明 |
|---|---|
| `GHAanchor.exe` | **桌面版**，双击即可运行；单文件便携，启动时自动申请管理员权限 |
| `ghanchor-cli.exe` | 命令行版，适合脚本 / 计划任务 |
| `GHAanchor-windows-x64.zip` | 便携压缩包（含以上两个程序、使用说明与 LICENSE） |

![GHAanchor 桌面界面](assets/screenshot.png)

桌面版内置能力：**一键优选并加速**（DoH 探测 → 写入 hosts）、**体检并修复**（健康检查 + 自动切换）、**还原系统**、**本地中继**开关、**Git 代理**开关、**开机自启**、每 60 秒后台守护，以及实时运行日志。

> 首次运行若出现 Windows SmartScreen 提示（程序未做代码签名），点击「更多信息 → 仍要运行」即可。
> Windows 7 不受支持；支持 Windows 10 / 11（x64）。

## 从源码安装（CLI，Python 3.9+）

要求：**Python 3.9+**（无需安装任何第三方依赖）。

```bash
git clone https://github.com/YUNMO-universe/ghanchor.git
cd ghanchor
python -m pip install .
```

安装后得到 `ghanchor` 命令；也可以不安装，直接在仓库目录用 `python -m ghanchor ...` 运行。运行 `ghanchor gui` 可打开与桌面版相同的图形界面。

### Windows 一键脚本（源码安装）

```powershell
git clone https://github.com/YUNMO-universe/ghanchor.git
cd ghanchor
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

写入 hosts 与注册计划任务需要管理员权限：请右键「以管理员身份运行」PowerShell；或直接使用上面的独立版 exe。

### Linux / macOS

```bash
git clone https://github.com/YUNMO-universe/ghanchor.git
cd ghanchor
bash scripts/install.sh
```

---

## 快速开始

### 第 1 步：自检

```bash
ghanchor doctor
```

会检查 hosts 写权限、DoH 端点可达性、系统 DNS 结果、Git 环境。

### 第 2 步：选优并写入 hosts

```bash
# Windows：在管理员 PowerShell 中执行；Linux/macOS：加 sudo
sudo ghanchor apply
```

输出示例：

```
github.com  ✓ 最优 140.82.112.3  132 ms
   ★ 140.82.112.3    132.1 ms  HTTP 200  TLS ✓  github.com
   ✓ 140.82.114.3    198.4 ms  HTTP 200  TLS ✓  github.com
api.github.com  ✓ 最优 140.82.112.6  145 ms
...
✓ 已写入 /etc/hosts（12 条记录）
```

此时打开浏览器或执行 `git clone https://github.com/...` 已经直连最优节点。

### 第 3 步：开启保活

```bash
# 前台守护（Ctrl-C 退出）
sudo ghanchor watch

# 注册后台任务（Windows 计划任务 / systemd 用户服务 / macOS LaunchAgent）
sudo ghanchor service install --every 5
```

守护逻辑：每 60 秒并发检查 hosts 中所有域名的实际连通性（短超时），一旦发现失效，只对失效域名重新选优并更新 hosts，并记录到日志 `~/.config/ghanchor/ghanchor.log`。

### 不想改 hosts？用本地中继

```bash
sudo ghanchor apply          # 先选优（也可直接 relay，会自动探测一次）
ghanchor relay               # 启动 127.0.0.1:17890
ghanchor git on              # 让 Git 的 GitHub 请求走本地中继
```

之后正常 `git clone / pull / push` 即可。`ghanchor git on` 写入的是：

```
http.https://github.com/.proxy = http://127.0.0.1:17890
http.https://*.github.com/.proxy = http://127.0.0.1:17890
http.https://raw.githubusercontent.com/.proxy = http://127.0.0.1:17890
http.https://objects.githubusercontent.com/.proxy = http://127.0.0.1:17890
```

它**不会修改任何仓库的 origin**。用完后：

```bash
ghanchor git off
```

### 一键组合

```bash
sudo ghanchor up                 # hosts 选优 + 本地中继 + Git 代理 + 持续守护
sudo ghanchor up --ephemeral     # 同上，但 Ctrl-C 退出时自动还原 hosts 与 Git 配置
sudo ghanchor up --no-relay      # 只用 hosts，不启动中继
```

---

## 命令参考

| 命令 | 作用 |
|---|---|
| `ghanchor doctor` | 环境自检：DoH / 系统 DNS / hosts 权限 / Git / 中继端口 |
| `ghanchor probe [域名...]` | 只探测并展示候选 IP 排名，不修改系统；`--json` 供脚本消费 |
| `ghanchor apply [域名...]` | 探测最优 IP 并写入 hosts；`--evolve` 扩展候选池 |
| `ghanchor restore` | 移除 hosts 受管块；`--from-backup` 用首次备份整文件还原 |
| `ghanchor status` | 查看当前映射并实时检查连通性 |
| `ghanchor watch [--once]` | 守护：健康检查 + 自动切换；`--once` 适合计划任务 |
| `ghanchor relay [--port 17890]` | 启动本地 CONNECT 中继，后台自动刷新映射 |
| `ghanchor git on\|off\|status` | 开关 Git 的 GitHub 专属代理配置 |
| `ghanchor up` | 一键：apply + relay + git on + watch |
| `ghanchor export-hosts [-o FILE] [--live]` | 导出静态 hosts 列表（CI 周更用） |
| `ghanchor service install\|uninstall\|status` | 注册/移除后台保活任务 |
| `ghanchor gui` | 打开桌面图形界面（与 Windows 独立版相同） |

通用探测参数：`--timeout 4`、`--samples 2`、`--workers 24`、`--limit 12`、`--no-doh`、`--evolve`、`--source <hosts URL>`。

---

## 每周自动更新的静态 hosts

仓库里的 [`hosts/github.hosts`](hosts/github.hosts) 由 GitHub Actions 每周一自动重测并提交（见 `.github/workflows/update-hosts.yml`）。不想运行任何后台工具时，直接把它复制到系统 hosts 即可：

- Windows：`C:\Windows\System32\drivers\etc\hosts`
- macOS / Linux：`/etc/hosts`

手动触发一次更新：

```bash
ghanchor export-hosts --live --evolve -o hosts/github.hosts
```

> 静态列表是某一时刻的快照，IP 仍可能随后失效；需要长期稳定请使用 `watch` 或 `service install`。

---

## 平台说明

### Windows

- 推荐直接使用发布页的 **`GHAanchor.exe`**：单文件、免安装、内置图形界面，双击后自动申请管理员权限；
- 桌面版关闭窗口后 hosts 记录会保留（维持加速），中继会随程序退出而停止；需要清理时点「还原系统」；
- 源码方式运行时，`apply` / `restore` / `watch` 修改 hosts 需要**管理员权限**；
- `ghanchor service install` 通过 `schtasks` 注册每 5 分钟运行一次的 `watch --once` 任务，任务名 `GHAanchorWatch`，使用 `pythonw.exe` 后台执行不弹窗；
- 如遇「拒绝访问」，请确认终端是「以管理员身份运行」。

### Linux

- `ghanchor service install` 写入 `~/.config/systemd/user/ghanchor.service` 并 `systemctl --user enable --now`；
- 如果系统启用了 systemd-resolved，写 hosts 后建议执行 `resolvectl flush-caches`（工具会自动尝试）。

### macOS

- `ghanchor service install` 写入 `~/Library/LaunchAgents/com.ghanchor.watch.plist`，每 5 分钟运行一次；
- 修改 hosts 需要 `sudo`。

### WSL / 容器

- `/etc/hosts` 常为 bind mount，工具已自动处理无法 rename 的情况（退化为原地写入）；
- WSL 中修改的是 WSL 自己的 hosts，Windows 宿主机需在 Windows 侧再运行一次；或改用 `ghanchor relay`，在 Windows 侧配置代理指向 WSL 的端口（需 WSL 端口转发）。

---

## 安全说明

- **不安装任何证书，不做 TLS 拦截**：hosts 与中继模式都只改变「连到哪个 IP」，证书校验始终由系统/浏览器/Git 完成；
- **不修改系统代理设置**：`relay` 只监听 `127.0.0.1`，`git on` 只写 Git 的 per-URL 配置；
- **不向第三方发送代码或凭据**：没有镜像站、没有云端节点；DoH 只发送域名查询；
- **可审计**：全部代码约 2800 行纯标准库 Python，无第三方运行时依赖；
- **可还原**：`ghanchor restore`、`ghanchor git off`、`ghanchor service uninstall` 覆盖全部改动。

> 提示：hosts 方案依赖 GitHub 官方边缘节点的 IP 可达性。若你所在网络对 GitHub 做了 SNI 阻断或 IP 级封锁，hosts 与本地直连中继都无法绕过——这类情况需要的是真正的隧道代理，而非本项目声称的能力。

---

## 项目结构

```
ghanchor/
├── ghanchor/
│   ├── cli.py        # 命令行入口与各子命令
│   ├── gui.py        # 桌面图形界面（tkinter）
│   ├── config.py     # 路径、目标域名表
│   ├── dns.py        # DoH（JSON + RFC 8484 wire）
│   ├── probe.py      # TCP / TLS / HTTP 探测与评分
│   ├── pool.py       # 自进化候选池与并发调度
│   ├── hosts.py      # hosts 受管块、备份、原子写入
│   ├── relay.py      # 本地 CONNECT 中继
│   ├── gitcfg.py     # Git per-URL 代理配置
│   ├── service.py    # 计划任务 / systemd / LaunchAgent
│   └── engine.py     # 选优、应用、健康检查、守护循环
├── ghanchor_gui.py / ghanchor_cli.py   # PyInstaller 打包入口
├── assets/           # 应用图标与界面截图
├── packaging/        # PyInstaller spec 与 Windows 版本资源
├── tests/test_core.py
├── hosts/github.hosts            # 每周自动更新的静态列表
├── scripts/install.ps1, install.sh
└── .github/workflows/
    ├── update-hosts.yml          # 每周重测并更新静态 hosts
    └── build-windows.yml         # 构建 Windows 独立软件并发布 Release
```

## 开发与测试

```bash
python -m unittest discover -s tests -v
python -m ghanchor doctor
python -m ghanchor probe github.com api.github.com --samples 1
python -m ghanchor gui              # 打开桌面界面（需要图形显示环境）
```

### 自行构建 Windows 独立软件

推送到 `v*` 标签（或手动触发 `Build Windows standalone` 工作流）后，GitHub Actions 会在 `windows-latest` 上：

1. 运行单元测试；
2. 用 `pyinstaller packaging/GHAanchor.spec` 构建 `GHAanchor.exe`（GUI）和 `ghanchor-cli.exe`（CLI）；
3. 校验 `ghanchor-cli.exe --version`、`GHAanchor.exe --smoke`；
4. 打包 `GHAanchor-windows-x64.zip` 并发布到 Release。

本地 Windows 构建：

```powershell
python -m pip install pyinstaller pillow
pyinstaller --noconfirm --clean packaging\GHAanchor.spec
# 产物位于 dist\GHAanchor.exe 与 dist\ghanchor-cli.exe
```

## 许可证

[MIT](LICENSE)

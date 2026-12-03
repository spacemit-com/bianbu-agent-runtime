# Bianbu Agent Runtime 原生 riscv64 构建

[English（主版本）](BUILDING.md) | [简体中文](BUILDING.zh-CN.md)

本文说明如何在 SpacemiT K3（`riscv64`，Bianbu Desktop）上原生构建 `bianbu-agent-runtime`，以及如何构建和安装它的 Debian 包。只支持 riscv64 原生构建，不提供交叉编译流程。

版本号以仓库自身为准：Debian 版本见 [debian/changelog](debian/changelog) 顶部，源码元数据见 [pyproject.toml](pyproject.toml)，依赖锁为 [uv.lock](uv.lock)。本文不复制这些数值，避免与仓库漂移。控制台端口同样不是固定值：DEB 安装后由服务账户 UID 派生（§7），只有源码树的 `config/development.yaml` 固定用 `9899`。

> 请按目标环境核对依赖来源和 Gateway 版本。

## 1. 支持环境与工具

| 项 | 要求 |
| --- | --- |
| 架构/系统 | SpacemiT K3，`riscv64`，Bianbu Desktop |
| Python | `>=3.14,<3.15`（`pyproject.toml`；`.python-version`） |
| 构建后端 | hatchling `>=1.27,<2`（`pyproject.toml`） |
| Python 包管理器 | `uv 0.11.x`；`debian/rules` 通过 `python3 -m uv` 调用，并在构建开始时预检版本 |
| C/C++ | `gcc`、`libfst-dev`（`debian/control`） |
| Debian 工具 | `debhelper-compat (= 13)`、`dpkg-dev`、`python3.14`、`python3-hatchling`、`python3-pip`、`curl`（`debian/control`） |
| 运行依赖 | `systemd`、`polkitd`、`adduser`、`ca-certificates`、`auditd`、`python3.14`，以及 `spacemit-ai-gateway`、`bianbu-agent-memory`、`bianbu-agent-securityd`、`bibit-intent`、`agent-browser`、`searxng`、`llama.cpp-tools-spacemit`、`libfst26`（`debian/control`） |

Runtime 的构建本身不需要 CMake、Node 或 Rust；Python 3.14 是硬要求。

## 2. 获取源码

公开源码见 [spacemit-com/bianbu-agent-runtime](https://github.com/spacemit-com/bianbu-agent-runtime)。请使用与你检出的源码版本对应的构建说明；源码公开不代表可访问内部软件源。

在仓库根目录检查并记录源码版本：

```bash
git status --porcelain   # 应为空
git rev-parse HEAD
```

## 3. 系统依赖

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential git curl ca-certificates \
  python3.14 python3.14-venv python3-pip python3-hatchling \
  libfst-dev debhelper dpkg-dev
```

`uv 0.11.x` 需要单独准备。`debian/rules` 不使用独立的 `uv` 命令，而是把 `UV` 定义为 `python3 -m uv`：构建开始时先执行 `python3 -m uv --version`，输出必须匹配 `uv 0.11.` 的预检；不匹配时规则会改用 `python3 -m pip install 'uv>=0.11,<0.12' ... --break-system-packages` 从仓库写死的内部源补装。该兜底会把 uv 直接装进系统全局 Python，只应视为本仓 CI 的应急路径，**不要**把它当作干净或公开环境的默认做法；推荐先把 uv 0.11.x 装进独立工具 venv，并让该 venv 的 `python3` 在 `PATH` 中优先，使 `python3 -m uv` 命中预检：

```bash
uv_tools=$(mktemp -d)
python3.14 -m venv "$uv_tools"
"$uv_tools/bin/python" -m pip install 'uv==0.11.*'
export PATH="$uv_tools/bin:$PATH"
python3 -m uv --version   # 需匹配 debian/rules 的 `^uv 0\.11\.`
```

源码树构建（§4）直接调用 `uv` 命令，与 DEB 构建里的 `python3 -m uv` 是同一个工具。`debian/requirements-extra.txt` 的 `bashlex` 与 `debian/rules` 下载的 `sqlite_vec` wheel 同样指向内部源（`debian/rules` 内写死，本文不复述完整 URL）；公开构建需要可访问的替代来源（见 §11）。

## 4. 源码树构建

```bash
uv sync --locked
uv build
uv run bianbu-agent --config config/development.yaml --help
```

说明：

- `uv sync --locked` 按 `uv.lock` 安装。`pyproject.toml` 配置了 Spacemit 显式索引与清华 PyPI 默认索引，riscv64 轮子（cffi/cryptography/orjson 等）来自 Spacemit 索引；公开环境需要把这些索引替换为可访问来源，否则 `--locked` 无法完成。
- `config/development.yaml` 的默认监听是 `0.0.0.0:9899`；仅本机使用时请改为 `127.0.0.1`。
- 首次运行前必须有全局模型：`bianbu-agent ... model bootstrap-chat` 会交互式询问 Provider ID、OpenAI 兼容 Base URL、模型名与 API Key，创建并激活第一个全局模型（`models/index.yaml` 的 `current_model`）。模型条目是不可修改的 `models/entries/<provider_id>__<model>.yaml`，自带连接信息与凭据；未固定模型的专家共用这一份选择；固定了 `provider`/`name` 的记录按该固定选择解析。没有选中模型时 Run 会失败并报 `global_model_required`，控制台会引导去添加模型。不要把真实 API key 提交到仓库。

## 5. Debian 包构建

```bash
dpkg-buildpackage -us -uc -b
```

`debian/rules` 的关键步骤：

- 用 `uv venv --clear --relocatable --system-site-packages --python /usr/bin/python3.14` 建 relocatable venv，复用系统 Python 3.14 与系统 site-packages；
- 用 `uv sync --locked --no-dev --no-install-project` 安装锁定依赖；riscv64 追加 `--no-install-package sqlite-vec`，改为装下面校验过的 wheel；
- 安装 `debian/requirements-extra.txt`（`bashlex`）；
- 在 riscv64 上下载 `sqlite_vec` wheel 并 SHA256 校验；
- 以 `uv pip install --no-deps --reinstall --no-build-isolation .` 安装本项目（依赖已在上一步装好，故 `--no-deps`）；
- 清理 venv 的 `__pycache__`、`activate*`、`CACHEDIR.TAG` 等构建残留；
- 在 `override_dh_auto_test` 中跑 `debian/tests/` 下的构建依赖、源码包契约、离线安装、桌面清理、postrm 清理、starter profile、system profile 检查，以及 `bianbu-agent --help`；
- 安装阶段复制 venv 与 wrapper，装 systemd unit、polkit 规则、tmpfiles，把 `resources/` 复制到 `/usr/share/bianbu-agent-runtime`，渲染 starter Agent，并预编译 venv 字节码。

构建需要能访问上述私有源；`dpkg-buildpackage` 本身不需要 root，但 `uv`/pip 的源与 wheel 必须可用。

产物在源码目录上一级，形如 `bianbu-agent-runtime_<DEB 版本>_<arch>.deb`。

## 6. 产物内容

| 路径 | 内容 |
| --- | --- |
| `/usr/lib/bianbu-agent-runtime/venv` | 锁定的 Python venv |
| `/usr/bin/bianbu-agent` | CLI wrapper |
| `/usr/bin/bianbu-agent-runtime` | Runtime 入口 |
| `/usr/bin/bianbu-agent-runtime-token` | 管理凭据辅助 |
| `/usr/share/bianbu-agent-runtime/` | 资源树：`config.yaml`、Agents、MCP、skills、plugins；不预置模型条目或 API 凭据 |
| `/usr/lib/systemd/system/bianbu-agent-runtime.service` | 系统级 Runtime 服务 |
| `/usr/lib/systemd/system/bianbu-agent-runtime-register.service` | 启动前注册/准备 |
| `/usr/lib/systemd/system/bianbu-agent-runtime-keepalive.{service,timer}` | 保活 |
| `/usr/share/polkit-1/rules.d/60-bianbu-agent-runtime.rules` | polkit 规则 |
| `/usr/lib/tmpfiles.d/bianbu-agent-runtime.conf` | 运行时目录 |

## 7. 安装、配置、启动、端口

```bash
package_version=$(dpkg-parsechangelog -S Version)
package_arch=$(dpkg-architecture -qDEB_HOST_ARCH)
sudo apt install "../bianbu-agent-runtime_${package_version}_${package_arch}.deb"
sudo systemctl status bianbu-agent-runtime.service
```

- 服务是**系统级**，`WantedBy=multi-user.target`（`debian/bianbu-agent-runtime.service`），开机启动，与谁登录无关。
- 默认 `User=bianbu-runtime`；安装时 postinst 会解析设备用户并写 `/etc/systemd/system/bianbu-agent-runtime.service.d/10-service-user.conf`（`debian/postinst`）。找不到设备用户时保留 `bianbu-runtime` 回退账号。
- 服务 `Requires=bianbu-securityd.service`、`After=...bianbu-agent-runtime-register.service`。
- 控制台端口由服务账户 UID 派生：UID 1000 以及小于 1000 的 UID 都用 `9899`，其余用 `9899 + ((uid - 1000) % 55637)`（`debian/provision-user.py`；见 [README.md](README.md) 与 [debian/README.Debian](debian/README.Debian)）。打开 `http://<device>:<port>/chat`。
- 配置/数据：服务账户的 `~/.bianbu-agent/config.yaml`；解析顺序为 `BIANBU_AGENT_CONFIG` → `/etc/bianbu-agent-runtime/service-user` 记录账户的 `~/.bianbu-agent/config.yaml` → 调用者自己的 `~/.bianbu-agent/config.yaml`。
- 运行时状态接口：`GET /api/v1/runtime/status`。

## 8. 安装副作用

以下是包安装会做的事，供安装者评估：

- postinst 创建 `bianbu-runtime` 组/用户、`bianbu-agent` 组，`/var/lib/bianbu-agent-runtime` 0750，`/etc/bianbu-agent` 0750，生成 admin token，写 service-user drop-in，并 enable/start 服务（`debian/postinst`）。
- **不随包分发模型与凭据**：`resources/models` 不预置任何模型或 Provider 条目，DEB 里没有 API key；首次使用需由部署方在控制台或 `model bootstrap-chat` 里创建全局模型。模型条目与凭据保存在 Runtime 数据目录的 `models/entries/*.yaml`（`0600`）；`models/index.yaml` 只记录当前模型的标识。源码包校验会显式拒绝打包 `resources/models/custom-bibit` 与 `resources/models/index.yaml`（`debian/tests/validate-source-package.sh`），因此也不存在“无凭据构建开关”。
- postinst 会 enable/start 服务；若只想解包、不启动，请在隔离根或镜像构建中处理，不要在共享板上直接安装。

## 9. Gateway 依赖与版本

- Runtime 依赖外部包 `spacemit-ai-gateway`（`debian/control`），但**不在本仓构建**；按外部包安装，本仓不修改、不重启、不注册模型。
- 只读查询：`AI_GATEWAY_BASE_URL` 默认 `http://127.0.0.1:18790`（`bianbu_agent/api/local_models.py`），读 `/v1/{model_type}/models`；Intent 在 8765，读 `/v1/models`。
- Gateway 的最低版本以发布方文档为准；本文不写死具体版本号。

## 10. 最小业务检查

在已安装、已启动、Gateway 已由外部准备好的机器上：

```bash
# 端口按 §7 的 UID 公式替换
curl -fsS "http://127.0.0.1:<port>/api/v1/runtime/status"
```

预期：HTTP 200，返回 `service_user` 与 `data_dir`；`/chat` 可打开控制台。刚装好的设备还没有全局模型，控制台会提示添加一个；此时发起 Run 会得到 `global_model_required`，不是安装故障。打开控制台的模型列表添加、测试并选用模型；也可由服务用户运行 `bianbu-agent model bootstrap-chat`（不探测服务端，已有当前模型时直接退出）。再发送一条简单的测试消息，验证所选模型能回复。

源码树回归：

```bash
uv run pytest -q
uv build
```

预期：按 `pyproject.toml` 的 pytest 配置执行通过。

## 11. 已知限制与公开缺口

- **Python 3.14 硬要求**：源码与 DEB 都要求 3.14，公开 Bianbu/Debian 镜像不保证提供。
- **私有源**：uv 兜底安装、`sqlite_vec` wheel 与 `bashlex` 依赖内部源（`debian/rules` 写死；`debian/requirements-extra.txt`），本文不复述其完整 URL；公开构建需要替代源，当前未提供。
- **首次需全局模型**：包内不含模型条目或凭据，安装后必须在控制台或 `model bootstrap-chat` 里创建全局模型，否则 Run 报 `global_model_required`（`bianbu_agent/models/catalog.py`）。
- **外部包缺口**：`spacemit-ai-gateway`、`bianbu-agent-memory`、`bianbu-agent-securityd`、`bibit-intent`、`agent-browser`、`searxng`、`llama.cpp-tools-spacemit`、`libfst26` 均由其他包或伙伴提供，公开来源待确认。
- **监听面**：默认 `0.0.0.0:9899`（`config/development.yaml`）；仅本机使用时改回环。
- 本文不描述 Gateway 的构建；Gateway 是外部包，安装来源是包源 wheel，不是本仓现场构建。

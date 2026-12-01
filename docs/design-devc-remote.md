# 设计：devc-remote

> 状态：已实现（v0.1）
> 目标：用 Python 实现一个纯命令行的 Dev Container 封装，面向“受限远程 Docker 主机”场景。

---

## 1. 目标与非目标

### 目标

1. **Python 3.11+ 实现**，以 `devc-remote` 作为唯一命令入口。
2. **纯命令行**：每条命令执行完即退出，不常驻、不启后台进程、不做 TUI。
3. 可打包为 **wheel**，`pip install` 后直接获得 `devc-remote` 命令。
4. 核心子命令：`ls`、`status`、`up`、`down`、`build`。
5. 支持 **shell 自动补全**（bash / zsh / fish / PowerShell）。
6. 独立配置目录：
   - Windows：`%APPDATA%\devc-remote`
   - 类 Unix：`~/.config/devc-remote`（含 macOS）
7. `settings.json` 是主入口，顶层是对象，**context 数组放在 `contexts` 字段中**：
   ```json
   {
     "contexts": [
       { "context": "local" },
       { "context": "remote1" }
     ]
   }
   ```
   顶层其他字段作为所有 context 共享的配置；每个 context 也可以使用独立配置文件或完全独立配置。
8. 支持配置 `features`、`runArgs`、`mounts`、`postStartCommand` 等基线字段，以及 **SSH 端口映射范围**。
9. 首版 **不集成 pi-coding-agent**。
10. 支持配置**容器内用户名**；启动时写入基于用户名的 label，避免同一远程主机上不同用户互相干扰。
11. 支持 **SSH 目标**与 **本地直连**两种执行模式：`mode: "ssh"`（默认，`local` 即 `ssh localhost`）和 `mode: "local"`（直接在本机执行 `docker` / `devcontainer`，不需要本机 sshd）。
12. 同时支持 **rootful Docker** 和 **rootless Docker**；不把“加入 docker 组”作为硬性前提。

### 非目标（首版）

- 不做 TUI、不做交互式仪表盘。
- 不做 Pi / Node 注入。
- 不做本地 ↔ 远程文件同步（代码在远程或 localhost）。
- 不做 Zed 扩展、不做自定义面板。
- 不做 compose 项目的完整基线注入（首版明确拒绝）。
- 不做 Docker API 客户端；全部通过 `ssh` / `docker` / `devcontainer` 命令行完成。
- 不自动提权（不使用 `sudo` 去访问 Docker socket）。

---

## 2. 总体结构

```mermaid
flowchart LR
    subgraph Local["本地（Windows / macOS / Linux）"]
        C[devc-remote CLI]
        CFG[settings.json 配置目录]
        SSHCFG[~/.ssh/devc-remote/config]
        AGENT[OpenSSH Agent]
    end

    subgraph Target["SSH 目标（远程主机或 localhost）"]
        DCLI[devcontainer CLI]
        DK[Docker Engine rootful/rootless]
        WS[(workspace)]
        ST[(~/.devc-remote)]
    end

    subgraph Container["Dev Container"]
        SSHD[sshd :2222]
        TOOLS[项目工具链]
    end

    C --> CFG
    C --> SSHCFG
    C -- "ssh host: docker/devcontainer" --> DCLI
    DCLI --> DK
    DK --> Container
    WS -. bind mount .-> Container
    ST -. generated config / authorized_keys .-> DCLI
    AGENT -. "Zed ForwardAgent" .-> SSHD
```

关键原则：

- **本地只做控制面**：读配置、合并、选端口、写 SSH 配置、调 `ssh`。
- **执行面统一在 SSH 目标上**：`docker`、`devcontainer`、workspace 都在目标机。
- **不常驻**：`up` 同步等待 `devcontainer up` 结束，然后退出。
- **没有强制 SSH 分支**：默认 `mode: "ssh"`；仅当 context 显式设置 `mode: "local"` 时直接在本机执行命令。

---

## 3. 前置条件

### 3.1 本地

- Python 3.11+；
- OpenSSH 客户端（Windows 用系统 OpenSSH，不用 Git Bash 的）；
- 能免交互登录每个 context 的 `ssh.host`：
  ```bash
  ssh -o BatchMode=yes <host> true
  ``` 包括 `{"context": "local"}` 这种情况：默认 `mode: "ssh"`，它使用 `ssh.host=localhost`，因此**本机也需要 sshd 和 key 登录**。若不想启用本机 sshd，请设置 `"mode": "local"` 使用本地直连模式（§21）。
- 本地 Agent 里有可用公钥（`ssh-add -L`）。

### 3.2 SSH 目标

- SSH 可登录；
- `devcontainer` CLI（standalone 安装，自带 Node 运行时）：
  ```bash
  curl -fsSL https://raw.githubusercontent.com/devcontainers/cli/main/scripts/install.sh | sh
  ```
- Docker Engine：
  - rootful：当前用户能访问 Docker socket（通常在 `docker` 组，或通过其他方式授予权限）；
  - rootless：当前用户拥有 rootless socket，**不需要 `docker` 组**。
- 可写目录（默认 `~/.devc-remote`）：仅用于 `authorized_keys` 和临时生成配置。

### 3.3 远程 CLI 路径

`ssh host '命令'` 是非登录 shell，通常不会读取 `.profile` / `.bashrc` 里的 PATH。因此：

- 优先使用绝对路径；
- 解析顺序：
  1. `context.devcontainer.cli` 显式配置；
  2. `command -v devcontainer`；
  3. `~/.devcontainers/bin/devcontainer`；
  4. `~/.devc-remote/bin/devcontainer`。

`devc-remote` 不负责安装远程 CLI；`up` / `build` 会做预检并给出明确的安装提示。

---

## 4. Docker 接入（rootful / rootless）

### 4.1 配置

```json
{
  "docker": {
    "context": null,
    "host": null,
    "buildkit": "auto"
  }
}
```

- `context`：Docker context 名称，例如 rootless 安装脚本创建的 `rootless`。
- `host`：Docker daemon 地址，例如 `unix:///run/user/1000/docker.sock`。
- `context` 与 `host` **互斥**；同时设置时直接报配置错误。
- `buildkit`：`auto` | `never`，透传给 `devcontainer up/build --buildkit`。

### 4.2 环境变量注入

`devc-remote` 在每条远程命令中显式注入 Docker 环境，不依赖 `.bashrc`：

| 配置 | 注入的变量 |
| --- | --- |
| `docker.context` | `DOCKER_CONTEXT=<name>` |
| `docker.host` | `DOCKER_HOST=<url>` |
| 都没配 | 不注入，使用 SSH 用户的 Docker 配置（context 文件 / 默认 socket） |

> Docker CLI 中 `DOCKER_CONTEXT` 会覆盖 `DOCKER_HOST`（官方文档明确说明）。
> 所以永远只设置其中一个，避免行为不确定。

示例：

```bash
# 远程实际执行形态
ssh dev-01 'DOCKER_HOST=unix:///run/user/1000/docker.sock docker version'
ssh dev-01 'DOCKER_CONTEXT=rootless devcontainer up ...'
```

`devcontainer` CLI 内部调用 `docker`，会继承这些环境变量。

### 4.3 Rootful Docker

- 需要当前用户能访问 `/var/run/docker.sock`。
- 典型方式是加入 `docker` 组：
  ```bash
  sudo usermod -aG docker $USER
  # 重新登录
  ```
- `devc-remote` 不做 `sudo` 提权；`docker version` 失败时给出提示。

### 4.4 Rootless Docker

Rootless 模式**不需要 `docker` 组**。要求：

- `newuidmap` / `newgidmap`（`uidmap` 包）；
- `/etc/subuid`、`/etc/subgid` 为当前用户分配至少 65,536 个 subordinate UID/GID；
- 通常还需要 cgroup v2 和 systemd user session；
- 如果希望 rootless Docker 在非登录状态下也运行：
  ```bash
  sudo loginctl enable-linger <user>
  ```

安装脚本通常会：

- 创建 Docker context `rootless`；
- 把它设为当前 context；
- 提示可能需要：
  ```bash
  export DOCKER_HOST=unix:///run/user/1000/docker.sock
  ```

`devc-remote` 的支持方式：

1. **优先显式配置**：
   ```json
   "docker": { "context": "rootless" }
   ```
   或：
   ```json
   "docker": { "host": "unix:///run/user/1000/docker.sock" }
   ```
2. **自动探测兜底**（按顺序）：
   - `ssh host 'docker version'` 直接成功（context 已持久化）；
   - `docker context ls` 中存在 `rootless`；
   - `/run/user/<uid>/docker.sock` 存在；
   - 仍失败则报错并给出 `systemctl --user start docker` / `loginctl enable-linger` / 配置 `docker.context` 的提示。

### 4.5 Rootless 的已知差异

| 主题 | 说明 |
| --- | --- |
| 端口发布 | 由 rootlesskit 处理；绑定 <1024 端口可能受限。默认端口范围 `22000+` 不受影响 |
| 网络模式 | `--network=host` 在 rootless 下能力有限；本设计本来就拒绝 host 网络 |
| Bind mount | 用户家目录下的路径可正常挂载；路径必须在用户可访问范围内 |
| UID 映射 | 容器 root 映射到宿主用户；`updateRemoteUserUID` 在 rootless 下可能有差异，遇到权限问题可在项目配置里设 `"updateRemoteUserUID": false` |
| BuildKit | 取决于 rootless 环境是否有可用的 buildx；失败时用 `docker.buildkit: "never"` 回退经典 builder |
| Socket | 通常在 `/run/user/<uid>/docker.sock`，不是 `/var/run/docker.sock` |
| 权限 | 不需要 `docker` 组；但需要正确的 subuid/subgid 和 linger |

### 4.6 预检

`up` / `build` 在远程执行：

```bash
ssh host '<DOCKER_ENV> docker version'
ssh host '<DOCKER_ENV> docker info --format "{{json .SecurityOptions}}"'
ssh host '<DOCKER_ENV> devcontainer --version'
```

- 如果 `docker version` 报 permission denied：提示 rootful 需要 docker 组，或改用 rootless。
- 如果 socket 不存在：提示 rootless 服务未启动 / linger 未开启。
- `SecurityOptions` 中包含 `rootless` 时，`status --verbose` 可以显示“rootless”。
- `devc-remote` 不会尝试 `sudo`。

---

## 5. 包结构

采用 `src/` 布局，保证 wheel 干净、测试可直接导入。

```text
pyproject.toml
README.md
src/devc_remote/
  __init__.py            # __version__
  __main__.py            # python -m devc_remote
  cli.py                 # click 命令入口
  completion.py          # completion 命令（输出各 shell 激活脚本）
  errors.py              # 异常与退出码
  output.py              # 表格 / JSON / 颜色

  config/
    __init__.py
    paths.py             # OS 配置目录、ssh 目录
    defaults.py          # 内置默认值（代码中）
    models.py            # dataclass：Settings/Context/Project/PortRange
    loader.py            # settings.json / contexts/*.json
    merge.py             # devcontainer 配置合并（JSONC）
    jsonc.py             # JSONC 解析（封装 json5）

  runtime/
    runner.py            # CommandRunner 协议 + SubprocessRunner（可注入假实现）
    ssh.py               # ssh 执行、BatchMode、引号、远程路径解析
    docker.py            # ps / inspect / port / rm / image / info
    devcontainer.py      # up / build / 输出 JSON 解析
    ports.py             # 端口范围选择、已占用端口探测
    identity.py          # label 方案、owner、config hash
    ssh_config.py        # ~/.ssh/devc-remote/config 块生成与替换

  commands/
    ls.py
    status.py
    up.py
    down.py
    build.py

tests/
  test_defaults.py
  test_config_loader.py
  test_merge.py
  test_ports.py
  test_ssh_config.py
  test_identity.py
  test_commands_dry_run.py
```

依赖：

```toml
dependencies = [
  "click>=8.6",
  "json5>=0.9",
]
```

- `click`：命令解析 + bash/zsh/fish/**PowerShell** 补全（8.6+ 原生支持）。
- `json5`：解析 JSONC（`devcontainer.json` 常带注释/尾逗号）。
- 其余全部标准库：`subprocess`、`pathlib`、`dataclasses`、`concurrent.futures`、`hashlib`、`shlex`、`json`、`platform`、`getpass`。

---

## 6. 配置目录与 `settings.json`

### 6.1 目录

```text
<config_dir>/
  settings.json          # 必需：顶层对象 + contexts 数组
  contexts/
    remote2.json         # 可选：某个 context 的独立配置
```

`<config_dir>`：

| 系统 | 路径 |
| --- | --- |
| Windows | `%APPDATA%\devc-remote` |
| 类 Unix | `${XDG_CONFIG_HOME:-$HOME/.config}/devc-remote` |

- 不再有 `defaults.json`。
- 真正的默认值全部在代码里（`config/defaults.py`）。
- `--config-dir` 可覆盖配置目录。

### 6.2 `settings.json` 顶层结构

顶层是对象，`contexts` 是数组：

```json
{
  "version": 1,
  "inherit": true,

  "ssh": {
    "containerPort": 2222,
    "portRange": [22000, 22999],
    "bindAddress": "127.0.0.1",
    "forwardAgent": true
  },

  "docker": {
    "context": null,
    "host": null,
    "buildkit": "auto"
  },

  "containerUser": "auto",
  "remoteStateDir": "~/.devc-remote",

  "features": {},
  "runArgs": [],
  "mounts": [],
  "postStartCommand": [],
  "containerEnv": {},
  "remoteEnv": {},

  "contexts": [
    { "context": "local", "mode": "local" },

    {
      "context": "remote1",
      "ssh": { "host": "dev-01", "user": "alice" },
      "workspaceRoot": "~/code",
      "owner": "alice",
      "containerUser": "vscode",
      "portRange": [22100, 22199],
      "projects": {
        "myproj": "~/code/myproj"
      }
    },

    {
      "context": "remote2",
      "config": "contexts/remote2.json",
      "inherit": false
    }
  ]
}
```

顶层字段就是**所有 context 共享的配置**；`contexts` 中的条目可以覆盖它。

内置默认值（`config/defaults.py`，代码中）：

```python
BUILTIN_DEFAULTS = {
    "mode": "ssh",
    "ssh": {
        "host": "localhost",
        "containerPort": 2222,
        "bindAddress": "127.0.0.1",
        "portRange": [22000, 22999],
        "forwardAgent": True,
    },
    "docker": {
        "context": None,
        "host": None,
        "buildkit": "auto",
    },
    "containerUser": "auto",
    "remoteStateDir": "~/.devc-remote",
    "features": {},
    "runArgs": [],
    "mounts": [],
    "postStartCommand": [],
    "containerEnv": {},
    "remoteEnv": {},
}
```

> `sshd` feature、authorized_keys 挂载、端口注入、postStart 复制公钥都不在 `BUILTIN_DEFAULTS` 里，
> 它们由“基线构建器”在生成配置时无条件加入；这样用户配置只需要关心自己的增量。

### 6.3 顶层字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `version` | int | 配置版本，当前 `1` |
| `inherit` | bool | 所有 context 是否默认继承顶层字段；默认 `true` |
| `mode` | string | 默认执行模式，`"ssh"` 或 `"local"`；通常只写在 context 上 |
| `ssh` | object | 全局 SSH/端口默认值 |
| `docker` | object | 全局 Docker 接入默认值 |
| `containerUser` | string | 默认容器内用户名，`"auto"` 表示交给 CLI |
| `user` | object | 内置 `user` feature 的创建参数：`username` / `uid` / `gid` / `group` / `shell` |
| `ensureUser` | bool | 是否自动注入内置 `user` feature 创建 `remoteUser`；默认 `true` |
| `ensureGit` | bool | 是否自动注入官方 `git` feature；默认 `true` |
| `remoteStateDir` | string | 保存 `authorized_keys`；临时生成配置放 `tmp/`，默认 `~/.devc-remote` |
| `features` | object | 全局追加 features |
| `runArgs` | array | 全局追加 docker run 参数 |
| `mounts` | array | 全局追加 mounts |
| `postStartCommand` | string \| array | 全局追加启动命令 |
| `containerEnv` | object | 容器环境变量 |
| `remoteEnv` | object | lifecycle/exec 环境变量（不影响 SSH 会话） |
| `contexts` | array | **必需**，context 条目列表 |

### 6.4 context 条目

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `context` | string | 必需，唯一；只允许 `[A-Za-z0-9._-]+` |
| `mode` | string | `"ssh"`（默认）或 `"local"`；local 直接在本机执行，不需要本机 sshd |
| `config` | string | 可选；独立配置文件路径，相对 `<config_dir>` 或绝对路径 |
| `inherit` | bool | 默认取顶层 `inherit`（顶层默认 `true`）；`false` 表示不继承顶层字段（内置默认仍生效） |
| `ssh` | object | SSH 连接配置；`host` 默认 `localhost` |
| `docker` | object | 覆盖全局 Docker 接入配置 |
| `workspaceRoot` | string | 代码根目录，默认 `~/code` |
| `owner` | string | 用户隔离标识；默认 SSH 目标上的 `$USER` |
| `containerUser` | string | 容器内用户名；`"auto"` 表示交给 CLI |
| `user` | object | 覆盖 `user` feature 参数；project 字段优先 |
| `ensureUser` | bool | 是否自动创建 `remoteUser`；默认继承顶层，project 级优先 |
| `ensureGit` | bool | 是否自动注入 `git` feature；默认继承顶层，project 级优先 |
| `portRange` | `[int, int]` | 覆盖 `ssh.portRange` |
| `projects` | object | 项目名 → 路径或项目配置 |
| `image` | string | 项目没有 devcontainer.json 时的默认镜像 |
| `features` | object | 覆盖/追加 features |
| `runArgs` | array | 追加 runArgs |
| `mounts` | array | 追加 mounts |
| `postStartCommand` | string \| array | 追加启动命令 |
| `containerEnv` / `remoteEnv` | object | 覆盖全局环境变量 |
| `remoteStateDir` | string | 覆盖全局状态目录 |
| `devcontainer` | object | CLI 路径、workspace 覆盖等 |

> `mode` 默认 `"ssh"`；`{"context": "local"}` 等价于 `{"context": "local", "mode": "ssh", "ssh": {"host": "localhost"}}`。
> 本地直连需要显式写 `"mode": "local"`，不会根据 context 名字自动切换（避免静默改变已有配置）。
> 远程 context 必须使用 `mode: "ssh"`。

### 6.5 独立配置

两种方式：

1. **内联覆盖**：直接在 `contexts` 条目里写字段。
2. **独立文件**：
   ```json
   {
     "context": "remote2",
     "config": "contexts/remote2.json",
     "inherit": false
   }
   ```
   `contexts/remote2.json` 结构与 context 条目相同，但**不能**包含 `context` 字段。
   `inherit` 只写在 `settings.json` 的 context 条目里；独立 `config` 文件里的 `inherit` 会被忽略并给出警告。

`inherit`：

- 顶层 `inherit` 是**所有 context 的默认值**，默认 `true`。
- context 自己的 `inherit` 覆盖顶层值；未写时取顶层值。
- 有效值：`effective_inherit = context.inherit if set else settings.inherit`（两步默认都是 `true`）。
- `true`：先加载内置默认，再叠加 `settings.json` 顶层字段，再叠加 `config` 文件，再叠加内联字段。
- `false`：跳过 `settings.json` 顶层字段；只使用内置默认 + `config` 文件 + 内联字段。

它只控制“是否继承 `settings.json` 顶层字段”，**不继承其他 context**，也**不会关闭内置基线**（sshd、端口发布、authorized_keys、postStart 仍然生效）。

> 这里的“默认配置”指 `settings.json` 顶层字段，不是代码里的内置基线。
> 内置基线始终生效；`inherit` 只决定要不要再叠加顶层共享字段。
>
> 顶层默认是 `true`，所以所有未显式设置的 context 默认也是 `true`。
> 如果顶层显式写成 `false`，未设置的 context 会跟随 `false`；某个 context 可以写 `inherit: true` 单独恢复继承。

示例：

```json
{
  "inherit": true,
  "portRange": [22000, 22999],
  "docker": { "context": "rootless" },
  "containerUser": "vscode",
  "contexts": [
    { "context": "remote1" },
    {
      "context": "remote2",
      "config": "contexts/remote2.json",
      "inherit": false
    }
  ]
}
```

`contexts/remote2.json`：

```json
{
  "ssh": { "host": "dev-02" },
  "portRange": [30000, 30099],
  "docker": { "host": "unix:///run/user/2000/docker.sock" },
  "containerUser": "node"
}
```

- `remote1` 会继承顶层 `rootless`、`vscode`、`22000-22999`。
- `remote2` 不继承这些；它使用自己的 `docker.host`、`node`、`30000-30099`。
- 两者都仍然有内置的 sshd、端口发布、公钥挂载与 postStart。

### 6.6 优先级

```text
内置默认（代码）
  → settings.json 顶层字段（若 effective inherit）
  → context 的 config 文件（若设置）
  → settings.json 中的 context 内联条目
  → context.projects 中的项目条目
  → 项目 .devcontainer/devcontainer.json
  → CLI 参数
```

注意：项目配置不是简单“最后赢”，而是按字段类型合并，见 §8。

加载时校验：

- `settings.json` 必须存在且为对象；`contexts` 必须是数组。
- `context` 名称唯一且非空。
- `ssh.host` 缺省为 `localhost`；如果显式给了 `ssh` 但没有 `host`，仍按 localhost。
- `portRange` 合法（见 §10.3）。
- `remoteStateDir` / `workspaceRoot` 必须是绝对路径或 `~` 开头。
- `docker.context` 与 `docker.host` 互斥。
- 未知字段只警告，不失败（前向兼容）。

---

## 7. Context 与 Project 模型

### 7.1 Context

```python
@dataclass(frozen=True)
class Context:
    name: str
    mode: str                      # "ssh"（默认）或 "local"
    ssh: SshConfig                 # host 默认 localhost；local 模式下忽略 host/user/port
    docker: DockerConfig           # context/host/buildkit
    workspace_root: str
    owner: str
    container_user: str            # "auto" 或具体用户名
    port_range: PortRange | None
    remote_state_dir: str
    devcontainer_cli: str
    projects: dict[str, Project]
    baseline: BaselineConfig       # features/runArgs/mounts/postStart/env/image
```

- `mode: "ssh"` 通过 SSH 执行命令；`mode: "local"` 直接在本机执行。
- `ssh.host` 默认 `localhost`；`mode: "local"` 时 `ssh.host` / `ssh.user` / `ssh.port` 不参与执行。
- `ssh.host` 可以是 `~/.ssh/config` 里的别名，也可以是 `user@host`。

### 7.2 Project

```python
@dataclass(frozen=True)
class Project:
    name: str
    path: str                    # SSH 目标上的工作区路径
    config: str | None           # devcontainer.json 路径；None = 自动发现
    container_user: str | None
    image: str | None
    baseline: BaselineConfig
```

`context.projects[name]` 可以写成：

```json
"myproj": "~/code/myproj"
```

或：

```json
"myproj": {
  "path": "~/code/myproj",
  "containerUser": "vscode",
  "features": { "...": {} }
}
```

### 7.3 项目解析

`devc-remote up <project>` 的解析顺序：

1. `--path` 显式指定 → 用它，项目名默认取 basename。
2. `context.projects[project]` 存在 → 用它。
3. `context.workspaceRoot` 存在 → `workspaceRoot/project`。
4. 如果 `<project>` 省略且 `context.projects` 恰好只有一个 → 使用它。
5. 否则报错。

路径解析：

- `~` 展开为 SSH 目标用户的家目录（通过 `ssh host 'printf %s "$HOME"'`）；
- 相对路径相对 `workspaceRoot`；
- 传给 CLI 前统一解析为绝对 POSIX 路径；引号参数里的 `~` 不会被远程 shell 展开。

### 7.4 Context 选择

- `--context/-c <name>` 显式指定。
- 环境变量 `DEVC_REMOTE_CONTEXT`。
- 否则使用 `settings.json` 中 `contexts` 数组的第一项。
- `ls` 默认遍历**所有** context；`--context` 可收窄。
- `up/down/status/build` 默认使用第一项；建议显式传 `--context`。

---

## 8. 配置合并

### 8.1 输入

- 内置基线；
- `settings.json` 顶层字段（若 effective inherit）；
- context 的 `config` 文件；
- context 内联条目；
- 项目条目；
- 项目 `devcontainer.json`（JSONC，来自 SSH 目标）；
- CLI 参数。

解析伪代码：

```python
def resolve_context(name: str) -> Context:
    settings = load_settings()                 # 顶层对象
    entry = find_by_name(settings["contexts"], name)
    if entry is None:
        raise ConfigError("context not found")

    layers = [BUILTIN_DEFAULTS]
    default_inherit = settings.get("inherit", True)
    effective_inherit = entry.get("inherit", default_inherit)
    if effective_inherit:
        layers.append(shared_settings(settings))  # 去掉 contexts / inherit
    if entry.get("config"):
        layers.append(load_json5(entry["config"]))
    layers.append(entry)
    return merge_context_layers(layers)

def resolve_project(ctx: Context, name: str | None, path: str | None) -> Project:
    if path:
        return Project(name=name or basename(path), path=path, ...)
    if name and name in ctx.projects:
        return ctx.projects[name]
    if name and ctx.workspace_root:
        return Project(name=name, path=join(ctx.workspace_root, name), ...)
    if not name and len(ctx.projects) == 1:
        return only(ctx.projects.values())
    raise ConfigError("project not found")
```

### 8.2 字段规则

| 字段 | 规则 |
| --- | --- |
| `features` | 按 feature id 合并；`user`（如有）、`git`、`sshd` 为基线；`sshd` 选项始终以基线为准 |
| `runArgs` | 追加 + 去重；端口映射最后注入 |
| `mounts` | 追加；按 `target` 去重；`/etc/devc-remote/*` 为保留路径，冲突报错 |
| `postStartCommand` | 基线步骤在前，项目步骤在后；最终生成**单个 shell 字符串**（devcontainer 的数组语义是 argv，不是多条命令） |
| `containerEnv` / `remoteEnv` | context 优先于项目；同名覆盖 |
| `remoteUser` | context 的 `containerUser` 明确指定时优先；否则项目 `containerUser`；否则 `user.username`；否则项目 `remoteUser`；否则 `auto` |
| 用户创建 | `remoteUser` 是具体普通用户名时注入内置 `user` feature（`username=<remoteUser>` + `user.*` 参数）；项目已声明 common-utils / 内置 feature 则不覆盖；`ensureUser: false` 关闭 |
| git | `ensureGit` 为真时注入 `ghcr.io/devcontainers/features/git:1`，默认 `version: os-provided`；项目声明了 git 时项目选项优先 |
| `image` / `build` | 项目配置优先；项目没有时用 context 的 `image` |
| `workspaceFolder` / `workspaceMount` | 项目配置优先 |
| `dockerComposeFile` | 首版**拒绝**，返回配置错误 |
| `networkMode` / `runArgs --network=host` | 拒绝（与端口发布冲突） |
| 其他字段 | 原样保留 |

> 执行模式由 `mode` 决定（SSH 或 local）；内置基线**始终**包含 sshd、端口发布、authorized_keys 挂载与 postStart；`git` 默认注入（`ensureGit` 可关），`user` 在需要创建用户时注入。没有 `ssh.enabled` 开关。

### 8.3 JSONC 与替换

- 用 `json5` 解析项目配置（支持注释、尾逗号）。
- **不解析** `${localEnv:...}` / `${localWorkspaceFolder}` 等替换；交给 `devcontainer` CLI 在 SSH 目标上解析。
- 注意：CLI 在 SSH 目标上运行，`localEnv` 是**目标机环境**，不是本地环境。

### 8.4 生成配置与 hash

- 生成配置写到 SSH 目标的**临时目录**：
  ```text
  <remoteStateDir>/tmp/<owner>/<context>-<project>-<hash>.json
  ```
- `up` 成功后删除；失败保留并打印路径，便于排查。
- `--keep-generated` 可强制保留，便于手动复用或调试。
- `hash = sha256(canonical_json + baseline_version)[:12]`，其中 `canonical_json` 使用 `sort_keys=True, separators=(",", ":")`。
- hash **不包含**每次动态选择的宿主端口，但包含 `ssh.portRange` / `containerPort` / `bindAddress` 等意图配置；否则每次 `up` 都会因端口变化而误判为“配置变了”。
- 计算时把 `runArgs` 中的 `-p ...` 端口映射替换为占位符 `<dynamic-port>`。
- `up` 使用 `--override-config <generated>`。
- 因为 CLI 的 `configFilePath` 仍指向项目原配置，`build.dockerfile` 等相对路径不受影响。
- `build` 没有 `--override-config`，只能用 `--config`；此时 `configFilePath` 变成生成文件路径，必须把相对路径改写为绝对路径（见 §12.5）。
- 内置 `user` feature 需要物化到工作区：`<workspace>/.devcontainer/.devc-remote-features/user`。
  `up` 使用 `./.devc-remote-features/user`；`build` 使用相对生成配置目录的路径（最终仍落在 `.devcontainer` 下）。
  成功后清理，失败或 `--keep-generated` 保留。

### 8.5 无项目配置

项目没有 `devcontainer.json` 时：

- 必须有 `context.image` 或项目条目 `image`；
- 生成的配置 = 基线 + `image` + `remoteUser`；
- `build` 对纯 `image` 项目直接报“无可构建内容”。

### 8.6 远程状态

除了 Docker label，目标机上严格来说只需要两类文件：

1. **`<remoteStateDir>/<owner>/authorized_keys`**
   - 必需；公钥，`0644`；
   - bind mount 到 `/etc/devc-remote`（目录挂载），供 `postStart` 复制到 `~/.ssh/authorized_keys`。
2. **`<remoteStateDir>/tmp/<owner>/*.json`**
   - 临时生成的 devcontainer 配置；
   - 成功后删除，失败保留；`--keep-generated` 可保留。
3. **`<workspace>/.devcontainer/.devc-remote-features/user/`**
   - 内置 `user` feature 的临时物化目录；
   - 成功后删除，失败或 `--keep-generated` 保留；工作区必须可写。

**不需要**持久化：

- 容器 ID / 项目映射：从 `docker ps` + `devc-remote.project` label 得到；
- 端口：从 `devc-remote.ssh-port` label 或 `docker port` 得到；
- 配置 hash：`devc-remote.config-hash` label；
- 容器用户：`devc-remote.container-user` label / `remoteUser`；
- 工作区：`devc-remote.workspace` label；
- 项目注册表：本地 `settings.json`；
- 日志 / 数据库 / 缓存：没有。

> 换句话说，`devc-remote` 没有“状态数据库”。它只保留一个公钥文件（容器启动所需），以及用完即删的生成配置。
>
> **可选：零持久状态方案**。把公钥通过 `remoteEnv` 传入，由 `postStartCommand` 写入 `~/.ssh/authorized_keys`，就完全不需要 `authorized_keys` 文件或挂载；目标机只剩 `tmp/` 里的临时生成配置，`up` 成功后即删除。
> 代价是公钥会出现在容器配置 / `docker inspect` 中（公钥不是秘密）。首版默认采用显式文件方案；如果更看重“目标机零状态”，可以切换到该方案。

---

## 9. 容器身份与 label

### 9.1 Label 方案

每个由 `devc-remote` 启动的容器都带：

```text
devc-remote.version=1
devc-remote.owner=<owner>
devc-remote.context=<context>
devc-remote.project=<project>
devc-remote.workspace=<absolute target path>
devc-remote.container-user=<containerUser>
devc-remote.config-hash=<hash>
devc-remote.ssh-port=<port>
```

- 通过 `devcontainer up --id-label name=value` 传入。
- 必带：`version`、`owner`、`context`、`project`、`workspace`、`config-hash`。
- 可选：`container-user`（`auto` 时写 `auto`）、`ssh-port`（动态端口时省略）。
- **所有查询、删除、状态判断都必须带 `owner`**，不能只按项目名查。
- `context` + `project` 用于同用户多项目；`owner` 用于同主机多用户隔离。

### 9.2 owner 的来源

优先级：

1. `context.owner` 显式配置；
2. `context.ssh.user`（仅 `mode: "ssh"`）；
3. 目标机登录用户（SSH 模式执行 `id -un`；local 模式使用本机 `getpass.getuser()`）；
4. 本地 `getpass.getuser()`（并给出警告）。

> 如果希望“label 直接取容器内用户名”，可以把 `owner` 显式设为 `containerUser`。
> 不推荐作为默认值：同一台主机上很多人都会用 `vscode`，反而无法区分。
> 推荐默认用目标机登录用户，并额外保留 `devc-remote.container-user` label 用于展示。

### 9.3 容器内用户名

- `context.containerUser` / 项目级 `containerUser` / `user.username` / 项目 `remoteUser`：
  - 具体值 → 注入生成配置的 `remoteUser`；
  - `"auto"` → 不写 `remoteUser`，由镜像/CLI 决定。
- **用户无需预先存在于镜像**。当 effective `remoteUser` 是具体普通小写用户名（不是 `root` / `auto`）时，
  `build_intent()` 自动注入包内置的
  `./.devc-remote-features/user` feature，选项来自 `user` 对象：
  `username`、`user_uid`、`user_gid`、`user_group`、`user_shell`。
  该 feature 在镜像构建阶段创建用户（含 home 目录）；用户已存在时直接跳过，
  不修改现有 UID/GID。
- 内置 feature 以本地路径形式交给 devcontainer CLI：CLI 只接受位于
  `<workspace>/.devcontainer/` 下、且以 `./` 或 `../` 开头的路径。
  `up` 使用 `./.devc-remote-features/user`；`build --config` 使用相对生成配置目录的路径。
  feature 文件在 `up` / `build` 前写入工作区，成功后清理；失败或 `--keep-generated` 时保留。
- 项目 devcontainer.json 若已声明 `common-utils` 或内置 `user` feature，以项目配置为准，
  devc-remote 不再自动注入。
- 注入发生在 `build_intent()`（hash 之前），因此属于 intent 并参与 config hash；
  `USER_FEATURE_VERSION` 也参与 hash，内置 install.sh 更新会触发重建。
- `ensureUser`（顶层 / context / project，默认 `true`，project 优先）可关闭注入。
  关闭后用户必须已存在于镜像；不存在时 `up` 退出码 `2`（`REMOTE_USER_NOT_FOUND`），
  并清理半创建容器。
- 显式数字 `uid` / `gid` 且项目未配置 `updateRemoteUserUID` 时，自动设置为 `false`，
  避免 devcontainer CLI 启动时把 UID/GID 改成宿主机用户。
- `git` feature 由 `build_intent()` 注入（`ensureGit`，默认 `true`），使用
  `version: os-provided`；项目显式声明 git 时项目选项优先。
- `up` 前写入 `devc-remote.container-user` label：effective remoteUser（context / project
  `containerUser` / `user.username`，否则项目 devcontainer 的 `remoteUser`），都没有时写 `auto`。
  这样 `ls` / `status` / `up` 复用路径无需用 `docker exec id -un` 猜测用户（容器默认
  以镜像用户运行，猜出来的是 root 而不是 remoteUser）。
- `up` 后以 CLI 输出的 `remoteUser` 为准，写入 SSH 配置的 `User` 与 `status` 展示。
- 如果配置值与实际值不一致，给出 warning。
- `auto` 模式下无法在 `up` 前知道用户名，因此 `devc-remote.container-user` 只写 `auto`；`status` 可通过 `docker exec <cid> id -un` 解析。若依赖 label 做展示或隔离，建议配置具体用户名。

### 9.4 冲突避免

- `devc-remote down` 只删除 `owner + context + project` 匹配的容器。
- `devc-remote ls` 只列出当前 `owner` 的容器。
- 端口选择会检查该主机上**所有** Docker 端口，避免与其他用户冲突。
- SSH Host 别名包含 context + project；不同用户各自维护自己的 `~/.ssh`，天然隔离。

> 如果多个用户共用同一个 SSH 登录账号，`$USER` 相同，`owner` 也会相同。此时必须显式给每个用户配置不同的 `owner`（例如 `alice-vscode`、`bob-node`），否则 label 无法区分。
> 使用 rootless Docker 时，daemon 本身就是 per-user 的，隔离更自然。

---

## 10. SSH 端口映射范围

### 10.1 配置

```json
{
  "ssh": {
    "containerPort": 2222,
    "bindAddress": "127.0.0.1",
    "portRange": [22000, 22999]
  }
}
```

- `containerPort`：容器内 sshd 端口，默认 `2222`。
  > 内置的官方 `sshd` feature 固定监听 `2222`，没有暴露端口选项。使用内置基线时 `containerPort` 必须是 `2222`；改成其他值需要自带 sshd feature/镜像，否则 `up` 直接报配置错误。
- `bindAddress`：目标机绑定地址，默认 `127.0.0.1`。
- `portRange`：目标机宿主端口范围（闭区间），默认 `[22000, 22999]`。
- 也允许 context 顶层 `"portRange": [start, end]`，等价；顶层优先于 `ssh.portRange`。

### 10.2 选端口算法

`up` 在生成配置前，在目标机（SSH 模式经 `ssh`，local 模式直接执行）执行：

1. 查询已占用端口：
   ```bash
   docker ps -a --format '{{.Ports}}'
   ```
   解析 `0.0.0.0:22100->` / `127.0.0.1:22100->`。
2. 把项目配置里的固定 `appPort`、`runArgs` 中的 `-p <hostPort>:...` 也当作已占用。
3. 可选：`ss -lntH` / `netstat -lnt`（存在才用），捕获非 Docker 监听。
4. 如果当前项目旧容器会被删除，排除它的端口。
5. 在 `[start, end]` 中取**最小空闲端口**。
   - 如果项目已经通过 `runArgs`/`appPort` 把 `containerPort`（默认 2222）映射到某个宿主端口，优先复用该端口；不在 `portRange` 内时给 warning。
6. 注入：
   ```json
   "runArgs": ["-p", "127.0.0.1:22100:2222"]
   ```
7. 如果 `up` 因端口冲突失败，换下一个端口重试，最多 3 次。
8. 作为 `--id-label devc-remote.ssh-port=<port>` 在 `up` 时传入（Docker label 创建后不可追加）。

如果 `portRange` 为 `null`：

- 使用 `-p 127.0.0.1::2222`，让 Docker 随机分配；
- `up` 后用 `docker port <cid> 2222/tcp` 读实际端口；
- 因为 `up` 前不知道端口，省略 `devc-remote.ssh-port` label，`ls/status` 用 `docker port` 兜底。

### 10.3 校验

- `1 <= start <= end <= 65535`。
- 范围至少 1 个端口。
- 端口选择失败 → 退出码 `5`（冲突/资源）。
- rootless Docker 下如果范围包含 <1024 的端口，给 warning（可能无法绑定）。

---

## 11. SSH 接入

### 11.1 生成的 SSH 配置

写入：

```text
<ssh_dir>/devc-remote/config
```

并在 `<ssh_dir>/config` 顶部确保有：

```sshconfig
Include devc-remote/config
```

每个项目一个块：

```sshconfig
# >>> devc-remote:remote1/myproj >>>
Host devc-remote-remote1-myproj
    HostName 127.0.0.1
    Port 22100
    User vscode
    ProxyJump dev-01
    ForwardAgent yes
    StrictHostKeyChecking accept-new
    UserKnownHostsFile ~/.ssh/devc-remote/known_hosts
    ServerAliveInterval 30
    ServerAliveCountMax 3
# <<< devc-remote:remote1/myproj <<<
```

规则：

- `mode: "ssh"`（默认）使用 `ProxyJump <ssh.host>`；`mode: "local"` 直接连接 `HostName:Port`，**不写 ProxyJump**，不需要本机 sshd。
- SSH 模式的 `local` context 默认 `ssh.host=localhost`，生成 `ProxyJump localhost`。
- `HostName` 是 `ssh.bindAddress`（SSH 模式在跳板机上解析；local 模式由本机解析）。
- `User` 用 `up` 输出的 `remoteUser`。
- `ForwardAgent` 由 `ssh.forwardAgent` 控制，默认 `true`。
- 不在块里写 `ControlMaster`，连接复用交给 Zed。
- Host 别名：`devc-remote-<context>-<project>`，只保留 `[A-Za-z0-9-]`；超过 60 字符加 hash 后缀。

### 11.2 known_hosts

- 独立文件：`<ssh_dir>/devc-remote/known_hosts`。
- `up` / `down` / 重建前执行：
  ```bash
  ssh-keygen -R "[<bindAddress>]:<port>" -f <known_hosts>
  ```
- `StrictHostKeyChecking accept-new`，首次自动接受，之后严格校验。

### 11.3 授权公钥

- 本地读取顺序：
  1. `ssh-add -L`（推荐，读系统 Agent）；
  2. `~/.ssh/*.pub`。
- 写到 SSH 目标的**每个 owner 一个目录**：
  ```text
  <remoteStateDir>/<owner>/authorized_keys
  ```
  目录 `0755`，文件 `0644`（公钥不是秘密）。
- 内置 mount 是**目录挂载**：
  ```text
  source=<remoteStateDir>/<owner>,target=/etc/devc-remote,type=bind,readonly
  ```
  这样以后加 `gitconfig` 之类文件不用改挂载；也能安全地原子替换 `authorized_keys`。
- 内置 `postStartCommand`：
  ```bash
  mkdir -p ~/.ssh
  cp /etc/devc-remote/authorized_keys ~/.ssh/authorized_keys
  chmod 700 ~/.ssh
  chmod 600 ~/.ssh/authorized_keys
  ```
  这样不需要预先知道 `remoteUser` 的 home 路径，也不需要 root。
  > 生成配置时这四步会被连接成一个 shell 字符串（`;` 分隔），因为 devcontainer 的 lifecycle 数组是 argv，不是多条命令。
- sshd 的 `AllowAgentForwarding` 保持 OpenSSH 默认值 `yes`；SSH 配置里的 `ForwardAgent` 才能生效。
- 写远程文件时用 `ssh host 'cat > <path>'` + stdin，避免 shell 引号问题；临时生成配置 `0600`，authorized_keys `0644`。

### 11.4 Windows 细节

- 优先使用：
  - `C:\Windows\System32\OpenSSH\ssh.exe`
  - `C:\Windows\System32\OpenSSH\ssh-add.exe`
- 配置可覆盖：
  ```json
  "ssh": { "clientPath": "C:\\Windows\\System32\\OpenSSH\\ssh.exe", "addPath": "..." }
  ```
- 写 SSH 配置文件时使用 **LF**，避免 CRLF 影响解析。
- `known_hosts` / `config` 都位于 `%USERPROFILE%\.ssh`。
- 启动 `ssh-agent`：
  ```powershell
  Set-Service ssh-agent -StartupType Automatic
  Start-Service ssh-agent
  ```

### 11.5 Zed 连接

`up` 成功后打印：

```text
zed ssh://devc-remote-remote1-myproj/workspaces/myproj
```

Zed 读取 `~/.ssh/config`，所以也可以：

- Remote Projects 对话框输入 `ssh devc-remote-remote1-myproj`；
- 或在 `ssh_connections` 中使用该 Host 别名。

---

## 12. 命令设计

全局参数：

```text
--context/-c <name>
--config-dir <path>
--json
--verbose/-v
--no-color
--timeout <seconds>       # 默认 30；up/build 不受此限
```

### 12.1 `ls`

```bash
devc-remote ls [--context NAME] [--all] [--contexts] [--json]
```

- 默认：按 **context → 容器** 分组列出所有 context 中当前 `owner` 的项目/容器。
- `--context NAME`：只列出指定 context 中的项目/容器。
- `--all`：包含已停止容器。
- `--contexts`：只列出配置的 context（名称、SSH host、Docker 模式、项目数），不查询容器。
- 已配置但未启动的项目显示为 `absent`。

输出示例：

```text
[local]  ssh=local  docker=rootful
  PROJECT   STATE    SSH                              PORT    CONTAINER   WORKSPACE
  tools     stopped  devc-remote-local-tools          22101   a1b2c3d     /workspaces/tools

[remote1]  ssh=dev-01  docker=rootless
  PROJECT   STATE    SSH                              PORT    CONTAINER   WORKSPACE
  myproj    running  devc-remote-remote1-myproj       22100   4d2f9c1     /workspaces/myproj
  api       absent   -                                -       -           -
```

`--json` 输出按 context 分组的结构：

```json
{
  "ok": true,
  "contexts": [
    {
      "context": "remote1",
      "ssh_host": "dev-01",
      "docker": "rootless",
      "containers": [
        {
          "project": "myproj",
          "state": "running",
          "ssh_host": "devc-remote-remote1-myproj",
          "ssh_port": 22100,
          "container_id": "4d2f9c1...",
          "workspace": "/workspaces/myproj",
          "owner": "alice",
          "container_user": "vscode",
          "config_hash": "ab12cd34ef56"
        }
      ]
    }
  ]
}
```

跨 context 查询使用 `ThreadPoolExecutor` 并行；单个 context 失败不阻塞其他 context，失败项带 `"error"` 字段，并在人类可读输出中显示为：

```text
[remote2]  ssh=dev-02  docker=rootless
  ERROR: ssh: connect to host dev-02: Connection timed out
```

### 12.2 `status`

```bash
devc-remote status [PROJECT] [--context NAME] [--json] [--logs N] [--verbose]
```

- 不传 `PROJECT`：显示该 context 下所有项目/容器概览。
- 传 `PROJECT`：显示详情。
- 字段：
  - context / project / owner
  - state / health
  - container id / image / created / started
  - SSH host / port / user
  - workspace
  - config hash
  - Docker 模式（rootless / rootful）+ socket/context
  - 所有 `devc-remote.*` labels
  - `--logs N`：追加最后 N 行日志。
- `--json` 返回单对象或数组。
- 项目/容器不存在时退出码 `4`；`ls` 仍会把已配置项目显示为 `absent`。

### 12.3 `up`

```bash
devc-remote up [PROJECT] [--context NAME] [--path PATH]
               [--rebuild] [--no-cache] [--dry-run]
               [--no-ssh-config] [--keep-generated] [--json]
```

流程：

1. 解析 context / project / path。
2. 加载并合并配置；校验 `dockerComposeFile`、`network=host` 等不支持项。
3. 预检（`mode: "ssh"` 通过 `ssh host`，`mode: "local"` 直接在本机执行）：
   - `ssh -o BatchMode=yes <host> true`（仅 SSH 模式）；
   - `docker version`（带 `DOCKER_HOST` / `DOCKER_CONTEXT`）；
   - `devcontainer --version`（绝对路径）。
4. 读取项目 `devcontainer.json`。
5. 查询旧容器（`owner + context + project`），读取 `devc-remote.config-hash`。
6. 如果 hash 一致且运行中且不是 `--rebuild`：
   - 复用；刷新 SSH 配置与端口；结束。
7. 如果 hash 一致但容器已停止：调用一次 `devcontainer up`（同 labels），让 CLI 启动并跑 `postStart`，然后刷新 SSH 配置；结束。
8. 如果需要重建：`docker rm -f` 旧容器。
9. 在端口范围中选空闲端口。
10. 生成合并配置，注入 `runArgs`、mounts、postStart。
11. 写目标机：
    - `<remoteStateDir>/tmp/<owner>/<context>-<project>-<hash>.json`
    - `<remoteStateDir>/<owner>/authorized_keys`
12. 通过 SSH 执行：
    ```bash
    <DOCKER_ENV> devcontainer up \
      --workspace-folder <path> \
      --override-config <generated> \
      --id-label devc-remote.owner=<owner> \
      --id-label devc-remote.context=<context> \
      --id-label devc-remote.project=<project> \
      --id-label devc-remote.workspace=<path> \
      --id-label devc-remote.container-user=<containerUser> \
      --id-label devc-remote.config-hash=<hash> \
      --id-label devc-remote.ssh-port=<port>   # 动态端口时省略
      [--buildkit never]
    ```
    `<DOCKER_ENV>` 是 `DOCKER_HOST=...` 或 `DOCKER_CONTEXT=...` 前缀。
13. 解析最后一行 JSON（日志在 stderr，结果 JSON 在 stdout）：
    - `containerId`
    - `remoteUser`
    - `remoteWorkspaceFolder`
14. 成功则删除临时生成配置（除非 `--keep-generated`）；失败保留并打印路径。
15. 用 `docker port` 校验端口与预期一致；不一致时以实际端口更新本地 SSH 配置（label 不可追加，动态端口场景本来就不写 label）。
16. 写 SSH 配置块，清理 known_hosts。
17. 输出摘要 + Zed 连接串；`--json` 返回结构化结果。

> 这些 `--id-label` 同时是容器 label。`devc-remote` 在调用前已经按 `owner + context + project` 删除旧容器，所以 CLI 自己的 label 查找不会命中过期容器；复用路径由 `devc-remote` 直接判断，不依赖 CLI。
>
> 配置 hash 变化会**自动删除并重建**容器；这是非交互命令，不会弹确认。容器内未挂载到宿主机/卷的数据会丢失，建议先用 `--dry-run` 预览。

`--dry-run`：

- 打印解析后的 context/project、合并配置、端口、将要执行的远程命令；
- 允许做只读远程调用（读配置、查已占用端口），但不创建容器、不写远程文件、不改 SSH 配置。

`--rebuild` / `--no-cache`：

- `--rebuild`：删除旧容器并重新 `up`（镜像可能命中缓存）。
- `--no-cache`：把 `--build-no-cache` 传给 `devcontainer up`，强制重建镜像。
- `--keep-generated`：保留临时生成配置（默认成功后删除）。

成功摘要示例：

```text
context   remote1
project   myproj
container 4d2f9c1a2b3c
image     vsc-myproj-...
workspace /workspaces/myproj
docker    rootless (unix:///run/user/1000/docker.sock)
ssh       devc-remote-remote1-myproj  (127.0.0.1:22100 via dev-01, user=vscode)
zed       zed ssh://devc-remote-remote1-myproj/workspaces/myproj
```

`--json`：

```json
{
  "ok": true,
  "context": "remote1",
  "project": "myproj",
  "container_id": "4d2f9c1a2b3c",
  "image": "vsc-myproj-...",
  "workspace": "/workspaces/myproj",
  "ssh_host": "devc-remote-remote1-myproj",
  "ssh_port": 22100,
  "ssh_user": "vscode",
  "zed_url": "ssh://devc-remote-remote1-myproj/workspaces/myproj"
}
```

### 12.4 `down`

```bash
devc-remote down [PROJECT] [--context NAME] [--all]
                 [--stop-only] [--rm-image] [--json]
```

- 默认：停止并删除项目容器，保留镜像；同时清理该项目的 SSH 配置块与 known_hosts 条目。
- `--stop-only`：只 `docker stop`，保留容器，**不删除** SSH 配置。
- `--all`：删除该 context 下当前 `owner` 的所有容器；只作用于 `--context` 选中的 context（未指定时用默认 context）。
- `--rm-image`：如果镜像没有被其他容器使用，则删除。
- 默认删除时同时清理：
  - `~/.ssh/devc-remote/config` 中对应块；
  - `known_hosts` 中 `[host]:port` 条目。
- 只按 `owner + context + project` 过滤，绝不误删其他用户容器。
- 容器不存在时视为成功（幂等），输出 `not found`；需要严格报错时用 `status`。

### 12.5 `build`

```bash
devc-remote build [PROJECT] [--context NAME] [--path PATH]
                  [--no-cache] [--image-name NAME]
                  [--keep-generated] [--json]
```

- 只构建镜像，不创建容器。
- 全部通过 SSH 在目标机执行（`mode: "local"` 时直接在本机执行）。
- 由于 `devcontainer build` **没有** `--override-config`：
  1. 生成合并配置；
  2. 把以下相对路径改写为**绝对路径**：
     - `build.dockerfile`
     - `build.context`
     - `dockerFile`（旧字段）
     - `dockerComposeFile`（首版反正拒绝）
     - `workspaceMount` 中的相对 source（若有）
  3. 写到目标机临时目录；
  4. 执行：
     ```bash
     <DOCKER_ENV> devcontainer build \
       --workspace-folder <path> \
       --config <generated> \
       --image-name <name> \
       [--no-cache] \
       [--buildkit never]
     ```
- 纯 `image` 项目直接报“无可构建内容”。
- 默认镜像名：`devc-remote/<context>/<project>:latest`（可覆盖）。
- `build` 不写 SSH 配置，不选端口，也不注入 `-p` 映射；`runArgs`/`mounts`/`postStart` 对构建无影响，但仍保留在生成配置里以保持一致性。
- 构建成功后删除临时配置；失败保留并打印路径；`--keep-generated` 可保留。
- **构建产物不会自动被 `up` 使用**：`up` 仍按项目配置构建/使用镜像。要复用预构建镜像，请把项目配置的 `image` 指向 `--image-name` 的 tag，或等待后续增加 `--use-build`。
- 如果远端 CLI 拒绝 workspace 外的 `--config`，回退为在项目 `.devcontainer/` 下写临时生成配置，构建后删除。

---

## 13. 自动补全

Click 8.6+ 原生支持 bash / zsh / fish / PowerShell。

```bash
devc-remote completion bash
devc-remote completion zsh
devc-remote completion fish
devc-remote completion powershell
```

输出对应激活脚本：

| shell | 激活方式 |
| --- | --- |
| bash | `eval "$(_DEVC_REMOTE_COMPLETE=bash_source devc-remote)"` |
| zsh | `eval "$(_DEVC_REMOTE_COMPLETE=zsh_source devc-remote)"` |
| fish | `_DEVC_REMOTE_COMPLETE=fish_source devc-remote \| source` |
| PowerShell | `$env:_DEVC_REMOTE_COMPLETE = 'powershell_source'` + `devc-remote \| Out-String \| Invoke-Expression` + `Remove-Item Env:_DEVC_REMOTE_COMPLETE` |

动态补全：

- `--context` 的 `shell_complete` 返回 `settings.json` 中的 context 名。
- `PROJECT` 的 `shell_complete` 根据当前 `--context` 返回项目名。
- 这些回调对四种 shell 都生效，不需要额外的隐藏命令。

`devc-remote completion --help` 中给出各 shell 的一行安装命令；README 同步。

---

## 14. 输出、错误与退出码

### 14.1 输出

- 默认人类可读表格；`--json` 输出稳定 JSON。
- 颜色仅在 TTY 且未 `--no-color` 时启用。
- `--verbose` 打印底层命令（对 `authorized_keys` 等敏感内容脱敏）。

### 14.2 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 2 | 配置错误 / 不支持的配置 |
| 3 | 前置条件失败（ssh/docker/devcontainer 不可用） |
| 4 | 未找到（context/project/container） |
| 5 | 资源冲突（端口范围耗尽、端口占用） |
| 6 | 远程命令失败 |
| 10 | 内部错误 |

`--json` 模式下错误也输出 JSON：

```json
{
  "ok": false,
  "error": {
    "code": "PORT_EXHAUSTED",
    "message": "no free port in 22100-22199",
    "context": "remote1"
  }
}
```

### 14.3 安全

- 不打印私钥；只传输公钥。
- `authorized_keys` 0644，容器内复制后 0600；用 bytes 读取/写入，统一 LF。
- 内置官方 `sshd` feature 默认 `PermitRootLogin yes` 且密码认证可用；端口默认只绑 loopback，风险受控。需要更严格时自带 sshd 配置或镜像。
- 官方 `sshd` feature 的 host key 在构建时生成，同一镜像的多个容器会共享；如需每容器唯一 host key，需要自定义 entrypoint/镜像。
- SSH 端口默认只绑 `127.0.0.1`，SSH 模式通过 ProxyJump 访问，local 模式由本机直接访问；如改 `bindAddress`，请自行评估暴露面。
- 远程命令统一用 `shlex.join` 构造，避免路径注入。
- context/project/owner 名称限制为 `[A-Za-z0-9._-]+`。
- `ssh` 控制命令使用 `BatchMode=yes`，避免卡在密码提示。
- 不自动 `sudo`；Docker 权限不足时给出明确提示。

---

## 15. 配置示例

### 15.1 `settings.json`

```json
{
  "version": 1,
  "inherit": true,

  "ssh": {
    "containerPort": 2222,
    "portRange": [22000, 22999],
    "bindAddress": "127.0.0.1",
    "forwardAgent": true
  },

  "containerUser": "auto",
  "remoteStateDir": "~/.devc-remote",

  "contexts": [
    { "context": "local", "mode": "local" },

    {
      "context": "remote1",
      "ssh": { "host": "dev-01", "user": "alice" },
      "workspaceRoot": "~/code",
      "owner": "alice",
      "containerUser": "vscode",
      "portRange": [22100, 22199],
      "projects": {
        "myproj": "~/code/myproj"
      }
    },

    {
      "context": "remote2",
      "config": "contexts/remote2.json",
      "inherit": false
    }
  ]
}
```

> `local` 没有写 `ssh.host`，使用内置默认 `localhost`。
> 因此本机也需要 sshd，并且 `ssh localhost` 能免交互登录。

### 15.2 Rootless Docker context

```json
{
  "context": "remote1",
  "ssh": { "host": "dev-01" },
  "docker": {
    "context": "rootless"
  },
  "workspaceRoot": "~/code",
  "projects": {
    "myproj": "~/code/myproj"
  }
}
```

如果安装脚本没有创建 `rootless` context，也可以写 socket：

```json
"docker": {
  "host": "unix:///run/user/1000/docker.sock",
  "buildkit": "never"
}
```

> `1000` 换成目标机用户的 UID。
> `context` 和 `host` 只能二选一。

### 15.3 `contexts/remote2.json`

```json
{
  "ssh": {
    "host": "dev-02",
    "user": "bob"
  },
  "docker": {
    "context": "rootless"
  },
  "workspaceRoot": "/srv/work",
  "owner": "bob",
  "containerUser": "node",
  "portRange": [23100, 23199],
  "projects": {
    "api": "/srv/work/api"
  }
}
```

### 15.4 项目侧 `devcontainer.json`

保持普通写法即可；`devc-remote` 会自动合并 sshd、端口、公钥挂载与 postStart：

```jsonc
{
  "name": "myproj",
  "build": {
    "dockerfile": "Dockerfile",
    "context": ".."
  },
  "remoteUser": "vscode",
  "postCreateCommand": "make setup"
}
```

### 15.5 可选：Git 身份

Git 身份不属于内置基线（首版不强制）。两种方式：

1. 在 context 里用 `postStartCommand` 配置：
   ```json
   "postStartCommand": [
     "git config --global user.name 'Your Name'",
     "git config --global user.email 'you@example.com'"
   ]
   ```
2. 用 `mounts` 挂载一个只读 gitconfig：
   ```json
   "mounts": [
     "source=${localEnv:HOME}/.devc-remote/gitconfig,target=/etc/gitconfig,type=bind,readonly"
   ]
   ```

> `${localEnv:HOME}` 在 SSH 目标上执行时是**目标用户**的家目录。
> 后续版本可以考虑加 `git: { name, email, signingKey }` 字段，由 CLI 自动生成 gitconfig。

---

## 16. 测试策略

### 16.1 单元测试

- `config/defaults`：内置默认值完整性。
- `config/loader`：顶层对象 + `contexts` 数组、`config` 文件、`inherit`、优先级。
- `config/merge`：
  - features 合并与 sshd 去重；
  - runArgs 去重与端口注入；
  - mounts 按 target 去重；
  - postStart 顺序；
  - compose / host network 拒绝；
  - JSONC 注释与尾逗号。
- `ports`：范围校验、已占用端口解析、最小空闲、耗尽、重试。
- `identity`：label 过滤、owner 解析、hash 稳定性。
- `ssh_config`：块生成、替换、Include 幂等、known_hosts 清理、LF 写入。
- `docker`：`DOCKER_HOST` / `DOCKER_CONTEXT` 注入、rootless 探测。
- `completion`：context/project 候选。

### 16.2 命令测试

- 注入 `FakeRunner`，断言 `up` 生成的 SSH 命令与配置文件。
- `--dry-run` 快照测试（golden file）。
- `ls` / `status` 的表格与 JSON 输出。

### 16.3 集成测试（可选）

- 用 rootful 或 rootless Docker 跑 `build` / `up` / `down`。
- 用一个假的 `ssh` 脚本模拟目标机。
- 远程目标用 `localhost` 也可以覆盖 SSH 路径。

### 16.4 工具

- `pytest`
- `mypy`（可选）
- `ruff`（可选）

---

## 17. 打包与安装

`pyproject.toml`：

```toml
[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "devc-remote"
version = "0.1.0"
description = "CLI wrapper for dev containers on SSH-accessible Docker hosts"
requires-python = ">=3.11"
dependencies = [
  "click>=8.6",
  "json5>=0.9",
]

[project.scripts]
devc-remote = "devc_remote.cli:main"

[project.optional-dependencies]
test = ["pytest>=7"]
dev = ["build", "mypy", "ruff"]
```

构建与安装：

```bash
python -m build
pip install dist/devc_remote-0.1.0-py3-none-any.whl
# 或隔离安装
pipx install devc-remote
```

- 纯 Python，wheel 为 `py3-none-any`。
- 版本号从 `importlib.metadata.version("devc-remote")` 读取。

---

## 18. 实施里程碑

### M1：骨架与配置（1–2 天）

- `pyproject.toml`、包结构、入口。
- 内置默认值 + `settings.json` 顶层对象 + `contexts` 数组。
- `ls --contexts`。
- `completion` 基础脚本。

### M2：SSH 执行层（1–2 天）

- `SshRunner`（BatchMode、引号、超时）。
- Docker rootful/rootless 预检与环境注入。
- `up/down/status` 的 SSH 路径跑通。
- `--dry-run`。

### M3：端口与 SSH 配置（1–2 天）

- 端口范围选择。
- SSH 配置块 + known_hosts。
- 公钥上传与 postStart。

### M4：build 与多 context（1–2 天）

- `build`（相对路径改写）。
- `ls` 跨 context 并行。
- label / hash 幂等。
- 错误码与 JSON 输出。

### M5：打磨（1 天）

- wheel 构建、pip 安装验证。
- 文档、示例配置。
- PowerShell 补全。
- 集成测试。

---

## 19. 决策状态

全部确认：

1. **`down` 语义**：默认“停止并删除容器、保留镜像”，`--stop-only` 只停止。
2. **`ls` 输出**：按 **context → 容器** 分组；`--context` 只列指定 context；`--contexts` 只列配置。
3. **`owner` 默认值**：优先 SSH 目标机登录用户（而不是 `containerUser`）。
4. **`build` 的相对路径**：改写为绝对路径 + `--config`，不往项目目录写临时文件。
5. **Python 版本**：`>=3.11`。
6. **compose**：暂不支持，首版明确拒绝。
7. **执行模式**：默认 `mode: "ssh"`；`mode: "local"` 为本机直连，不需要本机 sshd。
8. **`inherit`**：顶层和 context 都支持，默认 `true`；context 值覆盖顶层值。

---

## 20. 一句话总结

`devc-remote` 是一个**无守护进程、纯命令、配置驱动**的 Python CLI：读 `settings.json` 顶层对象与 `contexts` 数组，合并项目配置与内置基线，默认通过 SSH（`mode: "ssh"`）在目标机上调用 `devcontainer`，也可显式使用 `mode: "local"` 直接在本机执行；用 `owner + context + project` 标签隔离用户，用端口范围 + 生成的 SSH 配置把容器接进 Zed。Rootful 与 rootless Docker 都支持，但 Docker 连接信息必须显式注入，不能依赖非登录 SSH 的 shell 环境。

---

## 21. 本地直连模式（`mode: "local"`）

本地 Docker 场景不需要本机 sshd。显式配置：

```json
{
  "contexts": [
    {
      "context": "local",
      "mode": "local",
      "workspaceRoot": "~/code",
      "owner": "alice",
      "containerUser": "vscode",
      "portRange": [22100, 22199],
      "projects": { "myproj": "~/code/myproj" }
    }
  ]
}
```

行为差异：

| 项目 | `mode: "ssh"`（默认） | `mode: "local"` |
| --- | --- | --- |
| 控制面 | `ssh <host> 'docker …'` | 本机直接执行 `docker …` |
| 本机 sshd | 需要（包括 `local` context） | **不需要** |
| Docker 环境注入 | 远程 `env DOCKER_CONTEXT/HOST` | 本地进程环境 `DOCKER_CONTEXT/HOST` |
| 生成的 SSH 块 | `HostName` + `Port` + `ProxyJump` | `HostName` + `Port`，**无 ProxyJump** |
| Zed 连接容器 | 本地 → 跳板机 sshd → 容器 sshd | 本地 → 容器 sshd |
| `ssh.host` / `ssh.user` / `ssh.port` | 生效 | 忽略 |
| `owner` 默认 | `context.owner` → `ssh.user` → 目标机 `$USER` | `context.owner` → 本机 `getpass.getuser()` |
| workspace 路径 | POSIX 远程路径 | 本机路径 |

实现要点：

- `runtime/local.py:LocalExecutor` 与 `SshExecutor` 同接口；命令仍通过 `CommandRunner` 执行，Docker 环境变量仍显式注入。
- `Remote` 在 local 模式下用 `pathlib` 直接读写 `authorized_keys` 与临时配置，不经过 shell/SSH。
- 生成配置删除、authorized_keys 上传、端口选择、label、`down` 清理逻辑与 SSH 模式一致。
- rootful/rootless 预检、自动探测、端口冲突重试同样适用于 local 模式。
- 本地直连主要面向 macOS/Linux；Windows 本地路径仅做了基本路径/LF 处理，未做真实集成验证。

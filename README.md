# devc-remote

在 **Zed + Remote SSH** 模式下，用纯命令行管理远程（或 localhost）Docker 主机上的 Dev Container。

`devc-remote` 是一个可 `pip install` 的 Python CLI：

- 读取 `settings.json`：顶层是共享配置，`contexts` 是 context 数组；
- 把基线配置合并进项目的 `devcontainer.json`；
- 通过 SSH 在目标机（远程或 localhost）上执行 `docker` / `devcontainer`；
- 按配置的端口范围发布容器 sshd 端口；
- 生成 `~/.ssh` 配置，供 Zed 直接连接；
- 用 `owner + context + project` label 隔离同一主机上的不同用户；
- 支持 rootful 与 rootless Docker（rootless 不需要 docker 组）。

不常驻、不做 TUI、不写 Zed 插件。

## 文档

- **当前设计**：[`docs/design-devc-remote.md`](docs/design-devc-remote.md)
- **实现方案**：[`docs/implementation-plan.md`](docs/implementation-plan.md)

## 安装

```bash
pip install .
# 或隔离安装
pipx install .
```

从源码构建：

```bash
python -m build
pip install dist/devc_remote-*.whl
devc-remote --help
```

要求 Python 3.11+，本地有 OpenSSH 客户端。

> 实现说明：设计稿要求 `click>=8.6`，但 Click 目前最新版本是 `8.5.1`（不存在 8.6）。
> 本项目使用 `click>=8.5`；8.5 已原生支持 bash / zsh / fish / PowerShell 补全。

## 快速开始

```bash
mkdir -p ~/.config/devc-remote/contexts
cp examples/devc-remote.settings.json ~/.config/devc-remote/settings.json
cp examples/contexts/remote2.json ~/.config/devc-remote/contexts/
```

`settings.json` 顶层是对象，context 数组放在 `contexts` 中：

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
      "docker": { "context": "rootless" },
      "workspaceRoot": "~/code",
      "owner": "alice",
      "containerUser": "vscode",
      "portRange": [22100, 22199],
      "projects": {
        "myproj": "~/code/myproj"
      }
    }
  ]
}
```

- 顶层字段是所有 context 的共享配置；真正的默认值内置在代码里，没有 `defaults.json`。
- 顶层 `inherit` 默认 `true`，控制 context 是否默认继承 `settings.json` 顶层字段；
  context 自己的 `inherit` 覆盖顶层值。内置基线（sshd、端口、公钥挂载、postStart）始终生效。
- `mode` 默认 `"ssh"`。`{ "context": "local" }` 仍然是 `ssh localhost`；
  想直接使用本机 Docker、不启用本机 sshd，请写 `{ "context": "local", "mode": "local" }`。
- 独立配置放 `contexts/<name>.json`，用 `"config"` 引用；`"inherit": false` 表示不继承顶层字段。

## 运行模式

| 模式 | 控制面 | 需要本机 sshd | Zed 连接容器 |
| --- | --- | --- | --- |
| `mode: "ssh"`（默认） | `ssh <host> 'docker …'` | 需要（包括 `local` context） | 本地 → 跳板机 → 容器 sshd |
| `mode: "local"` | 本机直接执行 `docker …` | **不需要** | 本地 → 容器 sshd（无 ProxyJump） |

`mode: "local"` 的示例：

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

- local 模式仍然显式注入 `DOCKER_CONTEXT` / `DOCKER_HOST`，与 SSH 模式一致。
- local 模式生成的 SSH 配置只有 `HostName` / `Port` / `User`，**没有 ProxyJump**，Zed 直接连 `127.0.0.1:<port>`。
- 远程 context 必须使用 `mode: "ssh"`。
- 不会根据 context 名字自动切换模式，避免静默改变已有配置。

### 容器用户（containerUser / remoteUser）

`containerUser`（或项目 `devcontainer.json` 的 `remoteUser`）可以是镜像里原本不存在的用户。devc-remote 会在生成配置时自动注入官方 `ghcr.io/devcontainers/features/common-utils:2` feature，在构建镜像阶段创建该用户（含 home 目录）；如果用户已存在，则只做幂等配置。

- 仅当 effective remoteUser 是具体用户名、且不是 `root` / `auto` 时注入。
- 注入选项只负责创建用户：`installZsh: false`、`installOhMyZsh: false`、`upgradePackages: false`、`sudoers: false`、`installSsl: false`，不会静默授予 sudo。
- 如果项目 devcontainer.json 自己声明了 `common-utils` feature，devc-remote 不会覆盖你的选项。
- 注入发生在 `up` 和 `build` 共用的 intent 阶段，因此会参与 config hash：修改 remoteUser 会自动触发重建。

如果要完全关闭自动创建（例如镜像使用 common-utils 不支持的发行版，或用户由其它方式创建），把 `ensureUser` 设为 `false`（顶层、context、project 均可，project 优先）：

```json
{
  "contexts": [
    {
      "context": "local",
      "containerUser": "test",
      "ensureUser": false
    }
  ]
}
```

关闭后该用户必须已存在于镜像中；否则 `up` 会以退出码 `2`（`REMOTE_USER_NOT_FOUND`）失败，并清理半创建的容器。

也可以继续在项目 Dockerfile 里显式创建用户（此时 common-utils 的创建步骤会直接跳过）：

```dockerfile
FROM mcr.microsoft.com/devcontainers/base:ubuntu
RUN useradd -m -s /bin/bash test
```

```json
{
  "name": "myproj",
  "build": { "dockerfile": "Dockerfile", "context": ".." },
  "remoteUser": "test"
}
```

## 命令

```bash
# 列出所有 context 中的容器
devc-remote ls

# 只列某个 context
devc-remote ls --context remote1

# 只列配置的 context（不查询容器）
devc-remote ls --contexts

# 查看某个项目
devc-remote status myproj --context remote1

# 启动 / 复用 / 重建
devc-remote up myproj --context remote1
devc-remote up myproj --context remote1 --rebuild
devc-remote up myproj --context remote1 --dry-run

# 停止并删除容器（保留镜像）
devc-remote down myproj --context remote1
devc-remote down myproj --context remote1 --stop-only

# 只构建镜像
devc-remote build myproj --context remote1

# shell 补全
eval "$(devc-remote completion bash)"
```

通用参数：

```text
--context/-c NAME   选择 context
--config-dir PATH   覆盖配置目录
--json              稳定 JSON 输出
--verbose/-v        打印底层命令
--no-color          关闭颜色
--timeout SECONDS   SSH 命令超时（up/build 不受限）
```

`up` 成功后打印 Zed 连接串：

```text
zed ssh://devc-remote-remote1-myproj/workspaces/myproj
```

Zed 读取 `~/.ssh/config`，`~/.ssh/config` 顶部会被自动加入：

```sshconfig
Include devc-remote/config
```

每个项目一个块，例如：

```sshconfig
# >>> devc-remote:remote1/myproj >>>
Host devc-remote-remote1-myproj
    HostName 127.0.0.1
    Port 22100
    User vscode
    ProxyJump alice@dev-01
    ForwardAgent yes
    StrictHostKeyChecking accept-new
    UserKnownHostsFile ~/.ssh/devc-remote/known_hosts
    ServerAliveInterval 30
    ServerAliveCountMax 3
# <<< devc-remote:remote1/myproj <<<
```

## 自动补全

```bash
# bash
eval "$(devc-remote completion bash)"

# zsh
eval "$(devc-remote completion zsh)"

# fish
devc-remote completion fish | source

# PowerShell
devc-remote completion powershell | Out-String | Invoke-Expression
```

`--context` 与 `PROJECT` 参数会根据 `settings.json` 动态补全。

## Rootless Docker

显式配置优先：

```json
"docker": { "context": "rootless" }
```

或直接指定 socket：

```json
"docker": { "host": "unix:///run/user/1000/docker.sock" }
```

- `docker.context` 与 `docker.host` 互斥；永远只注入 `DOCKER_CONTEXT` 或 `DOCKER_HOST` 其中一个。
- 未配置时会尝试自动探测 `rootless` context 或 `/run/user/<uid>/docker.sock`。
- rootless 不需要 `docker` 组，但需要 `uidmap`、`/etc/subuid`、`/etc/subgid`；
  建议 `loginctl enable-linger <user>`。
- `devc-remote` 不执行 `sudo`；权限不足时给出明确提示。

## 远程状态

Docker label 是唯一事实来源。目标机上只保留：

```text
<remoteStateDir>/
  <owner>/
    authorized_keys          # 0644，目录挂载到 /etc/devc-remote
  tmp/
    <owner>/
      <context>-<project>-<hash>.json   # 成功后删除，失败保留
```

没有状态数据库、JSON 状态文件或日志。`up` 成功后删除临时配置；
`--keep-generated` 可保留，失败时也会保留并打印路径。

## 已知限制

- **compose 首版不支持**，会明确报错并建议改用 Dockerfile/image。
- 不支持 `networkMode: host` / `runArgs --network=host`（与 SSH 端口发布冲突）。
- 内置官方 sshd feature 固定监听 `2222`，`ssh.containerPort` 必须是 `2222`。
- `up` 复用运行中的容器时不会重新上传 `authorized_keys`；更新公钥后请 `--rebuild`。
- `containerUser` / `remoteUser` 默认由注入的 `common-utils` feature 自动创建（`ensureUser: false` 可关闭）；关闭后用户必须已存在，否则 `up` 以 `REMOTE_USER_NOT_FOUND`（退出码 2）报错。
- `mode: "local"` 主要面向 macOS/Linux 本机 Docker；Windows 本地路径只做了基本处理，未做真实集成验证。
- `build` 只构建镜像，不创建容器；构建产物不会自动被 `up` 使用，
  需要把项目 `image` 指向 `--image-name` 的 tag。
- 目标机需要预装 `devcontainer` CLI；不依赖非登录 SSH 的 PATH（会按绝对路径解析）。

## 开发

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e '.[test]'
.venv/bin/pytest -q
```

当前状态：

- [x] Python 包骨架、`settings.json` 顶层对象 + `contexts` + `inherit`
- [x] `mode: "ssh"` / `mode: "local"` 两种执行模式
- [x] `ls` / `ls --contexts` / `status` / `up` / `down` / `build` / `completion`
- [x] SSH 执行层 + rootful/rootless Docker 预检
- [x] 端口范围 / SSH 配置生成 / known_hosts 清理
- [x] wheel 打包与 pip 安装验证
- [x] 单元测试 + FakeRunner 命令测试 + golden tests
- [x] 本地 Docker 直连的 `up` / `status` / `ls` / `down` / `build`（macOS + Docker Desktop + devcontainer CLI 真实验证）
- [x] 真实容器 SSH 直连（generated SSH 配置 + 容器 sshd，无本机 sshd）
- [ ] 真实远程 rootful/rootless 集成测试（当前环境未验证）

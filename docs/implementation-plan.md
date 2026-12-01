# 实现方案：devc-remote

> 对应设计：[`design-devc-remote.md`](design-devc-remote.md)
> 目标：按 M1–M5 的顺序实现可安装、可测试的 `devc-remote` Python CLI。

---

## 1. 范围与前提

### 1.1 首版范围

- Python 3.11+，`src/` 布局，wheel 安装。
- 命令：`ls`、`status`、`up`、`down`、`build`、`completion`。
- 默认 `mode: "ssh"` 通过 SSH 执行；`local` context 仍为 `ssh localhost`。
- `mode: "local"` 直接在本机执行 `docker` / `devcontainer`，不需要本机 sshd。
- `settings.json` 顶层对象 + `contexts` 数组；`inherit` 顶层/context 级联。
- 内置默认值在代码中，无 `defaults.json`。
- 支持 rootful / rootless Docker；显式注入 `DOCKER_HOST` / `DOCKER_CONTEXT`。
- 基线：sshd、端口发布、authorized_keys、postStart；不支持 Pi。
- 状态：Docker label 为事实来源；目标机只保留 `authorized_keys` 和临时生成配置。
- compose 首版拒绝。

### 1.2 延后

- 零持久状态（公钥走 `remoteEnv`）作为 `authorized_keys.mode = "env"` 的后续选项。
- Pi / Node 注入。
- compose 支持。
- Mutagen 同步。
- TUI。
- 本地 ↔ 远程文件同步。

### 1.3 关键假设

- 每个 `mode: "ssh"` 的 context 的 `ssh.host` 都能 `ssh -o BatchMode=yes <host> true`；`mode: "local"` 不需要 SSH。
- 目标机有 `devcontainer` CLI（可由用户预装或在 PATH/固定路径）。
- 目标机 Docker 可用；rootless 需要 uidmap/subuid/linger。
- 项目代码已在目标机上。

---

## 2. 技术栈与依赖

```toml
requires-python = ">=3.11"
dependencies = [
  "click>=8.6",
  "json5>=0.9",
]
```

- `click`：命令 + bash/zsh/fish/PowerShell 补全。
- `json5`：解析 JSONC。
- 标准库：`subprocess`、`pathlib`、`dataclasses`、`concurrent.futures`、`hashlib`、`shlex`、`json`、`os`、`sys`、`getpass`、`textwrap`、`tempfile`。
- 测试：`pytest`。可选 `mypy`、`ruff`。

---

## 3. 目录结构

```text
pyproject.toml
README.md
src/devc_remote/
  __init__.py
  __main__.py
  cli.py
  completion.py
  errors.py
  output.py

  config/
    __init__.py
    paths.py
    defaults.py
    models.py
    loader.py
    merge.py
    jsonc.py

  runtime/
    runner.py
    ssh.py
    docker.py
    devcontainer.py
    ports.py
    identity.py
    ssh_config.py
    remote_fs.py

  commands/
    ls.py
    status.py
    up.py
    down.py
    build.py

tests/
  conftest.py
  test_defaults.py
  test_loader.py
  test_merge.py
  test_hash.py
  test_ports.py
  test_identity.py
  test_ssh_config.py
  test_remote_fs.py
  test_commands_ls.py
  test_commands_up.py
  test_commands_down.py
  test_commands_build.py
  golden/
```

### 3.1 模块职责

| 模块 | 职责 |
| --- | --- |
| `cli.py` | Click 入口、全局参数、异常兜底 |
| `completion.py` | `completion` 命令、context/project 候选 |
| `config/paths.py` | 本地配置目录、SSH 目录、Windows 差异 |
| `config/defaults.py` | `BUILTIN_DEFAULTS`、`DEFAULT_INHERIT`、`BASELINE_VERSION` |
| `config/models.py` | Settings/Context/Project/SshConfig/DockerConfig/PortRange |
| `config/loader.py` | 读取 `settings.json`、context 文件、inherit 解析、校验 |
| `config/merge.py` | devcontainer 配置合并、基线注入、hash |
| `config/jsonc.py` | `json5` 封装 |
| `runtime/runner.py` | `CommandRunner` 协议 + `SubprocessRunner` |
| `runtime/ssh.py` | 构造 `ssh` 命令、引号、环境注入 |
| `runtime/local.py` | `mode: "local"` 的本地执行器（不经 SSH） |
| `runtime/remote_fs.py` | 远程读写文件、mkdir、exists |
| `runtime/docker.py` | docker 预检、ps、inspect、port、rm |
| `runtime/devcontainer.py` | up/build 调用、stdout JSON 解析、stderr 流式输出 |
| `runtime/ports.py` | 已占用端口解析、范围选择、重试 |
| `runtime/identity.py` | owner、labels、config hash |
| `runtime/ssh_config.py` | 本地 SSH 配置块、Include、known_hosts |
| `commands/*` | 每个子命令的编排 |

---

## 4. 核心数据模型

```python
@dataclass(frozen=True)
class SshConfig:
    host: str = "localhost"          # ssh alias / user@host
    user: str | None = None
    port: int = 22
    container_port: int = 2222       # 内置 sshd 固定 2222
    bind_address: str = "127.0.0.1"
    port_range: tuple[int, int] | None = (22000, 22999)
    forward_agent: bool = True
    client_path: str | None = None   # Windows 可覆盖
    add_path: str | None = None

@dataclass(frozen=True)
class DockerConfig:
    context: str | None = None
    host: str | None = None          # 与 context 互斥
    buildkit: str = "auto"           # auto | never

@dataclass(frozen=True)
class BaselineConfig:
    features: dict[str, dict] = field(default_factory=dict)
    run_args: list[str] = field(default_factory=list)
    mounts: list[str] = field(default_factory=list)
    post_start: list[str] = field(default_factory=list)
    container_env: dict[str, str] = field(default_factory=dict)
    remote_env: dict[str, str] = field(default_factory=dict)
    image: str | None = None

@dataclass(frozen=True)
class Project:
    name: str
    path: str
    config: str | None = None
    container_user: str | None = None
    image: str | None = None
    baseline: BaselineConfig = ...

@dataclass(frozen=True)
class Context:
    name: str
    mode: str = "ssh"             # ssh | local
    inherit: bool
    ssh: SshConfig
    docker: DockerConfig
    workspace_root: str
    owner: str | None
    container_user: str
    port_range: tuple[int, int] | None
    remote_state_dir: str
    devcontainer_cli: str
    projects: dict[str, Project]
    baseline: BaselineConfig

@dataclass(frozen=True)
class Settings:
    version: int
    inherit: bool
    defaults: BaselineConfig
    ssh: SshConfig                  # 顶层默认
    docker: DockerConfig
    contexts: list[ContextEntry]    # 未解析条目
```

```python
@dataclass(frozen=True)
class ContextEntry:
    name: str
    inherit: bool | None
    config: str | None
    raw: dict

@dataclass(frozen=True)
class PreparedConfig:
    intent: dict      # 不含动态端口
    final: dict       # 注入端口/基线后的完整配置
    hash: str
```

### 4.1 约束

- `SshConfig.host` 默认 `localhost`。
- `container_port` 必须是 `2222`（内置 sshd feature 限制）。
- `DockerConfig.context` 与 `host` 互斥。
- `port_range` 为闭区间，1..65535。
- 名称限制 `[A-Za-z0-9._-]+`。

---

## 5. 配置加载与继承

### 5.1 `config/defaults.py`

```python
DEFAULT_INHERIT = True
BASELINE_VERSION = 1

BUILTIN_DEFAULTS = {
    "ssh": {
        "host": "localhost",
        "containerPort": 2222,
        "bindAddress": "127.0.0.1",
        "portRange": [22000, 22999],
        "forwardAgent": True,
    },
    "docker": {"context": None, "host": None, "buildkit": "auto"},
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

### 5.2 加载流程

```python
def load_settings(config_dir: Path) -> Settings:
    raw = jsonc.loads((config_dir / "settings.json").read_text("utf-8"))
    validate_object(raw)
    version = raw.get("version", 1)
    top_inherit = bool(raw.get("inherit", DEFAULT_INHERIT))
    entries = validate_context_entries(raw["contexts"])
    return Settings(
        version=version,
        inherit=top_inherit,
        defaults=parse_baseline(raw),          # 顶层共享字段
        ssh=parse_ssh(raw.get("ssh", {})),
        docker=parse_docker(raw.get("docker", {})),
        contexts=entries,
    )
```

### 5.3 解析 context

```python
def resolve_context(settings: Settings, name: str) -> Context:
    entry = find_entry(settings, name)
    file_cfg = jsonc.loads(resolve_path(entry.config).read_text()) if entry.config else {}
    default_inherit = settings.inherit
    effective_inherit = entry.inherit if entry.inherit is not None else default_inherit

    layers = [BUILTIN_DEFAULTS]
    if effective_inherit:
        layers.append(shared_settings(settings))   # 去掉 contexts / inherit / version
    if file_cfg:
        layers.append(without_control_fields(file_cfg))
    layers.append(without_control_fields(entry.raw))
    return build_context(layers)
```

### 5.4 校验

- `settings.json` 缺失/非对象 → `ConfigError`。
- `contexts` 缺失/非数组 → `ConfigError`。
- context 重名、非法名称 → `ConfigError`。
- `docker.context` 与 `docker.host` 同时存在 → `ConfigError`。
- `portRange` 非法 → `ConfigError`。
- `remoteStateDir`/`workspaceRoot` 非绝对/`~` 开头 → `ConfigError`。
- 未知字段 → warning。

### 5.5 测试

- 顶层 `inherit: true/false`。
- context `inherit` 覆盖顶层。
- 独立 `config` 文件。
- `context` 文件里的 `inherit` 被忽略并警告。
- 默认 `ssh.host=localhost`。

---

## 6. 配置合并与基线

### 6.1 两阶段构建

为了 hash 稳定，拆成两阶段：

```python
def prepare_config(context, project, runtime) -> PreparedConfig:
    # 1) 用户意图配置：不含动态端口
    intent = merge_user_and_project(context, project)
    validate_supported(intent)

    # 2) hash 只基于 intent + baseline_version
    digest = config_hash(intent, context, project)

    # 3) 注入运行时字段
    final = inject_baseline(intent, context, project, runtime, digest)
    return PreparedConfig(intent=intent, final=final, hash=digest)
```

`runtime`：

```python
@dataclass
class Runtime:
    owner: str
    remote_home: str
    ssh_port: int | None
    authorized_keys_dir: str
    workspace: str
```

### 6.2 基线注入

`inject_baseline`：

- `features`：
  ```json
  {"ghcr.io/devcontainers/features/sshd:1": {"gatewayPorts": "no"}}
  ```
  与项目/context features 合并，基线优先。
- `runArgs`：
  - 复制 intent 的 runArgs；
  - 去重；
  - 追加 `-p <bind>:<port>:<containerPort>`。
- `mounts`：
  - 复制 intent mounts；
  - 按 `target` 去重；
  - 追加 `source=<authorized_keys_dir>,target=/etc/devc-remote,type=bind,readonly`。
- `postStartCommand`：
  ```bash
  mkdir -p ~/.ssh
  cp /etc/devc-remote/authorized_keys ~/.ssh/authorized_keys 2>/dev/null || true
  chmod 700 ~/.ssh 2>/dev/null || true
  chmod 600 ~/.ssh/authorized_keys 2>/dev/null || true
  ```
  基线在前，项目/context 在后。
  > 注意：devcontainer 的 lifecycle 数组是 **argv**（一个命令 + 参数），不是多条命令。
  > 因此最终生成配置里的 `postStartCommand` 必须是一个 shell 字符串，用 `;` 连接基线步骤和用户步骤；项目 devcontainer 的数组形式用 `shlex.join` 转成 argv 命令。
- `remoteUser`：
  - `context.container_user` 是具体值 → 写入；
  - `auto` → 不写。
- 保证用户存在：effective `remoteUser` 是具体普通小写用户名（非 `root` / `auto`）时，
  `build_intent()` 注入包内置 `./.devc-remote-features/user` feature
  （`username=<remoteUser>` + `user.uid/gid/group/shell`），在构建阶段创建用户；
  项目已声明 common-utils 或内置 user feature 时不覆盖。
  `ensureUser: false`（顶层 / context / project，project 优先）可关闭。
  注入属于 intent，参与 config hash。
- `git`：`ensureGit`（默认 `true`）为真时注入
  `ghcr.io/devcontainers/features/git:1`，默认 `version: os-provided`；项目选项优先。
- 内置 `user` feature 以本地路径交给 CLI；`up` 使用
  `./.devc-remote-features/user`，`build --config` 使用相对生成配置目录的路径。
  feature 文件在命令前写入 `<workspace>/.devcontainer`，成功后清理，失败或
  `--keep-generated` 保留。
- `image`：
  - 项目有 `image`/`build` → 保留；
  - 否则用 context/project `image`；
  - 都没有 → `ConfigError`。

### 6.3 拒绝项

- `dockerComposeFile` 存在 → `ConfigError`（消息说明首版不支持）。
- `runArgs` 含 `--network=host` 或 `networkMode=host` → `ConfigError`。
- `containerPort != 2222` 且使用内置 sshd → `ConfigError`。
- `remoteUser` / `containerUser` 不存在且 `ensureUser: false`（或内置 user feature 被禁用）
  → 运行期 `ConfigError(REMOTE_USER_NOT_FOUND)`，并清理半创建容器。

### 6.4 hash

```python
def config_hash(intent: dict, context: Context, project: Project) -> str:
    payload = {
        "version": BASELINE_VERSION,
        "context": context.name,
        "project": project.name,
        "config": strip_dynamic_port(intent),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:12]
```

`strip_dynamic_port` 把 `runArgs` 中匹配 `-p ...:<containerPort>` 的项替换为 `<dynamic-port>`。

内置 `user` feature 存在时，payload 额外包含 `userFeatureVersion`，用于在内置 `install.sh` 更新后触发重建。

### 6.5 `build` 的路径改写

```python
def rewrite_relative_paths(config: dict, config_dir: str) -> dict:
    # build.dockerfile / build.context / dockerFile / workspaceMount
    # 相对路径 -> posixpath.normpath(join(config_dir, value))
```

`devcontainer build` 不支持 `--override-config`，只能用 `--config`；`configFilePath` 会变成生成文件，所以必须改写。

### 6.6 测试

- features 去重、`user`/`git`/`sshd` 注入与路径替换。
- runArgs 去重、端口注入。
- mounts target 去重、保留路径冲突。
- postStart 顺序。
- remoteUser 优先级。
- compose/host network/containerPort 拒绝。
- hash 稳定、端口不影响 hash、portRange 影响 hash。
- build 路径改写。

---

## 7. 远程执行层

### 7.1 `CommandRunner`

```python
class CommandRunner(Protocol):
    def run(
        self,
        argv: list[str],
        *,
        input: bytes | None = None,
        timeout: float | None = None,
        capture: bool = True,
    ) -> subprocess.CompletedProcess: ...
```

- `SubprocessRunner`：`subprocess.run`。
- `FakeRunner`：测试用，记录 argv，返回预设 stdout/stderr/returncode。

### 7.2 `Remote`

```python
class Remote:
    def __init__(self, ssh: SshConfig, docker: DockerConfig, runner: CommandRunner): ...

    def run(self, argv: list[str], *, input: bytes | None = None,
            timeout: float | None = None) -> Result: ...

    def read_file(self, path: str) -> bytes: ...
    def write_file(self, path: str, data: bytes, mode: int = 0o600) -> None: ...
    def mkdir(self, path: str) -> None: ...
    def exists(self, path: str) -> bool: ...
```

### 7.3 命令构造

本地执行：

```python
argv = [
    ssh_client,
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=10",
    *(["-p", str(ssh.port)] if ssh.port != 22 else []),
    *(["-l", ssh.user] if ssh.user else []),
    "--",
    ssh.host,
    remote_command,
]
```

> `--` 必须在 **host 之前**，用于结束 ssh 自身的选项解析；host 之后的所有参数都是远程命令。
> 不要写成 `ssh host -- command`，否则远端 shell 会把 `--` 当作命令的一部分。

`remote_command` 用 POSIX 引号构造：

```python
def remote_command(argv: list[str], env: dict[str, str]) -> str:
    prefix = ["env", *[f"{k}={v}" for k, v in env.items()]]
    return shlex.join([*prefix, *argv])
```

- `env` 只包含 `DOCKER_HOST` 或 `DOCKER_CONTEXT`（二选一）。
- 不依赖 `.bashrc`。
- 不使用 ControlMaster（避免后台进程）。

### 7.4 远程文件

- `read_file`：`remote.run(["cat", path])` → `ssh ... -- <host> "cat '<path>'"`。
- `write_file`：
  ```python
  umask = 0o777 & ~mode  # mode=0o600 -> 0o077; mode=0o644 -> 0o022
  cmd = f"umask {umask:o}; mkdir -p {dirname}; cat > {path}"
  remote.run(["sh", "-c", cmd], input=data)
  ```
  路径用 `shlex.quote` 包装。
- `exists`：`test -e <path>`，返回码 0/1。
- `mkdir`：`mkdir -p <path>`。

### 7.5 错误

- `RemoteCommandError` 包含 `argv`（脱敏）、`returncode`、`stderr`。
- 超时 → `PrerequisiteError` / `RemoteCommandError`。
- SSH 连接失败 → `PrerequisiteError`（退出码 3）。

### 7.6 测试

- argv 构造（含 user/port/env）。
- 引号正确（空格、单引号）。
- `write_file` stdin。
- 超时与错误映射。

---

## 8. Docker 接入

### 8.1 预检

```python
@dataclass
class DockerInfo:
    version: str
    rootless: bool
    endpoint: str | None

def detect_docker(remote: Remote, cfg: DockerConfig) -> DockerInfo:
    # 1) docker version --format '{{.Server.Version}}'
    # 2) docker info --format '{{json .SecurityOptions}}'
    # 3) 失败时尝试 rootless context / /run/user/<uid>/docker.sock
```

### 8.2 根因提示

- permission denied：
  - rootful：提示加入 `docker` 组，或改用 rootless。
- socket 不存在：
  - 提示 `systemctl --user start docker`、`loginctl enable-linger`、配置 `docker.context`。
- 不自动 `sudo`。

### 8.3 查询

```python
def list_containers(remote, owner, *, context=None, project=None, all=False) -> list[ContainerRow]
def inspect_container(remote, cid) -> dict
def container_port(remote, cid, container_port=2222) -> int | None
def remove_container(remote, cid) -> None
def image_in_use(remote, image) -> bool
```

- `docker ps -a --filter label=devc-remote.owner=<owner> ... --format ...`
- 解析 `.Label "devc-remote.*"`。
- `docker inspect` JSON。
- `docker port <cid> 2222/tcp` 取第一行。

### 8.4 测试

- rootful 成功。
- rootless context 成功。
- rootless socket 自动探测。
- permission denied 错误文案。
- `docker ps` 解析（含空 ports、IPv6）。

---

## 9. 端口、身份、SSH 配置

### 9.1 端口

```python
def used_ports(remote: Remote, excludes: set[int] = set()) -> set[int]:
    # docker ps -a --format '{{.Ports}}'; 解析 :PORT->
    # 可选 ss -lntH

def select_port(port_range: tuple[int, int], used: set[int]) -> int:
    for p in range(start, end + 1):
        if p not in used:
            return p
    raise ConflictError("no free port in ...")
```

- `up` 时排除即将删除的旧容器端口。
- 把项目固定 `appPort` / `runArgs -p` 加入 used。
- `up` 失败且 stderr 含 port conflict → 下一个端口重试，最多 3 次。

### 9.2 身份

```python
def resolve_owner(ctx: Context, remote: Remote) -> str:
    # ctx.owner > ctx.ssh.user > remote `id -un` > local getpass

def labels(owner, ctx, project, workspace, container_user, digest, port) -> dict[str, str]
```

Labels：

```text
devc-remote.version=1
devc-remote.owner=<owner>
devc-remote.context=<context>
devc-remote.project=<project>
devc-remote.workspace=<path>
devc-remote.container-user=<containerUser>
devc-remote.config-hash=<hash>
devc-remote.ssh-port=<port>
```

- 所有查询/删除：`owner + context + project`。
- `owner` 名称清洗：非 `[A-Za-z0-9._-]` 替换为 `_`。

### 9.3 SSH 配置

```python
def upsert_block(config_path: Path, key: str, block: str) -> None
def remove_block(config_path: Path, key: str) -> None
def ensure_include(main_config: Path, include: str) -> None
def cleanup_known_hosts(path: Path, host: str, port: int) -> None
```

- 块标记：
  ```text
  # >>> devc-remote:<context>/<project> >>>
  ...
  # <<< devc-remote:<context>/<project> <<<
  ```
- `Host` 别名：`devc-remote-<context>-<project>`，清洗并限长。
- `User` 用 `up` 输出的 `remoteUser`。
- `HostName` = `bindAddress`；`ProxyJump` = `ssh.host`。
- 写本地文件统一 LF；原子替换（temp + `os.replace`）。
- `known_hosts` 用 `ssh-keygen -R "[host]:port" -f ...`。

### 9.4 测试

- 端口范围耗尽、重试、排除旧容器。
- owner 解析优先级。
- label 过滤。
- SSH 块插入/替换/删除/幂等。
- known_hosts 清理。
- LF 写入。

---

## 10. 命令实现

### 10.1 `ls`

1. 加载 settings。
2. 选定 contexts（默认全部）。
3. 每个 context：
   - 解析 owner；
   - `list_containers`；
   - 合并 `context.projects` 中未运行的项目（`absent`）。
4. `ThreadPoolExecutor` 并行；单 context 失败记录 error。
5. 按 context 分组输出；`--json` 输出分组结构。

### 10.2 `status`

1. 解析 context/project。
2. `list_containers` / `inspect_container`。
3. 组装状态、labels、端口、用户、Docker 模式。
4. `--logs N` → `docker logs --tail N`。
5. `--json` 输出。

### 10.3 `up`

1. 解析 context/project/path。
2. 加载配置，`prepare_config`。
3. SSH 预检（`ssh true`、`docker version`、`devcontainer --version`）。
4. 读取项目 `devcontainer.json`。
5. 查询旧容器，比较 hash。
6. 复用 / 启动 / 重建。
7. 选端口。
8. 生成 final config。
9. 写远程：
   - `<remoteStateDir>/tmp/<owner>/<context>-<project>-<hash>.json`；
   - `<remoteStateDir>/<owner>/authorized_keys`。
10. `devcontainer up`：
    - 流式 stderr；
    - 解析 stdout 最后一行 JSON。
11. 成功删除临时配置（`--keep-generated` 保留）。
12. 校验端口，写 SSH 配置，清理 known_hosts。
13. 输出摘要 / JSON。

### 10.4 `down`

1. 解析 context/project。
2. 查询容器。
3. `--stop-only` → `docker stop`；否则 `docker rm -f`。
4. `--rm-image` → 检查镜像未被使用后 `docker rmi`。
5. 清理 SSH 块 + known_hosts（仅删除容器时）。
6. 不存在 → 成功（幂等）。

### 10.5 `build`

1. 解析 context/project/path。
2. `prepare_config`（不选端口、不注入 `-p`）。
3. 改写相对路径为绝对路径。
4. 写临时配置。
5. `devcontainer build --config ...`。
6. 成功删除临时配置；失败保留。

### 10.6 `completion`

- `completion bash|zsh|fish|powershell` 输出激活脚本/指令。
- `--context` / `PROJECT` 使用 Click `shell_complete` 回调。

---

## 11. 状态与清理

目标机只保留：

```text
<remoteStateDir>/
  <owner>/
    authorized_keys          # 0644，目录挂载到 /etc/devc-remote
  tmp/
    <owner>/
      <context>-<project>-<hash>.json   # 成功后删除
```

- 不保存容器/端口/hash 状态。
- `down` 不删除 `authorized_keys`（可能被其他容器共享）；后续可加 `--prune`。
- `tmp` 失败保留、成功删除；`--keep-generated` 保留。
- 如果后续采用零状态模式：去掉 `authorized_keys`，公钥走 `remoteEnv`，`tmp` 仍临时。

---

## 12. 输出、错误、日志

### 12.1 输出

- stdout：结果（表格/JSON/摘要）。
- stderr：进度、devcontainer 日志、警告。
- `--json`：stdout 只输出 JSON。
- `--verbose`：打印底层命令（Docker env、路径；不打印私钥）。

### 12.2 错误

```python
class DevcRemoteError(Exception):
    code: str
    exit_code: int

class ConfigError(DevcRemoteError): exit_code = 2
class PrerequisiteError(DevcRemoteError): exit_code = 3
class NotFoundError(DevcRemoteError): exit_code = 4
class ConflictError(DevcRemoteError): exit_code = 5
class RemoteCommandError(DevcRemoteError): exit_code = 6
```

- Click 入口统一捕获，`--json` 输出错误对象。
- 非预期异常 → 10，打印 traceback（`--verbose`）。

### 12.3 日志

- `devcontainer up/build` 的 stderr 流式转发；stdout 捕获解析。
- 失败时把临时配置路径、容器 ID、stderr 尾部写入错误消息。

---

## 13. 测试计划

### 13.1 单元测试

| 模块 | 用例 |
| --- | --- |
| defaults | 必需键、默认值、互斥项 |
| loader | 顶层 inherit、context inherit、config 文件、校验错误 |
| merge | features/runArgs/mounts/postStart/remoteUser/image、拒绝项 |
| hash | 稳定、端口无关、portRange 相关 |
| ports | 解析、排除、耗尽、重试 |
| identity | owner 优先级、label、名称清洗 |
| ssh_config | 插入/替换/删除、Include、known_hosts、LF |
| remote_fs | 读写、权限、引号 |
| docker | rootless 探测、ps 解析、port 解析 |
| completion | context/project 候选 |

### 13.2 命令测试（FakeRunner）

- `up --dry-run` golden file。
- `mode: "local"` 的 `up/build/ls`（无 SSH 调用、无 ProxyJump）。
- `up` 复用/停止/重建三条路径。
- `down` 删除/停止/不存在。
- `build` 路径改写。
- `ls` 分组、`absent`、单 context 失败。
- `status` 字段。
- `--json` 错误结构。

### 13.3 集成测试（可选）

- 目标机 `localhost`（需 sshd + Docker）。
- rootful / rootless 各跑一次 `up/down/status/build`。
- 用一个假 `ssh` 脚本模拟远程输出。
- Windows CI 只跑单元测试（不跑 SSH 集成）。

### 13.4 测试数据

- `tests/fixtures/settings/*.json`
- `tests/fixtures/devcontainer/*.jsonc`
- `tests/golden/up/*.json`

---

## 14. 打包与发布

```toml
[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "devc-remote"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["click>=8.6", "json5>=0.9"]

[project.scripts]
devc-remote = "devc_remote.cli:main"

[project.optional-dependencies]
test = ["pytest>=7"]
dev = ["build", "mypy", "ruff"]
```

验证：

```bash
python -m build
python -m venv .venv && . .venv/bin/activate
pip install dist/devc_remote-0.1.0-py3-none-any.whl
devc-remote --help
devc-remote completion bash
```

- 版本号从 `importlib.metadata.version("devc-remote")`。
- `pipx install devc-remote` 为推荐安装方式。

---

## 15. 里程碑与任务清单

### M1：骨架与配置（约 2 天）

- [ ] T1 `pyproject.toml` + `src/` 布局 + `__main__`
- [ ] T2 `config/defaults.py`
- [ ] T3 `config/models.py`
- [ ] T4 `config/jsonc.py`
- [ ] T5 `config/loader.py`（settings/context/inherit/校验）
- [ ] T6 `config/paths.py`（Windows/Unix）
- [ ] T7 `cli.py` 空壳 + 全局参数
- [ ] T8 `ls --contexts`
- [ ] T9 单元测试（T2–T6）

验收：`devc-remote ls --contexts` 能列出配置中的 context；`pytest` 通过。

### M2：合并与基线（约 2 天）

- [ ] T10 `config/merge.py` 用户配置合并
- [ ] T11 基线注入（sshd/端口/公钥/postStart）
- [ ] T12 hash + 动态端口剥离
- [ ] T13 拒绝项（compose/host network/containerPort）
- [ ] T14 无项目配置回退
- [ ] T15 golden tests

验收：给定 settings + 项目 devcontainer.json，生成稳定 config 与 hash；`--dry-run` 可打印。

### M3：远程执行与 Docker（约 3 天）

- [ ] T16 `runtime/runner.py` + `SubprocessRunner`
- [ ] T17 `runtime/ssh.py`（argv、引号、env）
- [ ] T18 `runtime/remote_fs.py`
- [ ] T19 `runtime/docker.py`（version/info/ps/inspect/port/rm）
- [ ] T20 rootful/rootless 预检
- [ ] T21 `runtime/devcontainer.py`（up/build、JSON 解析）
- [ ] T22 `runtime/ports.py`
- [ ] T23 `runtime/identity.py`
- [ ] T24 `runtime/ssh_config.py`
- [ ] T25 测试（FakeRunner）

验收：FakeRunner 下 `up` 生成完整 SSH 命令；真实 localhost 能 `docker version`。

### M4：命令实现（约 3 天）

- [ ] T26 `commands/ls.py`
- [ ] T27 `commands/status.py`
- [ ] T28 `commands/up.py`
- [ ] T29 `commands/down.py`
- [ ] T30 `commands/build.py`
- [ ] T31 `output.py` 表格/JSON
- [ ] T32 错误码与异常兜底
- [ ] T33 命令测试 + golden

验收：localhost/远程目标完成 `up → status → ls → down`；`build` 可用。

### M5：打包与打磨（约 2 天）

- [ ] T34 `completion.py` + 四种 shell 指令
- [ ] T35 wheel 构建与 pip 安装验证
- [ ] T36 README / 示例配置
- [ ] T37 rootless 集成验证
- [ ] T38 Windows 单测与路径/LF 检查
- [ ] T39 代码整理（ruff/mypy 可选）

验收：`pip install dist/*.whl` 后 `devc-remote --help`、`completion` 正常；示例配置可跑通。

---

## 16. 风险与缓解

| 风险 | 缓解 |
| --- | --- |
| SSH 非登录 shell PATH 缺 devcontainer | 使用绝对路径；预检解析顺序 |
| rootless 环境变量未生效 | 显式 `DOCKER_HOST`/`DOCKER_CONTEXT`；自动探测 |
| Docker label 值非法 | owner/context/project 名称清洗 |
| 端口竞态 | 选端口后 up 失败重试，最多 3 次 |
| authorized_keys 更新后运行中容器不生效 | 目录挂载 + 提示 `--rebuild`；后续可 `docker exec` 同步 |
| devcontainer CLI 版本差异 | 预检 `--help`/版本；固定最低版本 |
| Windows CRLF | 所有本地 SSH 配置/known_hosts 用 LF |
| 生成配置删除后手动 CLI 不可用 | `--keep-generated`；文档说明 |
| 多用户共享 SSH 账号 | 显式 `owner`；rootless 天然隔离 |
| compose/host network | 明确拒绝并给替代建议 |

---

## 17. Definition of Done

- [ ] `pip install` 后 `devc-remote` 可用。
- [ ] `settings.json` 顶层 + `contexts` + `inherit` 行为符合设计。
- [ ] `ls` 按 context 分组；`--context` 过滤。
- [ ] `up` 在 localhost 和远程目标上完成：容器启动、端口发布、SSH 配置生成、Zed 可连。
- [ ] `down` 删除容器并清理 SSH 配置/known_hosts。
- [ ] `build` 能构建镜像；相对路径改写正确。
- [ ] rootful 与 rootless Docker 均验证。
- [ ] `--json` 输出稳定；错误码符合约定。
- [ ] 单元测试 + golden tests 通过。
- [ ] 目标机只保留 `authorized_keys` 与临时配置；无状态数据库。
- [ ] README 包含安装、配置、补全、rootless 说明。

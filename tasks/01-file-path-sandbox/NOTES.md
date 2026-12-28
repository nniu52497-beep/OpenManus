# 任务 01 笔记：文件路径沙盒防御

> **对应任务说明**：[TASK.md](TASK.md)  
> **状态**：✅ 已通关（`28 passed`）  
> **完整体系化复盘手册（841 行）**：[DEBRIEF.md](DEBRIEF.md)

## 核心要点速记
- **第一性原理**：安全校验必须在模型上下文之外的执行层强制落实，绝不依赖 System Prompt 软引导。
- **5 道关卡**：独立 `workspace_root`（构造即 `.resolve()`）→ 相对路径锚定工作区 → `Path.resolve(strict=False)`（展开 `..` 与文件/父目录/悬空软链且不误杀新建）→ `is_relative_to()` 按组件拦截 `/workspace_evil` 并覆盖 `read/write/exists/is_directory` → 纯 Python 遍历防 Shell 注入与二阶子目录软链穿透 + 报错不泄宿主机真实路径。
- **本次 Review 破案**：26 passed 全绿下抓出 `_list_local_directory()` 中 `child.is_dir()` 穿透外链子目录漏洞，先补红灯再改 `child.is_dir() and not child.is_symlink()` 修绿。

## 延伸对比：应用层路径沙盒与 OS 级文件隔离边界

> 参考整理：[NamiAI：Agent 沙箱设计与实现（01/04/05）](https://namiai.tech/sandbox/)（结合 DeepSeek Harness `dsh-fs-sandbox` / `dsh-sandbox-local` 工程设计）。

1. **单一事实来源（Single Source of Truth）防内置工具绕过**：
   - Agent 的命令执行工具（如 `bash`）与进程内内置文件工具（如 `read_file`、`write_file`、`str_replace_editor`）必须共用同一份经物理路径规范化（`Path.resolve()` / `canonicalPath`，彻底展开符号链接并去重）后的可写根目录集合 `writableRoots`，避免出现“外部 Shell 被锁在工作区，而内置文件工具绕过沙箱改写宿主机目录”的双轨漏洞。
2. **应用层路径校验的边界与向 OS 级文件隔离演进**：
   - 任务 01 的应用层路径校验仅能拦截进程内文件工具；一旦把执行权交给 `bash` / `python` 子进程运行任意脚本或二进制程序，应用层字符串检查无法约束子进程直接发起的系统调用。
   - 工业级本地文件沙箱通过抽象统一策略模式（`read-only` 全盘只读 / `workspace-write` 仅工作区与私有临时目录可写 / `danger-full-access` 显式放行），在 OS 层按平台自动选择内核隔离原语：Linux 优先使用 `bwrap`（`--ro-bind / / --bind <workspace> <workspace>`，借助 Bind Mount + Mount/User Namespace），在禁用 User Namespace 的容器/云主机中降级至内核 5.13+ 原生 `Landlock` LSM；macOS 切换至系统原生 `Seatbelt`（`sandbox-exec`）；Windows 采用受限令牌（Restricted Token）与动态目录 ACL（详见任务 05 `NOTES.md` 第 5.7 节）。
   - 同时需注意：全局只读（`--ro-bind / /`）只锁写入不锁读取，对于 `~/.ssh`、`~/.aws` 等高危凭据目录仍须从读视图中显式屏蔽，防止被读出外泄。

## 我的个人笔记

- 

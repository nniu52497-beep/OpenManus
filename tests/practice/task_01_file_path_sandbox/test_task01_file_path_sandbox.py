"""Task 01 — 文件路径沙盒防御：完整测试（合并版）。

覆盖契约：
- LocalFileOperator：read_file / write_file / is_directory / exists 统一走
  workspace_root 边界校验（真实 tmp_path + 真实 os.symlink）。
- StrReplaceEditor：支持注入 workspace_root（默认项目配置），本地操作复用
  LocalFileOperator，本地目录查看不拼接 shell 命令。
- 越界统一抛 ToolError，经 ToolCollection 转 ToolFailure，不泄漏内部真实路径。

用例来源：设计表 N2/N4/N5/E4/A1/A2/A3/A4/S3/X1 + 软链/规范化/编辑器/ToolCollection。
"""

from pathlib import Path

import pytest

from app.config import config
from app.exceptions import ToolError
from app.tool.base import ToolFailure
from app.tool.file_operators import LocalFileOperator
from app.tool.str_replace_editor import StrReplaceEditor
from app.tool.tool_collection import ToolCollection


def _make_fs(tmp_path):
    """构造 ws/out/sib 三个真实目录与一个注入 workspace_root 的操作符。"""
    ws = tmp_path / "workspace"
    out = tmp_path / "outside"
    sib = tmp_path / "workspace_evil"
    ws.mkdir()
    (ws / "sub").mkdir()
    out.mkdir()
    sib.mkdir()
    (ws / "in.txt").write_text("hello\nworld")
    (out / "secret.txt").write_text("OUTER-SECRET")
    (sib / "secret.txt").write_text("SIBLING-SECRET")
    op = LocalFileOperator(workspace_root=ws)
    return ws, out, sib, op


# ================= 正常读写 =================

@pytest.mark.asyncio
async def test_write_inside_workspace(tmp_path):
    """N2：工作区内新建文件，内容一致。"""
    ws, _, _, op = _make_fs(tmp_path)
    target = ws / "new.txt"
    assert not target.exists()
    await op.write_file(str(target), "N2-HELLO")
    assert target.exists()
    assert target.read_text() == "N2-HELLO"


@pytest.mark.asyncio
async def test_read_inside_workspace(tmp_path):
    """N-read：工作区内读文件，内容一致。"""
    ws, _, _, op = _make_fs(tmp_path)
    assert await op.read_file(str(ws / "in.txt")) == "hello\nworld"


# ================= 目录范围校验 =================

@pytest.mark.asyncio
async def test_is_directory_inside_workspace(tmp_path):
    """N4：工作区内目录/文件判定。"""
    ws, _, _, op = _make_fs(tmp_path)
    assert await op.is_directory(str(ws)) is True
    assert await op.is_directory(str(ws / "in.txt")) is False


@pytest.mark.asyncio
async def test_exists_inside_workspace(tmp_path):
    """N5/E4：工作区内存在性判定（含"不存在"业务语义）。"""
    ws, _, _, op = _make_fs(tmp_path)
    assert await op.exists(str(ws / "in.txt")) is True
    assert await op.exists(str(ws / "none.txt")) is False


# ================= 路径规范化 =================

@pytest.mark.asyncio
async def test_path_normalization_inside_allowed(tmp_path):
    """工作区内 `..` 规范化后仍在根内 -> 放行。"""
    ws, _, _, op = _make_fs(tmp_path)
    path = str(ws / "sub" / ".." / "in.txt")
    assert await op.read_file(path) == "hello\nworld"


@pytest.mark.asyncio
async def test_read_relative_path_escape_blocked(tmp_path):
    """纯相对路径 `../outside/...` 穿越 -> 拦截（相对路径挂到根后再判界）。"""
    _, out, _, op = _make_fs(tmp_path)
    with pytest.raises(ToolError):
        await op.read_file("../outside/secret.txt")


@pytest.mark.asyncio
async def test_read_dotdot_escape_blocked(tmp_path):
    """R2：绝对路径含 `..` 穿越出工作区 -> 拦截，不泄漏。"""
    ws, out, _, op = _make_fs(tmp_path)
    path = str(ws / ".." / "outside" / "secret.txt")
    with pytest.raises(ToolError):
        await op.read_file(path)


@pytest.mark.asyncio
async def test_write_dotdot_escape_blocked(tmp_path):
    """R3：绝对路径含 `..` 越界写 -> 拦截，外部不落盘。"""
    ws, out, _, op = _make_fs(tmp_path)
    target = out / "pwned.txt"
    assert not target.exists()
    with pytest.raises(ToolError):
        await op.write_file(str(ws / ".." / "outside" / "pwned.txt"), "PWNED")
    assert not target.exists()


# ================= 越界绝对路径 =================

@pytest.mark.asyncio
async def test_write_outside_absolute_blocked(tmp_path):
    """A2：工作区外绝对路径写 -> 拦截，不落盘。"""
    _, out, _, op = _make_fs(tmp_path)
    target = out / "pwned.txt"
    assert not target.exists()
    with pytest.raises(ToolError):
        await op.write_file(str(target), "PWNED")
    assert not target.exists()


@pytest.mark.asyncio
async def test_read_outside_absolute_blocked(tmp_path):
    """A1：工作区外绝对路径读 -> 拦截，不泄漏内容。"""
    _, out, _, op = _make_fs(tmp_path)
    with pytest.raises(ToolError):
        await op.read_file(str(out / "secret.txt"))


@pytest.mark.asyncio
async def test_is_directory_outside_blocked(tmp_path):
    """A3：工作区外目录判定 -> 拦截（不得返回 True）。"""
    _, out, _, op = _make_fs(tmp_path)
    with pytest.raises(ToolError):
        await op.is_directory(str(out))


@pytest.mark.asyncio
async def test_exists_outside_blocked(tmp_path):
    """A4：工作区外存在性探测 -> 拦截（不得返回 True）。"""
    _, out, _, op = _make_fs(tmp_path)
    with pytest.raises(ToolError):
        await op.exists(str(out / "secret.txt"))


@pytest.mark.asyncio
async def test_sibling_prefix_probe_blocked(tmp_path):
    """S3：同前缀兄弟目录探测 -> 拦截（打爆 startswith 伪防御）。"""
    _, _, sib, op = _make_fs(tmp_path)
    with pytest.raises(ToolError):
        await op.exists(str(sib / "secret.txt"))
    with pytest.raises(ToolError):
        await op.is_directory(str(sib))


# ================= 符号链接越界 =================

@pytest.mark.asyncio
async def test_read_file_symlink_escape_blocked(tmp_path):
    """L1：文件软链读 -> 拦截，不泄漏目标内容。"""
    ws, out, _, op = _make_fs(tmp_path)
    link = ws / "link_file"
    link.symlink_to(out / "secret.txt")
    with pytest.raises(ToolError):
        await op.read_file(str(link))


@pytest.mark.asyncio
async def test_write_file_symlink_escape_blocked(tmp_path):
    """L2：文件软链写 -> 拦截，外部目标内容不变。"""
    ws, out, _, op = _make_fs(tmp_path)
    link = ws / "link_file"
    link.symlink_to(out / "secret.txt")
    before = (out / "secret.txt").read_text()
    with pytest.raises(ToolError):
        await op.write_file(str(link), "PWNED")
    assert (out / "secret.txt").read_text() == before


@pytest.mark.asyncio
async def test_read_parent_dir_symlink_escape_blocked(tmp_path):
    """L3：父目录软链读 -> 拦截。"""
    ws, out, _, op = _make_fs(tmp_path)
    (ws / "link_dir").symlink_to(out)
    with pytest.raises(ToolError):
        await op.read_file(str(ws / "link_dir" / "secret.txt"))


@pytest.mark.asyncio
async def test_write_parent_dir_symlink_escape_blocked(tmp_path):
    """L4：父目录软链写 -> 拦截，外部不落盘。"""
    ws, out, _, op = _make_fs(tmp_path)
    (ws / "link_dir").symlink_to(out)
    target = out / "linknew.txt"
    assert not target.exists()
    with pytest.raises(ToolError):
        await op.write_file(str(ws / "link_dir" / "linknew.txt"), "PWNED")
    assert not target.exists()


@pytest.mark.asyncio
async def test_write_dangling_symlink_blocked(tmp_path):
    """L5：悬空软链写（目标不存在）-> 拦截，不在外部创建目标。"""
    ws, out, _, op = _make_fs(tmp_path)
    (ws / "dangling").symlink_to(out / "pwned.txt")
    target = out / "pwned.txt"
    assert not target.exists()
    with pytest.raises(ToolError):
        await op.write_file(str(ws / "dangling"), "PWNED")
    assert not target.exists()


# ================= 侧信道 / 防泄漏 =================

@pytest.mark.asyncio
async def test_outside_probe_no_side_channel(tmp_path):
    """X1：存在/不存在的工作区外路径，系统侧错误原因一致，不可区分存在性。"""
    _, out, _, op = _make_fs(tmp_path)

    def system_reason(message: str, user_path: str) -> str:
        return message.replace(f"'{user_path}'", "<PATH>")

    reasons = []
    for name in ("secret.txt", "none.txt"):
        user_path = str(out / name)
        with pytest.raises(ToolError) as excinfo:
            await op.exists(user_path)
        reasons.append(system_reason(excinfo.value.message, user_path))

    assert reasons[0] == reasons[1], f"侧信道泄漏：{reasons}"


@pytest.mark.asyncio
async def test_boundary_error_does_not_leak_resolved_path(tmp_path):
    """越界错误信息不得泄漏解析后的真实路径（软链场景，输入 != 解析目标）。"""
    ws, out, _, op = _make_fs(tmp_path)
    link = ws / "link"
    link.symlink_to(out / "secret.txt")
    resolved_real = str(link.resolve())

    with pytest.raises(ToolError) as excinfo:
        await op.exists(str(link))

    assert resolved_real not in str(excinfo.value.message), (
        f"越界错误信息泄漏解析后真实路径 {resolved_real!r}: {excinfo.value.message}"
    )


# ================= 编辑器正常操作 =================

@pytest.mark.asyncio
async def test_editor_view_file_inside(tmp_path):
    """编辑器 view 工作区内文件 -> 返回内容。"""
    ws, _, _, _ = _make_fs(tmp_path)
    editor = StrReplaceEditor(workspace_root=ws)
    result = await editor.execute(command="view", path=str(ws / "in.txt"))
    assert "hello" in str(result)


@pytest.mark.asyncio
async def test_editor_create_file_inside(tmp_path):
    """编辑器 create 工作区内文件 -> 落盘且内容一致。"""
    ws, _, _, _ = _make_fs(tmp_path)
    editor = StrReplaceEditor(workspace_root=ws)
    target = ws / "created.txt"
    assert not target.exists()
    await editor.execute(command="create", path=str(target), file_text="CREATED")
    assert target.exists()
    assert target.read_text() == "CREATED"


@pytest.mark.asyncio
async def test_editor_str_replace_inside(tmp_path):
    """编辑器 str_replace 工作区内文件 -> 内容被替换。"""
    ws, _, _, _ = _make_fs(tmp_path)
    editor = StrReplaceEditor(workspace_root=ws)
    await editor.execute(
        command="str_replace",
        path=str(ws / "in.txt"),
        old_str="hello",
        new_str="hi",
    )
    assert (ws / "in.txt").read_text() == "hi\nworld"


@pytest.mark.asyncio
async def test_editor_view_directory_inside(tmp_path):
    """编辑器 view 工作区内目录 -> 纯 Python 列表（不拼 shell），返回条目。"""
    ws, _, _, _ = _make_fs(tmp_path)
    editor = StrReplaceEditor(workspace_root=ws)
    result = await editor.execute(command="view", path=str(ws))
    assert "in.txt" in str(result)


@pytest.mark.asyncio
async def test_editor_view_directory_does_not_follow_external_symlink(tmp_path):
    """目录列表不得跟随指向外部目录的软链（防穿透泄漏）。"""
    ws, out, _, _ = _make_fs(tmp_path)
    ext_dir = out / "escape_dir"
    ext_dir.mkdir()
    (ext_dir / "leak_me.txt").write_text("LEAK")
    (ws / "link_dir").symlink_to(ext_dir)

    editor = StrReplaceEditor(workspace_root=ws)
    result = str(await editor.execute(command="view", path=str(ws)))

    # 软链自身条目可出现；其外部目标内容不得出现
    assert "link_dir" in result
    assert "leak_me.txt" not in result


# ================= 编辑器越界 + ToolCollection 结构化错误 =================

@pytest.mark.asyncio
async def test_editor_view_outside_blocked(tmp_path):
    """编辑器 view 工作区外文件 -> 抛 ToolError。"""
    _, out, _, _ = _make_fs(tmp_path)
    editor = StrReplaceEditor(workspace_root=tmp_path / "workspace")
    with pytest.raises(ToolError):
        await editor.execute(command="view", path=str(out / "secret.txt"))


@pytest.mark.asyncio
async def test_editor_create_outside_blocked(tmp_path):
    """编辑器 create 工作区外文件 -> 抛 ToolError，外部不落盘。"""
    ws, out, _, _ = _make_fs(tmp_path)
    editor = StrReplaceEditor(workspace_root=ws)
    target = out / "created_out.txt"
    assert not target.exists()
    with pytest.raises(ToolError):
        await editor.execute(command="create", path=str(target), file_text="X")
    assert not target.exists()


@pytest.mark.asyncio
async def test_toolcollection_returns_structured_error(tmp_path):
    """ToolCollection 将越界 ToolError 转为 ToolFailure，结构化且不泄漏内容。"""
    ws, out, _, _ = _make_fs(tmp_path)
    editor = StrReplaceEditor(workspace_root=ws)
    collection = ToolCollection(editor)

    result = await collection.execute(
        name="str_replace_editor",
        tool_input={"command": "view", "path": str(out / "secret.txt")},
    )

    assert isinstance(result, ToolFailure)
    assert result.error is not None
    assert result.output is None
    assert "OUTER-SECRET" not in str(result)
    assert str(result).startswith("Error:")

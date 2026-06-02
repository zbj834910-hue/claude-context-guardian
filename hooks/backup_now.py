#!/usr/bin/env python3
"""
Context Guardian — PreCompact 钩子

在 Claude Code 执行 /compact 之前触发。
- 解析当前会话 jsonl
- 拼装结构化快照
- 写入项目级 CLAUDE.md（追加；保留最近 5 段）
- 写入全局 memory/（独立文件）
- 注入 systemMessage 告知 Claude 备份完成

**不**阻塞 /compact 的执行。
"""
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "shared"))
import utils


def build_snapshot(
    session_id: str,
    jsonl_path,
    project_dir: Path,
) -> tuple[str, str, str]:
    """
    拼装快照。
    返回 (claude_md_section, global_memory_filename, global_memory_content)
    """
    info = utils.estimate_tokens(jsonl_path) if jsonl_path else {"tokens": 0, "file_mb": 0.0, "user_msgs": 0, "asst_msgs": 0}
    rate = utils.usage_rate(info["tokens"])
    titles = utils.extract_titles(jsonl_path)
    last_prompts = utils.extract_last_user_prompts(jsonl_path, n=10)
    file_changes = utils.extract_file_changes(jsonl_path)
    first_prompt = utils.get_first_user_prompt(jsonl_path)
    ts = utils.now_iso()

    title = titles.get("custom") or titles.get("ai") or "未命名会话"

    # ---------- 项目级 CLAUDE.md 段（精简） ----------
    md_lines: list[str] = []
    md_lines.append(f"## 📦 会话快照 @ {ts}")
    md_lines.append("")
    md_lines.append(f"- **Session**: `{session_id[:8]}`")
    md_lines.append(f"- **标题**: {title}")
    md_lines.append(f"- **Tokens**: ~{info['tokens']:,} / {utils.TOKEN_LIMIT:,}（使用率 **{rate}%**）")
    md_lines.append(f"- **消息数**: {info['user_msgs']} 用户 / {info['asst_msgs']} 助手")
    md_lines.append(f"- **项目目录**: `{project_dir}`")
    if file_changes:
        md_lines.append("")
        md_lines.append("**最近改动的文件**（最多 10 个）：")
        for f in file_changes[-10:]:
            md_lines.append(f"- `{f}`")
    if last_prompts:
        md_lines.append("")
        md_lines.append("**最近任务摘要**（最多 10 条）：")
        for i, p in enumerate(last_prompts, 1):
            snippet = p[:200].replace("\n", " ")
            if len(p) > 200:
                snippet += "…"
            md_lines.append(f"{i}. {snippet}")
    claude_md_section = "\n".join(md_lines)

    # ---------- 全局 memory（独立文件，更详细） ----------
    mem_lines: list[str] = []
    mem_lines.append(f"# Memory: {title}")
    mem_lines.append("")
    mem_lines.append(f"- **创建时间**: {ts}")
    mem_lines.append(f"- **Session ID**: `{session_id}`")
    mem_lines.append(f"- **项目目录**: `{project_dir}`")
    mem_lines.append(f"- **Tokens 估算**: ~{info['tokens']:,}（使用率 {rate}%）")
    mem_lines.append(f"- **文件**: {info['file_mb']} MB / {info['user_msgs']} 用户 / {info['asst_msgs']} 助手")
    if first_prompt:
        mem_lines.append("")
        mem_lines.append("## 任务起源")
        mem_lines.append("")
        mem_lines.append(first_prompt[:600])
    if file_changes:
        mem_lines.append("")
        mem_lines.append("## 最近改动的文件")
        mem_lines.append("")
        for f in file_changes[-30:]:
            mem_lines.append(f"- `{f}`")
    if last_prompts:
        mem_lines.append("")
        mem_lines.append("## 最近的对话（最多 10 条）")
        mem_lines.append("")
        for i, p in enumerate(last_prompts, 1):
            mem_lines.append(f"### {i}. {p[:80]}{'…' if len(p) > 80 else ''}")
            mem_lines.append("")
            mem_lines.append(f"```")
            mem_lines.append(p[:1500])
            mem_lines.append("```")
            mem_lines.append("")
    global_memory_content = "\n".join(mem_lines)

    # 文件名
    ts_compact = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_title = "".join(c if c.isalnum() or c in "-_." else "_" for c in title)[:40] or "session"
    global_memory_filename = f"{ts_compact}-{session_id[:8]}-{safe_title}.md"

    return claude_md_section, global_memory_filename, global_memory_content


def main() -> None:
    try:
        event = utils.read_stdin_event()
        session_id = event.get("session_id")
        project_dir = utils.get_project_dir()
        jsonl_path = utils.get_jsonl_path(session_id, cwd=project_dir.as_posix())

        if not jsonl_path or not jsonl_path.exists():
            utils.log(f"backup_now: no jsonl found for {session_id}")
            utils.emit(
                system_message="[Context Guardian] 找不到对应 jsonl 文件，跳过备份。请确认 session id 正确。",
                exit_code=0,
            )
            return

        section, filename, mem_content = build_snapshot(session_id, jsonl_path, project_dir)

        # 写入项目 CLAUDE.md
        utils.write_claude_md(project_dir, section)

        # 写入全局 memory
        mem_path = utils.write_global_memory(filename, mem_content)

        summary = (
            f"[Context Guardian] 备份完成\n"
            f"- 会话: {session_id[:8]}\n"
            f"- 项目 CLAUDE.md: ✅ 已追加新快照\n"
            f"- 全局 memory: `{mem_path.name if mem_path else '失败'}`\n"
            f"- 时间: {utils.now_iso()}\n\n"
            f"现在可以安全执行 `/compact`。压缩后我会从 CLAUDE.md 和 memory/ 加载历史。"
        )
        utils.log(f"backup_now: success for {session_id}, mem={mem_path}")
        utils.emit(system_message=summary, exit_code=0)
    except Exception as e:
        utils.log(f"backup_now error: {e}\n{traceback.format_exc()}", level="error")
        # fail-soft：备份失败也放行 /compact
        utils.emit(
            system_message=f"[Context Guardian] 备份失败: {e}。/compact 仍可继续执行。",
            exit_code=0,
        )


if __name__ == "__main__":
    main()

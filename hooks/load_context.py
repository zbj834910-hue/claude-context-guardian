#!/usr/bin/env python3
"""
Context Guardian — SessionStart 钩子

在每个 Claude Code 会话开始时触发。
1. 估算当前会话 jsonl 规模
2. 注入项目级 CLAUDE.md 关键摘要 + 全局 memory
3. 告知 Claude 当前会话规模与防护状态
"""
import sys
import traceback
from pathlib import Path

# 把 shared/ 加进 sys.path
sys.path.insert(0, str(Path(__file__).parent / "shared"))
import utils


def read_head(path: Path, max_lines: int = 60) -> str:
    """读文件前 max_lines 行。失败返回空字符串。"""
    try:
        if not path or not path.exists():
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = []
            for i, line in enumerate(f):
                if i >= max_lines:
                    break
                lines.append(line.rstrip())
            return "\n".join(lines)
    except Exception:
        return ""


def list_recent_memory(n: int = 5) -> list[Path]:
    """列出全局 memory 下最近 n 个 .md 文件（按修改时间倒序）。"""
    try:
        mem_dir = utils.GLOBAL_MEMORY_DIR
        if not mem_dir.exists():
            return []
        files = sorted(mem_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        return files[:n]
    except Exception:
        return []


def build_context_block(project_dir: Path, jsonl_path) -> str:
    """
    拼装注入到 Claude 上下文的 systemMessage。
    """
    # 1. 会话规模
    info = utils.estimate_tokens(jsonl_path) if jsonl_path else {"tokens": 0, "file_mb": 0.0, "user_msgs": 0, "asst_msgs": 0}
    rate = utils.usage_rate(info["tokens"])
    tokens = info["tokens"]
    file_mb = info["file_mb"]
    user_msgs = info["user_msgs"]
    asst_msgs = info["asst_msgs"]

    # 2. 项目级 CLAUDE.md
    claude_md = project_dir / "CLAUDE.md"
    project_claude_head = read_head(claude_md, max_lines=60)

    # 3. 全局 memory 最近 3 个
    mem_files = list_recent_memory(n=3)
    mem_summaries = []
    for f in mem_files:
        head = read_head(f, max_lines=40)
        if head.strip():
            mem_summaries.append(f"### `{f.name}`\n{head}")

    # 4. 拼装
    lines: list[str] = []
    lines.append("## 🛡️ Context Guardian 已启用")
    lines.append("")
    lines.append(f"**会话规模**: ~{tokens:,} tokens ({file_mb} MB) | 使用率 **{rate}%** | {user_msgs} 用户消息 / {asst_msgs} 助手消息")
    lines.append(f"**项目目录**: `{project_dir}`")
    lines.append("")
    if rate >= utils.THRESHOLD_RED:
        lines.append(f"⚠️ **高危**：使用率 ≥ {utils.THRESHOLD_RED}%，请在每次新输入前考虑执行 `/compact`")
    elif rate >= utils.THRESHOLD_YELLOW:
        lines.append(f"💡 **注意**：使用率 ≥ {utils.THRESHOLD_YELLOW}%，建议适时 `/compact`")
    else:
        lines.append("✅ 上下文健康")
    lines.append("")

    if project_claude_head.strip():
        lines.append("---")
        lines.append("")
        lines.append(f"### 📄 项目 CLAUDE.md（前 60 行，文件: `{claude_md.name}`）")
        lines.append("")
        lines.append("```markdown")
        lines.append(project_claude_head)
        lines.append("```")
        lines.append("")

    if mem_summaries:
        lines.append("---")
        lines.append("")
        lines.append("### 🧠 全局 memory（最近 3 个）")
        lines.append("")
        lines.extend(mem_summaries)
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("**防护规则**：")
    lines.append("- 每次 PreCompact 会自动备份会话快照到 CLAUDE.md + memory/")
    lines.append("- token 使用率 ≥ 90% 时输入会被硬拦截（提示执行 `/compact`）")
    lines.append("- 关键决策请写入 CLAUDE.md，方便跨会话续接")
    return "\n".join(lines)


def main() -> None:
    try:
        event = utils.read_stdin_event()
        session_id = event.get("session_id")
        project_dir = utils.get_project_dir()
        jsonl_path = utils.get_jsonl_path(session_id, cwd=project_dir.as_posix())
        block = build_context_block(project_dir, jsonl_path)
        utils.log(f"SessionStart: session={session_id} cwd={project_dir} jsonl={jsonl_path}")
        utils.emit(system_message=block, exit_code=0)
    except Exception as e:
        utils.log(f"SessionStart error: {e}\n{traceback.format_exc()}", level="error")
        # fail-soft：不要让 SessionStart 失败阻塞整个会话
        utils.emit(system_message="", exit_code=0)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Context Guardian — 归档工具

不挂到 hooks.json，是 CLI 工具。

用法：
    python3 archiver.py <session_id> [--cwd <project_dir>]

作用：
1. 解析 .jsonl → 完整可读 markdown
2. 写入：
   - <archives_dir>/<timestamp>-<sid8>-full.md（完整对话）
   - <project_dir>/CLAUDE.md（追加"项目交接书"段，不重复 PreCompact 快照）
   - ~/.claude/memory/<timestamp>-<sid8>-handoff.md（全局 handoff）

设计目标：让用户能从一份交接书"无缝"续上一个已爆掉的会话。
"""
import argparse
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

# 允许直接 `python3 archiver.py` 跑
sys.path.insert(0, str(Path(__file__).parent / "shared"))
import utils


def render_full_markdown(session_id: str, jsonl_path: Path, project_dir: Path) -> str:
    """把 jsonl 渲染成完整 markdown 对话。"""
    info = utils.estimate_tokens(jsonl_path)
    rate = utils.usage_rate(info["tokens"])
    titles = utils.extract_titles(jsonl_path)
    title = titles.get("custom") or titles.get("ai") or "未命名会话"
    ts = utils.now_iso()

    lines: list[str] = []
    lines.append(f"# 完整会话归档：{title}")
    lines.append("")
    lines.append(f"- **Session ID**: `{session_id}`")
    lines.append(f"- **项目目录**: `{project_dir}`")
    lines.append(f"- **归档时间**: {ts}")
    lines.append(f"- **Tokens 估算**: ~{info['tokens']:,}（使用率 {rate}%）")
    lines.append(f"- **消息数**: {info['user_msgs']} 用户 / {info['asst_msgs']} 助手")
    lines.append(f"- **文件大小**: {info['file_mb']} MB")
    lines.append("")
    lines.append("---")
    lines.append("")

    # 解析 user 和 assistant
    with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                ev = __import__("json").loads(line)
            except Exception:
                continue
            t = ev.get("type")
            ts_line = (ev.get("timestamp") or "")[:19]
            if t == "user":
                msg = ev.get("message", {})
                content = msg.get("content", "")
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    parts = []
                    for c in content:
                        if isinstance(c, dict) and c.get("type") == "text":
                            parts.append(c.get("text", ""))
                        elif isinstance(c, dict) and c.get("type") == "tool_result":
                            result = c.get("content", "")
                            if isinstance(result, str):
                                parts.append(f"[Tool Result]\n{result[:1500]}")
                            else:
                                parts.append(f"[Tool Result] {str(result)[:1500]}")
                    text = "\n".join(parts)
                else:
                    text = ""
                if not text.strip():
                    continue
                # 过滤本地命令噪音
                if text.strip().startswith("<local-command"):
                    continue
                lines.append(f"\n## 👤 用户 @ {ts_line}")
                lines.append("")
                lines.append(text[:8000])  # 防止单条过大
                lines.append("")
            elif t == "assistant":
                msg = ev.get("message", {})
                content = msg.get("content", "")
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    parts = []
                    for c in content:
                        if isinstance(c, dict) and c.get("type") == "text":
                            parts.append(c.get("text", ""))
                        elif isinstance(c, dict) and c.get("type") == "tool_use":
                            name = c.get("name", "?")
                            inp = c.get("input", {})
                            inp_str = str(inp)[:500]
                            parts.append(f"\n[Tool: {name}]\n```json\n{inp_str}\n```\n")
                    text = "\n".join(parts)
                else:
                    text = ""
                if not text.strip():
                    continue
                lines.append(f"\n## 🤖 助手 @ {ts_line}")
                lines.append("")
                lines.append(text[:8000])
                lines.append("")

    return "\n".join(lines)


def build_handoff_section(session_id: str, jsonl_path: Path, project_dir: Path) -> str:
    """
    拼一份"项目交接书" markdown 段，写入 CLAUDE.md。
    包含：项目背景、已完成、关键决策/产物、待办、关键文件位置。
    """
    info = utils.estimate_tokens(jsonl_path)
    titles = utils.extract_titles(jsonl_path)
    title = titles.get("custom") or titles.get("ai") or "未命名会话"
    first_prompt = utils.get_first_user_prompt(jsonl_path)
    last_prompts = utils.extract_last_user_prompts(jsonl_path, n=10)
    file_changes = utils.extract_file_changes(jsonl_path)
    ts = utils.now_iso()

    lines: list[str] = []
    lines.append(f"## 🔁 项目交接书（Context Guardian 自动生成）")
    lines.append("")
    lines.append(f"> 生成于 {ts} | 源会话: `{session_id[:8]}` | 原项目: {title}")
    lines.append("")
    lines.append("### 任务起源")
    lines.append("")
    if first_prompt:
        lines.append(first_prompt[:1000])
    else:
        lines.append("（未能从历史中提取到首条用户输入）")
    lines.append("")

    if file_changes:
        lines.append("### 实际产出的文件（来自 file-history-snapshot）")
        lines.append("")
        for f in file_changes[:50]:
            lines.append(f"- `{f}`")
        lines.append("")

    if last_prompts:
        lines.append("### 最近的对话方向（用于续接）")
        lines.append("")
        for i, p in enumerate(last_prompts, 1):
            snippet = p[:200].replace("\n", " ")
            if len(p) > 200:
                snippet += "…"
            lines.append(f"{i}. {snippet}")
        lines.append("")

    lines.append("### 续接指南")
    lines.append("")
    lines.append(f"1. **先读本文件（`{project_dir.name}/CLAUDE.md`）了解全貌**")
    lines.append(f"2. 原始完整对话在 `~/.claude/context-guardian/archives/` 下")
    lines.append(f"3. 全局 handoff 在 `~/.claude/memory/` 下")
    lines.append(f"4. 开始新会话时，第一句告诉 Claude \"接着 <session_id 前 8 位> 的工作继续\"")
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Context Guardian — 归档爆掉的会话")
    parser.add_argument("session_id", help="会话 id（8 位或完整 UUID）")
    parser.add_argument("--cwd", help="项目目录，默认为当前目录")
    parser.add_argument("--no-full", action="store_true", help="不生成完整对话归档（默认生成）")
    args = parser.parse_args()

    try:
        session_id = args.session_id
        project_dir = Path(args.cwd).resolve() if args.cwd else Path.cwd().resolve()
        jsonl_path = utils.get_jsonl_path(session_id, cwd=project_dir.as_posix())
        if not jsonl_path or not jsonl_path.exists():
            # 兜底：尝试只用前 8 位
            short = session_id[:8]
            for p in (Path.home() / ".claude" / "projects").glob(f"*/{short}*.jsonl"):
                jsonl_path = p
                session_id = p.stem
                break

        if not jsonl_path or not jsonl_path.exists():
            print(f"❌ 找不到 session_id={session_id} 对应的 .jsonl 文件", file=sys.stderr)
            return 1

        print(f"📂 找到 jsonl: {jsonl_path}")
        info = utils.estimate_tokens(jsonl_path)
        print(f"📊 估算: {info['tokens']:,} tokens / {info['file_mb']} MB / {info['user_msgs']} 用户消息")

        ts_compact = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

        # 1) 完整归档
        if not args.no_full:
            full_md = render_full_markdown(session_id, jsonl_path, project_dir)
            utils.ARCHIVES_DIR.mkdir(parents=True, exist_ok=True)
            full_path = utils.ARCHIVES_DIR / f"{ts_compact}-{session_id[:8]}-full.md"
            full_path.write_text(full_md, encoding="utf-8")
            print(f"✅ 完整对话归档: {full_path} ({len(full_md.encode('utf-8')) / 1024 / 1024:.1f} MB)")

        # 2) 项目级 CLAUDE.md 交接书
        handoff = build_handoff_section(session_id, jsonl_path, project_dir)
        utils.write_claude_md(project_dir, handoff)
        print(f"✅ 项目 CLAUDE.md 交接书: {project_dir}/CLAUDE.md")

        # 3) 全局 memory handoff
        mem_path = utils.write_global_memory(
            f"{ts_compact}-{session_id[:8]}-handoff.md",
            handoff,
        )
        if mem_path:
            print(f"✅ 全局 memory: {mem_path}")

        print()
        print("🎉 归档完成。建议：")
        print(f"   1. 关闭当前会话（如果还在用）")
        print(f"   2. `cd \"{project_dir}\"`")
        print(f"   3. `claude` 开新会话")
        print(f"   4. 第一句: \"接着 {session_id[:8]} 的工作继续（先读 CLAUDE.md）\"")
        return 0
    except Exception as e:
        print(f"❌ 归档失败: {e}\n{traceback.format_exc()}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

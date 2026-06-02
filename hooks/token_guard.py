#!/usr/bin/env python3
"""
Context Guardian — UserPromptSubmit 钩子

在每次用户输入提交前触发。
- < 75%：静默通过
- 75-89%：提示执行 /compact
- ≥ 90%：硬拦截（exit 2），告知用户必须先 /compact

注意：用户输入包含 /compact 时，本钩子放行（让 PreCompact 先做备份）。
"""
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "shared"))
import utils


def extract_user_text(event: dict) -> str:
    """从事件中拿用户原始文本。"""
    # 文档里字段是 user_prompt
    text = event.get("user_prompt") or event.get("prompt") or ""
    if isinstance(text, str):
        return text
    # 兜底
    msg = event.get("message", {})
    content = msg.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text":
                return c.get("text", "")
    return ""


def main() -> None:
    try:
        event = utils.read_stdin_event()
        session_id = event.get("session_id")
        user_text = extract_user_text(event)
        project_dir = utils.get_project_dir()
        jsonl_path = utils.get_jsonl_path(session_id, cwd=project_dir.as_posix())

        # /compact 命令放行：让 PreCompact 先跑
        if "/compact" in user_text.lower() or user_text.strip().startswith("/compact"):
            utils.log(f"token_guard: bypass for /compact, session={session_id}")
            utils.emit(system_message="", exit_code=0)
            return

        info = utils.estimate_tokens(jsonl_path) if jsonl_path else {"tokens": 0, "file_mb": 0.0, "user_msgs": 0, "asst_msgs": 0}
        rate = utils.usage_rate(info["tokens"])
        tokens = info["tokens"]

        if rate >= utils.THRESHOLD_RED:
            msg = (
                f"🚨 **上下文硬拦截**：当前使用率 **{rate}%** (~{tokens:,} tokens)\n\n"
                f"已达到危险阈值（≥{utils.THRESHOLD_RED}%），**必须先执行 `/compact` 压缩上下文**，"
                f"否则下一次请求很可能失败。\n\n"
                f"**建议步骤**：\n"
                f"1. 输入 `/compact`（Context Guardian 会自动备份会话到 CLAUDE.md 和 memory/）\n"
                f"2. 压缩后会自动恢复\n\n"
                f"如果需要彻底清空，请开启新会话（先读 CLAUDE.md 即可续上工作）。"
            )
            utils.log(f"token_guard: HARD BLOCK at {rate}%, session={session_id}")
            # exit 2 = 阻塞事件，stderr 反馈给 Claude
            print(msg, file=sys.stderr)
            sys.exit(2)

        if rate >= utils.THRESHOLD_YELLOW:
            msg = (
                f"⚠️ 上下文使用率 **{rate}%** (~{tokens:,} tokens)。"
                f"建议在接下来几轮输入前执行 `/compact`，避免到 {utils.THRESHOLD_RED}% 触发硬拦截。"
            )
            utils.log(f"token_guard: warn at {rate}%, session={session_id}")
            utils.emit(system_message=msg, exit_code=0)
            return

        # 静默通过
        utils.emit(system_message="", exit_code=0)
    except Exception as e:
        utils.log(f"token_guard error: {e}\n{traceback.format_exc()}", level="error")
        utils.emit(system_message="", exit_code=0)


if __name__ == "__main__":
    main()

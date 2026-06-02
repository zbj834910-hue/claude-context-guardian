"""
Context Guardian — 共享工具模块

提供：
- 从 stdin 读 hook 事件数据
- 在 ~/.claude/projects/ 下定位会话 .jsonl
- 估算 token 数、解析用户输入、文件修改、AI 标题
- 把快照写入项目级 CLAUDE.md（去重旧快照）和全局 memory/
- 统一 JSON 输出协议（approve / block / soft）
- 写结构化日志

所有外部依赖：仅 Python 标准库。
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# ============================================================================
# 阈值与常量（可调）
# ============================================================================

# token 使用率阈值（百分比）
THRESHOLD_YELLOW = 75   # 黄区：仅提示
THRESHOLD_RED = 90      # 红区：硬拦截

# 上下文窗口上限（按 Opus 4.8 1M 算；如用 Sonnet 4.6 1M 也适用）
TOKEN_LIMIT = 1_000_000

# token 估算公式（按 jsonl 文件大小反推 Claude 实际 token 数）
# 经验值：实测 11.5MB jsonl 实际占用约 262K tokens（爆掉前最后请求 361841）
# → 比例 ≈ 262144 / 12,066,816 chars ≈ 0.022 tokens/char
# jsonl 含大量结构化数据（JSON 包装、键名、时间戳等），真实文本比例小
# 取保守值 0.05 tokens/char（向上偏安全，提前触发拦截）
TOKEN_RATIO = 0.05

# CLAUDE.md 保留最近多少段会话快照
CLAUDE_MD_KEEP_SNAPSHOTS = 5

# 全局 memory 目录
GLOBAL_MEMORY_DIR = Path.home() / ".claude" / "memory"

# 归档目录
ARCHIVES_DIR = Path.home() / ".claude" / "context-guardian" / "archives"

# 日志目录
LOGS_DIR = Path.home() / ".claude" / "context-guardian" / "logs"


# ============================================================================
# Hook 事件数据（stdin）— 模块级缓存
# ============================================================================

# stdin 只能读一次。模块级缓存保证多次调用都拿到同一份数据。
_STDIN_CACHE: dict | None = None


def read_stdin_event(force: bool = False) -> dict:
    """从 stdin 读取 hook 事件 JSON。结果缓存以供同进程内多次访问。

    force=True 时强制重读（用于 stdin 数据被外部进程替换的场景；一般用不到）。
    """
    global _STDIN_CACHE
    if _STDIN_CACHE is not None and not force:
        return _STDIN_CACHE
    try:
        _STDIN_CACHE = json.load(sys.stdin)
    except Exception:
        _STDIN_CACHE = {}
    return _STDIN_CACHE


def get_session_id() -> str | None:
    """从 stdin 事件中获取 session_id。"""
    return read_stdin_event().get("session_id")


def get_project_dir() -> Path:
    """从 stdin 事件中获取项目目录（cwd），兜底为当前工作目录。

    优先用 stdin 里的 cwd。如果 stdin 里没有 cwd 或 cwd 为空，再用 os.getcwd()。
    """
    event = read_stdin_event()
    cwd = event.get("cwd")
    if cwd and isinstance(cwd, str) and cwd.strip():
        return Path(cwd).resolve()
    return Path(os.getcwd()).resolve()


# ============================================================================
# 会话文件定位
# ============================================================================

def _slugify_cwd(cwd: str) -> str:
    """
    Claude Code 把 cwd 转成项目目录名的规则：
    路径里的 `/` 替换为 `-`，去掉前导 `-`，每段里再把 `:` 替换为 `-`。
    例：/Users/zbj/Desktop/工作/ClaudeCode/PDR
       -> -Users-zbj-Desktop----ClaudeCode-PDR
    """
    # 先把路径分隔符替换为 -
    s = cwd.replace("/", "-")
    # 把 : 替换为 -（Windows 盘符）
    s = s.replace(":", "-")
    # 去掉前导 -
    s = s.lstrip("-")
    return s


def get_jsonl_path(session_id: str, cwd: str | None = None) -> Path | None:
    """
    定位会话对应的 .jsonl 文件。
    会扫描 ~/.claude/projects/ 下所有子目录，直到找到名为 <session_id>.jsonl 的文件。
    """
    if not session_id:
        return None
    projects_dir = Path.home() / ".claude" / "projects"
    if not projects_dir.exists():
        return None
    # 直接用 cwd 推导
    if cwd is None:
        cwd = get_project_dir().as_posix()
    slug = _slugify_cwd(cwd)
    candidate = projects_dir / slug / f"{session_id}.jsonl"
    if candidate.exists():
        return candidate
    # 兜底：扫一遍（兼容某些边缘路径）
    for path in projects_dir.glob(f"*/{session_id}.jsonl"):
        return path
    return None


# ============================================================================
# JSONL 解析与信息提取
# ============================================================================

def parse_jsonl(jsonl_path: Path, types: list[str] | None = None) -> list[dict]:
    """逐行读 jsonl，按 types 过滤。返回事件列表。"""
    if not jsonl_path or not jsonl_path.exists():
        return []
    result = []
    try:
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if types is None or obj.get("type") in types:
                    result.append(obj)
    except Exception as e:
        log(f"parse_jsonl error: {e}", level="error")
    return result


def estimate_tokens(jsonl_path: Path) -> dict:
    """
    估算 jsonl 对应的 token 数。
    返回 {tokens, file_mb, user_msgs, asst_msgs, total_chars}
    """
    if not jsonl_path or not jsonl_path.exists():
        return {"tokens": 0, "file_mb": 0.0, "user_msgs": 0, "asst_msgs": 0, "total_chars": 0}
    total_chars = 0
    user_msgs = 0
    asst_msgs = 0
    try:
        with open(jsonl_path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                total_chars += len(chunk)
        # 再走一遍 jsonl 计消息数（小文件没事，大文件可优化）
        with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = obj.get("type")
                if t == "user":
                    user_msgs += 1
                elif t == "assistant":
                    asst_msgs += 1
    except Exception as e:
        log(f"estimate_tokens error: {e}", level="error")
    tokens = int(total_chars * TOKEN_RATIO)
    return {
        "tokens": tokens,
        "file_mb": round(total_chars / 1024 / 1024, 2),
        "user_msgs": user_msgs,
        "asst_msgs": asst_msgs,
        "total_chars": total_chars,
    }


def usage_rate(tokens: int) -> float:
    """使用率百分比。"""
    return round(tokens / TOKEN_LIMIT * 100, 1) if TOKEN_LIMIT else 0.0


def extract_last_user_prompts(jsonl_path: Path, n: int = 10) -> list[str]:
    """
    提取最近 n 条用户原始输入（last-prompt 类型最接近"用户输入"语义）。
    兼容从 user 消息里取 text 字段。
    """
    if not jsonl_path or not jsonl_path.exists():
        return []
    prompts: list[str] = []
    # 优先用 last-prompt（Claude Code 写得很干净）
    last_prompts = parse_jsonl(jsonl_path, types=["last-prompt"])
    for ev in last_prompts:
        text = ev.get("lastPrompt") or ev.get("message") or ev.get("content") or ""
        if isinstance(text, str) and text.strip():
            prompts.append(text.strip())
    if prompts:
        return prompts[-n:]
    # 兜底：user 类型
    users = parse_jsonl(jsonl_path, types=["user"])
    for ev in users:
        msg = ev.get("message", {})
        content = msg.get("content", "")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = ""
            for c in content:
                if isinstance(c, dict) and c.get("type") == "text":
                    text = c.get("text", "")
                    break
        else:
            text = ""
        if text.strip():
            prompts.append(text.strip())
    return prompts[-n:]


def extract_file_changes(jsonl_path: Path) -> list[str]:
    """从 file-history-snapshot 提取最近修改过的文件路径。"""
    if not jsonl_path or not jsonl_path.exists():
        return []
    snapshots = parse_jsonl(jsonl_path, types=["file-history-snapshot"])
    files: list[str] = []
    seen: set[str] = set()
    for ev in snapshots:
        attachment = ev.get("attachment", {})
        if not isinstance(attachment, dict):
            continue
        content = attachment.get("content", {})
        if not isinstance(content, dict):
            continue
        for f in content.get("files", []):
            p = f.get("path") if isinstance(f, dict) else None
            if p and p not in seen:
                seen.add(p)
                files.append(p)
    return files


def extract_titles(jsonl_path: Path) -> dict:
    """提取 ai-title 和 custom-title。"""
    if not jsonl_path or not jsonl_path.exists():
        return {"ai": "", "custom": ""}
    out = {"ai": "", "custom": ""}
    events = parse_jsonl(jsonl_path, types=["ai-title", "custom-title"])
    for ev in events:
        t = ev.get("type")
        # 不同版本字段名可能不同，做兼容
        if t == "ai-title":
            out["ai"] = (
                ev.get("aiTitle")
                or ev.get("title")
                or ev.get("message")
                or (ev.get("attachment", {}) or {}).get("title", "")
                or ""
            )
        elif t == "custom-title":
            out["custom"] = (
                ev.get("customTitle")
                or ev.get("title")
                or ev.get("message")
                or (ev.get("attachment", {}) or {}).get("title", "")
                or ""
            )
    return out


def get_first_user_prompt(jsonl_path: Path) -> str:
    """首条用户消息（用于 handoff 写"项目背景"）。"""
    if not jsonl_path or not jsonl_path.exists():
        return ""
    users = parse_jsonl(jsonl_path, types=["user"])
    for ev in users:
        msg = ev.get("message", {})
        content = msg.get("content", "")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            for c in content:
                if isinstance(c, dict) and c.get("type") == "text":
                    text = c.get("text", "")
                    break
        if text.strip() and not text.startswith("<local-command"):
            return text.strip()
    return ""


# ============================================================================
# 文件写入
# ============================================================================

def write_claude_md(project_dir: Path, section_markdown: str, marker: str = "## 📦 会话快照") -> None:
    """
    追加一段会话快照到项目级 CLAUDE.md。
    - 若文件不存在则创建
    - 已有 N 段快照时删除最旧的（保留最近 CLAUDE_MD_KEEP_SNAPSHOTS 段）
    - 自动避免连续重复（完全相同的快照只保留一份）
    """
    if not project_dir:
        return
    claude_md = project_dir / "CLAUDE.md"
    try:
        if claude_md.exists():
            content = claude_md.read_text(encoding="utf-8", errors="replace")
        else:
            content = f"# {project_dir.name}\n\n> 由 Context Guardian 维护\n\n"

        # 去重：如果最后一段与新内容完全相同，跳过
        if section_markdown.strip() and section_markdown.strip() in content:
            log(f"write_claude_md: skip duplicate snapshot for {project_dir.name}")
            return

        # 找到所有 marker 出现的位置
        lines = content.split("\n")
        marker_indices = [i for i, ln in enumerate(lines) if ln.startswith(marker)]
        # 保留最近 KEEP_SNAPSHOTS 段
        if len(marker_indices) > CLAUDE_MD_KEEP_SNAPSHOTS:
            # 找出要删除的最旧的那一段
            to_remove = len(marker_indices) - CLAUDE_MD_KEEP_SNAPSHOTS
            # 从前向后逐段删除
            new_lines = lines[:]
            removed = 0
            i = 0
            while removed < to_remove and i < len(new_lines):
                if new_lines[i].startswith(marker):
                    # 找到下一段 marker 起点
                    j = i + 1
                    while j < len(new_lines) and not new_lines[j].startswith("## "):
                        j += 1
                    del new_lines[i:j]
                    removed += 1
                else:
                    i += 1
            content = "\n".join(new_lines).rstrip() + "\n"

        # 追加
        if not content.endswith("\n"):
            content += "\n"
        content += "\n" + section_markdown.strip() + "\n"
        claude_md.write_text(content, encoding="utf-8")
        log(f"write_claude_md: wrote snapshot to {claude_md}")
    except Exception as e:
        log(f"write_claude_md error: {e}\n{traceback.format_exc()}", level="error")


def write_global_memory(filename: str, content: str) -> Path | None:
    """写一份到全局 memory 目录。返回写入路径。"""
    try:
        GLOBAL_MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        path = GLOBAL_MEMORY_DIR / filename
        path.write_text(content, encoding="utf-8")
        log(f"write_global_memory: wrote {path}")
        return path
    except Exception as e:
        log(f"write_global_memory error: {e}", level="error")
        return None


# ============================================================================
# 统一输出协议
# ============================================================================

def emit(
    *,
    system_message: str = "",
    exit_code: int = 0,
    extra: dict[str, Any] | None = None,
) -> None:
    """
    输出钩子结果到 stdout 并以 exit_code 退出。
    - exit 0 + 空 systemMessage：静默通过
    - exit 0 + systemMessage：注入到 Claude 上下文，不阻塞
    - exit 2 + systemMessage：阻塞（仅 PreCompact/Stop 等阻塞事件有效）
    """
    out: dict[str, Any] = {
        "continue": True,
        "suppressOutput": False,
    }
    if system_message:
        out["systemMessage"] = system_message
    if extra:
        out.update(extra)
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(exit_code)


# ============================================================================
# 日志
# ============================================================================

def log(message: str, level: str = "info") -> None:
    """写一条结构化日志到 logs/。失败时静默。"""
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        log_file = LOGS_DIR / f"{ts[:8]}.log"
        with open(log_file, "a", encoding="utf-8") as f:
            ts_full = datetime.now(timezone.utc).isoformat()
            f.write(f"[{ts_full}] [{level.upper()}] {message}\n")
    except Exception:
        # 静默失败
        pass


# ============================================================================
# 工具：当前时间
# ============================================================================

def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

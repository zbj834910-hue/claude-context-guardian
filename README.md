# Context Guardian Plugin

永久解决 Claude Code "上下文窗口爆掉" 问题的三层防护 plugin。

## 三层防护

| 层 | 触发 | 钩子脚本 | 行为 |
|----|------|----------|------|
| **预防** | `UserPromptSubmit`（每次输入） | `token_guard.py` | 估算 token 使用率，≥75% 提示，≥90% **硬拦截** |
| **预防** | `SessionStart`（会话开始） | `load_context.py` | 注入 CLAUDE.md + memory 历史摘要，让 Claude 自动续上 |
| **检测** | `PreCompact`（`/compact` 之前） | `backup_now.py` | 自动备份关键信息到 CLAUDE.md 和 `~/.claude/memory/`，再让 /compact 执行 |
| **恢复** | 命令行（一次急救） | `archiver.py <session_id>` | 解析 jsonl → 生成完整可读 Markdown + 项目级 CLAUDE.md 交接书 |

## 安装

在 `~/.claude/settings.json` 的 `enabledPlugins` 块追加：

```json
"enabledPlugins": {
  "context-guardian@local": true
}
```

`local` marketplace 会自动发现 `~/.claude/plugins/context-guardian/`。

## 重启生效

`hooks` 在会话开始时加载，所以需要：

```bash
exit   # 退出当前会话
claude # 重新进入
```

用 `claude --debug` 或 `/hooks` 验证。

## 阈值

可在 `hooks/shared/utils.py` 顶部调整：

```python
THRESHOLD_YELLOW = 75   # 黄区：提示
THRESHOLD_RED = 90      # 红区：硬拦截
TOKEN_LIMIT = 1_000_000 # 1M 上下文
```

## 卸载

```bash
# 1. 关闭插件
# settings.json -> enabledPlugins.context-guardian@local = false
# 2. 删除文件
rm -rf ~/.claude/plugins/context-guardian
# 3. 重启 Claude Code
```

## 目录结构

```
context-guardian/
├── .claude-plugin/
│   └── plugin.json
├── hooks/
│   ├── hooks.json
│   ├── load_context.py
│   ├── token_guard.py
│   ├── backup_now.py
│   ├── archiver.py
│   └── shared/
│       └── utils.py
├── logs/                  # 自动生成
└── README.md
```

## 依赖

仅 Python 3.8+ 标准库，零外部依赖。

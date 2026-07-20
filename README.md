# ai-session-backup

每 15 分钟备份本机 **Claude Code / Codex / Kimi Code** 三个 CLI 的会话输入输出历史，
每个会话一个文件（原始 `jsonl` + 可读 `.md`），用于 Warp / VSCode 崩溃后找回各窗口的对话记录。

## 原理

三个工具本身就把完整会话历史写在磁盘上，本工具只做集中同步、可读化和自动清理，
不抓终端屏幕，不需要任何系统权限。

| 工具 | 源 | 备份位置 |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | `data/claude/<项目>/<会话>.jsonl` + `.md` |
| Codex | `~/.codex/sessions/**/rollout-*.jsonl` | `data/codex/<rollout>.jsonl` + `.md` |
| Kimi Code | `~/.kimi-code/sessions/*/session_*/agents/*/wire.jsonl` | `data/kimi/<工作区>/<会话>__<agent>.jsonl` + `.md` |

## 清理规则（每轮同步后执行）

- 源会话文件 **7 天无更新**（mtime，可用 `--stale-days` 调整）→ 删除备份
- 会话所属 **worktree / 项目目录已不存在** → 删除备份
- 源文件本身已被删除 → 删除备份
- cwd 解析失败时只按第一条规则清理（保守，不误删）

有意**不**检测「窗口关闭」：崩溃时窗口也会关闭，这时删除备份就失去了崩溃保护的意义。
7 天无更新的会话会被自动清掉，备份目录不会无限增长。

## 安装（launchd 定时任务）

```sh
mkdir -p ~/toolworkspcac/ai-session-backup/logs
cp ~/toolworkspcac/ai-session-backup/com.wendylin.session-backup.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.wendylin.session-backup.plist
# 立即触发一次验证：
launchctl kickstart gui/$(id -u)/com.wendylin.session-backup
```

若 `bootstrap` 报错（旧系统），改用 `launchctl load -w <plist>`。

## 卸载

```sh
launchctl bootout gui/$(id -u)/com.wendylin.session-backup
rm ~/Library/LaunchAgents/com.wendylin.session-backup.plist
```

## 历史丢失后怎么恢复

先判断是否真的需要动备份：Warp / VSCode 崩溃**不会**丢源文件，三个工具自己就能续聊
（`claude -c` / `codex resume` / `kimi -c`，在原项目目录下执行）。只有源文件本身没了
（误删、工具自动清理、磁盘问题）才需要下面的恢复。

### A. 只想找回内容（最常用，百分百可靠）

打开 `data/` 下对应会话的 `.md`（可读版）或 `.jsonl`（完整原始版）即可。
更快的做法：直接在新会话里让 AI 读备份文件，比如说——

> 读一下 `~/toolworkspcac/ai-session-backup/data/kimi/wd_xxx/session_xxx__main.md`，
> 这是我们之前的对话记录，接着做。

### B. 想让工具原生 resume 那个会话

把备份文件拷回原位置，再用工具的 resume 命令：

```sh
# Claude Code（目录结构和 ~/.claude/projects/ 一致）
cp data/claude/<slug>/<uuid>.jsonl ~/.claude/projects/<slug>/
cd <原项目目录> && claude -r <uuid>

# Codex（日期子目录从文件名取：rollout-2026-07-20T... → 2026/07/20/）
cp data/codex/rollout-XXX.jsonl ~/.codex/sessions/YYYY/MM/DD/
codex resume        # 或 codex resume --last

# Kimi Code（__main.jsonl → wire.jsonl，__state.json → state.json）
mkdir -p ~/.kimi-code/sessions/<wd>/session_<uuid>/agents/main
cp data/kimi/<wd>/session_<uuid>__main.jsonl  ~/.kimi-code/sessions/<wd>/session_<uuid>/agents/main/wire.jsonl
cp data/kimi/<wd>/session_<uuid>__state.json  ~/.kimi-code/sessions/<wd>/session_<uuid>/state.json
cd <原工作区目录> && kimi -S <uuid>
```

注意：

- 备份在会话停止更新 **7 天后会被自动清理**，要恢复得在这之前
- B 方式依赖各工具的内部格式，若 resume 失败就退回 A 方式——内容永远在
- 较早的 kimi 备份可能没有 `__state.json`（此文件是后加的），只有 wire 也能试 resume

## 手动运行 / 调试

```sh
/usr/bin/python3 session_backup.py --verbose          # 跑一轮：同步 + 清理
/usr/bin/python3 session_backup.py --dry-run          # 只打印会删什么，不真删
/usr/bin/python3 session_backup.py --stale-days 0 --dry-run   # 验证「无更新」规则：应列出全部
```

日志：`logs/backup.log`；增量同步状态：`data/state.json`。

## 文件说明

- `session_backup.py` — 全部逻辑，仅依赖 Python 3 标准库（系统 `/usr/bin/python3` 即可）
- `session-backup` — launchd 启动入口（shell 包装），让「登录项与扩展」里显示为 `session-backup` 而不是 `python3`
- `com.wendylin.session-backup.plist` — launchd 配置模板（`StartInterval=900`，`RunAtLoad=true`）
- `data/` — 备份输出（运行时生成）
- `logs/` — launchd 输出日志（运行时生成）

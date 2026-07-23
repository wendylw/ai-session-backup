# ai-session-backup

每 15 分钟备份本机 AI CLI 的会话输入输出历史（当前支持 **Claude Code / Codex / Gemini CLI / Kimi Code**），
每个会话一份备份（原始记录 + 可读 `.md`），用于 Warp / VSCode 崩溃后找回各窗口的对话记录。

## 原理

这些工具本身就把完整会话历史写在磁盘上，本工具只做集中同步、可读化和自动清理，
不抓终端屏幕，不需要任何系统权限。**没装的工具会自动跳过**，只装其中一个也能正常用；
也可以用 `--tools` 按名字只备份指定的几个（见「安装」）。

| 工具 | 源 | 备份位置 |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | `data/claude/<项目>/<会话>.jsonl` + `.md` |
| Codex | `~/.codex/sessions/**/rollout-*.jsonl` | `data/codex/<rollout>.jsonl` + `.md` |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.json` | `data/gemini/<项目>/<session>.json` + `.md` |
| Kimi Code | `~/.kimi-code/sessions/*/session_*/agents/*/wire.jsonl` | `data/kimi/<工作区>/<会话>__<agent>.jsonl` + `.md` |

## 清理规则（每轮同步后执行）

- 源会话文件 **7 天无更新**（mtime，可用 `--stale-days` 调整）→ 删除备份
- 会话所属 **worktree / 项目目录已不存在** → 删除备份
- 源文件本身已被删除 → 删除备份
- cwd 解析失败时只按第一条规则清理（保守，不误删）

有意**不**检测「窗口关闭」：崩溃时窗口也会关闭，这时删除备份就失去了崩溃保护的意义。
7 天无更新的会话会被自动清掉，备份目录不会无限增长。

也就是说，本工具是「近期会话的崩溃保险」，不是长期归档：停止更新超过 7 天的会话不会有备份。

## 安装（macOS launchd 定时任务）

```sh
git clone <本仓库地址> && cd ai-session-backup
./install.sh
```

没有 git、拿到的是别人发的 `ai-session-backup.zip`：解压后进入目录执行 `./install.sh`，效果相同。
（维护者在本仓库目录跑 `./package.sh` 可重新生成 zip，不含 `data/` 和 `logs/`。）

`install.sh` 会在 `~/Library/LaunchAgents/` 生成 plist（路径按 clone 位置自动填写）、
注册 launchd 任务并立即跑一轮。之后每 15 分钟自动备份，开机自启。
重复执行 `install.sh` 是安全的（幂等）。

只备份部分工具（可选名字：`claude` / `codex` / `gemini` / `kimi`，可用 `--list-tools` 查看）：

```sh
./install.sh --tools claude,kimi
```

这本质是把名单写进 `config.json`（见「配置」），之后直接改那个文件即可，不用重装。
手动跑一轮时同样可以加 `--tools claude,kimi`。
注意：被取消选择的工具，其已有备份会原样保留（不再更新、不再被清理），重新选择后恢复正常。

要求：macOS + 系统自带 `/usr/bin/python3`，无任何第三方依赖。

## 卸载

```sh
./uninstall.sh     # 只移除定时任务，data/ 和 logs/ 保留
```

## 历史丢失后怎么恢复

先判断是否真的需要动备份：Warp / VSCode 崩溃**不会**丢源文件，这些工具自己就能续聊
（`claude -c` / `codex resume` / `gemini --resume` / `kimi -c`，在原项目目录下执行）。
只有源文件本身没了（误删、工具自动清理、磁盘问题）才需要下面的恢复。

### A. 只想找回内容（最常用，百分百可靠）

打开 `data/` 下对应会话的 `.md`（可读版）或原始文件（完整版）即可。
更快的做法：直接在新会话里让 AI 读备份文件，比如说——

> 读一下 `<本仓库目录>/data/kimi/wd_xxx/session_xxx__main.md`，这是我们之前的对话记录，接着做。

### B. 想让工具原生 resume 那个会话（一条命令）

```sh
/usr/bin/python3 session_backup.py --restore data/kimi/wd_xxx/session_xxx__main.md
```

`--restore` 自动完成「拷回原位置」：

- 参数可以是备份路径（绝对、相对仓库、相对 `data/` 都行；给 `.md` 会自动找原始文件），
  也可以只是会话 id 的一段（如 `--restore a42f64ac`；唯一匹配即可，多个匹配会列出来让你缩小范围）
- 一次拷回该会话的**全部**相关文件（kimi 的 wire + state + 各 agent、claude 的 subagents 目录等）
- 源位置已存在文件时**不会覆盖**（说明会话还在，直接 resume 即可）
- 完成后打印 resume 命令（含项目目录），照抄执行即可，例如
  `cd "/Users/xxx/proj" && kimi -S a42f64ac-...`

各工具的原位置映射（`--restore` 就是按这个反推的）：

| 工具 | 备份 → 原位置 |
|---|---|
| Claude Code | `data/claude/` 内路径镜像 `~/.claude/projects/` |
| Codex | `rollout-YYYY-MM-DDT...` → `~/.codex/sessions/YYYY/MM/DD/` |
| Gemini CLI | `data/gemini/<slug>/` → `~/.gemini/tmp/<slug>/chats/` |
| Kimi Code | `session_X__<agent>.jsonl` → `~/.kimi-code/sessions/<wd>/session_X/agents/<agent>/wire.jsonl`；`__state.json` → `session_X/state.json` |

注意：

- 备份在会话停止更新 **7 天后会被自动清理**，要恢复得在这之前
- 恢复依赖各工具的内部格式，若 resume 失败就退回 A 方式——内容永远在

## 配置（可选）

在仓库目录新建 `config.json` 可以持久调整行为，定时任务每轮都会读，改完即生效、无需重装：

```json
{
  "tools": ["claude", "kimi"],
  "stale_days": 7
}
```

- `tools`：只备份这些工具（数组或 `"claude,kimi"` 逗号串都行）；不写默认全部
- `stale_days`：无更新多少天后删备份；不写默认 7

优先级：命令行参数 > `config.json` > 默认值。`./install.sh --tools ...` 本质就是帮你写这个文件。

## 手动运行 / 调试

```sh
/usr/bin/python3 session_backup.py --verbose          # 跑一轮：同步 + 清理
/usr/bin/python3 session_backup.py --dry-run          # 只打印会删什么，不真删
/usr/bin/python3 session_backup.py --stale-days 0 --dry-run   # 验证「无更新」规则：应列出全部
/usr/bin/python3 session_backup.py --search "关键词"  # 全文搜索所有 .md 备份（不分大小写）
/usr/bin/python3 session_backup.py --list-tools       # 列出支持的工具名
/usr/bin/python3 session_backup.py --restore <目标>   # 把某个会话的备份拷回原位置，打印 resume 命令
```

日志：`logs/backup.log`（超过 1MB 自动截断，保留最新部分）；增量同步状态：`data/state.json`。

## DeepSeek / GLM / 其他模型呢？

本工具备份的对象是 **CLI 工具**写在磁盘上的会话文件，不是模型。
DeepSeek、GLM 这类模型通常是通过 API 接进 Claude Code / Codex 里用的
（智谱官方 GLM Coding Plan 就是这么设计的），会话照样落在宿主工具的目录下，
已经在备份范围内，无需任何额外配置。

## 支持新的 AI 工具

每加一个工具只需两处小改动（各约 20 行，都在 `session_backup.py`）：

1. 一个 `collect_xxx()`：按该工具的会话文件位置 glob，返回 src / dest / cwd
   （cwd 解析不出来就给 `None`，退化为只按时间规则清理）
2. 一个 `render_xxx()`：把会话内容渲染成可读 Markdown

然后在 `COLLECTORS` 和 `RENDERERS` 里各注册一行即可（`--tools` 的可选名字自动包含新工具）。欢迎 PR。

## 文件说明

- `session_backup.py` — 全部逻辑，仅依赖 Python 3 标准库（系统 `/usr/bin/python3` 即可）
- `ai-session-backup` — launchd 启动入口（shell 包装，自定位所在目录），让「登录项与扩展」里显示为 `ai-session-backup` 而不是 `python3`
- `install.sh` / `uninstall.sh` — 安装 / 移除 launchd 定时任务（每 15 分钟，`RunAtLoad`）
- `package.sh` — 生成分享用的 `ai-session-backup.zip`（排除 data/、logs/、config.json 等本机内容）
- `config.json` — 可选本机配置（见「配置」，已 gitignore，不打进 zip）
- `data/` — 备份输出（运行时生成，已 gitignore，含私人对话内容，不要提交）
- `logs/` — launchd 输出日志（运行时生成，已 gitignore）

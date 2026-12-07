# ai-session-backup

每 15 分钟备份本机 AI CLI 的会话历史，默认备份 **Claude Code、Codex CLI 和 Kimi Code**。
备份包含 gzip 压缩的原始记录和可直接阅读的 `.md`，用于 Warp 或 VS Code 崩溃后找回对话。

## 原理

这些工具本身就把完整会话历史写在磁盘上，本工具只做集中同步、可读化和自动清理，
不抓终端屏幕，不需要任何系统权限。**没装的工具会自动跳过**，只装其中一个也能正常用；
也可以用 `--tools` 按名字只备份指定的几个（见「安装」）。

| 工具 | 源 | 备份位置 |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | `data/claude/<项目>/<会话>.jsonl.gz` + `.md` |
| Codex | `~/.codex/sessions/**/rollout-*.jsonl` | `data/codex/<rollout>.jsonl.gz` + `.md` |
| Gemini CLI（手动启用） | `~/.gemini/tmp/*/chats/session-*.json` | `data/gemini/<项目>/<session>.json.gz` + `.md` |
| Kimi Code | `~/.kimi-code/sessions/*/session_*/agents/*/wire.jsonl` | `data/kimi/<工作区>/<会话>__<agent>.jsonl.gz` + `.md` |

原始记录使用 gzip 无损压缩，Markdown 可直接打开或用 `--search` 搜索。
下一次正常同步会迁移已启用工具仍在保留范围内的旧备份，并在校验压缩内容后删除旧副本。
压缩后仍有 10 MiB 以上、且源文件至少 24 小时未更新的备份，会尝试更高的压缩等级。只有校验通过且体积更小才会替换。
`--dry-run` 同样会同步，但保留迁移前的旧副本。

## 清理规则（每轮同步时执行）

- 源会话文件 **7 天无更新**（mtime，可用 `--stale-days` 调整）→ 删除备份
- 会话所属 **worktree / 项目目录已不存在** → 删除备份
- 源文件消失 → 自首次确认消失起保留 24 小时，宽限期结束后随下一轮同步清理
- cwd 解析失败时跳过项目目录检查

有意**不**检测「窗口关闭」：崩溃时窗口也会关闭，这时删除备份就失去了崩溃保护的意义。
7 天无更新的会话会被自动清掉，备份目录不会无限增长。

这是近期会话的崩溃保险。源文件仍在时按无更新天数清理，源文件消失时按首次确认消失的时间清理。

## 安装（macOS launchd 定时任务）

```sh
git clone <本仓库地址> && cd ai-session-backup
./install.sh
```

没有 git、拿到的是别人发的 `ai-session-backup.zip`：解压后进入目录执行 `./install.sh`，效果相同。
（维护者在本仓库目录跑 `./package.sh` 可重新生成 zip，不含 `data/` 和 `logs/`。）

`install.sh` 会在 `~/Library/LaunchAgents/` 生成 plist（路径按 clone 位置自动填写）、
注册 launchd 任务并立即跑一轮。之后每 15 分钟自动备份，开机自启。
定时任务直接运行安装目录里的 `ai-session-backup`。在原目录升级脚本后，下一轮会自动使用新版本。

只备份部分工具（可选名字：`claude` / `codex` / `gemini` / `kimi`，可用 `--list-tools` 查看）：

```sh
./install.sh --tools claude,kimi
```

这本质是把名单写进 `config.json`（见「配置」），之后直接改那个文件即可，不用重装。
手动跑一轮时同样可以加 `--tools claude,kimi`。
已有 Gemini 备份仍可搜索和还原。默认任务跳过 Gemini 的同步和清理。以前若在 `config.json` 的 `tools` 中明确启用了 `gemini`，可从名单中移除它来停用。

要求：macOS + 系统自带 `/usr/bin/python3`，无任何第三方依赖。

## 卸载

```sh
./uninstall.sh     # 只移除定时任务，data/ 和 logs/ 保留
```

## 历史丢失后怎么恢复

先判断是否真的需要动备份：Warp / VSCode 崩溃**不会**丢源文件，这些工具自己就能续聊
（`claude -c` / `codex resume` / `gemini --resume` / `kimi -c`，在原项目目录下执行）。
如果源文件本身没了，且 `data/` 中仍有备份，可按下面的方式恢复。同步首次确认源文件消失后会保留备份 24 小时。源文件重新出现后，下次同步会清除缺失记录，并按常规规则处理。

### A. 阅读和搜索历史

打开 `data/` 下对应会话的 `.md` 查看摘要。找不到文件时，从安装目录运行 `./ai-session-backup --search "关键词"`。
需要完整原文时，可以直接查看压缩文件的内容。

```sh
gzip -dc "data/kimi/wd_xxx/session_xxx__main.jsonl.gz" | less
```

### B. 想让工具原生 resume 那个会话（一条命令）

```sh
./ai-session-backup --restore data/kimi/wd_xxx/session_xxx__main.md
```

`--restore` 会自动解压 gzip 备份并把原始记录放回原位置。

- 参数可以是备份路径（支持 `.gz`、旧的未压缩备份和 `.md`，可用绝对路径、相对仓库或相对 `data/` 的路径），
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

- 源文件仍在时，默认 7 天无更新会自动清理备份。源文件已消失时，按 24 小时宽限期处理。
- 如果工具无法 resume，可直接从仍存在的备份中读取原文

## 配置（可选）

在仓库目录新建 `config.json` 可以持久调整行为，定时任务每轮都会读，改完即生效、无需重装：

```json
{
  "tools": ["claude", "kimi"],
  "stale_days": 7
}
```

- `tools` 可用数组或 `"claude,kimi"` 这样的逗号分隔字符串。省略时使用 `claude,codex,kimi`。
- `stale_days`：无更新多少天后删备份；不写默认 7

优先级：命令行参数 > `config.json` > 默认值。`./install.sh --tools ...` 本质就是帮你写这个文件。

## 手动运行 / 调试

```sh
./ai-session-backup --verbose          # 同步并清理
./ai-session-backup --dry-run          # 同步并预览清理，保留旧副本
./ai-session-backup --search "关键词"  # 搜索 Markdown，不区分大小写
./ai-session-backup --list-tools       # 列出可显式选择的工具
./ai-session-backup --restore a42f64ac # 按 ID 片段恢复，打印 resume 命令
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

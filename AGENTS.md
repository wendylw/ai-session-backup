# AGENTS.md

给 AI 编码助手的项目说明。

## 项目是什么

macOS 小工具。launchd 每 15 分钟把本机会话同步到 `data/`，保存 gzip 压缩的原始文件和可读 Markdown，并自动清理过期备份。
默认启用 Claude Code、Codex CLI 和 Kimi Code。Gemini CLI 保留显式选择和旧备份还原的支持。
定位是「近期会话的崩溃保险」，**不是**长期归档（默认源文件 7 天无更新即删备份）。

## 结构

- `session_backup.py` — 全部逻辑。**硬约束：只用 Python 3 标准库**，必须兼容系统 `/usr/bin/python3`，不引入任何第三方依赖
- `ai-session-backup` — launchd 启动入口（sh 包装，自定位所在目录）。文件名决定 macOS「登录项与扩展」里的显示名，改名要考虑这个副作用
- `install.sh` / `uninstall.sh` — 安装 / 移除 launchd 任务（label 固定 `local.ai-session-backup`）；`install.sh --tools` 本质是写 `config.json`
- `package.sh` — 打 zip 分享（排除 data/ logs/ config.json .git）
- `config.json` — 可选本机配置（`tools` / `stale_days`），不进 git、不进 zip
- `data/`、`logs/` — 运行时产物，含私人对话，**绝不提交**

## 常用命令

- 手动同步用 `./ai-session-backup --verbose`。定时任务也使用同一个入口。
- 搜索 Markdown 用 `./ai-session-backup --search "关键词"`。读取压缩原文用 `gzip -dc "备份路径.jsonl.gz"`。
- 用 `./ai-session-backup --restore` 加上 gzip、旧原始文件、Markdown 路径或会话 ID 片段，恢复原始文件并打印 resume 命令。已有原文件会保留。
- 安装 / 重装：`./install.sh`；打包：`./package.sh`
- 改代码后验证：先 `--verbose` 跑一轮看 `done:` 行正常，再针对改动点用真实数据专项验证

## 关键行为（改动时别破坏）

- 源文件仍在时，超 `stale_days` 无更新或已知的会话 cwd 目录消失会清理备份。cwd 解析失败时跳过项目目录检查。
- 首次确认源文件消失时，在 state 记录时间并保留备份 24 小时。再次看到源文件时清除缺失记录。读取错误时保留备份。
- `--tools` 未选中的工具：其备份**原样保留**，不更新也不清理（`cleanup_orphans` 按启用的工具过滤）
- 有意**不**检测「窗口关闭」——崩溃也会关窗，检测了就失去崩溃保护的意义
- 配置优先级：命令行参数 > `config.json` > 默认值
- `logs/backup.log` 由 `rotate_log()` 限制在 1MB 以内（截断保留最新 256KB）
- 迁移旧备份时先完整校验 gzip 内容，再替换压缩备份并移除旧副本。
- 压缩后至少 10 MiB 且源文件至少 24 小时未更新时，尝试更高的 gzip 压缩等级。校验通过且更小才替换，同一版本成功评估后跳过后续尝试。
- `--dry-run` 会同步 gzip 和更新 state，预览过期清理并保留迁移前的旧副本。

## 加新工具

1. 一个 `collect_xxx()`：glob 该工具的会话文件，返回 src / dest / cwd（cwd 解析不出给 `None`）
2. 一个 `render_xxx()`：把会话内容渲染成 Markdown
3. 在 `COLLECTORS` 和 `RENDERERS` 各注册一行（`--tools` / `--list-tools` 自动包含新工具）。需要默认启用时再更新 `DEFAULT_TOOLS`。

**必须拿真实会话文件验证渲染效果**，不要凭格式文档盲写。

## 约定

- 代码注释、commit message 用英文；README 用中文
- 提交前 `git status` 确认没有 `data/`、`logs/`、`config.json`、`*.zip` 被 stage
- 备份目录里的内容全是用户私人对话，调试时不要把内容贴到外部

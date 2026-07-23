# AGENTS.md

给 AI 编码助手的项目说明。

## 项目是什么

macOS 小工具：每 15 分钟（launchd）把本机 AI CLI（Claude Code / Codex / Gemini CLI / Kimi Code）
写在磁盘上的会话历史同步到 `data/`，并渲染可读 `.md`；自动清理过期备份。
定位是「近期会话的崩溃保险」，**不是**长期归档（默认源文件 7 天无更新即删备份）。

## 结构

- `session_backup.py` — 全部逻辑。**硬约束：只用 Python 3 标准库**，必须兼容系统 `/usr/bin/python3`，不引入任何第三方依赖
- `ai-session-backup` — launchd 启动入口（sh 包装，自定位所在目录）。文件名决定 macOS「登录项与扩展」里的显示名，改名要考虑这个副作用
- `install.sh` / `uninstall.sh` — 安装 / 移除 launchd 任务（label 固定 `local.ai-session-backup`）；`install.sh --tools` 本质是写 `config.json`
- `package.sh` — 打 zip 分享（排除 data/ logs/ config.json .git）
- `config.json` — 可选本机配置（`tools` / `stale_days`），不进 git、不进 zip
- `data/`、`logs/` — 运行时产物，含私人对话，**绝不提交**

## 常用命令

- 跑一轮：`/usr/bin/python3 session_backup.py --verbose`（`--dry-run` 只打印会删什么，同步照常）
- 搜索备份：`--search "关键词"`；列出工具名：`--list-tools`
- 恢复会话：`--restore <备份路径或 id 片段>`（拷回原位置，已存在不覆盖，打印 resume 命令）
- 安装 / 重装：`./install.sh`；打包：`./package.sh`
- 改代码后验证：先 `--verbose` 跑一轮看 `done:` 行正常，再针对改动点用真实数据专项验证

## 关键行为（改动时别破坏）

- 清理三规则：源文件超 `stale_days` 无更新 / 会话 cwd 目录已不存在 / 源文件本身消失 → 删备份；
  cwd 解析不出来时只按时间规则清理（保守，不误删）
- `--tools` 未选中的工具：其备份**原样保留**，不更新也不清理（`cleanup_orphans` 按启用的工具过滤）
- 有意**不**检测「窗口关闭」——崩溃也会关窗，检测了就失去崩溃保护的意义
- 配置优先级：命令行参数 > `config.json` > 默认值
- `logs/backup.log` 由 `rotate_log()` 限制在 1MB 以内（截断保留最新 256KB）
- `--dry-run` 的语义：同步照常进行、state 照常写入，只有删除是假装——改这里要先读代码确认

## 加新工具

1. 一个 `collect_xxx()`：glob 该工具的会话文件，返回 src / dest / cwd（cwd 解析不出给 `None`）
2. 一个 `render_xxx()`：把会话内容渲染成 Markdown
3. 在 `COLLECTORS` 和 `RENDERERS` 各注册一行（`--tools` / `--list-tools` 自动包含新工具）

**必须拿真实会话文件验证渲染效果**，不要凭格式文档盲写。

## 约定

- 代码注释、commit message 用英文；README 用中文
- 提交前 `git status` 确认没有 `data/`、`logs/`、`config.json`、`*.zip` 被 stage
- 备份目录里的内容全是用户私人对话，调试时不要把内容贴到外部

# agy-collab

让 Claude Code 在后台调用 Antigravity CLI（`agy`，Gemini），作为独立的第二位专家：交叉审查分析代码、报告和交付物，独立复算关键数字，检索文献，发散出点子。决策时两边并行独立思考，由 Claude 按理由（不按来源）综合。

- `SKILL.md`：Claude Code 读取的主文件，写明何时调用、怎么调用、怎么整合结果
- `scripts/agy_run.py`：调用入口（安装后为 `agy-collab <ask|idea|review|research|work|edit>`）。按模式用会话级 `--settings` 限定读写和命令权限，默认禁读患者级数据目录，一律用最前沿的 Gemini 模型和最高推理强度
- `scripts/agy_update.sh`：由 launchd 定时运行 `agy update`，版本变化时记录更新说明并重新识别前沿模型
- `scripts/install.sh`：安装或修复（skill 软链、`~/.local/bin/agy-collab`、launchd 任务）；`--uninstall` 卸载
- `scripts/remind_hook.py`：可选的 PostToolUse 提醒 hook（默认不装）
- `references/prompts.md`：各类任务的提示模板
- `evals/`：触发测试（合成演示数据 fixture，agy 走演练模式）

## 安装

需要 macOS、已登录的 `agy`（`~/.local/bin/agy`）和 Claude Code。

```bash
bash scripts/install.sh
agy-collab status
```

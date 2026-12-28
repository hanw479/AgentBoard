# AgentBoard 工作区入口

项目源码位于 `AgentBoard/`。处理本工作区的 AgentBoard 任务时，先读取并遵守 [项目协作规范](AgentBoard/AGENTS.md)。主 Agent 负责规划、整合和最终验收。独立任务可使用 Codex 原生 Subagents，项目不设子 Agent 数量或并发上限，按任务需要与平台可用槽位动态调度。简单任务直接完成。

从 `AgentBoard/` 执行测试。引用同一份项目规范，避免工作区入口与项目内部的规则分叉。

## 并行开发与离线测试

需要与其他会话并行改动、构建、测试或运行服务时，先使用 `parallel-workspace-guard` 技能，另开 Codex Worktree。文件范围从仓库根计算，包含 `AgentBoard/` 前缀。不要改动旁边的临时副本。普通单会话流程保持不变。

新工作树可选择「AgentBoard · 离线测试」本地环境。新建或复用工作树时，从工作树根运行 `python -X utf8 -B AgentBoard/setup_worktree.py`。它只在关联工作树缺少配置时创建离线样例，已有不同配置时停止。不要从主目录复制配置、数据库、历史或隧道文件。

进入工作树内的 `AgentBoard/` 后，每次离线全量测试用 `python -X utf8 -B setup_worktree.py --test`，先核验样例，再运行项目原有的 unittest 命令。单项测试也先执行初始化脚本，失败立即停止，保留原配置。需要验证本地服务时，使用 `python -X utf8 -B setup_worktree.py --smoke`。仅需离线只读预览时改用 `--serve`，它会使用临时配置、临时数据库和独立回环端口。并行测试不要使用启动脚本、`--open` 或默认 8765 端口，不接入真实模型或公网隧道。

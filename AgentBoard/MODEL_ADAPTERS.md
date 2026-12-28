# 模型接入与分场景自检

AgentBoard 每一步只请求指定的模型一次。宿主提供本轮消息和允许的函数，判断提议是否有效，决定是否执行和重试。适配器不持有数据库句柄。仓库内置的适配器使用 OpenAI 兼容的 Chat Completions 协议。

## 先离线验证

在独立工作树运行以下命令。第一条只核对或创建无模型凭据的离线样例。测试使用临时目录和动态回环端口，不需要配置密钥。

```powershell
python -X utf8 -B AgentBoard/setup_worktree.py
Set-Location -LiteralPath .\AgentBoard
python -X utf8 -B -m unittest test_openai_model test_model_checks test_trpg_model test_portable_cast
python -X utf8 -B setup_worktree.py --test
```

## 配置兼容端点

1. 参照 [openai.example.json](openai.example.json) 在仓库外准备一个仅宿主可读的连接文件。顶层每个键代表一个连接别名。`local` 演示无认证的本机文本服务，`gateway` 演示 HTTPS 服务。示例地址是占位值。
2. 让启动 AgentBoard 的进程通过环境变量 `AGENTBOARD_OPENAI_CONFIG` 指向这个文件。远程连接需在 `api_key_env` 中填写**环境变量名**。用本机密钥管理方式为进程注入其值。不要将密钥放入 JSON、URL、命令参数或角色卡。
3. 成员档案只引用别名。初次使用时可参照以下本机 `profiles.json` 示例。将模型 ID 替换为实际值。已有成员只修改对应的模型字段，保留原 ID、角色卡、权限和步数。不要改动离线测试工作树的样例。

```json
{
  "Alpha": {
    "name": "测试甲",
    "provider": "openai",
    "connection": "gateway",
    "model": "vendor/exact-model-id",
    "timeout": 120,
    "task_tools": ["create", "claim", "resolve"]
  },
  "Beta": {
    "name": "测试乙",
    "provider": "openai",
    "connection": "local",
    "model": "local-model-id",
    "task_tools": []
  }
}
```

在 PowerShell 中设置路径后可先检查私聊和跑团配置。请把示例路径换成自己准备的连接文件位置。

```powershell
$env:AGENTBOARD_OPENAI_CONFIG = Join-Path $HOME 'AgentBoard\connections.json'
python -X utf8 -B model_checks.py --profiles .\profiles.json --agent Alpha --scene private
python -X utf8 -B model_checks.py --profiles .\profiles.json --agent Beta --scene structured
```

`base_url` 填 API 根地址，包含服务要求的版本前缀，如 `/v1`。适配器追加 `/chat/completions`。不接受用户信息、查询串、片段或自定义请求头。仅 `127.0.0.1` 和 `[::1]` 可用 HTTP 或省略 `api_key_env`。远程连接使用 HTTPS 并校验证书。请求直接连接指定主机，不读取代理设置，不跟随重定向。

| 连接字段 | 默认值 | 选择依据 |
| --- | --- | --- |
| `tool_mode` | `native` | `native` 要求原生工具并关闭并行调用。`json` 在系统消息中加入工具定义，从文本解析一次调用。`off` 只保留独立文本和已开启的结构化能力。 |
| `structured_mode` | `json_schema` | `json_schema` 发送严格结构。`json_object` 发送 JSON 对象模式和结构提示。`prompt` 只附结构提示。`off` 明确拒绝此场景。 |
| `stream` | `true` | 有预览回调且场景允许时请求 SSE。仅支持整条响应的服务请设为 `false`。 |
| `stream_usage` | `true` | 流式调用有 `on_usage` 回调时才发送 `stream_options.include_usage`。不接受该选项的服务请设为 `false`。 |

连接模式以配置为准。原生工具不可用时不会自动重发 JSON 请求。模型 ID 必须明确指定。若服务端显式报告不同的模型 ID，请核对网关路由或改用预期的精确版本 ID。缺失模型、连接、凭据或能力都会给出错误。远程服务将收到本轮提供的消息和工具定义，应只选可信端点。

## 选择自检场景

```powershell
python -X utf8 -B model_checks.py --profiles .\profiles.json --agent "成员ID" --scene group
```

将 `成员ID` 换为待检查的成员。默认只核对配置和适配器声明，不发模型请求。可在宿主内调用 `model_checks.check_profile(profile, scene="all", probe=False)`。传入单个成员的配置字典，无需创建 Board。返回对象包含 `ok` 和按场景索引的 `checks`，各项含 `status` 和 `detail`。CLI 全部符合时退出码为 0，有缺失或失败时为 1。

| 场景 | 主动探测的内容 |
| --- | --- |
| `text` | 独立 `generate(messages)` 返回指定短文本。 |
| `private` | 从多个可选函数中选择 `finish`，检查答复和断点字段。 |
| `group` | 仅传入 `speak`，核对调用方定义的可选字段是否保留。 |
| `game` | 模拟一份 `play` 工具定义并检查返回的参数。 |
| `structured` | 通过 `structured` 获取符合样例结构的 JSON。 |
| `stream` | 检查公开正文快照。关闭工具时检查独立文本预览。 |
| `usage` | 检查普通响应的数值回执，无回执时不推定用量为零。 |
| `cancel` | 检查发出请求前设置的取消信号。 |
| `timeout` | 只验证超时配置。调用中取消和总时限由回环测试模拟。 |

**仅在明确愿意向所选服务发送测试请求时才加 `--probe` 或传 `probe=True`。** 探测使用合成数据，不带现有角色卡、聊天、笔记和存档，不执行工具。单场景最多发一次生成请求，默认 `all` 最多七次，可能计费。可以只检查需要的场景。

- `configured` 表示配置检查通过，尚未核实服务响应。
- `passed` 表示探测满足该场景要求。
- `unavailable` 表示适配器未开放或连接显式关闭这项能力。
- `failed` 表示配置无效、请求失败或缺少预期结果。报告不回显原始请求、响应、连接地址和密钥。

## 调用契约

- `live.model_for(board)` 只看 `board.team[board.me]`。每次创建一个新实例，沿用 `model.model`、`model.timeout`、`model.calls`。
- `model(messages, tools)` 返回 `{"name": "...", "arguments": {...}}`。只接受一项已声明的工具。无效提议返回 `None`，宿主管理重试预算。连接或协议错误会中止本次请求。`OpenAIModel.generate(messages)` 或传空工具列表可获取纯文本。
- 群聊每步只传一个工具。自由聊天评分用 `rate_interest`，入选后的发言和其他群聊用 `speak`。新参数放进 `parameters.properties`，只有必填项列入 `required`。发言顺序、候选人和结束条件归调用方。严格输出要求列全字段时，适配器在发送时把可选项编码为可空字段，返回时恢复省略项。参见 [函数调用](https://developers.openai.com/api/docs/guides/function-calling?api-mode=chat) 和 [结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=chat)。
- `structured(prompt, schema, rules)` 返回 JSON 文本，不触发正文预览。兼容适配器校验项目使用的对象、数组、基础类型、必填字段、枚举和数值范围。业务层仍需校验权限和合法行动。
- `on_text(text)` 接收累积快照。单独文本请求只取正文。工具请求只预览 `speak.text` 或 `finish.answer`，建议将正文放在参数首位。若无法安全识别前缀则跳过预览。不会将推理、其他工具参数或结构化输出作为正文发送。
- `cancel` 接受带 `is_set()` 的事件。取消抛出 `RuntimeError`，超时抛出 `streaming.ModelTimeout`。兼容适配器对连接、写入和读取使用同一个时限，响应上限为 4,000,000 字节。服务端已接收的请求仍可能计费。
- `on_usage(receipt)` 仅接收提供方实际返回的非负整数计数，统一为 `input_tokens`、`output_tokens`、`total_tokens`。流式回执可在最后一个空 `choices` 事件中到达。参见 [Chat Completions 请求说明](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)。

## 共享入口接线

模型设置页识别提供方 `openai` 并单独显示名称，保留原档案的 `connection`，无需将连接文件、密钥环境变量或地址送到浏览器。服务端只从可信档案选取连接，主动探测不能由普通状态读取触发。桌游席位和跑团可选成员继续由各业务入口决定。底层 `play` 或 `structured` 自检成功不代表成员已列入可选名单。

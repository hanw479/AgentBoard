# 世界书检索与本地转换

`LoreContextBuilder` 给单个视角构建一次调用的上下文。规则解析器把确切证据放进 `rules`，世界书只提供叙事背景。索引可以跨请求复用，触发计时由战役单独保存。[经典跑团](TRPG.md)和 [PF2e](PF2E.md) 共用构建器，分别管理资料、规则和存档版本。

## 书架和开局绑定

操作与示例见[跑团说明](TRPG.md)。本机工作台和独立跑团共用书架。专用 `POST /api/campaign/worldbook` 只接收同源的原始 JSON 文件体，不接收文件路径、网址或压缩包。普通战役接口仍有 64,000 字节限制。联机访客没有该入口。请在可信的本机环境操作，任何能直接操作房主界面的人都能管理书架。

- 上传阶段只在当前服务内存中预览，最多保留最近 3 份，凭据 15 分钟内有效。预览按每页 12 条列出可用条目。可见范围切换需预览成功后再确认。先检查文件再导入，作者备注或扩展字段可能含个人信息。
- 书架支持 `entries` 对象或数组。可用 `key`、`keys`、`keywords` 指定主关键词，用 `keysecondary` 或 `secondary_keys` 指定副关键词。常见的空关键词列表、空计时字段和编辑器备注会规范化。停用项、空正文、宏、脚本、正则、非必然的概率触发和不支持的访问过滤不参与激活。无效 JSON、重复键、编号冲突和无法确认的范围会报错。未识别字段随原件保留，不作为规则执行。
- 书架最多 128 本、256 MiB。单本和本局总计均限制为 32 MiB、5 万条、5 万个关联，主关键词和别名合计不超过 100 万字，存档投影估算上限 64 MiB。单本条目数、关联和投影估算包含停用项，合并选书时按有效条目数、有效关键词长度和各书原有关联数、投影估算核对。超限时先按主题拆分。大量常驻项可能超过某个视角的上下文预算，请减少常驻项并用关键词触发。
- 管理操作走 `POST /api/campaign` 的 `book_list`、`book_preview`、`book_discard`、`book_import`、`book_edit`。新建战役只提交 `worldbooks: [{id, rev}]`，不用时省略。服务在同一读事务内核对启用状态、版本和总量。两入口同时编辑时，旧版本会被拒绝，请刷新重选。
- 战役的 `worldbook_snapshots` 表按所选顺序保存规范化资料和原文件哈希。正文和各存档点只绑定快照哈希，加载时校验。书架名称、原始文件名、来源 URL 和编辑器注释不传入模型。删除、改名、停用对其他已创建战役无效。原件、快照和测试数据库均不提交。

可在离线工作树中运行 `python -X utf8 -B -m unittest test_lore_shelf test_lore_shelf_http`、`node --test tests/lore_shelf.test.js` 和 `python -X utf8 -B pf_check_ui.py`。浏览器检查需要本机 Playwright 与 Edge 或 Chromium，测试全程使用临时合成资料。

## 命令行导入

从隔离工作树的 `AgentBoard/` 执行。下面的命令只输出兼容报告。

```powershell
python -X utf8 -B lore_import.py trpg_library/public/dream.json --namespace dream
python -X utf8 -B lore_import.py .\Golarion_PF2e_Worldbook.json --namespace local --visibility public
```

第二条命令的路径指向自己有权使用的文件。确认所有可见内容、标题、来源和关键词都可向参与者展示后，再选择 `public`。未声明可见性的外部文本默认仅供本机主持人使用，带角色标识的条目限定到该角色。显式选择 `gm` 可收窄范围。条目不能放宽书级限制。

可加 `--output` 在本机**新建**转换文件。它可能含私密资料和停用原文，不应放在静态资源、共享目录或提交范围内。程序不访问网址、不执行外部脚本，不给来源资料授予分发许可。可见性表示谁能读到内容，发布授权需单独核实。

```python
from pathlib import Path
from lore_import import import_book
from lore_context import LoreContextBuilder

book = import_book(Path("trpg_library/public/dream.json").read_bytes(), namespace="dream")
index = LoreContextBuilder(book["entries"], max_depth=1, max_nodes=32)
result = index.build(["我去查公簿。"], world="demo", campaign="example", scene="hall",
                     turn=1, context_tokens=8192, reserve=1024)
print([hit["id"] for hit in result["hits"]])
```

导入参考 [SillyTavern World Info](https://docs.sillytavern.app/usage/core-concepts/worldinfo/) 的关键词、可选过滤、常驻和计时机制。实现只支持下列子集。

| 输入 | 转换行为 |
|---|---|
| 顶层 `entries` 数组或对象 | `uid` 或 `id` 优先，否则取数组序号或对象键。保留原始 `uid` 并以 `namespace:uid` 标识条目。重复 ID、同义字段多次指定、非有限数值、重复 JSON 键会报错 |
| AgentBoard 的 `always` 与 `keywords/text` | 书级常驻文本单列为 `namespace:__always__`。公开的 10 本现有书可转换为 94 条触发记录和 8 条常驻记录 |
| `key`、`keys`、`aliases`、`keysecondary`、`secondary_keys`、`content` | 转成主词、别名、副词和正文。可用字符串列表或逗号分隔的普通词。`comment` 可作为标题 |
| `selective`、`selectiveLogic` | 启用副词时，0 要求任一出现，1 排除全部出现，2 要求全部未出现，3 要求全部出现。主词与别名至少一项匹配 |
| `constant`、`order`、`insertion_order`、`enabled`、`disable`、`disabled` | 归一为常驻、优先级、有效性。停用的条目不会建索引 |
| `caseSensitive`、`matchWholeWords`、`scanDepth` | 默认 NFKC、折叠大小写和空白。英文使用词界，中文可在连续汉字中命中。深度为最近 0 至 128 条已授权记录 |
| `sticky`、`cooldown`、`delay` | 以调用者的整数回合计时。可以将 `sticky` 设为 `"scene"`，持续到切换场景 |
| `links` | 本书原始 ID 列表。跨来源绑定仅由调用方校验后通过规范化 ID 添加 |

`report` 给出格式、条数、停用原因和未支持字段。传入原始 UTF-8 字节时，`source_sha256` 覆盖完整原件。字典输入按规范 JSON 计算，`hash_basis` 会注明差异。`canonical_sha256` 使用 UTF-8、排序键与紧凑分隔符。若需检测原文重复键，请传原始字节或字符串。单书最多 64 MiB、10 万个外部条目。

未知字段及原始扩展保存在 `inert`。本机绑定层可读取其中的 `extensions.agentboard`，对稳定编号、版本和来源逐项验证，再把资料绑定到本战役。`campaign_sharing` 仅标注共享意图，调用者仍须限定实际战役。请勿把兼容报告或惰性字段回传给模型或其他角色。

不执行宏、脚本、自动化、正则、随机触发或向量召回。标有正则键、宏、低于 100% 的有效概率、未支持的角色或触发条件的条目保留在本机并停用。分组抽选、插入位置、深度角色、递归开关等参数只作惰性元数据。未知或矛盾的访问范围会被拒绝或隔离。标签和资料内容一律按数据处理。

## 视角、排序与计时

规范条目至少要有独立字符串 `id` 和 `text`。可增加 `title/source`、`keywords/aliases/secondary`、`logic`、`priority`、`constant`、`enabled`、`whole_words`、`case_sensitive`、`scan_depth`、`links` 及计时信息。规范数据直接传给构建器时，缺少访问标记即视为公开资料。外部文件应先通过转换器。

- `scope` 可为 `global/world/campaign/scene/character/gm`。世界、战役和场景需带同名标识。角色需有 `actor`。`visibility` 支持 `public/gm/character`。同时提供的标识必须全部相符。主持身份不叠加角色权限。
- 服务端提供经授权的身份和视角，切勿直接接受模型指定的 `actor` 或 `gm`。先按范围选择分区，再查前缀树、归并候选。不可见的条目、链接与计时不会出现在该视角的返回值中。
- `events` 按从旧到新排列。字符串表示公开事件。私密事件必须带 `text`、`visibility` 和对应标识。密令、原始档案和未过滤的聊天记录不能当公开文本输入。`rules` 与 `character` 应为服务端已经投影的规则证据和本视角状态，它们不参与关键词检索。
- 常驻及仍需保留的记录优先。其余依次按优先级降序、整条记录精确匹配、最近提及、较长匹配和稳定 ID 排列。主词共同命中的记录按 ID 区分。副词逻辑支持 `and_any/or`、`and_all/and`、`not_any/not`、`not_all`。
- 只沿已命中记录的显式 ID 广度优先扩展。默认一层，最多两层。默认至多访问 32 个候选节点，最多注入 8 条。每个 ID 只处理一次，不用注入正文继续触发。
- `state` 只保存本视角的身份、回合和计时起点。每个视角独立写入对应战役的 SQLite 快照，存档分支复制同一逻辑战役的计时。切换场景会清除计时。跨身份、跨战役、跨世界或回合倒退会被拒绝。回到旧存档时须传回同一份旧状态。
- 例如第 4 回合触发 `sticky=2, cooldown=1`，第 5、6 回合继续显示，第 7 回合冷却，第 8 回合可以重新触发。相同回合重复构建不会推迟到期日。规则证据与冷却计时无关。

## 预算和诊断

`context_tokens` 是调用者分给该次上下文的总容量。请先扣除适配器、系统提示和其他固定字段开销。`reserve` 为生成预留容量。按紧凑 JSON 的 UTF-8 字节数给字节型分词器保守预留，实际计费以提供方回执为准。

角色和规则证据完整保留。常驻及已激活的保留条目也需完整放入。必要内容超预算或超条数时抛出 `ContextBudgetError`，调用者需分次查询或扩大容量。余量的 40% 优先给最近的完整事件，其余供一般叙事使用，剩余空间再补入较早事件。普通公开叙事截短时带 `truncated=true`。有计时效果或限主持、角色的条目只有完整放入才会激活，否则诊断记录预算过滤。

旧 PF2e 版本 3 曾把私密摘录占用的空间计入检索预算。为重放已保存的计时，构建器默认保留对应空间，并丢弃摘录。经典版本 4 从首次绑定起显式使用 `reuse_private_space=True`，私密条目放不下时把容量留给后续候选。两种方式均不会向任何视角下发截断的私文。

`hits` 给出稳定 ID、触发词、原因、出处与摘录。`diagnostics` 提供已访问节点数、过滤原因、估算方式和本地耗时。`tokens` 分列 `rules/character/lore/events/wrapper`，合计 `used`，并报告容量、预留和剩余额度。只计入 `hits/rules/character/events` 四个字段。诊断和计时状态不发给模型。耗时字段不能作为重放等价条件。

## 经典跑团绑定

`classic_lore.py` 参考 [SillyTavern World Info](https://docs.sillytavern.app/usage/core-concepts/worldinfo/) 的关键字、条件和计时机制。AgentBoard 以已裁定的行动次数为时钟，同一轮各席各自结算。捏人、开场、查询、刷新、失败和重试都不单独增加行动次数。`sticky="scene"` 持续到场景改变，当前经典剧本以整场冒险为一个场景。旧档原算法仍在 `trpg_lore.py`，版本 4 的公开书、本机书、主持线索和可选古籍走索引。

- 构建器默认 `include_events=True`、`include_constants=True`。经典模型调用已按既有协议发送结构化事件，因此设 `include_events=False`，保留触发扫描并避免重复注入。公开查阅不带存档计时，另设 `include_constants=False`，常驻不会挤占查询预算或触发无关联接。
- 公开、捏人、主持和每个席位分别保存计时。捏人只使用公开设定。`worldbook` 保留 `book/keyword/text` 三字段。玩家私文只进本席的 `personal_lore`，主持私文只进 `narrator.lore`，本机书的原始编号、路径和来源字段不会透传。服务只返回公共命中及公开预算，另向真人返回本席私文。古籍仍按最近公开记录单独筛选，每次至多发一条给主持。
- 每次调用依据配置的 `context_tokens` 估算容量，默认 16,384，最高 131,072。先计入系统提示、结构约束、格式余量、角色状态、近期剧情和生成预留（兼容接口默认 2,048，本机扩展可指定更高的预留量）。必要时先移除较早的摘要，再缩小历史窗口，保留最近事件、行动者上一次完整行动与待裁定正文。公开和真人预览使用 14,336 的独立预算。模型侧容量不足时停止该步。
- 每次提交只保存本步预算与各视角计时，不写入检索词或整份本机资料。由旧版升级的分支保留原有前缀。首次冷读按公开前缀重放，后续写入核对上一个已验证版本和本次增量。动态档在开局、模型调用前、返回后及写入前复核内容，时间戳相同的等长修改也会触发版本冲突。校验摘要用于发现损坏，不能防止有权重写整个本机数据库的人同时替换摘要。

## 可复现实验

```powershell
python -X utf8 -B -m unittest test_lore_context test_trpg_lore test_classic_lore test_classic_lore_http
python -X utf8 -B bench_lore_context.py --repeats 50
```

`bench_lore_context.py` 包含 22 条人工标注查询，其中 15 条有匹配、7 条应为空。语料使用合成条目，覆盖中英文、别名、同词多条、显式链接、副词、未授权资料和无匹配。去掉一条固定背景后计算 Recall@8，精确命中要求顺序与完整答案一致。高频词单独测量，防止尾部开销被普通查询掩盖。每种规模另测 50 次高频词，普通查询各测 1,100 次。索引构建和热查询分开统计。结果受硬件和并行负载影响。

| 合成条目 | 构建 ms | P50 ms | P95 ms | 高频词 P95 ms | Recall@8 | 精确命中 |
|---:|---:|---:|---:|---:|---:|---:|
| 10,000 | 115.63 | 0.0637 | 0.0857 | 0.1501 | 100% | 100% |
| 20,000 | 250.01 | 0.0567 | 0.0775 | 0.2098 | 100% | 100% |

两组预留相同，容量 4096、生成 1024、输入估值均值 389、最大 643。两组均正确排除 7 个负例。全程零模型调用，无实际模型耗时数据。上述指标仅反映此语料上的字面检索和预算组装。

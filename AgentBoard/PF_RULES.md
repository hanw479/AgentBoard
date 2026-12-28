# PF2e 规则数据与离线检索

`RuleResolver` 只读一个版本的一种规则代际。它提供结构化证据和候选项，自动执行的范围由战役规则适配器另行校验。查到专长、法术、物品或怪物不会自动解锁能力。世界背景、场景变化、角色卡及私有记忆均留在各自的存储中。索引没有角色、房间、模型接口或战役写入权限。

## 离线体验

从已初始化的隔离工作树进入 `AgentBoard/`。无须模型、网络或外部数据，使用 Python 3.10 和支持 FTS5 与 trigram 的 SQLite 即可。仓库内置 68 条源记录的结构化事实和 8 条程序规则摘要，重制版 59 条，旧版 17 条。

~~~powershell
python -X utf8 -B -m unittest test_pf_rules
python -X utf8 -B bench_pf_rules.py --repeats 50
~~~

~~~python
from pf_rules import RuleResolver, RuleAmbiguity

with RuleResolver() as rules:
    print(rules.version, rules.fingerprint, rules.count)
    spell = rules.get("pf2e:spells:kBhaPuzLUSwS6vVf", "spell")
    assert rules.resolve("电弧术") == spell
    print(spell["source"], spell["mechanics"]["defense"])
    print(rules.get_action_cost("力场弹幕", "spell"))
    print(rules.resolve_feat("法师原型")["level"])
    print(rules.get_prerequisites("Wizard Dedication"))
    print(rules.get_item("匕首")["mechanics"]["damage"])
    print(rules.get_condition("Frightened")["mechanics"])
    print([s["name"] for s in rules.list_spells_by_rank_and_tradition(1, "arcane")])
    print([r["name"] for r in rules.dependencies(spell["stable_id"], depth=1)])
    print(rules.search("arcane force", "spell", rank=1, limit=5))
    print(rules.diagnostics)
    try:
        rules.resolve("侦测魔法")
    except RuleAmbiguity as conflict:
        print(conflict.candidates)  # 一个动作和一个法术，须明确类型或编号

with RuleResolver(remaster=False) as legacy:
    print(legacy.resolve_feat("探路者特工入门")["publication"])
~~~

## 扩展本机索引

上游版本为 [foundryvtt/pf2e 的固定提交](https://github.com/foundryvtt/pf2e/tree/ad8e25406dea8447ffe2503ec869919a17e3f736/packs/pf2e)。只在已获得相应数据使用权限时运行以下命令。`--private` 是操作者对本机私用范围的确认。文件应位于仓库及战役目录之外，命令拒绝覆盖原有路径。已有匹配的 `packs/pf2e` 目录或专用 ZIP 时可跳过下载。目录须保留 Git 原始字节，换行转换也会导致校验失败。

~~~powershell
$dir = Join-Path $env:LOCALAPPDATA 'AgentBoard\pf2e-evidence'
New-Item -ItemType Directory -Path $dir -Force
$zip = Join-Path $dir 'pf2e-ad8e254.zip'
$db = Join-Path $dir 'rules-zh.sqlite3'
if (-not (Test-Path -LiteralPath $zip)) {
    python -X utf8 -B pf_import.py fetch --private $zip
    if ($LASTEXITCODE -ne 0) { throw '规则源校验失败' }
}
python -X utf8 -B pf_import.py build --private $zip $db
if ($LASTEXITCODE -ne 0) { throw '本地导入失败' }
python -X utf8 -B bench_pf_rules.py --database $db --sizes 10000 20000 --repeats 50
~~~

已有源目录时直接执行 `python -X utf8 -B pf_import.py build --private .\packs\pf2e $db`。下载命令仅访问固定提交的 GitHub 归档流，筛选指定规则包的普通 JSON 文件，忽略目录元数据、脚本及图像。导入器不解包到文件系统，不求值宏、表达式或规则脚本，不读取战役。每个文件上限 300,000 字节。完成 SQLite 完整性及外键检查后才一次性发布到新的本地路径。

服务端可从受信本地配置选用 `RuleResolver(path, remaster=True, fingerprint=stored_fingerprint)`。客户端和模型只能传入受控查询参数。首次打开核对所选代际的规范化记录摘要以及每条内置证据。后续在同一进程内按文件路径、设备、文件号、大小、修改及创建或状态变更时间和代际缓存验证结果。建议每线程复用一个连接，结束时调用 `close()`。索引以只读不可变方式打开，出现事务附属文件会拒绝读取。禁止在使用期间原位修改。新版本请另建文件，旧战役继续绑定原指纹。文件标识缓存依赖可信本机存储，不能替代对来源和文件权限的核实。

## 数据边界与核验

| 数据 | 内容与核验 |
| --- | --- |
| `pf_data/core.json` | 自写的机械字段、有限关联、关键词、出处和文件 SHA-256。45 条构筑及规则记录，另有 23 条用户世界书引用的元数据。23 个 `rule_refs` 均核对了原编号、类型、名称、路径与出版物，其中 6 条重制版，17 条旧版。 |
| `pf_data/packs.json` | 依据固定提交的 Git Trees 数据核对 22 个包。按 `packs/pf2e/` 之下的相对路径排序，逐行拼接路径、制表符、Git blob 编号及换行，再计算 SHA-256。每个包还需符合文件数。 |
| `pf_data/aliases.json` | 自编检索别名，结构为稳定编号到字符串列表。扩展库新增 555 条记录的 641 个中文标签。标签可能同名，并非官方译名。 |
| `rules` | 唯一键为 `stable_id, kind, version`。源编号格式为 `pf2e:<包名>:<原始 ID>`。保存来源 URL、出版物、上游许可标记、重制标记、机器字段、前置条件、动作成本、关联及未支持字段。 |
| `documents` | 仅本机扩展库保存导入记录的原始字节。此表不进入全文检索、查询返回值或模型上下文。 |
| `terms`、`tags`、`keywords`、`fragments` | 规则名称与别名、属性筛选和全文检索的派生索引。可从经过验证的源重建。 |

8 条 `pf2e:definitions:*` 的原始编号来自 Archives of Nethys 的《Pathfinder Player Core》规则页面。分别为[属性提升](https://2e.aonprd.com/Rules.aspx?ID=2036)、[四级结果](https://2e.aonprd.com/Rules.aspx?ID=2286)、[攻击检定](https://2e.aonprd.com/Rules.aspx?ID=2288)、[多次攻击减值](https://2e.aonprd.com/Rules.aspx?ID=2289)、[基本豁免](https://2e.aonprd.com/Rules.aspx?ID=2297)、[技能检定](https://2e.aonprd.com/Rules.aspx?ID=2300)、[回合开始](https://2e.aonprd.com/Rules.aspx?ID=2428)及[回合结束](https://2e.aonprd.com/Rules.aspx?ID=2429)。`hash_scope=mechanical_summary` 表示摘要自身的哈希，`source_file` 表示源文件原始字节的哈希。

`fingerprint` 基于固定提交、索引结构版本、代际以及按稳定编号、类型与版本排序的规范 JSON 计算 SHA-256，覆盖规则的来源哈希、中文标签与程序摘要。路径和 SQLite 行号不参与计算。使用同一份内置证据的不同规模数据集也有各自独立的指纹，创建战役时须保存版本、代际及实际选用的指纹。

| 代际 | 内置摘要 | 本机扩展摘要 |
| --- | --- | --- |
| 重制 | `7f6c842c2bfc5c866d5197e0fd44bc9b6b8099ae907b449df7ba71e046ec2b15` | `61a63ae2a5766ce30587dc918df04ae2fae4dd1e6a80a1b7d7ea03d0bea09f1d` |
| 旧版 | `cd975c1d7316b383a46393177e731963b2069d989e7b822f77d7ce34d80e2ea6` | `64373b38128877bb6574bc18260ce302f75cfcd035f7ec7b3ea73c0fc46ddf52` |

## 检索及支持范围

- `get` 接收大小写敏感的稳定编号。`resolve` 支持精确名称、中文别名或编号。多个精确候选会触发 `RuleAmbiguity`，最多列出 20 条供澄清。代际和版本不匹配会触发 `RuleVersionError`，缺失记录或不合规条件抛出 `ValueError`。
- `search` 返回候选。可按 `kind, rank, level, rarity, category, trait, tradition, spell_class` 检索，`archetype` 限定为带原型标签的专长，`monster` 对应 NPC，`item` 包括不同物品类型。等级、环级与熟练度是不同概念。按环级与传承列出的普通法术排除戏法和专注法术。每页 1 至 100 条，用 `offset` 翻页。无匹配返回空列表。
- 先按 SQLite 唯一键和规范化名称匹配。名称做 Unicode NFKC、大小写与空白归一。精确词被类型、版本或筛选条件排除时直接返回空。其余检索将中文切为相邻双字，英文按词拆分，以 [FTS5 BM25](https://www.sqlite.org/fts5.html#the_bm25_function) 按名称、别名、分类属性及前置条件加权，权重为 10、8、2、1。无命中时以名称和别名的 trigram 索引查子串，短于三个字符时回退到 `instr`。输入最多 256 字符，模糊检索最多 24 个不同词项。模型无法指定 SQL、FTS 表达式、文件或程序。
- `dependencies` 按同一代际的显式实体编号逐层访问，默认 1 层 20 条，最多 2 层 64 条，去重并阻断循环。导入时仅解析可唯一定位的已知包引用和经人工核对的固定关联。复杂引用、歧义及超过单条 64 条的关联标为 `unresolved_links`。扩展索引有 3,208 条记录带此标记。扩展检索提供核查线索，无法据此认定依赖完整。
- `action_cost` 是可用的整动作数量列表，`[0]` 仅表示明确的自由动作。反应、被动、其他耗时及缺失数据须查看 `action_type` 和 `unsupported`。前置条件为来源提供的字段，未给出条件不能据此认定资格。伤害表达式、升级表、条件谓词及 Foundry 规则元素一律不由本模块解释执行。未支持字段在 `unsupported` 中按名称保留，原值仅存私用源文档。
- 最近一次选择查询的 `diagnostics` 含检索方式、命中编号、出处、时间、版本及指纹，不保留检索文本。证据不受旧的 320 字世界书限制。服务层须逐条装入足量预算，必要条件过长时应分次查证或阻塞裁定。

## 实测

固定提交的 22 个包共核对 21,976 个源 JSON，原始字节合计 88,681,874。因缺出版物标题跳过 16 条。其余 21,960 条的源哈希均已与本机原始字节比对，另有 8 条程序摘要。上游标记 ORC 的源记录有 15,900 条，标记 OGL 的有 6,060 条。许可和代际分别取值，禁止互相推断。

在 Windows、Python 3.10、SQLite 3.35.5 上运行上述命令。评测使用 [固定手工标注问题](pf_data/queries.json)。小库 37 题，扩展库 70 题，覆盖中英文、全角输入、同名跨类型、原型前提、属性筛选、跨实体关联、模糊匹配及无匹配问题。每档先预热一次，逐题重复 50 轮，记录 `perf_counter_ns` 的近邻分位数。每个问题单独限定代际。1 万和 2 万档在保留内置记录和标注目标后按稳定编号的 SHA-256 顺序补充真实记录，临时库仅用于测量检索，不复制原始文档。

| 总条数（重制 / 旧版） | 查询次数 | Recall@5 | 精确命中 | 无匹配判对 | P50 / P95 毫秒 | 估算 Token P50 / P95 | 超出 2,048 的题数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 76（59 / 17） | 1,850 | 36/36 | 20/20 | 6/6 | 0.0310 / 0.0832 | 324 / 835 | 0 |
| 10,000（7,503 / 2,497） | 3,500 | 68/70 | 38/38 | 8/8 | 0.0288 / 0.1058 | 367 / 901 | 0 |
| 20,000（15,027 / 4,973） | 3,500 | 68/70 | 38/38 | 8/8 | 0.0348 / 0.2565 | 367 / 1,631 | 1 |
| 21,968（16,495 / 5,473） | 3,500 | 68/70 | 38/38 | 8/8 | 0.0374 / 0.2380 | 367 / 1,631 | 1 |

Recall@5 按命中的目标编号数除以全部标注的正例编号数计算。精确命中要求返回的候选编号集合完全相等。扩展库前置条件 8/8 与标注逐项相符。宽泛问题 `fire` 的前五项漏掉 Fireball 和 Breathe Fire，单独用精确名称可取回。此小型定向评测不能代表所有自然语言问题。按项目 `game_usage` 的方法，用完整候选 JSON 的 UTF-8 字节数除以 3 向上取整估算证据预算，最大为 2,186。没有截短必要字段。延迟只包括本地检索和数据解析，排除构建、开库和序列化。模型调用 0 次，没有实测模型延迟。另测完整重制版首次开库及核验约 94 毫秒，100 次重复打开并关闭的 P50/P95 为 1.11/1.58 毫秒。

## 来源与使用范围

本项目的 Python 实现、手工检索标签及评测题独立编写。机械事实参照 Paizo Inc. 的《Pathfinder Player Core》（2023）等逐条标注的出版物及 PF2e for Foundry VTT 志愿者团队整理的资料。内置清单保留必要名称、编号、前提、数值与出处。规则模块使用用户提供的 `Golarion_PF2e_Worldbook.json` 核对规则引用。背景条目通过[独立的本机世界书索引](PF2E.md)接入。仓库不随附该文件、第三方规则正文、原始数据包、插图、脚本或扩展库。

本机导入的 ZIP、SQLite 及其中的源文档按私用范围管理。本工具没有公开数据导出功能。上游[项目许可说明](https://github.com/foundryvtt/pf2e/blob/ad8e25406dea8447ffe2503ec869919a17e3f736/README.md)区分代码、游戏内容和双方合作授权。公开发布前应分别核对 [Paizo 授权政策](https://paizo.com/licenses)、[ORC 正文](https://downloads.paizo.com/ORC_License_FINAL.pdf)、[上游 ORC 署名及保留内容说明](https://github.com/foundryvtt/pf2e/blob/ad8e25406dea8447ffe2503ec869919a17e3f736/static/licenses/ORCLicense.md)和 [OGL 1.0a 及版权声明](https://github.com/foundryvtt/pf2e/blob/ad8e25406dea8447ffe2503ec869919a17e3f736/static/licenses/OpenGameLicense.md)。逐项确认署名、许可文本与版权声明义务，并排除没有取得发布授权的保留内容、产品标识、商标、专名与设定。不要仅凭文件中的许可标签或可公开访问的仓库推断再发行权。

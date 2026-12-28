# PF2e 一级法师演武

`pf_engine.py` 提供一场可复算的原创港区演武。适配器标识为 `pf2e`，版本为 `remaster-1`。这里只支持下列一级法师和固定场地，旧轻量跑团继续使用原有规则。导入其他专长或法术不会自动增加可执行动作。

## 离线演示

在已经初始化离线样例、包含 `pf_rules.py` 和 `pf_data/` 的隔离工作树内，从 `AgentBoard/` 用 PowerShell 运行。演示预设 d20 出 10、d4 出 2、d6 出 3，不连接模型或服务，不读写战役。

```powershell
@'
from pf_rules import RuleResolver
import pf_engine as pf

with RuleResolver() as rules:
    builds = ["scholar", "slinger"]
    state = pf.new_encounter(builds, rules)
    events = []
    while state["won"] is None:
        intent = pf.default_intent(state)
        state, event = pf.resolve(state, intent, lambda sides: sides // 2, rules)
        print(event["sequence"], event["text"])
        events.append(event)
    assert pf.replay(builds, events, rules) == state
    print(len(events), state["won"], state["actors"]["foe"]["hp"])
'@ | python -X utf8 -B -
```

最后一行应为 `9 True 0`。同样的演示也可以用 `choices(state)` 取得可用菜单，逐步指定 `{"id": "strike"}` 等动作。定向测试用 `python -X utf8 -B -m unittest -v test_pf_engine`。完整离线测试用 `python -X utf8 -B setup_worktree.py --test`。

## 构筑从何而来

[人类](https://2e.aonprd.com/Ancestries.aspx?ID=64)采用多才人类传承，在一级获得一个通用专长。族裔专长选[天生技能](https://2e.aonprd.com/Feats.aspx?ID=4479)。[学者背景](https://2e.aonprd.com/Backgrounds.aspx?ID=440)选择奥法，受训后取得对应的确保专长。职业为[法师](https://2e.aonprd.com/Classes.aspx?ID=39)，选[战斗魔法学派](https://2e.aonprd.com/ArcaneSchools.aspx)及[法术替换](https://2e.aonprd.com/ArcaneThesis.aspx)论文，随身武器作为奥术联结物。论文、确保的使用和日常活动不在本场菜单中。

[属性提升](https://2e.aonprd.com/Rules.aspx?ID=2036)从六项调整值均为零开始。人类提升智力和敏捷，学者提升智力和表内自由项，法师提升智力。最后提升智力、敏捷、体质、魅力，投掷学者将最后的魅力改为力量。每阶段不重复提升同一属性。初始生命为人类 8 加法师 6 加体质调整值，[健壮](https://2e.aonprd.com/Feats.aspx?ID=5227)再加 1。基础速度 25 尺，[健步](https://2e.aonprd.com/Feats.aspx?ID=5150)再加 5 尺。

| 构筑编号 | 学者自由项 | 通用专长 | HP | AC | 威吓 | 武器和准备差异 |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `scholar` | 魅力 | 健步 | 15 | 15 | +5 | 匕首、电弧、三次力能弹幕 |
| `sentinel` | 体质 | 健壮 | 17 | 15 | +4 | 同上 |
| `duelist` | 敏捷 | 健步 | 15 | 16 | +4 | 匕首攻击 +6 |
| `warder` | 感知 | 健壮 | 16 | 15 | +4 | 一次力能弹幕换成秘法护甲 |
| `slinger` | 力量 | 健壮 | 16 | 15 | +3 | 木棒替代匕首，念动射弹替代电弧 |

一级受训熟练加值为 +3，专家为 +5。意志达到专家，强韧、反射、察觉、简单武器、无甲防御和法术均受训。法术攻击为 +3 加智力 +4，法术 DC 为 17。无甲 AC 为 10 加 3 加敏捷。11 项受训技能按[重复受训技能替换规则](https://2e.aonprd.com/Rules.aspx?ID=2037)分配。

- 学者提供奥法和学术学识。法师重复的奥法改选威吓。
- 法师额外给 2 加智力调整值，共六项，选体操、手艺、交涉、医疗、神秘、社会。
- 五套预设都用天生技能补上隐秘与运动。自选时也可以改成欺骗与表演或自然与宗教。

### 自选构筑

在「席位与构筑」中点「调整」。服务端对七项选择逐一校验，实时返回属性、技能、HP、AC、攻击、豁免和法术 DC。采用构筑后按同一套规则重新计算。菜单共 720 种合法组合，五套预设均在其中。

| 选择 | 接口字段 | 可用值 |
| --- | --- | --- |
| 学者第二项提升 | `background` | `str`、`dex`、`con`、`wis`、`cha` |
| 最后四项中除智力、敏捷和体质外的一项 | `free` | `str`、`wis`、`cha` |
| 多才人类的通用专长 | `general` | `fleet` 健步或 `toughness` 健壮 |
| 联结武器 | `weapon` | `dagger` 匕首或 `club` 木棒 |
| 攻击戏法 | `attack` | `arc` 电弧或 `projectile` 念动射弹 |
| 第二个普通准备槽 | `prepared` | `barrage` 力能弹幕或 `armor` 秘法护甲 |
| 天生技能 | `training` | `scout` 隐秘与运动、`speaker` 欺骗与表演、`naturalist` 自然与宗教 |

```python
custom = dict(background="dex", free="wis", general="toughness", weapon="dagger",
              attack="arc", prepared="armor", training="speaker")
with RuleResolver() as rules:
    card = pf.preview(custom, rules)
    state = pf.new_encounter([custom, "sentinel"], rules)
    assert card["hp"] == state["actors"]["p1"]["hp"]
```

法术书含 10 个常见奥术戏法和 5 个常见一环法术。课程另给护盾术、喷火和力能弹幕。实际准备 5 个戏法（电弧或念动射弹，加侦测魔法、光亮术、魔法伎俩、传讯术）和课程戏法护盾术。一环的前两格是普通准备槽，最后一格为课程专用的力能弹幕。护法学者第二格为秘法护甲，其余普通格均准备力能弹幕。两个同名准备槽分别消耗。学派给的力场箭使用独立的 1 点专注池。

`build_options()` 返回预览，开场时再用固定版本的规则逐项核验属性提升、专长等级和前置条件、职业特性、武器、法术资格、槽位、动作成本和已支持的机械字段。角色卡中的 `boosts`、`proficiencies`、`rule_ids` 可对照来源。字段缺失或已核验条件改变时拒绝开场。

## 演武范围与裁定

港区擂台的约定由本项目原创。先攻已排好，1 至 6 名玩家按座次行动，随后轮到唯一的守卫。双方相邻、无遮挡、能看见和听清彼此，使用共同语言。每位法师持有联结武器，场上备有可供念动射弹使用的无人持有小石子。守卫使用匕首，生命为 4 加玩家人数乘 12，AC 15、反射和意志均 +5、攻击 +6、力量 +2。它是场景自定义对手。HP 到 0 退出演武。守卫退出即玩家获胜，全员退出或 30 轮（三分钟）内未击退守卫即挑战失败。

每名参赛者[回合开始](https://2e.aonprd.com/Rules.aspx?ID=2428)有三个动作，剩余动作无法带入下回合。`end` 可[提前结束](https://2e.aonprd.com/Rules.aspx?ID=2429)。[四级检定](https://2e.aonprd.com/Rules.aspx?ID=2286)以 d20 加调整值对照 DC 和正负 10 的界线，天然 20 或 1 再向上或向下调整一级。以下动作均由服务端菜单限定目标。

| 动作编号 | 成本 | 本场结算 |
| --- | ---: | --- |
| `strike`、`strike.p1` 等 | 1 | [打击](https://2e.aonprd.com/Actions.aspx?ID=2306)检定对 AC。[匕首](https://2e.aonprd.com/Weapons.aspx?ID=358)用敏捷命中，造成 1d4 加力量穿刺伤害。[木棒](https://2e.aonprd.com/Weapons.aspx?ID=357)用力量命中，造成 1d6 加力量钝击伤害。大成功翻倍。守卫须选明尚在场的玩家。 |
| `demoralize` | 1 | [挫志](https://2e.aonprd.com/Actions.aspx?ID=2395)用威吓对守卫意志 DC，成功或大成功施加[恐惧](https://2e.aonprd.com/Conditions.aspx?ID=76) 1 或 2。同类取高值，检定和 DC 减去当前值，在守卫回合结束时减一。无论结果如何，守卫对该席的十分钟免疫持续至散场。 |
| `arc` | 2 | [电弧](https://2e.aonprd.com/Spells.aspx?ID=1509)单目标，2d4 电击伤害。[基本反射豁免](https://2e.aonprd.com/Rules.aspx?ID=2297)从大失败到大成功依次为双倍、全额、向下取半、零。 |
| `projectile` | 2 | [念动射弹](https://2e.aonprd.com/Spells.aspx?ID=1718)法术攻击检定对 AC，命中 2d6 钝击伤害，大成功翻倍。 |
| `shield` | 1 | [护盾术](https://2e.aonprd.com/Spells.aspx?ID=1671)给予 AC +1 环境加值，到自己的下一回合开始。选择时即同意在首次物理命中时用一次反应[格挡](https://2e.aonprd.com/Feats.aspx?ID=5212)，减伤至多 5，护盾消失，十分钟内无法再用。若未格挡，下回合可再次施放。 |
| `armor` | 2 | [秘法护甲](https://2e.aonprd.com/Spells.aspx?ID=1611)消耗对应准备槽，AC +1 物品加值，可与护盾叠加，本场持续。全部角色的敏捷均低于 +5 上限。 |
| `bolt` | 1 | [力场箭](https://2e.aonprd.com/Spells.aspx?ID=1896)花 1 点专注，自动命中，造成 1d4+1 力场伤害。 |
| `barrage.1` 至 `.3` | 1–3 | [力能弹幕](https://2e.aonprd.com/Spells.aspx?ID=1536)每次施放消耗一个对应的准备槽。每动作一发，自动命中同一目标，每发独立掷 1d4+1，合并为一次力场伤害。 |
| `bond.1` 至 `.3` | 1–3 | 当日至少已施放一次准备的力能弹幕后，可用一次免费动作汲取联结物，立即按正常动作数重施该法术，免用新槽。两步原子结算。 |

[多重攻击减值](https://2e.aonprd.com/Rules.aspx?ID=2289)在同一回合按攻击次数计算。当前用匕首为 0、−4、−8，木棒和念动射弹为 0、−5、−10。未命中也计次，电弧等豁免或自动命中法术不计次。

## 接口及安全边界

- `new_encounter(builds, rules)` 接受预设编号或完整的自选构筑对象组成的列表，规则从服务端的 `RuleResolver` 获取。状态可直接序列化为 JSON，含规则版本、数据指纹、座次、轮次、剩余动作和各自资源。需要恢复时，服务层先核对锁定版本和指纹。
- `choices(state)` 只给当前行动者提供合法菜单。`resolve(state, {"id": ...}, roller, rules)` 只接受一个菜单编号，额外参数、超支、越权目标和未知条目都拒绝。返回新状态和事件，原状态不变。`roller(sides)` 必须由服务端提供，返回 1 至面数之间的整数。
- `public(state)` 只给公共战况。`public(state, "p1")` 增加本席构筑和资源，`public(state, "gm")` 提供各席机械卡。调用方必须先完成身份授权。玩家个人目标及记忆由上层单独保管，未知卡片字段不会透传。不要把完整状态或其他人可用的菜单发给玩家。
- 事件保存顺序号、行动者、目标、成本、来源编号、检定、原始骰型与点数和伤害结果。`apply_event(state, event, rules)` 用事件记录的骰点复算，比较全部字段，拒绝重复或跳号。`replay(builds, events, rules)` 从初始阵容重放，最多 630 个事件。新意图的幂等键、分支、持久化、事务和消息权限由上层负责。同一持久化事件应走复算接口，不能再次请求新骰。
- 支持范围限于上表，尚无通用先攻、移动距离、死亡与濒死、升级、其他状态或反应、法术升环、装备符文、复杂专长和原型结算。没有菜单的行为需明确人工裁定。模型叙述不写入数值状态。

## 来源边界

构筑和战斗使用 [Foundry PF2e 固定规则数据](https://github.com/foundryvtt/pf2e/tree/ad8e25406dea8447ffe2503ec869919a17e3f736/packs/pf2e)中的 Player Core 重制版机械字段，以及上文所列 Archives of Nethys 规则的独立核对结果。规则记录按稳定编号、类别、数据版本和指纹绑定，中文名称仅用于展示或检索。引擎代码、测试、角色姓名和演武场景为项目原创。本模块不包含上游脚本、插画、整本规则或世界设定原文。资料的出版物、许可和允许范围随规则数据管理，不因本适配器可读取而取得额外发布授权。

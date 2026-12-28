# 散场之后 · AP1 接口和验收样例

AP1 规定三款桌游、工作台和本机社交模块的交接方式。存档版本与接口版本分别演进。战役角色、战役存档和访客服务各自独立。用户操作见 [使用说明](README.md)和[群聊与关系记忆](SOCIAL.md)。

## 共同样例

下面的对象仅用于合成测试。摘要展示本例的语义，实际保存逐字采用原局核验结果。A、B 昵称相同，可以共用同一个模型。C 未在场。

```json
{
  "members": [
    {"id": "A", "name": "同伴", "avatar": "", "enabled": true},
    {"id": "B", "name": "同伴", "avatar": "", "enabled": true},
    {"id": "C", "name": "丙", "avatar": "", "enabled": true}
  ],
  "new_game": {"action": "new", "game_type": "beacon", "seats": [null, {"agent":"A"}, {"agent":"B"}]},
  "source": {
    "ref": {"memory_id": 41, "rev": 2}, "room": 17, "round": 2, "game_type": "beacon",
    "body": "供能 3/3，校光 1/2，未点亮", "witnesses": ["A", "B"]
  },
  "read": {"action": "album.detail", "ref": {"memory_id": 41, "rev": 2}, "payload": {"room":17}},
  "write": {"action": "feed.post", "request_id": "fixture-request-0001", "ref": {"memory_id":41,"rev":2}, "payload":{"body":"下局先一起核对缺口。"}},
  "success": {"ok": true, "data": {"id": 7, "rev": 1, "replayed": false}},
  "failure": {"ok": false, "error": {"code":"stale", "message":"记录已变化，请刷新后重试。"}}
}
```

按以下顺序验证。已提交终局只产生候选，确认后才产生共同经历。自动互动默认关闭。开启后，新确认且获准的原局可有动态、回复和邀约。A 对 B 的看法只在 A 的授权上下文出现。改邀 C 只提供新局配置。第 41 条记录被遗忘后，基于第 2 版的输出不可提交。接受邀约只预填，最后确认才开桌，重试返回同一房间。

## 桌游和记忆

| 负责模块 | 接口与约束 |
| --- | --- |
| 角色卡 `member_context` | `directory(c, profiles)` 只给已启用的成员 ID、称呼、本机头像版本与启用状态。桌游再核模型准入。房主可见的头像地址和内部 ID 不提供给访客。 |
| 模型输入 | `prepare(c, profiles, agent, members, *, scene, restricted=True, impressions=False, seat_labels=None)` 只暴露返回对象的 `identity` 和 `data` 给模型，`members` 是完整 AI 受众。传入的 `seat_labels` 仅指本桌公开席号和开局昵称，用来区分同名及改名的玩家。场景为 `game`、`social`、`interview` 或 `review`。不持锁调用。提交前在写事务中用 `current(c, profiles, prepared, members, *, restricted=True, impressions=False, seat_labels=None)` 重查，`copies(text, prepared)` 作附加复述保护。过期时丢弃，并保留实际调用回执。 |
| 范围 | 先按来源和见证人交集过滤，再限制数量和长度。来源不全的自记不跨场景。单 AI、旧同人多席、访客和默认混合局使用受限人格。单机社交局可主动启用本人对在场者的获准印象。自动动态、复盘不带个人看法、私聊或局内秘密。 |
| 开局 | `GET /api/game-catalog` 返回 `games` 和 `campaigns`，每种桌游的 `players` 是可用统一成员。保留 `/api/game`，`seats` 以 `null` 表示房主、`guest:编号` 表示当前朋友、`{"agent":"ID"}` 明确表示成员，兼容无歧义的 ID 字符串。`/api/cast` 返回 410，旧的 `instances` 开局参数会被拒绝并提示刷新。一张卡一席，允许昵称重名，以席号区分。 |
| 引擎与注册 | 保留 `Game.create(seats, options)`、`Game.restore(snapshot)`、三个引擎的原构造与 `load` 接口。席位只用 `agent`、`name` 和访客的 `peer`。新局显式设置实例属性 `snapshot_version=2` 和 `game_type`，不依赖图鉴。局内心智仅有 `reads/note/day/period` 等短期判断。保留狼局 `award`，另两桌可跳过 `review`。 |
| 读档 | 保持 `game_archive.load_table/read_room/dump_table`。v2 禁止实例、人格和经验字段。无版本及 v1 按原规则严格读，旧席位和队列按原样隔离。无法确认身份时提示恢复，不能覆盖未完局。旧映射集中到 `legacy_tables`，仅用于兼容。旧经验表可缺省，仅在恢复时验证，`wolf_memory.verify_rooms(c,tables,profiles)` 返回房间数与损坏编号。 |
| 公开来源 | `public_rounds.options(c,profiles,room)` 从已结束原局返回 `[{round,body,witnesses}]`，至少两位不同 AI。狼局只给整局核实规则与结果，另外两桌按已结轮次。提前结束单独标识。不得从原始日志、私价、个人贡献或身份推断共同事实。 |
| 个人建议 | 复盘只给本人提出可选建议，评分中只能依据已公开结算，不能将策略落入牌桌快照。房主确认时重新核对候选、身份、来源版本与归属，再调 `member_context.confirm_review(c,profiles,*,agent,source,origin,body,rev=0)` 写统一自记。个人复盘只接受 `game` 的 `{room,round}`。从采访记下发言另用 `/api/bonds` 的 `room` 来源 `{topic,line}`。旧同人多席不自动成长。 |

## 本机社交

房主工作台通过同源 JSON `POST /api/afterparty` 访问。请求上限沿用 64000 字节，访客和独立战役无入口。新服务使用 `handle(c,ctx,request)`，持久模块另有 `initialize(c)`、`validate(c)`。宿主保有 SQLite 连接、事务和回滚权。只读查询不改变任务或未读状态。业务拒绝区分输入、授权、失效、版本冲突、重复、占用和限额，不回传内部异常。

- `ctx.actor` 来自宿主，`ctx.now` 为 UTC 秒。宿主用 `ctx.resolve(ref,audience)` 同时核验现存的统一记忆、原局、版本和完整受众，返回样例中的来源对象。浏览器不能声明作者、见证人或可信摘要。请求带完整动作名与 `payload`，写入带 `request_id`，修改还带 `expected_rev`。同号同参重放返回可核对的回执，同号异参拒绝。
- `relation.*`、`album.*` 是只读投影，按原局去重，明确评价按持有人、对象、原记录和版本生效。确认、修订、遗忘仍在 `/api/bonds`。已保存的游戏结算不能改写。
- `feed.*`、`automation.*` 使用 `ap_feed_`、`ap_job_` 表。终局条件更新命中后，同一事务调用 `ap_feed.on_ended(c,room_id)`。确认后调用 `on_confirmed(c,ctx,ref)`，旧局不回填。撤回时使引用及衍生任务失效。认领和预算预留先提交，再锁外调用模型，最后重验。每局至多 1 帖、2 条评论、1 次邀约、4 次尝试，每工作区本地日 20 次尝试。无结果和失败也计数，缺少用量为未知。重启暂停，不默认重跑。
- `interview.*`、`invite.*` 使用 `ap_action_` 表。采访仅经原群聊，2–6 人，默认邀请接话，可改自由聊天。有活跃话题只保留草稿。邀约消费与 `Games.change(new)` 插入新局共用写事务，检查版本、名单和现有桌。仅保留获准的配置，重验在线席。失败不消耗，重放不重开。
- 前端通过 `window.AgentBoardAfterparty.mount(root,ports)` 挂载。请求走 `ports.request`，由宿主接来源、角色卡、话题、回忆确认及大厅预填。离开时销毁订阅和短期表情。仅为已提交的公开内容显示 `neutral/happy/thinking/proud/surprised/awkward/speechless/sad`，暗牌时中性，缺图降级，可关闭并尊重减少动态效果。

## 开局、确认与重新连接

- 大厅开局提交 `current`（当前桌号，无历史时为 0）、`request_id`、`game_type` 和 `seats`。已接受的邀约另带 `invite: {id,rev}`。单机社交局传 `social: true`，有访客时服务端关闭跨局印象。先查回执，再检查桌号、活动桌和当前席位资格。开局和消费邀约同成同败。
- 已结束的桌通过 `candidate.list` 查询公开结算。游戏经历的 `/api/bonds` 确认带原文、`origin`、`request_id` 及当前 `automation_rev`。设置刚被修改时，先读新预算，再由用户重新决定。服务端重建见证人名单，访客无确认权限。个人建议用 `/api/game` 的 `confirm_review`，带 `room`、`agent`、`rev`、`request_id`，不采信客户端回传的建议正文。
- 采访用 `interview.prepare` 保存草稿，再用 `interview.start` 核验并交给 `Discussion.change`。群聊事务提交后才启动调度，公开房间请求不能直接传入内部采访参数。回放跳转只接受当前页面仍有效的来源。
- 自动任务认领后保留尝试次数。开始生成、建立共享 HTTP 连接后及提交结果时都要重新确认授权。网络调用与重试退避均在锁外进行。数据库忙只重试原结算。无法核实的服务响应保留未知状态，避免再次发送相同内容。已经发出的请求无法撤回。
- 房主填写的动态、评论或采访草稿只在当前页面会话中暂存，未核实的写入回执保留同一请求号。原文重试可核对原记录，改稿产生新请求号。已提交的采访草稿由服务保存。清除浏览器记录、刷新页面或切换身份可能丢失尚未提交的文字。

## 复验入口

在初始化过的独立工作树内，用临时数据运行下列命令。浏览器检查要求本机已有 Playwright 和可启动的浏览器，配置见 [群聊与关系记忆](SOCIAL.md#离线验收)。

```powershell
python -X utf8 -B -m unittest test_character test_default_members test_member_context test_memory test_growth_revision test_bonds test_public_rounds
python -X utf8 -B -m unittest test_identity_migration test_afterparty_visibility test_afterparty_e2e
python -X utf8 -B -m unittest test_ap_host test_ap_feed test_ap_jobs test_ap_actions test_ap_relations test_interviews
python -X utf8 -B setup_worktree.py --test
python -X utf8 -B setup_worktree.py --smoke
node --test
python -X utf8 -B social_ui_check.py
python -X utf8 -B afterparty_ui_check.py
```

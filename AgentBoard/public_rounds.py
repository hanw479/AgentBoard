"""Host-only public outcomes for shared memories and personal review."""
from game_archive import LEGACY_COLUMNS, ROOM_COLUMNS, VERSION, load_table, read_room
from game_registry import GAMES
from legacy_tables import unverified_seats
from werewolf import VILLAGER, WOLF


def _wolf_outcome(table):
    # An ended archive validates the awards, but result alone is not evidence.
    # Never copy a log line, a seat or a role into the returned fact.
    unknown = ("对局已结束", False, False)  # public wording, early ending, verified outcome
    reveals = [i for i, row in enumerate(table.log, 1)
               if not row["author"] and row["ch"] == "public" and row["period"] == "终局"
               and "。身份揭晓：" in row["text"]]
    if len(reveals) != 1:
        return unknown
    index = reveals[0]
    # Old unversioned rooms may not carry a separate report boundary.
    end = getattr(table, "report_end", None if hasattr(table, "snapshot_version") else index)
    if type(end) is not int or end != index:
        return unknown
    row = table.log[index - 1]
    title, _, roster = row["text"].partition("。身份揭晓：")
    if row["day"] != table.day or title != table.result or roster != "，".join(
            f"{p['id']}号 {p['role']}" for p in table.players):
        return unknown
    if title == GAMES["wolf"].early_end:
        return "房主提前结算，本局平局", True, True

    # A normal win must also be possible under the final public board and rule.
    wolves = len(table.live(WOLF))
    good = len(table.live()) - wolves
    if not wolves:
        expected = "好人阵营获胜" if good else "双方同归于尽，平局"
    elif not good or (table.win == "屠边" and len(table.live(VILLAGER)) in (0, good)):
        expected = "狼人阵营获胜"
    else:
        return unknown
    return (expected, False, True) if title == expected else unknown


def _wolf(table):
    size = len(table.players)
    rule = "屠边" if table.win == "屠边" else "屠城"
    outcome, early, verified = _wolf_outcome(table)
    opening = table.log[0]
    setting = "有警长" if table.sheriff else "无警长"
    if (opening["author"] or opening["ch"] != "public" or
            opening["text"] != f"欢迎入座。{size} 人暗牌 · {rule} · {setting}。请查看法官私信。"):
        return f"狼人杀 · {size} 人局，对局已结束。", early, False
    election = "开启" if table.sheriff else "未开启"
    return f"狼人杀 · {size} 人局，采用{rule}规则，{election}警长竞选。{outcome}。", early, verified


def _beacon(entry):
    station = entry["station"]
    result = "点亮了灯塔" if entry["success"] else "未点亮灯塔"
    return (f"灯塔接力第 {entry['round']} 轮，团队供能 {entry['power']}/{station['power']} 点，"
            f"校光 {entry['focus']}/{station['focus']} 点，{result}。")


def _auction(entry):
    hired = sum(row["outcome"] == "获聘" for row in entry["rows"])
    pool = entry["contract"]["pool"]
    result = (f"{hired} 人获聘，每人分得 {entry['share']} 百万"
              if hired else "无人获聘，委托金全部回港")
    return f"百万美金第 {entry['round']} 轮，委托金 {pool} 百万，{result}。"


def _ended_room(c, room):
    if type(room) is not int or not 0 < room < 2**63:
        raise ValueError("无效的房间编号")
    columns = {r["name"] for r in c.execute("PRAGMA table_info(wolf_rooms)")}
    if not {"id", "created", "size", "status", "result", "data"} <= columns:
        raise ValueError("对局存档缺少必要字段")
    select = ROOM_COLUMNS if "game_type" in columns else LEGACY_COLUMNS
    row = c.execute(f"SELECT {select} FROM wolf_rooms WHERE id=?", (room,)).fetchone()
    if row is None:
        raise ValueError("找不到这场对局")
    table = read_room(row)
    if table.status != "ended":
        raise ValueError("请等对局和复盘结束后再记录共同经历")
    return table


def _facts(table, *, shared):
    """Only verified AI seats can witness an outcome. Guests and names never confer membership."""
    agents = [p["agent"] for p in table.players if p["agent"] is not None]
    witnesses = list(dict.fromkeys(agents))
    if shared and len(witnesses) < 2:
        raise ValueError("需要至少两位不同的 AI 成员同桌参与")
    if not shared and (not agents or len(witnesses) != len(agents)):
        raise ValueError("个人复盘需要能唯一确认的 AI 席位")
    current = getattr(table, "snapshot_version", None) == VERSION
    if not current and unverified_seats(table.players):
        raise ValueError("无法确认这场对局的 AI 席位归属")

    kind = getattr(table, "game_type", "wolf")
    if kind == "wolf":
        body, early, verified = _wolf(table)
        texts = [body]
    elif kind in ("millions", "beacon"):
        if not table.ledger:
            raise ValueError("这场对局没有已结算的轮次")
        describe = _beacon if kind == "beacon" else _auction
        # Engine validators replay settled rounds. Skipping the review does not shorten the ledger.
        early = len(table.ledger) < table.rounds
        verified = not early and table.summary is not None
        # Pre-AP1 memories are verified byte-for-byte against their original summaries.
        suffix = "本局提前结束。" if current and early else ""
        texts = [describe(entry) + suffix for entry in table.ledger]
    else:
        raise ValueError("这款游戏暂不支持记录共同经历")
    automatic = shared and current and not early and verified
    rows = [dict(round=i, body=body, witnesses=witnesses.copy()) for i, body in enumerate(texts, 1)]
    return dict(game_type=kind, early=early, automatic=automatic, options=rows)


def recorded_options(c, room):
    """Rebuild a past fact from the archive alone. Never authorize a new action here."""
    return _facts(_ended_room(c, room), shared=True)["options"]


def _summary(table, profiles, *, shared):
    result = _facts(table, shared=shared)
    witnesses = result["options"][0]["witnesses"]
    if not isinstance(profiles, dict) or any(not isinstance(profiles.get(key), dict) for key in witnesses):
        raise ValueError("这场对局的成员档案不完整")
    result["automatic"] = result["automatic"] and all(
        profiles[agent].get("enabled", True) is True for agent in witnesses)
    return result


def summary(c, profiles, room):
    """Check one committed ending. Eligibility never constitutes consent to run a task."""
    return _summary(_ended_room(c, room), profiles, shared=True)


def options(c, profiles, room):
    """Shared memories require a committed ending and at least two distinct members."""
    return summary(c, profiles, room)["options"]


def review_options(table, profiles):
    """A provisional public summary, never authority to commit a memory."""
    if table.status not in ("scoring", "ended"):
        raise ValueError("请等对局进入结算后再复盘")
    return _summary(load_table(vars(table)), profiles, shared=False)["options"]


def personal_options(c, profiles, room, agent):
    """Re-read the committed outcome and check the proposed strategy's owner."""
    rows = _summary(_ended_room(c, room), profiles, shared=False)["options"]
    if agent not in rows[0]["witnesses"] or profiles[agent].get("enabled", True) is not True:
        raise ValueError("只有在场且已启用的成员可确认个人复盘")
    return rows

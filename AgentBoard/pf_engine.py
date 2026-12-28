"""Pinned Player Core subset for an original, three-minute exhibition bout.

No I/O, network, model callbacks, or evaluation of imported text. Players choose
one exact menu ID. The service supplies a RuleResolver and a trusted dice source.
"""
from copy import deepcopy
import json


RULESET_ID = "pf2e"
RULESET_VERSION = "remaster-1"
DATA_VERSION = "ad8e25406dea8447ffe2503ec869919a17e3f736"
MAX_ROUNDS = 30
DEGREES = ("大失败", "失败", "成功", "大成功")

# No display name, model output or uploaded macro is an execution key.
HUMAN = "pf2e:ancestries:IiG7DgeLWYrSNXuX"
VERSATILE = "pf2e:heritages:hFBwsVcSnNCJoimo"
SCHOLAR = "pf2e:backgrounds:v0WPfxN6G8XFfFZT"
WIZARD = "pf2e:classes:RwjIZzIxzPpUglnK"
ARCANE_SCHOOL = "pf2e:class-features:7nbKDBGvwSx9T27G"
ARCANE_THESIS = "pf2e:class-features:M89l9FOnjHe63wD7"
SCHOOL = "pf2e:class-features:E4GZDMn4DYk6qSEV"
SPELLCASTING = "pf2e:class-features:S6WW4Yyg4XonXGHD"
THESIS = "pf2e:class-features:QzWXMCSGNfvvpYgF"
BOND = "pf2e:class-features:au0lwQ1nAcNQwcGh"
DRAIN = "pf2e:actions:v82XtjAVN4ffgVVR"
NATURAL_SKILL = "pf2e:feats:Rfyhlyql1GSoDkI2"
ASSURANCE = "pf2e:feats:W6Gl9ePmItfDHji0"
FLEET = "pf2e:feats:Ux73dmoF8KnavyUD"
TOUGHNESS = "pf2e:feats:AmP0qu7c5dlBSath"
STRIKE = "pf2e:actions:VjxZFuUXrCU94MWR"
DAGGER = "pf2e:equipment:rQWaJhI5Bko5x14Z"
CLUB = "pf2e:equipment:c58wczIzH2gzeXQL"
DEMORALIZE = "pf2e:actions:2u915NdUyQan6uKF"
FRIGHTENED = "pf2e:conditions:TBSHQspnbcqxsmjL"
SHIELD_BLOCK = "pf2e:feats:jM72TjJ965jocBV8"
SHIELD = "pf2e:spells:TVKNbcgTee19PXZR"
ARC = "pf2e:spells:kBhaPuzLUSwS6vVf"
BARRAGE = "pf2e:spells:gKKqvLohtrSJj3BM"
BOLT = "pf2e:spells:Hu38hoAUSYeFpkVa"
FIRE = "pf2e:spells:y6rAdMK6EFlV6U0t"
ARMOR = "pf2e:spells:aAbfKn8maGjJjk2W"
PROJECTILE = "pf2e:spells:60sgbuMWN0268dB7"
CHECKS = "pf2e:definitions:degrees"
MAP = "pf2e:definitions:map"
START = "pf2e:definitions:start-turn"
END = "pf2e:definitions:end-turn"
BASIC_SAVE = "pf2e:definitions:basic-save"
BOOSTS = "pf2e:definitions:boosts"
ATTACKS = "pf2e:definitions:attacks"
SKILL_CHECKS = "pf2e:definitions:skills"

# The first 5/10 cantrips are prepared. Shield is a curriculum cantrip.
# Breathe Fire and Force Barrage are the two extra rank-1 curriculum spells.
_CANTRIPS = (ARC, "pf2e:spells:gpzpAAAJ1Lza2JVl", "pf2e:spells:WBmvzNDfpwka3qT4",
             "pf2e:spells:Qw3fnUlaUbnn7ipC", "pf2e:spells:vLzFcIaSXs7YTIqJ",
             "pf2e:spells:4gBIw4IDrSfFHik4", "pf2e:spells:IxhGEKl63R4QBvkj",
             "pf2e:spells:6DfLZBl8wKIV03Iq", "pf2e:spells:OhD2Z6rIGGD5ocZA",
             PROJECTILE, SHIELD)
_RANK_ONE = ("pf2e:spells:UKsIOWmMx4hSpafl", "pf2e:spells:4koZzrnMXhhosn0D",
             "pf2e:spells:Wu0xFpewMKRK3HG8", ARMOR,
             "pf2e:spells:4YnON9JHYqtLzccu", FIRE, BARRAGE)
_CORE = {HUMAN: "ancestry", VERSATILE: "heritage", SCHOLAR: "background", WIZARD: "class",
         ARCANE_SCHOOL: "classfeature", ARCANE_THESIS: "classfeature",
         SCHOOL: "classfeature", SPELLCASTING: "classfeature", THESIS: "classfeature",
         BOND: "classfeature", NATURAL_SKILL: "feat", ASSURANCE: "feat", DAGGER: "weapon", CLUB: "weapon",
         FLEET: "feat", TOUGHNESS: "feat", STRIKE: "action", DRAIN: "action",
         DEMORALIZE: "action", FRIGHTENED: "condition", SHIELD_BLOCK: "feat",
         CHECKS: "definition", MAP: "definition", START: "definition", END: "definition", BASIC_SAVE: "definition",
         BOOSTS: "definition", ATTACKS: "definition", SKILL_CHECKS: "definition",
         **{key: "spell" for key in (*_CANTRIPS, *_RANK_ONE, BOLT)}}
_COSTS = {STRIKE: [1], DRAIN: [0], DEMORALIZE: [1], ARC: [2], SHIELD: [1], BOLT: [1],
          BARRAGE: [1, 2, 3], ARMOR: [2], PROJECTILE: [2]}

# Only these reviewed effects are implemented. Other fields, including rule
# elements, must never be interpreted as additional abilities or instructions.
_FACTS = {
    BOOSTS: dict(maximum=4, minimum=-1, distinct=True, free_at_level_one=4),
    ATTACKS: dict(base="d20", melee_ability="str", ranged_ability="dex", target="ac"),
    SKILL_CHECKS: dict(base="d20", modifier="key_attribute", training="depends_on_action"),
    CHECKS: dict(critical_failure_margin=-10, critical_success_margin=10, natural_1_shift=-1,
                 natural_20_shift=1, degrees=["critical_failure", "failure", "success", "critical_success"]),
    MAP: dict(standard=[0, -5, -10], agile=[0, -4, -8], current_weapon=True, turn_only=True, count_trait="attack"),
    START: dict(actions=3, reactions=1, carryover=False),
    END: dict(discard_remaining_actions=True, keep_reaction=True),
    BASIC_SAVE: dict(critical_failure=2, failure=1, success=0.5, critical_success=0),
    HUMAN: dict(hp=8, speed=25, reach=5),
    VERSATILE: dict(general_feat_level=1),
    WIZARD: dict(hp=6, spellcasting=1, perception=1, trainedSkills=dict(additional=2, value=["arcana"]),
                 savingThrows=dict(fortitude=1, reflex=1, will=2)),
    NATURAL_SKILL: dict(additional_trained=2, category="ancestry"),
    ASSURANCE: dict(category="skill"),
    FLEET: dict(speed_bonus=5, category="general"),
    TOUGHNESS: dict(hp_per_level=1, category="general"),
    SPELLCASTING: dict(level1_slots=2, cantrip_slots=5),
    SCHOOL: dict(extra_slots_per_rank=1),
    DRAIN: dict(frequency={"max": 1, "per": "day"}),
    DEMORALIZE: dict(skill="intimidation", defense="will", range_feet=30, language_penalty=-4,
                     frightened=dict(success=1, critical_success=2), target_immunity_minutes=10),
    FRIGHTENED: dict(check_and_dc_penalty_per_value=-1, decay_at_turn_end=1),
    BARRAGE: dict(automatic_hit=True, shards_per_action=1, combine_per_target=True),
    SHIELD: dict(ac_bonus=1, hardness=5, lockout_minutes=10),
    ARMOR: dict(ac_bonus=1, dex_cap=5),
    PROJECTILE: dict(max_bulk=1),
    DAGGER: dict(category="simple", damage=dict(dice=1, die="d4", damageType="piercing")),
    CLUB: dict(category="simple", damage=dict(dice=1, die="d6", damageType="bludgeoning")),
}


def _same(a, b):
    # Dict equality in Python silently accepts 1 == True and 1 == 1.0.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)


def _require(condition, message="此规则记录与已核验版本不符，无法自动裁定"):
    if not condition:
        raise ValueError(message)


def _record(rules, key):
    row = rules.get(key, kind=_CORE[key])
    _require(row["stable_id"] == key and row["kind"] == _CORE[key]
             and row["version"] == DATA_VERSION and row["remaster"] is True,
             "规则来源、版本或类别不匹配，无法自动裁定")
    if row["level"] is not None:
        _require(type(row["level"]) is int, "规则等级无效")
    if key in _COSTS:
        _require(_same(row["action_cost"], _COSTS[key]), "行动消耗与已核验规则不一致")
    if key in _FACTS:
        _require(_same({k: row["mechanics"][k] for k in _FACTS[key]}, _FACTS[key]))
    return row


def _verify_rules(rules):
    """Mechanical contracts only. Unknown effects remain inert even for a valid book."""
    records = {key: _record(rules, key) for key in _CORE}
    mechanics = {key: row["mechanics"] for key, row in records.items()}
    _require("common" in mechanics[HUMAN]["languages"]["value"]
             and mechanics[VERSATILE]["ancestry"]["uuid"].endswith("." + records[HUMAN]["original_id"]))
    _require("arcana" in mechanics[SCHOLAR]["skill_choices"]
             and mechanics[SCHOLAR]["trainedSkills"]["lore"] == ["Academia Lore"])
    _require(ASSURANCE in records[SCHOLAR]["links"] and BOLT in records[SCHOOL]["links"]
             and {ARCANE_SCHOOL, ARCANE_THESIS, SPELLCASTING, BOND} <= set(records[WIZARD]["links"])
             and SCHOOL in records[ARCANE_SCHOOL]["links"] and THESIS in records[ARCANE_THESIS]["links"],
             "背景、学派、职业特性或法术的授予关系未经验证")
    wizard = mechanics[WIZARD]
    _require(wizard["keyAbility"]["value"] == ["int"]
             and _same([wizard["attacks"]["simple"], wizard["defenses"]["unarmored"]], [1, 1]))
    _require({SHIELD, BARRAGE, FIRE, ARMOR} <= set(mechanics[SCHOOL]["curriculum"]))
    _require("attack" in records[STRIKE]["traits"])
    _require({"finesse", "agile"} <= set(records[DAGGER]["traits"])
             and not {"finesse", "agile"}.intersection(records[CLUB]["traits"]))
    for weapon in (DAGGER, CLUB):
        _require(mechanics[weapon]["usage"]["value"] == "held-in-one-hand"
                 and _same(mechanics[weapon]["runes"], dict(potency=0, property=[], striking=0)))
    for spell in (*_CANTRIPS, *_RANK_ONE):
        row = records[spell]
        _require(row["level"] == 1 and "arcane" in row["traditions"] and row["rarity"] == "common"
                 and ("cantrip" in row["traits"]) == (spell in _CANTRIPS), "法术环阶、学派来源或可用资格无效")
    _require(records[BOLT]["level"] == 1 and {"focus", "wizard"} <= set(records[BOLT]["traits"]))
    for spell in (ARC, BARRAGE, BOLT):
        damage = mechanics[spell]["damage"]["0"]
        _require((damage["formula"], damage["type"]) == (("2d4", "electricity") if spell == ARC
                                                         else ("1d4+1", "force")))
    save = mechanics[ARC]["defense"]["save"]
    _require(save["basic"] is True and save["statistic"] == "reflex")
    _require(records[SHIELD_BLOCK]["action_type"] == "reaction" and SHIELD_BLOCK in records[SHIELD]["links"])
    _require(records[DRAIN]["action_type"] == "free" and DRAIN in records[BOND]["links"])
    _require("attack" in records[PROJECTILE]["traits"] and mechanics[PROJECTILE]["damage"]["0"]["formula"] == "2d6"
             and "bludgeoning" in mechanics[PROJECTILE]["damage_types"])
    return records


# The two human boosts are Intelligence and Dexterity. Scholar gives Int
# and one different free choice. Wizard grants Int. The final four are distinct.
_PATHS = {
    "scholar": ("快步学者", "cha", FLEET, "擅长威吓，适合在施法前压低守卫的检定与防御。"),
    "sentinel": ("坚韧学者", "con", TOUGHNESS, "耐力更强，能承受更多反击。"),
    "duelist": ("近战学者", "dex", FLEET, "提高近战命中、防御与反射豁免。"),
    "warder": ("护法学者", "wis", TOUGHNESS, "备有秘法护甲，能和护盾术叠加，少一次力能弹幕。"),
    "slinger": ("投掷学者", "str", TOUGHNESS, "以木棒和念动射弹进攻。两者共享多重攻击减值。"),
}
_SPELL_LABEL = {BARRAGE: "力能弹幕", ARMOR: "秘法护甲", ARC: "电弧",
                PROJECTILE: "念动射弹", SHIELD: "护盾术", BOLT: "力场箭"}
_WEAPONS = {DAGGER: "匕首", CLUB: "木棒"}
_NAMES = ("青岑", "弥洛", "诺芙", "伊莱", "织夏", "维安")
# Scholar (Arcana + Academia Lore), replace duplicate Wizard Arcana with
# Intimidation, six free trained skills, then Natural Skill grants two more.
_SKILLS = {"arcana": "int", "academia_lore": "int", "intimidation": "cha",
           "acrobatics": "dex", "crafting": "int", "diplomacy": "cha",
           "medicine": "wis", "occultism": "int", "society": "int"}
_TRAINING = {"scout": {"stealth": "dex", "athletics": "str"},
             "speaker": {"deception": "cha", "performance": "cha"},
             "naturalist": {"nature": "wis", "religion": "wis"}}
# Choices are discrete, audited options. An ID describes a complete profile, not
# a skill bonus or a caller-provided item. Order is part of remaster-1.
OPTIONS = dict(background=("str", "dex", "con", "wis", "cha"), free=("str", "wis", "cha"),
               general=("fleet", "toughness"), weapon=("dagger", "club"),
               attack=("arc", "projectile"), prepared=("barrage", "armor"), training=tuple(_TRAINING))


def _key(build):
    if type(build) is str and build in _PATHS:
        return build
    _require(type(build) is dict and set(build) == set(OPTIONS)
             and all(type(build[k]) is str and build[k] in choices for k, choices in OPTIONS.items()),
             "未支持的构筑选项，不能直接指定数值、等级或额外能力")
    return "custom." + ".".join(build[k] for k in OPTIONS)


def _options(build_id):
    _require(type(build_id) is str, "构筑编号无效")
    if build_id in _PATHS:
        _, background, feat, _ = _PATHS[build_id]
        return dict(background=background, free="str" if build_id == "slinger" else "cha",
                    general="fleet" if feat == FLEET else "toughness",
                    weapon="club" if build_id == "slinger" else "dagger",
                    attack="projectile" if build_id == "slinger" else "arc",
                    prepared="armor" if build_id == "warder" else "barrage", training="scout")
    config = dict(zip(OPTIONS, build_id.split(".")[1:]))
    _require(_key(config) == build_id, "构筑编号无效")
    return config


def _loadout(build_id):
    opts = _options(build_id)
    weapon = CLUB if opts["weapon"] == "club" else DAGGER
    attack = PROJECTILE if opts["attack"] == "projectile" else ARC
    prepared = [BARRAGE, ARMOR if opts["prepared"] == "armor" else BARRAGE, BARRAGE]
    return weapon, attack, prepared


def _profile(build_id):
    opts = _options(build_id)
    feat = FLEET if opts["general"] == "fleet" else TOUGHNESS
    title, _, _, description = _PATHS.get(build_id, ("自选学者", "", feat, "按所选的属性、专长、技能和准备槽生成。"))
    weapon, cantrip, prepared = _loadout(build_id)
    boosts = dict(ancestry=["int", "dex"], background=["int", opts["background"]], wizard=["int"],
                  free=["int", "dex", "con", opts["free"]])
    attributes = dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 0)
    for stage in boosts.values():
        for ability in stage:
            attributes[ability] += 1
    trained = {**_SKILLS, **_TRAINING[opts["training"]]}
    skills = {name: 3 + attributes[ability] for name, ability in trained.items()}
    return dict(id=build_id, title=title, description=description, boosts=boosts, options=opts,
                level=1, ancestry="人类", background="学者", class_name="法师",
                attributes=attributes, hp=14 + attributes["con"] + int(feat == TOUGHNESS),
                speed=25 + (5 if feat == FLEET else 0), skills=skills,
                feats=["天生技能", "确保（奥法）", "健壮" if feat == TOUGHNESS else "健步"],
                equipment=[_WEAPONS[weapon] + "（联结物）", "法术书"],
                prepared_names=[_SPELL_LABEL[k] for k in prepared],
                spells=[_SPELL_LABEL[k] for k in dict.fromkeys([*prepared, cantrip, SHIELD, BOLT])])


def build_options():
    """Public previews; owned cards also show each source and actual preparation."""
    return [_profile(key) for key in _PATHS]


def _qualify(card, records, general):
    boost = records[BOOSTS]["mechanics"]
    _require(len(card["boosts"]["free"]) == boost["free_at_level_one"]
             and all(boost["minimum"] <= x <= boost["maximum"] for x in card["attributes"].values()),
             "属性超出一级构筑范围")
    for stage, source in (("ancestry", HUMAN), ("background", SCHOLAR)):
        allowed = records[source]["mechanics"]["boosts"]
        for i, attribute in enumerate(card["boosts"][stage]):
            _require(attribute in allowed[str(i)]["value"], "族裔或背景属性提升无效")
    _require(all(len(values) == len(set(values)) for values in card["boosts"].values()),
             "同一阶段不可重复提升同一属性")
    for key in (general, ASSURANCE, NATURAL_SKILL):
        feat = records[key]
        _require(type(feat["level"]) is int and 1 <= feat["level"] <= card["level"],
                 "角色等级不满足专长要求")
        if key == ASSURANCE:
            _require(feat["prerequisites"] == ["trained in at least one skill"]
                     and "arcana" in card["skills"], "此专长需要受训的奥法技能")
        else:
            _require(feat["prerequisites"] == [], "尚不支持此专长的前置条件")
            trait = "human" if key == NATURAL_SKILL else "general"
            _require(trait in feat["traits"], "专长类别与构筑不匹配")
    _require(all(records[k]["level"] == 1 for k in (ARCANE_SCHOOL, ARCANE_THESIS, SCHOOL, SPELLCASTING, THESIS, BOND)),
             "角色等级不满足职业特性要求")


def _wizard(build_id, seat, records):
    profile = _profile(build_id)
    weapon, attack_cantrip, prepared = _loadout(build_id)
    attributes = profile["attributes"]
    feat = FLEET if profile["options"]["general"] == "fleet" else TOUGHNESS
    human = records[HUMAN]["mechanics"]
    wizard = records[WIZARD]["mechanics"]
    casting = records[SPELLCASTING]["mechanics"]
    feat_data = records[feat]["mechanics"]
    level = profile["level"]
    hp = human["hp"] + level * (wizard["hp"] + attributes["con"] + feat_data.get("hp_per_level", 0))
    speed = human["speed"] + feat_data.get("speed_bonus", 0)
    _require(_same([hp, speed], [profile["hp"], profile["speed"]]), "角色预览与规则核验结果不一致")
    ranks = dict(wizard["savingThrows"], perception=wizard["perception"], simple=wizard["attacks"]["simple"],
                 unarmored=wizard["defenses"]["unarmored"], spellcasting=wizard["spellcasting"])
    proficiency = {name: level + rank * 2 for name, rank in ranks.items()}
    spell_attack = proficiency["spellcasting"] + attributes["int"]
    slots = casting["level1_slots"] + records[SCHOOL]["mechanics"]["extra_slots_per_rank"]
    cantrips = [attack_cantrip, *_CANTRIPS[1:casting["cantrip_slots"]], SHIELD]
    _require(len(prepared) == slots and prepared[-1] in records[SCHOOL]["mechanics"]["curriculum"]
             and set(prepared) <= set(_RANK_ONE) and set(cantrips) <= set(_CANTRIPS),
             "准备槽与法术书或学派课程不一致")
    sources = [HUMAN, VERSATILE, SCHOLAR, BOOSTS, WIZARD, ARCANE_SCHOOL, SCHOOL, SPELLCASTING, ARCANE_THESIS, THESIS,
               BOND, NATURAL_SKILL, ASSURANCE, feat, weapon, *_CANTRIPS, *_RANK_ONE, BOLT]
    card = dict(id=f"p{seat}", name=_NAMES[seat-1], build_id=build_id, level=level,
                ancestry="人类", heritage="多才人类", background="学者", class_name="法师",
                school="战斗魔法", thesis="法术替换", attributes=attributes, speed=speed,
                boosts=profile["boosts"], proficiencies=proficiency,
                skills=profile["skills"], feats=profile["feats"], equipment=profile["equipment"], weapon=weapon,
                hp=hp, max_hp=hp, ac=10 + proficiency["unarmored"] + attributes["dex"],
                fortitude=proficiency["fortitude"] + attributes["con"], reflex=proficiency["reflex"] + attributes["dex"],
                will=proficiency["will"] + attributes["wis"], perception=proficiency["perception"] + attributes["wis"],
                attack=proficiency["simple"] + attributes["dex" if weapon == DAGGER else "str"],
                strength=attributes["str"], attack_cantrip=attack_cantrip,
                spell_dc=10 + spell_attack, spell_attack=spell_attack,
                spells=profile["spells"], spellbook=[records[k]["name"] for k in (*_CANTRIPS, *_RANK_ONE)],
                cantrips=[records[k]["name"] for k in cantrips], prepared=prepared, armor=False,
                slots=slots, max_slots=slots, focus=1, max_focus=1, bond=1, shield=False,
                reaction=True, shield_spent=False, frightened=0, rule_ids=sources)
    _qualify(card, records, feat)
    return card


def new_encounter(builds, rules):
    """Build from reviewed configurations. The exhibition begins after initiative."""
    _require(type(builds) is list and 1 <= len(builds) <= 6, "演武需要 1 至 6 名玩家")
    try:
        records = _verify_rules(rules)
        actors = {f"p{i}": _wizard(_key(build), i, records) for i, build in enumerate(builds, 1)}
    except (TypeError, AttributeError, KeyError, IndexError):
        raise ValueError("构筑所需的规则字段缺失或无效") from None
    hp = 4 + 12 * len(builds)
    actors["foe"] = dict(id="foe", name="擂台守卫", class_name="守卫", level=1, hp=hp, max_hp=hp,
                         ac=15, reflex=5, will=5, attack=6, strength=2, frightened=0, immune=[],
                         equipment=["演武匕首"], weapon=DAGGER, rule_ids=[STRIKE, DAGGER])
    return dict(ruleset_id=RULESET_ID, ruleset_version=RULESET_VERSION, fingerprint=rules.fingerprint,
                actor="p1", round=1, actions=3, attacks=0, won=None, sequence=0, actors=actors)


def preview(build, rules):
    """Compute a read-only preview through the same eligibility checks as a new campaign."""
    actor = new_encounter([build], rules)["actors"]["p1"]
    return dict(_profile(actor["build_id"]), ac=actor["ac"], attack=actor["attack"],
                spell_dc=actor["spell_dc"], fortitude=actor["fortitude"],
                reflex=actor["reflex"], will=actor["will"])


def _ac(card):
    # All five builds have Dex <= +3, below the rank-1 Mystic Armor cap.
    return card["ac"] - card["frightened"] + int(card.get("shield", False)) + int(card.get("armor", False))


def public(state, viewer=None):
    """No audience or model identity grants a card. Only server-chosen seats do."""
    view = {field: state[field] for field in ("actor", "round", "actions", "attacks", "sequence", "won")}
    view["actors"] = {}
    for key, card in state["actors"].items():
        fields = ("id", "name", "class_name", "level", "hp", "max_hp", "frightened")
        visible = {k: card[k] for k in fields}
        if viewer == key or viewer == "gm":
            fields = ("ancestry", "background", "heritage", "school", "thesis", "build_id", "attributes",
                      "boosts", "proficiencies",
                      "fortitude", "reflex", "will", "attack", "perception", "spell_dc", "spell_attack",
                      "speed", "skills", "feats", "equipment", "spells", "spellbook", "cantrips", "prepared",
                      "slots", "max_slots", "focus", "max_focus", "bond", "reaction", "shield_spent", "rule_ids")
            visible.update({k: deepcopy(card[k]) for k in fields if k in card})
            if "prepared" in card:
                visible["prepared_names"] = [_SPELL_LABEL[k] for k in card["prepared"]]
        visible.update(ac=_ac(card), shield=card.get("shield", False), armor=card.get("armor", False))
        view["actors"][key] = visible
    return view


def choices(state):
    """Issue only supported actions with a concrete actor, target and cost."""
    if state["won"] is not None:
        return []
    actor, actions = state["actor"], state["actions"]
    cards = state["actors"]
    me, foe = cards[actor], cards["foe"]
    result = []

    def offer(key, label, target, cost, *sources):
        if actions >= cost:
            proof = list(sources)
            if key == "strike" or key.startswith("strike."):
                proof.append(ATTACKS)
            if key == "demoralize":
                proof.append(SKILL_CHECKS)
            if cost == actions or key == "end":
                proof.extend([END, START])
                if me["frightened"]:
                    proof.append(FRIGHTENED)
            result.append(dict(id=key, label=label, actor=actor, target=target,
                               cost=cost, rule_ids=list(dict.fromkeys(proof))))

    if actor == "foe":
        for key, player in sorted(cards.items()):
            if key == "foe" or not player["hp"]:
                continue
            reactions = (SHIELD, SHIELD_BLOCK) if player["shield"] else ()
            condition = (FRIGHTENED,) if foe["frightened"] else ()
            protection = (ARMOR,) if player["armor"] else ()
            offer("strike." + key, "匕首打击 · " + player["name"], key, 1,
                  STRIKE, DAGGER, CHECKS, MAP, *reactions, *condition, *protection)
    else:
        condition = (FRIGHTENED,) if foe["frightened"] else ()
        offer("strike", _WEAPONS[me["weapon"]] + "打击", "foe", 1, STRIKE, me["weapon"], CHECKS, MAP, *condition)
        if actor not in foe["immune"]:
            offer("demoralize", "威吓 · 挫志", "foe", 1, DEMORALIZE, FRIGHTENED, CHECKS)
        if me["attack_cantrip"] == ARC:
            offer("arc", "电弧 · 戏法", "foe", 2, ARC, CHECKS, BASIC_SAVE, *condition)
        elif me["attack_cantrip"] == PROJECTILE:
            offer("projectile", "念动射弹 · 戏法", "foe", 2, PROJECTILE, CHECKS, MAP, *condition)
        if ARMOR in me["prepared"] and not me["armor"]:
            offer("armor", "秘法护甲 · 一环", actor, 2, ARMOR, SPELLCASTING)
        if not me["shield"] and not me["shield_spent"]:
            offer("shield", "护盾术 · 首次命中时格挡", actor, 1, SHIELD, SHIELD_BLOCK)
        if me["focus"]:
            offer("bolt", "力场箭 · 专注", "foe", 1, BOLT, SCHOOL)
        for cost in (1, 2, 3):
            if BARRAGE in me["prepared"]:
                offer(f"barrage.{cost}", f"力能弹幕 · {cost} 发", "foe", cost, BARRAGE, SPELLCASTING)
            if me["bond"] and me["prepared"].count(BARRAGE) < _loadout(me["build_id"])[2].count(BARRAGE):
                offer(f"bond.{cost}", f"汲取联结物 · 弹幕 {cost} 发", "foe", cost, DRAIN, BARRAGE, BOND)
    offer("end", "结束回合", actor, 0, END, START)
    return result


def default_intent(state):
    """Offline policy, deliberately subject to the same server menu as a model."""
    menu = choices(state)
    _require(menu, "演武已经结束")
    if state["actor"] == "foe":
        return {"id": menu[0]["id"]}
    available = {x["id"] for x in menu}
    for key in ("demoralize", "barrage.3", "barrage.2", "bond.3", "bond.2", "arc", "projectile", "bolt", "strike"):
        if key in available:
            return {"id": key}
    return {"id": "end"}


def degree(die, modifier, dc):
    """A natural 1 or 20 shifts a numeric result by one degree, even at extreme DCs."""
    _require(type(die) is int and 1 <= die <= 20 and type(modifier) is int and type(dc) is int,
             "无效的检定数据")
    delta = die + modifier - dc
    raw = 3 if delta >= 10 else 2 if delta >= 0 else 1 if delta > -10 else 0
    return DEGREES[min(3, max(0, raw + (die == 20) - (die == 1)))]


def _pass_turn(state):
    cards = state["actors"]
    actor = cards[state["actor"]]
    actor["frightened"] = max(0, actor["frightened"] - 1)
    # Derive order from seat IDs; JSON object iteration order isn't a save format.
    order = [f"p{i}" for i in range(1, len(cards))] + ["foe"]
    current = order.index(state["actor"])
    for seat in order[current + 1:] + order[:current + 1]:
        if not cards[seat]["hp"]:
            continue
        if order.index(seat) <= current:
            if state["round"] == MAX_ROUNDS:
                state.update(won=False, actions=0)
                return
            state["round"] += 1
        state.update(actor=seat, actions=3, attacks=0)
        if seat != "foe":
            cards[seat].update(shield=False, reaction=True)
        return
    raise ValueError("异常的参赛状态")


def _act(state, move, roller):
    """Resolve one admitted action on a private draft."""
    me = state["actors"][move["actor"]]
    target = state["actors"][move["target"]]
    key, cost = move["id"], move["cost"]
    state["sequence"] += 1
    state["actions"] -= cost
    event = dict(move, round=state["round"], sequence=state["sequence"], rolls=[],
                 degree="", damage=0, blocked=0, text="")

    def roll(sides):
        result = roller(sides)
        _require(type(result) is int and 1 <= result <= sides, "掷骰记录不合法")
        event["rolls"].append(dict(sides=sides, value=result))
        return result

    def check(card, name, modifier, dc):
        die = roll(20)
        degree_name = degree(die, modifier, dc)
        event.update(degree=degree_name, check=dict(actor=card["id"], name=name, die=die,
                                                    modifier=modifier, total=die + modifier, dc=dc))
        return DEGREES.index(degree_name)

    detail, damage = "", 0
    if key in ("strike", "projectile") or key.startswith("strike."):
        weapon = PROJECTILE if key == "projectile" else me["weapon"]
        agile = weapon == DAGGER
        penalty = min(state["attacks"], 2) * (4 if agile else 5)
        attack = me["spell_attack"] if weapon == PROJECTILE else me["attack"]
        label = "法术攻击" if weapon == PROJECTILE else _WEAPONS[weapon] + "攻击"
        result = check(me, label, attack - penalty - me["frightened"], _ac(target))
        event["map"] = -penalty
        event["damage_type"] = "piercing" if agile else "bludgeoning"
        state["attacks"] += 1
        detail = event["degree"]
        if result >= 2:
            raw = roll(6) + roll(6) if weapon == PROJECTILE else roll(4 if agile else 6) + me["strength"]
            damage = raw * (2 if result == 3 else 1)
            if target.get("shield") and target["reaction"]:
                event["blocked"] = min(5, damage)
                damage -= event["blocked"]
                target.update(shield=False, shield_spent=True, reaction=False)
                detail += f"，护盾格挡抵消 {event['blocked']} 点"
    elif key == "demoralize":
        result = check(me, "威吓", me["skills"]["intimidation"], 10 + target["will"] - target["frightened"])
        target["frightened"] = max(target["frightened"], result - 1)
        # Regardless of result, the ten-minute immunity outlasts this exhibition.
        target["immune"].append(me["id"])
        detail = f"{event['degree']}，守卫恐惧 {target['frightened']}，本场免疫该席再次挫志"
    elif key == "arc":
        event["damage_type"] = "electricity"
        result = check(target, "反射豁免", target["reflex"] - target["frightened"], me["spell_dc"])
        raw = roll(4) + roll(4)
        damage = (raw * 2, raw, raw // 2, 0)[result]
        detail = "守卫反射豁免" + event["degree"]
    elif key == "shield":
        me["shield"] = True
        detail = "防御等级 +1，直到下个自身回合开始或首次格挡"
    elif key == "armor":
        me["slots"] -= 1
        me["prepared"].remove(ARMOR)
        me["armor"] = True
        detail = "消耗 1 个一环准备槽，防御等级 +1"
    elif key == "bolt":
        event["damage_type"] = "force"
        me["focus"] -= 1
        damage = roll(4) + 1
        detail = "消耗 1 专注点，自动命中"
    elif key.startswith(("barrage.", "bond.")):
        event["damage_type"] = "force"
        if key.startswith("bond."):
            me["bond"] -= 1
            detail = "使用今日联结物次数，自动命中"
        else:
            me["slots"] -= 1
            me["prepared"].remove(BARRAGE)
            detail = "消耗 1 个一环准备槽，自动命中"
        damage = sum(roll(4) + 1 for _ in range(cost))
    elif key == "end":
        detail = "放弃本回合剩余动作"
        state["actions"] = 0
    else:
        raise ValueError("尚未支持该行动的自动裁定")

    if "damage_type" in event:
        event["damage"] = damage
        event["hp_before"] = target["hp"]
        target["hp"] = max(0, target["hp"] - damage)
        event["hp_after"] = target["hp"]
        detail += f"，{target['name']}受到 {damage} 点伤害"
        if target["hp"] == 0:
            detail += "并退出演武"
    if not state["actors"]["foe"]["hp"]:
        state["won"] = True
    elif not any(c["hp"] for k, c in state["actors"].items() if k != "foe"):
        state["won"] = False
    if state["won"] is not None:
        state["actions"] = 0
    elif not state["actions"]:
        _pass_turn(state)
        if state["won"] is False:
            detail += "，演武已到时限"
    event["text"] = f"{me['name']}{'' if key == 'end' else '使用'}{move['label']}，{detail}。"
    return event


def _check_state(state, rules):
    _require(state["ruleset_id"] == RULESET_ID and state["ruleset_version"] == RULESET_VERSION
             and state["fingerprint"] == rules.fingerprint, "规则版本或数据指纹冲突")
    _require(state["won"] is None, "演武已经结束")
    _require(type(state["sequence"]) is int and 0 <= state["sequence"] < MAX_ROUNDS * 7 * 3
             and type(state["round"]) is int and 1 <= state["round"] <= MAX_ROUNDS
             and type(state["actions"]) is int and 1 <= state["actions"] <= 3
             and type(state["attacks"]) is int and 0 <= state["attacks"] <= 3 - state["actions"],
             "回合进度或可用动作无效")
    cards = state["actors"]
    _require(2 <= len(cards) <= 7 and state["actor"] in cards and cards[state["actor"]]["hp"] > 0
             and set(cards) == {"foe", *(f"p{i}" for i in range(1, len(cards)))}, "参赛者无效")
    _require(cards["foe"]["hp"] and any(c["hp"] for k, c in cards.items() if k != "foe"),
             "演武目标已达成")
    for key, card in cards.items():
        _require(card["id"] == key and type(card["max_hp"]) is int
                 and type(card["hp"]) is int and 0 <= card["hp"] <= card["max_hp"]
                 and type(card["frightened"]) is int and 0 <= card["frightened"] <= 2,
                 "生命或状态数据不合法")
        if key == "foe":
            immune = card["immune"]
            _require(card["weapon"] == DAGGER and type(immune) is list
                     and len(set(immune)) == len(immune) and set(immune) <= set(cards) - {"foe"},
                     "守卫武器或免疫来源无效")
            continue
        _require(all(type(card[k]) is bool for k in ("shield", "reaction", "shield_spent"))
                 and (not card["shield"] or (card["reaction"] and not card["shield_spent"]))
                 and (card["reaction"] or card["shield_spent"]) and not card["frightened"],
                 "护盾、反应或状态无效")
        weapon, cantrip, initial = _loadout(card["build_id"])
        spells = card["prepared"]
        _require(type(card["level"]) is int and card["level"] == 1
                 and _same([card["max_slots"], card["max_focus"]], [3, 1])
                 and type(card["slots"]) is int and type(spells) is list
                 and card["slots"] == len(spells) <= card["max_slots"]
                 and card["weapon"] == weapon and card["attack_cantrip"] == cantrip
                 and set(spells) <= set(initial) and spells.count(BARRAGE) <= initial.count(BARRAGE)
                 and type(card["armor"]) is bool and spells.count(ARMOR) + int(card["armor"]) == initial.count(ARMOR)
                 and (card["bond"] or spells.count(BARRAGE) < initial.count(BARRAGE))
                 and all(type(card[k]) is int and card[k] in (0, 1) for k in ("focus", "bond")),
                 "等级、构筑或法术资源无效")


def resolve(state, intent, roller, rules):
    """Choose by exact option ID. No numeric inputs, narration or arbitrary rule IDs."""
    _require(type(intent) is dict and set(intent) == {"id"} and type(intent["id"]) is str,
             "仅接受一个合法的行动编号")
    try:
        _check_state(state, rules)
        move = next((m for m in choices(state) if m["id"] == intent["id"]), None)
        _require(move is not None, "暂不支持该行动，或当前动作、目标或资源不满足条件")
        for source in move["rule_ids"]:
            _record(rules, source)
        draft = deepcopy(state)
        event = _act(draft, move, roller)
        return draft, event
    except (KeyError, TypeError, AttributeError, IndexError):
        raise ValueError("战斗数据或规则字段不完整") from None


def apply_event(state, event, rules):
    """Verify the complete event without consuming entropy, then apply it once."""
    _require(type(event) is dict and type(event.get("rolls")) is list
             and event.get("sequence") == state["sequence"] + 1, "行动编号重复或不连续")
    rolls = iter(event["rolls"])

    def recorded(sides):
        item = next(rolls, None)
        _require(type(item) is dict and item.get("sides") == sides, "缺少骰点或骰型不匹配")
        return item.get("value")

    updated, expected = resolve(state, {"id": event.get("id")}, recorded, rules)
    _require(_same(event, expected), "已存裁定与规则复算结果不一致")
    return updated


def replay(builds, events, rules):
    """Derive authoritative state from the initial roster and exact recorded outcomes."""
    _require(type(events) is list and len(events) <= MAX_ROUNDS * 7 * 3, "演武记录数量不合法")
    state = new_encounter(builds, rules)
    for event in events:
        state = apply_event(state, event, rules)
    return state

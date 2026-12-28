"""Registration of trusted tables and independent campaigns. Saved data never supplies a module path."""
import re
from dataclasses import dataclass
from typing import Callable

from trpg import SIZES as TRPG_SIZES

import beacon
import millions
import werewolf
from game_checks import check_wolf, check_millions
from game_rules import RULES, MILLION_RULES


@dataclass(frozen=True)
class Entry:
    key: str
    name: str
    sizes: tuple
    default: int

    def public(self):
        return dict(key=self.key, name=self.name, sizes=self.sizes, default=self.default)


@dataclass(frozen=True)
class Game(Entry):
    engine: type
    build: Callable
    validate: Callable
    rules: str
    review: str
    skippable: bool = False
    early_end: str = "房主提前结束，本局不计胜负"

    def create(self, seats, options):
        if len(seats) not in self.sizes:
            raise ValueError("请选择正确的席位数量")
        return self.build(seats, options)

    def restore(self, snapshot):
        self.validate(snapshot)
        return self.engine.load(snapshot)

    def public(self):
        return dict(super().public(), review=self.review, skippable=self.skippable)


@dataclass(frozen=True)
class Campaign(Entry):
    """A local adventure has its own command API and saves, never table seats or guests."""
    endpoint: str
    factory: Callable
    genre: str
    description: str

    @property
    def page(self):
        return "/" + self.key

    def public(self):
        return dict(super().public(), mode="campaign", page=self.page, endpoint=self.endpoint,
                    genre=self.genre, description=self.description)


def _campaign_host(db, config, *, standalone):
    from trpg_service import Campaigns
    return Campaigns(db, config, standalone=standalone)


def register(*entries):
    """Only bundled Python declarations can register an engine or mount an endpoint."""
    result = {}
    endpoints = set()
    for entry in entries:
        if (not isinstance(entry, (Game, Campaign)) or not isinstance(entry.key, str)
                or not re.fullmatch(r"[a-z][a-z_0-9]*", entry.key) or entry.key in result
                or not isinstance(entry.name, str) or not entry.name.strip()
                or not isinstance(entry.sizes, tuple) or entry.default not in entry.sizes
                or type(entry.default) is not int or any(type(n) is not int or n < 1 for n in entry.sizes)
                or tuple(sorted(set(entry.sizes))) != entry.sizes):
            raise ValueError("无效或重复的游戏注册")
        if isinstance(entry, Campaign):
            if (not callable(entry.factory) or not isinstance(entry.endpoint, str)
                    or not re.fullmatch(r"/api/campaign(?:/[a-z_0-9]+)?", entry.endpoint)
                    or any(not isinstance(x, str) or not x.strip() for x in (entry.genre, entry.description))
                    or entry.endpoint in endpoints):
                raise ValueError("无效或重复的战役入口")
            endpoints.add(entry.endpoint)
        result[entry.key] = entry
    return result


def _wolf(seats, options):
    return werewolf.Table(seats, options.get("sheriff", False), options.get("win", "屠边"))


def _auction(seats, options):
    return millions.Table(seats, options.get("no_repeat", False),
                          random_leader=options.get("random_leader", False))


def _beacon(seats, options):
    return beacon.Table(seats)


REGISTRY = register(
    Game("wolf", "狼人杀", tuple(werewolf.DECKS), 9, werewolf.Table, _wolf, check_wolf,
         RULES, "award", early_end="主持人提前结束，本局平局"),
    Game("millions", "百万美金", tuple(range(3, 9)), 5, millions.Table, _auction, check_millions,
         MILLION_RULES, "review", skippable=True),
    Game("beacon", "灯塔接力", tuple(range(2, 7)), 4, beacon.Table, _beacon, beacon.validate,
         beacon.RULES, "review", skippable=True),
    Campaign("trpg", "轻量跑团", TRPG_SIZES, 3, "/api/campaign", _campaign_host,
             "角色扮演", "AI 主持 · 自由行动 · 独立存档"),
)
# Preserve the established table-only API for existing games, old archives and guest sessions.
GAMES = {k: g for k, g in REGISTRY.items() if isinstance(g, Game)}
CAMPAIGNS = {k: g for k, g in REGISTRY.items() if isinstance(g, Campaign)}


def campaign_spec(key):
    if not isinstance(key, str) or key not in CAMPAIGNS:
        raise ValueError("不支持的战役类型")
    return CAMPAIGNS[key]


def game_spec(key):
    if not isinstance(key, str) or key not in GAMES:
        raise ValueError("不支持的游戏类型")
    return GAMES[key]

"""Offline AP1 contract tests. No profiles, chat history or table snapshots."""
import json
import sqlite3
import unittest
from copy import deepcopy
from itertools import islice
from unittest.mock import Mock

import ap_relations as relations

SUMMARY = "供能 3/3，校光 1/2，未点亮"
SECRET = "仅限持有者的原文"


def ref(key, rev=1):
    return {"memory_id": key, "rev": rev}


class Authorized:
    """Synthetic host with separate card, recipient, source and label grants."""

    def __init__(self, c):
        self.c = c
        self.now = 1800000000
        self.actor = "card"
        self.audience = ("A",)
        self.impressions = False
        self.members = {k: {"name": "同伴", "model": "同一个模型", "enabled": True} for k in "ABCD"}
        self.events = {}
        self.tags = []
        self.memories = {}
        self.pages = []
        self.resolutions = []
        self.scans = 0

    def add(self, key=41, *, rev=2, room=17, number=2, game="beacon", body=SUMMARY,
            at=100, opened=90, witnesses=("A", "B"), pairs=(("A", "B"),), **flags):
        fact = {"ref": ref(key, rev), "game_type": game, "room": room, "round": number,
                "body": body, "witnesses": list(witnesses)}
        self.events[key] = {"fact": fact, "at": at, "opened": opened, "pairs": pairs,
                            "confirmed": True, "exists": True, "allowed": True, **flags}
        return fact["ref"].copy()

    def tag(self, key, source, tags, *, at=120, owner="A", peer="B", rev=1):
        self.memories[key] = {"owner": owner, "peer": peer, "rev": rev, "body": SECRET}
        note = {"kind": "impression", "memory_ref": ref(key, rev), "owner": owner, "peer": peer,
                "at": at, "tags": tags, "body": SECRET}
        if source is not None:
            note["ref"] = source.copy()
        self.tags.append(note)

    def relation_scope(self, c, actor):
        assert c is self.c and actor == self.actor
        return {"view": actor, "members": [k for k, p in self.members.items() if p["enabled"]],
                "audience": self.audience, "impressions": self.impressions}

    def visible(self, event, audience):
        witnesses = event["fact"]["witnesses"]
        return (event["exists"] and event["confirmed"] and event["allowed"]
                and len(set(witnesses)) == len(witnesses) >= 2
                and set(audience) <= set(witnesses)
                and all(self.members[w]["enabled"] for w in witnesses))

    def resolve(self, reference, audience):
        self.resolutions.append((reference.copy(), audience))
        event = self.events.get(reference["memory_id"])
        if not event or not event["exists"]:
            raise LookupError(SECRET)
        if not self.visible(event, audience):
            raise PermissionError(SECRET)
        if event["fact"]["ref"] != reference:
            raise relations.RelationError("conflict")
        # Extra service fields must never be forwarded.
        return dict(event["fact"], internal=SECRET, god=True, bid=999)

    def labels(self, private_owner, filters):
        if private_owner is None:
            return []
        visible = []
        for t in self.tags:
            owner, peer = t["owner"], t["peer"]
            if (owner != private_owner or peer != filters.get("peer", peer)
                    or not self.members[peer]["enabled"]):
                continue
            memory = self.memories.get(t["memory_ref"]["memory_id"])
            if (not memory or memory["rev"] != t["memory_ref"]["rev"]
                    or (memory["owner"], memory["peer"]) != (owner, peer)
                    or ("game_type" in filters and "ref" not in t)):
                continue
            if "ref" in t:
                source = self.events.get(t["ref"]["memory_id"])
                if (not source or not self.visible(source, self.audience)
                        or source["fact"]["ref"] != t["ref"] or (owner, peer) not in source["pairs"]
                        or source["fact"]["game_type"] != filters.get("game_type", source["fact"]["game_type"])):
                    continue
            if t["tags"] and filters.get("since", 0) <= t["at"] < filters.get("until", 2**53):
                visible.append(t)
        return sorted(visible, key=lambda r: (r["at"], r["memory_ref"]["memory_id"]), reverse=True)

    def relation_page(self, c, audience, *, kind, filters, before, limit, private_owner):
        assert c is self.c and audience == self.audience
        assert 1 <= limit <= 51
        self.pages.append((kind, filters.copy(), before, limit, private_owner))
        edges, rooms, events = [], [], []
        for event in self.events.values():
            self.scans += 1
            if not self.visible(event, audience):
                continue
            fact = event["fact"]
            game, room = fact["game_type"], fact["room"]
            at = event["opened" if kind == "rooms" else "at"]
            if (not filters.get("since", 0) <= at < filters.get("until", 2**53)
                    or game != filters.get("game_type", game) or room != filters.get("room", room)
                    or ("member" in filters and filters["member"] not in fact["witnesses"])):
                continue
            if kind == "rooms":
                if before is None or (at, room, game) < before:
                    rooms.append({"at": at, "room": room, "game_type": game, "ref": fact["ref"]})
                continue
            for owner, peer in event["pairs"]:
                if (owner != filters.get("owner", owner) or peer != filters.get("peer", peer)
                        or not {owner, peer} <= set(fact["witnesses"])):
                    continue
                if kind == "events":
                    row = {"at": at, "ref": fact["ref"], "body": SECRET}
                    events.append(((at, fact["ref"]["memory_id"]), row))
                else:
                    if before is not None and (owner, peer) <= before:
                        continue
                    edges.append({"owner": owner, "peer": peer, "game_type": game,
                                  "room": room, "ref": fact["ref"]})
        if kind == "pairs":
            edges.sort(key=lambda e: (e["owner"], e["peer"], e["game_type"], e["room"]))
            rows = {(r["owner"], r["peer"]): r for r in islice(relations.group_pairs(edges), limit)}
            counts = {}
            for note in self.labels(private_owner, filters):
                key = note["owner"], note["peer"]
                if before is not None and key <= before:
                    continue
                selected = [axis for axis in note["tags"] if counts.get((key, axis), 0) < 2]
                if selected:
                    for axis in selected:
                        counts[key, axis] = counts.get((key, axis), 0) + 1
                    row = rows.setdefault(key, {"owner": key[0], "peer": key[1], "games": []})
                    row.setdefault("impressions", []).append(note)
            return [rows[k] for k in sorted(rows)[:limit]]
        if kind == "rooms":
            rooms.sort(key=lambda r: (r["at"], r["room"], r["game_type"]), reverse=True)
            return list(islice(relations.group_rooms(rooms), limit))
        assert kind == "events"
        for note in self.labels(private_owner, filters):
            events.append(((note["at"], note["memory_ref"]["memory_id"]), note))
        return [row for k, row in sorted(events, reverse=True) if before is None or k < before][:limit]


class RelationsTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.ctx = Authorized(self.c)
        self.anchor = self.ctx.add()

    def call(self, action, **payload):
        result = relations.handle(self.c, self.ctx, {"action": action, "payload": payload})
        self.assertTrue(result["ok"], result)
        self.assertNotIn(SECRET, json.dumps(result, ensure_ascii=False))
        return result["data"]

    def detail(self, reference=None, **payload):
        anchor = self.anchor if reference is None else reference
        return relations.handle(self.c, self.ctx, {"action": "album.detail", "ref": anchor, "payload": payload})

    def error(self, result, code):
        self.assertEqual(set(result), {"ok", "error"})
        self.assertIs(result["ok"], False)
        self.assertEqual(set(result["error"]), {"code", "message"})
        self.assertEqual(result["error"]["code"], code)
        self.assertNotIn(SECRET, json.dumps(result, ensure_ascii=False))

    def edge(self, **filters):
        edge, = self.call("relation.overview", **filters)["items"]
        return edge

    def test_same_model_rename_deduplicates_rounds_and_keeps_game_identity(self):
        self.ctx.add(42, number=1)
        self.ctx.add(43, game="millions", number=1, body="无人获聘，委托金全部回港")
        self.ctx.add(44, game="wolf", room=18, number=1, body="屠边规则，好人阵营获胜")
        first = self.edge()
        self.ctx.members["A"]["name"] = "新名字"
        self.assertEqual(first, self.edge(owner="A", peer="B"))
        self.assertEqual((first["owner"], first["peer"], first["shared_games"]), ("A", "B", 3))
        self.assertEqual(self.edge(game_type="beacon")["shared_games"], 1)
        self.assertEqual(first["ratings"], {k: {"value": "尚不了解"} for k in
                                            ("trust", "cooperation", "competition")})
        self.ctx.audience = ("B",)
        self.assertEqual(self.call("relation.overview")["items"], [])
        self.ctx.actor, self.ctx.audience = "host", ()
        self.assertEqual(self.call("relation.timeline", owner="B", peer="A")["items"], [])

    def test_directory_and_pair_cursor_preserve_exact_member_ids(self):
        peer = "B" * 4100 + "🧑‍🍳"
        self.ctx.members[peer] = dict(self.ctx.members["B"])
        self.ctx.add(42, room=18, witnesses=("A", peer), pairs=(("A", peer),))
        self.ctx.add(43, room=19, witnesses=("A", "C"), pairs=(("A", "C"),))
        page = self.call("relation.overview", limit=2)
        self.assertEqual([edge["peer"] for edge in page["items"]], ["B", peer])
        self.assertEqual(self.edge(cursor=page["next_cursor"])["peer"], "C")
        self.assertEqual(self.edge(peer=peer)["shared_games"], 1)

    def test_explicit_directional_labels_with_change_and_live_revision(self):
        self.ctx.events[41]["pairs"] = [("A", "B"), ("B", "A")]
        old = self.ctx.add(40, room=16, at=80, number=1)
        self.ctx.tag(70, old, {"trust": -1}, at=110)
        self.ctx.tag(71, self.anchor, {"trust": 1})
        self.ctx.tag(72, self.anchor, {"cooperation": -1, "competition": 1})
        self.ctx.tag(74, self.anchor, {"trust": -1}, owner="B", peer="A")
        ratings = self.edge()["ratings"]
        self.assertEqual(ratings["trust"], {
            "value": 1, "at": 120, "ref": self.anchor, "memory_ref": ref(71),
            "previous": {"value": -1, "at": 110, "ref": old, "memory_ref": ref(70)},
        })
        self.assertEqual(ratings["cooperation"]["value"], -1)
        self.assertEqual(ratings["competition"]["value"], 1)
        latest = self.call("relation.timeline", owner="A", peer="B")["items"]
        self.assertEqual([i["kind"] for i in latest], ["impression"] * 3 + ["event"] * 2)
        self.assertEqual(latest[0]["tags"], {"cooperation": -1, "competition": 1})
        self.assertEqual(latest[1]["memory_ref"], ref(71))
        self.ctx.audience = ("B",)
        self.assertEqual(self.edge()["ratings"]["trust"]["value"], -1)
        self.error(relations.handle(self.c, self.ctx, {"action": "relation.overview",
                   "payload": {"owner": "A"}}), "forbidden")
        self.ctx.audience = ("A",)
        self.ctx.memories[71]["rev"] = 2
        self.assertEqual(self.edge()["ratings"]["trust"]["value"], -1)
        del self.ctx.memories[70]
        self.assertEqual(self.edge()["ratings"]["trust"], {"value": "尚不了解"})
        self.ctx.tag(71, self.anchor, {"trust": -1}, rev=2)
        self.assertEqual(self.edge()["ratings"]["trust"], {
            "value": -1, "at": 120, "ref": self.anchor, "memory_ref": ref(71, 2),
        })
        self.ctx.events[41]["fact"]["ref"] = ref(41, 3)
        self.assertEqual(self.edge()["ratings"]["cooperation"], {"value": "尚不了解"})
        self.error(self.detail(room=17), "conflict")
        del self.ctx.events[41]
        self.assertEqual(self.edge()["shared_games"], 1)
        self.error(self.detail(room=17), "stale")
        del self.ctx.events[40]
        self.assertEqual(self.call("relation.overview")["items"], [])

    def test_free_text_and_public_role_behaviour_are_never_scores(self):
        self.ctx.memories[80] = {"owner": "A", "peer": "B", "rev": 1, "body": "绝对信任，有默契，拒绝邀约"}
        self.ctx.add(50, game="wolf", room=50, number=1, body="狼人阵营获胜")
        self.ctx.members["B"]["name"] = "竞争对手"
        self.assertEqual({v["value"] for v in self.edge()["ratings"].values()}, {"尚不了解"})
        self.assertNotIn("拒绝邀约", str(self.call("relation.timeline", peer="B")))

    def test_authorization_precedes_all_counts_order_and_pagination(self):
        for key in range(60, 100):
            self.ctx.add(key, room=key, at=key+100, opened=key+100, allowed=False)
        self.ctx.add(101, room=101, at=222, confirmed=False)
        self.ctx.add(102, room=102, at=222, witnesses=("B", "C"), pairs=(("B", "C"),))
        self.ctx.add(103, room=103, at=222, witnesses=("A", "A"))
        self.ctx.add(104, room=104, at=222, witnesses=("A", "B", "C"))
        # A different holder's inaccessible label must never reach the ordering key.
        self.ctx.tag(105, None, {"trust": 1}, owner="B", peer="A")
        del self.ctx.tags[-1]["at"]
        self.assertEqual(self.edge(limit=1)["shared_games"], 2)
        page = self.call("relation.timeline", peer="B", limit=1)
        self.assertEqual(page["items"][0]["ref"], ref(104, 2))
        rest = self.call("relation.timeline", peer="B", cursor=page["next_cursor"])
        self.assertEqual(rest["items"][0]["ref"], self.anchor)
        self.ctx.actor, self.ctx.audience = "feed", ("A", "B", "C")
        self.assertEqual(self.edge()["shared_games"], 1)
        self.assertEqual([i["room"] for i in self.call("album.list")["items"]], [104])
        self.error(self.detail(room=17), "forbidden")
        self.ctx.actor, self.ctx.audience = "model", ("C",)
        self.error(self.detail(room=17), "forbidden")
        self.assertEqual(self.call("relation.overview")["items"], [])
        self.assertTrue(all(ident["memory_id"] in (41, 102, 104) for ident, _ in self.ctx.resolutions))

    def test_private_card_and_opted_in_model_only_never_album_or_feed(self):
        self.ctx.tag(88, self.anchor, {"trust": 1})
        for view, audience, opt_in in (("host", (), True), ("model", ("A",), False),
                                       ("feed", ("A",), True), ("feed", ("A", "B"), True)):
            with self.subTest(view=view, audience=audience):
                self.ctx.actor, self.ctx.audience, self.ctx.impressions = view, audience, opt_in
                self.ctx.pages.clear()
                for action in ("relation.overview", "relation.timeline"):
                    result = self.call(action, owner="A", peer="B")
                    self.assertNotIn("tags", str(result))
                    self.assertNotIn("memory_ref", str(result))
                self.assertTrue(all(p[-1] is None for p in self.ctx.pages))
        self.ctx.actor, self.ctx.audience = "model", ("A",)
        self.assertEqual(self.edge()["ratings"]["trust"]["value"], 1)
        self.ctx.actor = "card"
        self.ctx.pages.clear()
        self.assertNotIn("tags", str(self.call("album.list")))
        self.assertNotIn("tags", str(self.detail(room=17)))
        self.assertTrue(all(p[-1] is None for p in self.ctx.pages))

    def test_disabled_members_and_untrusted_actors(self):
        self.ctx.tag(65, self.anchor, {"trust": 1})
        self.assertEqual(self.edge()["shared_games"], 1)
        self.ctx.members["B"]["enabled"] = False
        self.assertEqual(self.call("relation.overview")["items"], [])
        self.assertEqual(self.call("album.list")["items"], [])
        self.error(self.detail(room=17), "forbidden")
        self.ctx.pages.clear()
        for view, audience in (("visitor", ("A",)), ("trpg", ()), ("card", ("B",)),
                               ("feed", ()), ("model", ()), ("card", ("A", "C")), ("feed", ("A", "A"))):
            self.ctx.actor, self.ctx.audience = view, audience
            self.error(relations.handle(self.c, self.ctx, {"action": "album.list"}), "forbidden")
        self.assertEqual(self.ctx.pages, [])

    def test_album_groups_by_game_room_and_only_expands_confirmed_rounds(self):
        earlier = self.ctx.add(40, number=1, body="第一轮")
        self.ctx.add(42, number=3, confirmed=False, body="未确认")
        self.ctx.add(43, room=17, game="millions", body="另一桌")
        self.ctx.add(44, room=20, witnesses=("A", "D"), pairs=(("A", "D"),))
        page = self.call("album.list", member="B")
        self.assertEqual({(r["game_type"], r["room"], r["round_count"]) for r in page["items"]},
                         {("beacon", 17, 2), ("millions", 17, 1)})
        card, = self.call("album.list", game_type="beacon", member="B")["items"]
        data = self.detail(card["ref"], room=17)["data"]
        self.assertEqual(data["witnesses"], ["A", "B"])
        self.assertEqual(data["rounds"], [{"ref": earlier, "round": 1, "body": "第一轮"},
                                          {"ref": self.anchor, "round": 2, "body": SUMMARY}])
        self.assertEqual(data["source"], {"room": 17, "god": False, "roster": False, "channel": "public"})
        self.assertNotIn(SECRET, str(data))
        self.error(self.detail(room=18), "stale")
        self.error(self.detail(room=17, game_type="wolf"), "stale")
        self.error(self.detail(ref(42, 2), room=17), "forbidden")
        del self.ctx.events[40]
        self.assertEqual(self.detail(room=17)["data"]["rounds"], data["rounds"][1:])
        self.assertEqual(self.edge(game_type="beacon", peer="B")["shared_games"], 1)

    def test_equal_timestamp_keyset_filtering_deletion_and_insert(self):
        for key in range(42, 49):
            self.ctx.add(key, room=key)
        self.ctx.add(52, game="millions", room=52)
        self.ctx.add(53, at=99, room=53)
        self.ctx.add(54, at=101, room=54)
        self.ctx.add(55, room=55, witnesses=("A", "C"), pairs=(("A", "C"),))
        filters = {"owner": "A", "peer": "B", "game_type": "beacon", "since": 100, "until": 101, "limit": 3}
        self.assertEqual(self.edge(**filters)["shared_games"], 8)
        first = self.call("relation.timeline", **filters)
        self.assertEqual([r["ref"]["memory_id"] for r in first["items"]], [48, 47, 46])
        del self.ctx.events[46], self.ctx.events[44]
        self.ctx.add(56, room=56)
        seen = []
        cursor = first["next_cursor"]
        while cursor:
            self.assertIsInstance(cursor, str)
            page = self.call("relation.timeline", cursor=cursor, **filters)
            seen.extend(i["ref"]["memory_id"] for i in page["items"])
            cursor = page["next_cursor"]
        self.assertEqual(seen, [45, 43, 42, 41])
        self.assertEqual(self.edge(**filters)["shared_games"], 7)

    def test_album_and_edge_keys_survive_deletion_of_representative(self):
        self.ctx.add(42, room=17, number=1, at=300)
        self.ctx.add(43, room=16, at=150, witnesses=("A", "C"), pairs=(("A", "C"),))
        first = self.call("album.list", limit=1)
        peers = self.call("relation.overview", limit=1)
        self.assertEqual(first["items"][0]["room"], 17)
        self.assertEqual(peers["items"][0]["peer"], "B")
        del self.ctx.events[first["items"][0]["ref"]["memory_id"]]
        page = self.call("album.list", cursor=first["next_cursor"], limit=1)
        self.assertEqual([i["room"] for i in page["items"]], [16])
        self.assertIsNone(page["next_cursor"])
        second = self.call("relation.overview", cursor=peers["next_cursor"], limit=1)
        self.assertEqual([i["peer"] for i in second["items"]], ["C"])

    def test_missing_original_is_not_a_fallback_to_cached_or_injected_text(self):
        self.assertTrue(self.detail(room=17)["ok"])
        self.ctx.events[41]["exists"] = False
        self.error(self.detail(room=17), "stale")
        for action, payload in (("album.list", {}), ("relation.overview", {}),
                                ("relation.timeline", {"peer": "B"})):
            self.assertEqual(self.call(action, **payload), {"items": [], "next_cursor": None})
        self.ctx.events[41]["exists"] = True
        self.ctx.resolve = Mock(side_effect=LookupError(SECRET))
        self.assertEqual(self.call("album.list")["items"], [])
        self.assertEqual(self.call("relation.timeline", peer="B")["items"], [])
        self.assertEqual(self.call("relation.overview")["items"], [])
        self.error(self.detail(room=17), "stale")

    def test_filter_and_resolve_before_lookahead_do_not_expose_dropped_refs(self):
        for i in range(42, 46):
            self.ctx.add(i, room=i)
        resolve = self.ctx.resolve

        def recheck(reference, audience):
            if reference["memory_id"] == 45:
                raise PermissionError(SECRET)
            if reference["memory_id"] == 43:
                return None
            return resolve(reference, audience)

        self.ctx.resolve = recheck
        page = self.call("relation.timeline", peer="B", limit=1)
        self.assertEqual(page["items"][0]["ref"], ref(44, 2))
        self.assertEqual(json.loads(page["next_cursor"]), [100, 44])
        self.assertEqual([p[3] for p in self.ctx.pages], [2, 1, 1])
        rest = self.call("relation.timeline", peer="B", cursor=page["next_cursor"])
        self.assertEqual([i["ref"]["memory_id"] for i in rest["items"]], [42, 41])
        self.assertIsNone(rest["next_cursor"])

    def test_provider_must_progress_and_cannot_force_unbounded_retry(self):
        row = {"at": 100, "ref": self.anchor}
        for bad in ([row] * 2, [row, {"at": 101, "ref": ref(42)}], [row] * 3):
            self.ctx.relation_page = Mock(return_value=bad)
            self.error(relations.handle(self.c, self.ctx, {"action": "relation.timeline",
                       "payload": {"peer": "B", "limit": 1}}), "unavailable")
        del self.ctx.relation_page
        for i in range(42, 60):
            self.ctx.add(i, room=i)
        self.ctx.resolve = Mock(return_value=None)
        self.error(relations.handle(self.c, self.ctx, {"action": "relation.timeline",
                   "payload": {"peer": "B", "limit": 1}}), "stale")
        self.assertEqual(len(self.ctx.pages), 4)
        self.assertEqual(self.ctx.resolve.call_count, 8)

    def test_malformed_or_misdirected_labels_cannot_cross_views_or_revisions(self):
        self.ctx.tag(51, self.anchor, {"trust": 1})
        good, = self.ctx.tags
        row = self.ctx.relation_page(self.c, ("A",), kind="pairs", filters={}, before=None,
                                     limit=1, private_owner="A")[0]
        self.ctx.relation_page = Mock(return_value=[row])
        row["impressions"] = [dict(good, owner="B", peer="A"), dict(good, ref=ref(41, 1)),
                              dict(good, memory_ref=ref(41, 1)), dict(good, at=True)]
        self.assertEqual(self.edge()["ratings"]["trust"], {"value": "尚不了解"})
        row["impressions"] = [good, dict(good, tags={"trust": -1}, memory_ref=ref(51, 2))]
        self.assertEqual(self.edge()["ratings"]["trust"], {"value": "尚不了解"})
        different_game = self.ctx.add(43, room=19, game="wolf", number=1)
        row["impressions"] = [dict(good, ref=different_game)]
        self.assertEqual(self.edge()["ratings"]["trust"], {"value": "尚不了解"})
        row["impressions"] = [good]
        self.ctx.actor = "feed"
        self.assertEqual(self.edge()["ratings"]["trust"], {"value": "尚不了解"})
        self.ctx.relation_page = Mock(return_value=[good])
        self.assertEqual(self.call("relation.timeline", owner="A", peer="B")["items"], [])
        self.ctx.actor = "card"
        self.ctx.relation_page = Mock(return_value=[dict(good, ref=ref(42))])
        self.assertEqual(self.call("relation.timeline", peer="B")["items"], [])

    def test_only_explicit_signed_integer_tags_from_one_current_impression(self):
        self.ctx.tag(61, None, {"trust": 1})
        note, = self.ctx.tags
        for tags in (None, {}, [], {"trust": True}, {"trust": 1.0}, {"trust": "1"},
                     {"trust": 0}, {"trust": 2}, {"trust": 1, "other": -1}, {"cooperation": SECRET}):
            with self.subTest(tags=tags):
                self.ctx.relation_page = Mock(return_value=[dict(note, tags=tags)])
                self.assertEqual(self.call("relation.timeline", peer="B")["items"], [])
        self.ctx.relation_page = Mock(return_value=[note, {"kind": "candidate", "at": 100, "ref": self.anchor}])
        self.assertEqual(self.call("relation.timeline", peer="B", game_type="beacon")["items"], [])

    def test_latest_per_axis_union_uses_immutable_id_to_break_ties(self):
        self.ctx.tag(64, None, {"trust": 1, "cooperation": -1})
        self.ctx.tag(63, None, {"trust": -1})
        self.ctx.tag(65, None, {"trust": -1, "competition": 1})
        self.ctx.tag(62, None, {"trust": -1, "cooperation": 1, "competition": 1})
        ratings = self.edge()["ratings"]
        self.assertEqual(ratings["trust"]["memory_ref"], ref(65))
        self.assertEqual(ratings["trust"]["previous"]["memory_ref"], ref(64))
        self.assertEqual(ratings["cooperation"]["previous"]["memory_ref"], ref(62))
        self.assertNotIn("previous", ratings["competition"])
        self.assertEqual(self.edge(until=120)["ratings"]["trust"], {"value": "尚不了解"})
        del self.ctx.memories[64]
        ratings = self.edge()["ratings"]
        self.assertNotIn("previous", ratings["trust"])
        self.assertEqual(ratings["cooperation"]["value"], 1)

    def test_unlinked_impressions_are_private_and_never_attached_to_a_game(self):
        self.ctx.tag(61, None, {"trust": -1, "cooperation": 1}, at=100)
        self.ctx.tag(60, None, {}, at=101)
        self.ctx.tag(62, None, {"competition": 1}, owner="A", peer="C")
        self.assertEqual(self.edge(peer="B")["shared_games"], 1)
        self.assertEqual(self.edge(peer="B")["ratings"]["trust"],
                         {"value": -1, "memory_ref": ref(61), "at": 100})
        self.assertEqual(self.edge(peer="B", game_type="beacon")["ratings"]["trust"], {"value": "尚不了解"})
        self.assertEqual(self.edge(peer="C")["shared_games"], 0)
        first = self.call("relation.timeline", peer="B", limit=1)
        self.assertEqual(first["items"], [{"kind": "impression", "memory_ref": ref(61), "at": 100,
                                           "tags": {"trust": -1, "cooperation": 1}}])
        self.assertEqual(self.call("relation.timeline", peer="B", game_type="beacon")["items"][0]["kind"],
                         "event")
        self.assertEqual(self.call("relation.timeline", peer="B", since=101)["items"], [])
        self.ctx.actor, self.ctx.audience = "feed", ("A",)
        self.assertEqual(self.call("relation.overview", peer="C")["items"], [])
        self.assertEqual(self.call("relation.timeline", owner="A", peer="C")["items"], [])
        self.ctx.actor = "card"
        del self.ctx.memories[61]
        rest = self.call("relation.timeline", peer="B", cursor=first["next_cursor"])
        self.assertEqual([i["ref"] for i in rest["items"]], [self.anchor])
        self.assertEqual(self.edge(peer="B")["ratings"]["trust"], {"value": "尚不了解"})

    def test_resolver_must_return_a_confirmed_public_fact_for_this_audience(self):
        original = self.ctx.events[41]["fact"]
        for extra in ({"source": "room"}, {"kind": "impression"}, {"owner": "A"},
                      {"confirmed": False}, {"ref": ref(True)}, {"ref": ref(99)},
                      {"ref": ref(41, True)}, {"game_type": "wolf"}, {"round": 4},
                      {"body": "\ud800"}, {"witnesses": ["A", "A"]}, {"witnesses": ["A"]}):
            with self.subTest(extra=extra):
                self.ctx.resolve = Mock(return_value={**original, **extra})
                self.error(self.detail(room=17), "stale")
        for witnesses in (["B", "C"], ["A", "missing"]):
            self.ctx.resolve = Mock(return_value=dict(original, witnesses=witnesses))
            self.error(self.detail(room=17), "forbidden")
        self.ctx.resolve = Mock(return_value=dict(original, ref=ref(41, 3)))
        self.error(self.detail(room=17), "conflict")

    def test_detail_requires_exact_anchor_and_consistent_public_rounds(self):
        req = {"action": "album.detail", "ref": self.anchor, "payload": {"round": 2}}
        self.error(relations.handle(self.c, self.ctx, dict(req, expected_rev=1)), "conflict")
        self.error(relations.handle(self.c, self.ctx, dict(req, expected_rev=False)), "invalid")
        self.assertTrue(relations.handle(self.c, self.ctx, dict(req, expected_rev=2))["ok"])
        self.ctx.add(42, number=1, witnesses=("A", "B", "C"))
        self.error(self.detail(room=17), "stale")
        self.ctx.add(42, number=2)
        self.error(self.detail(room=17), "stale")
        self.ctx.add(42, number=1)
        group = {"at": 90, "game_type": "beacon", "room": 17, "refs": [ref(42, 2)]}
        for album in (group, dict(group, room=99), dict(group, refs=[])):
            self.ctx.relation_page = Mock(return_value=[album])
            self.error(self.detail(room=17), "stale")

    def test_mixed_time_order_and_filtered_wrong_members(self):
        self.ctx.add(31, room=20, at=110, opened=99)
        self.ctx.add(61, room=22, at=90, opened=92)
        self.ctx.add(71, room=23, at=125, opened=110, witnesses=("A", "C"), pairs=(("A", "C"),))
        result = self.call("relation.timeline", owner="A", peer="B")
        self.assertEqual([i["ref"]["memory_id"] for i in result["items"]], [31, 41, 61])
        self.assertEqual(result["items"][1]["source"]["god"], False)
        self.assertEqual([a["room"] for a in self.call("album.list", since=92, until=100)["items"]], [20, 22])
        # Recheck the visible facts even when an adapter failed to apply a filter.
        self.ctx.relation_page = Mock(return_value=[{"at": 125, "ref": ref(71, 2)},
                                                    {"at": 100, "ref": self.anchor}])
        self.assertEqual(self.call("relation.timeline", peer="B", since=110)["items"], [])
        self.ctx.relation_page = Mock(return_value=[{"owner": "A", "peer": "C", "games": []}])
        self.assertEqual(self.call("relation.overview", peer="B")["items"], [])
        self.assertEqual(self.call("relation.overview")["items"], [])

    def test_raw_requests_and_malformed_cursor_never_become_authority(self):
        for req in [None, [], {}, {"action": "list"}, {"action": "relation.revise"},
                    {"action": "album.detail", "payload": {"room": 17}},
                    {"action": "album.list", "actor": "host"},
                    {"action": "relation.timeline", "payload": {"owner": "A"}},
                    {"action": "album.list", "payload": None},
                    {"action": "album.detail", "ref": ref(True), "payload": {"room": 17}},
                    {"action": "album.detail", "ref": {**self.anchor, "body": SECRET}},
                    {"action": "album.detail", "ref": ref(41, 0)},
                    {"action": "album.detail", "ref": ref(2**53)}]:
            with self.subTest(req=req):
                self.error(relations.handle(self.c, self.ctx, req), "invalid")
        for bad in ({"witnesses": ["A"]}, {"author": "B"}, {"audience": []}, {"body": SECRET},
                    {"tags": {}}, {"god": True}, {"member": "我"}, {"member": " A"}, {"limit": False},
                    {"game_type": "auction"}, {"game_type": []}, {"since": True}, {"since": 1, "until": 1},
                    {"cursor": True}, {"cursor": "["}, {"cursor": "[0,1]"}, {"cursor": "x"*5000}):
            self.error(relations.handle(self.c, self.ctx, {"action": "album.list", "payload": bad}), "invalid")
        for n in (0, 51):
            self.error(relations.handle(self.c, self.ctx, {"action": "album.list", "payload": {"limit": n}}),
                       "limit")
        self.assertFalse(self.ctx.pages)
        self.assertFalse(self.ctx.resolutions)

    def test_errors_are_fixed_and_distinguishable(self):
        for code in ("busy", "limit", "duplicate", "forbidden", "stale", "conflict"):
            self.ctx.resolve = Mock(side_effect=relations.RelationError(code))
            self.error(self.detail(room=17), code)
        self.ctx.resolve = Mock(side_effect=relations.RelationError("busy"))
        self.error(relations.handle(self.c, self.ctx, {"action": "album.list"}), "busy")
        self.ctx.resolve = Mock(side_effect=RuntimeError(SECRET))
        self.error(self.detail(room=17), "unavailable")
        self.ctx.relation_page = Mock(side_effect=PermissionError(SECRET))
        self.error(relations.handle(self.c, self.ctx, {"action": "album.list"}), "forbidden")

    def test_no_transaction_or_input_mutation(self):
        self.c.execute("PRAGMA query_only=ON")
        self.c.execute("BEGIN")
        request = {"action": "album.detail", "ref": self.anchor, "payload": {"room": 17}}
        prior = deepcopy((request, self.ctx.events))
        result = relations.handle(self.c, self.ctx, request)
        self.assertTrue(result["ok"])
        result["data"]["witnesses"].clear()
        result["data"]["rounds"][0]["ref"].clear()
        self.assertEqual((request, self.ctx.events), prior)
        self.assertTrue(self.c.in_transaction)
        self.assertEqual(self.c.total_changes, 0)

    def test_long_history_one_metadata_pass_and_bounded_resolution(self):
        for i in range(10000):
            for number in (1, 2):
                self.ctx.add(1000 + 2*i + number, room=1000+i, number=number, at=1000+i,
                             opened=900+i, witnesses=("A", "B", "C"), pairs=(("A", "B"), ("A", "C")))
        page = self.call("relation.overview", limit=1)
        self.assertEqual(page["items"][0]["shared_games"], 10001)
        self.assertTrue(page["next_cursor"])
        self.assertEqual(self.ctx.scans, len(self.ctx.events))
        self.assertLessEqual(len(self.ctx.resolutions), 2)
        self.assertEqual(len(self.ctx.pages), 1)
        self.ctx.resolutions.clear()
        albums = self.call("album.list", limit=4)
        self.assertEqual([i["round_count"] for i in albums["items"]], [2]*4)
        self.assertLessEqual(len(self.ctx.resolutions), 10)
        self.ctx.resolutions.clear()
        self.assertEqual(len(self.call("relation.timeline", peer="B", limit=4)["items"]), 4)
        self.assertLessEqual(len(self.ctx.resolutions), 5)

    def test_streaming_aggregate_does_not_consume_later_pairs(self):
        def metadata():
            for i in range(1, 5001):
                yield {"owner": "A", "peer": "B", "game_type": "beacon", "room": (i+1)//2, "ref": ref(i)}
            yield {"owner": "A", "peer": "B", "game_type": "millions", "room": 1, "ref": ref(5001)}
            yield {"owner": "A", "peer": "C", "game_type": "beacon", "room": 3, "ref": ref(5002)}
            self.fail("a page of one pair should stop after lookahead")

        first, = list(islice(relations.group_pairs(metadata()), 1))
        self.assertEqual([(g["game_type"], g["count"]) for g in first["games"]],
                         [("beacon", 2500), ("millions", 1)])

    def test_aggregate_rejects_unsorted_input_instead_of_recounting_a_room(self):
        row = {"owner": "A", "peer": "B", "game_type": "beacon", "room": 1, "ref": self.anchor}
        with self.assertRaises(relations.RelationError):
            list(relations.group_pairs([row, dict(row, room=2), row]))

    def test_album_reducer_counts_a_room_once_before_limiting(self):
        first = {"at": 12, "room": 17, "game_type": "beacon", "ref": self.anchor}
        second = dict(first, ref=ref(40))
        older = dict(first, room=16, ref=ref(39))

        def metadata():
            yield from (first, first, second, older)
            self.fail("room lookahead must stop at the next key")

        album = next(relations.group_rooms(metadata()))
        self.assertEqual(album, {"at": 12, "room": 17, "game_type": "beacon", "refs": [self.anchor, ref(40)]})
        for rows in ([older, first], [first, dict(first, ref=ref(41, 3))],
                     [dict(first, ref=ref(i)) for i in range(1, 5)]):
            with self.assertRaises(relations.RelationError):
                list(relations.group_rooms(rows))


if __name__ == "__main__":
    unittest.main()

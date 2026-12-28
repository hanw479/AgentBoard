"""Synthetic, offline tests. No model, personal archive, or imported book required."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unittest

from lore_context import LoreContextBuilder, ContextBudgetError
from lore_import import import_book


def entry(key, *words, **fields):
    return dict({"id": key, "text": key + " 记事", "keywords": list(words)}, **fields)


def ids(result):
    return [hit["id"] for hit in result["hits"]]


def wire_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


class ContextTests(unittest.TestCase):
    def test_only_public_excerpts_can_be_clipped(self):
        sentence = "渡船长夜巡斜桥" * 115
        for access, view in ((dict(scope="character", actor="p1"), dict(actor="p1")),
                             (dict(visibility="gm"), dict(gm=True))):
            builder = LoreContextBuilder([entry("a", "码头", text=sentence, **access),
                                          entry("b", "码头", text="公开发船日期" * 150)],
                                         reuse_private_space=True)
            for limit in (320, 512, 720):
                result = builder.build(["码头"], **view, context_tokens=limit, reserve=0)
                self.assertEqual(ids(result), ["b"])
                self.assertTrue(result["hits"][0]["truncated"])
                self.assertEqual(result["diagnostics"]["filtered"], {"budget": 1})
            self.assertEqual(builder.build(["码头"], **view)["hits"][0]["text"], sentence)

    def test_old_private_budget_replays_original_timers_without_disclosing_fragments(self):
        rows = [entry("a", "渡口", scope="character", actor="p1", text="隐藏资料" * 128),
                entry("b", "渡口", sticky=2)]
        options = dict(actor="p1", context_tokens=512, reserve=0)
        old = LoreContextBuilder(rows).build(["渡口"], **options)
        self.assertEqual(ids(old), [])
        self.assertEqual(old["state"]["timers"], {})
        new = LoreContextBuilder(rows, reuse_private_space=True).build(["渡口"], **options)
        self.assertEqual(ids(new), ["b"])
        self.assertEqual(new["state"]["timers"], {"b": 0})

    def test_trigger_only_scan_keeps_the_callers_structured_history_out_of_the_budget(self):
        builder = LoreContextBuilder([entry("gate", "大门")])
        text = "旧事" * 300 + "大门"
        result = builder.build([text], context_tokens=1800, reserve=1024, include_events=False)
        self.assertEqual(ids(result), ["gate"])
        self.assertEqual(result["events"], [])
        self.assertNotIn("history_budget", result["diagnostics"]["filtered"])
        self.assertEqual(builder.build([text])["events"], [text])
        self.assertRaises(ValueError, builder.build, [text], include_events=1)

    def test_priority_exact_recency_aliases_and_boundaries(self):
        rows = [entry("late", "渡口"), entry("same-key", "渡口"), entry("old", "灯塔"),
                entry("exact", "Flare", aliases=["焰火"]), entry("first", "gate", priority=101),
                entry("no", "eat", "ring"), entry("case", "FLARE", case_sensitive=True)]
        original = deepcopy(rows)
        events = ["Ｆｌａｒｅ", "去灯塔Gate边吃饭", "Great spring. 前往渡口。"]
        for order in (rows, reversed(rows)):
            search = LoreContextBuilder(order)
            self.assertEqual(ids(search.build(events)), ["first", "exact", "late", "same-key", "old"])
            self.assertEqual(ids(search.build(["空中有焰火。"])), ["exact"])
            self.assertEqual(ids(search.build(["FLARE"])), ["case", "exact"])
        self.assertEqual(rows, original)

    def test_secondary_across_messages_and_depth(self):
        modes = ["and_any", "not_all", "not_any", "and_all"]
        rows = [entry(k, "灯塔", secondary=["浅滩", "暗礁"], logic=k) for k in modes]
        rows.append(entry("near", "灯塔", scan_depth=1))
        search = LoreContextBuilder(rows)
        for newer, expected in [("远眺", {1, 2}), ("暗礁", {0, 1}), ("浅滩暗礁", {0, 3})]:
            self.assertEqual(set(ids(search.build(["灯塔", newer]))), {modes[n] for n in expected})
        self.assertFalse(ids(search.build(["暗礁"])))
        self.assertIn("near", ids(search.build(["灯塔"])))

    def test_scope_precedes_retrieval_links_events_and_diagnostics(self):
        public = entry("public", "船", links=["secret", "other"])
        hidden = [entry("secret", constant=True, visibility="gm", priority=200),
                  entry("other", "船", actor="p1", scope="character", sticky=1)]
        rows = [public, entry("match", "禁词"), entry("world", scope="world", world="w", constant=True),
                entry("run", scope="campaign", campaign="c", constant=True),
                entry("pier", scope="scene", scene="s", world="w", campaign="c", constant=True)]
        events = ["船", {"text": "禁词", "visibility": "gm"}]
        mixed = LoreContextBuilder(rows + hidden)
        strict = mixed.build(events)
        allowed = LoreContextBuilder(rows).build(["船"])
        for result in (strict, allowed):
            result["diagnostics"].pop("elapsed_ms")
        self.assertEqual(strict, allowed)
        self.assertEqual(ids(strict), ["public"])
        self.assertNotIn("secret", json.dumps(strict))
        self.assertEqual(set(ids(mixed.build(events, world="w", campaign="c", scene="s"))),
                         {"public", "world", "run", "pier"})
        self.assertNotIn("pier", ids(mixed.build(events, campaign="c", scene="s")))
        self.assertEqual(set(ids(mixed.build(events, gm=True))), {"public", "secret", "match"})
        self.assertEqual(set(ids(mixed.build(events, actor="p1"))), {"public", "other"})
        self.assertEqual(ids(mixed.build(events, actor="p2")), ["public"])
        with self.assertRaises(ValueError):
            mixed.build(events, actor="p1", gm=True)

    def test_state_round_trip_branch_cooldown_and_retry(self):
        search = LoreContextBuilder([entry("note", "台阶", sticky=2, cooldown=2),
                                     entry("map", "里程", sticky="scene")])
        viewpoint = dict(world="w", campaign="c", scene="dock", actor="p1")
        first = search.build(["台阶里程"], turn=2, **viewpoint)
        state = json.loads(json.dumps(first["state"]))
        for t in (3, 4):
            self.assertEqual(set(ids(search.build([], state=state, turn=t, **viewpoint))), {"map", "note"})
        self.assertEqual(set(ids(search.build(["台阶里程"], state=state, turn=2, **viewpoint))), {"map", "note"})
        for t in (5, 6):
            later = search.build(["台阶"], turn=t, state=state, rules=[{"id": "note"}], **viewpoint)
            self.assertEqual(ids(later), ["map"])
            self.assertEqual(later["rules"], [{"id": "note"}])
            self.assertEqual(later["diagnostics"]["filtered"]["cooldown"], 1)
        self.assertIn("note", ids(search.build(["台阶"], state=state, turn=7, **viewpoint)))
        self.assertEqual(ids(search.build([], state=state, turn=3, **dict(viewpoint, scene="sea"))), [])
        for identity in ("actor", "campaign", "world"):
            with self.assertRaises(ValueError):
                search.build([], turn=3, state=state, **dict(viewpoint, **{identity: "other"}))
        self.assertEqual(state, first["state"])

    def test_bounded_breadth_first_expansion_never_scans_results(self):
        rows = [entry("a", "start", links=["b", "c"], text="hidden-key"),
                entry("b", links=["a", "d"]), entry("c", links=["d"]), entry("d", links=["e"]),
                entry("e", "hidden-key"), entry("f", "start", enabled=False)]
        for depth, cap, expectation in [(0, 6, "a"), (1, 6, "abc"), (2, 6, "abcd"), (2, 2, "ab")]:
            result = LoreContextBuilder(rows, max_depth=depth, max_nodes=cap).build(["start"])
            self.assertEqual(ids(result), list(expectation))
            self.assertLessEqual(result["diagnostics"]["nodes"], cap)

    def test_budget_preserves_required_parts_and_reports_clipping(self):
        policy = entry("edition", text="固定规则版本", constant=True)
        note = entry("port", "锚", text="船坞有绳索。" * 500)
        search = LoreContextBuilder([policy, note])
        evidence = [{"id": "test:spell", "condition": "条件" * 240, "cost": 2}]
        hero = {"hp": 19, "inventory": ["短杖"]}
        result = search.build(["旧" * 1000, "找锚"], character=hero, rules=evidence,
                              context_tokens=2700, reserve=250)
        self.assertEqual(result["rules"], evidence)
        self.assertEqual(result["character"], hero)
        self.assertEqual(ids(result), ["edition", "port"])
        self.assertTrue(result["hits"][1]["truncated"])
        self.assertEqual(result["events"][-1], "找锚")
        self.assertEqual(result["hits"][0]["text"], policy["text"])
        used = wire_size({k: result[k] for k in ("hits", "rules", "character", "events")})
        self.assertEqual(result["diagnostics"]["tokens"]["used"], used)
        self.assertLessEqual(used + 250, 2700)
        result["rules"][0]["cost"] = 3
        result["character"]["hp"] = 0
        self.assertEqual(evidence[0]["cost"], 2)
        self.assertEqual(hero["hp"], 19)
        with self.assertRaises(ContextBudgetError):
            search.build([], rules=evidence, context_tokens=1300, reserve=250)
        with self.assertRaises(ContextBudgetError):
            search.build([], context_tokens=168, reserve=120)

    def test_same_term_many_rows_uses_priority_and_keeps_different_ids(self):
        rows = [entry(str(i), "海图", aliases=["map"], priority=i) for i in range(1000)]
        rows[999].update(secondary=["外海"], logic="AND")
        search = LoreContextBuilder(rows)
        expected = [str(n) for n in range(998, 990, -1)]
        result = search.build(["map", "上海图" * 100])
        self.assertEqual(ids(result), expected)
        self.assertEqual(result["diagnostics"]["nodes"], 8)
        self.assertEqual(result["diagnostics"]["filtered"]["secondary"], 1)
        self.assertEqual(result["hits"][0]["keyword"], "map")
        for key in ("text", "id", "priority", "source"):
            rows[998][key] = "mutable"
        self.assertEqual(ids(search.build(["海图"])), expected)

    def test_delayed_constant_and_scoped_private_query(self):
        search = LoreContextBuilder([entry("opening", constant=True, delay=2),
                                     entry("hull", "船坞", scope="character", actor="p1", delay=2),
                                     entry("echo", "船坞", scan_depth=1)])
        event = {"text": "船坞", "visibility": "character", "actor": "p1"}
        self.assertEqual(ids(search.build([event], actor="p1", turn=1)), ["echo"])
        self.assertEqual(ids(search.build([event, "另一条"], actor="p1", turn=2)), ["opening", "hull"])
        for view in ({}, {"actor": "p2"}, {"gm": True}):
            result = search.build([event], turn=2, **view)
            self.assertEqual(ids(result), ["opening"])
            self.assertNotIn("船坞", str(result))
            with self.assertRaises(ValueError):
                search.build([], character=event, **view)
        with self.assertRaises(ValueError):
            search.build([], rules=[dict(scope="gm", text="隐藏")])
        with self.assertRaises(ValueError):
            search.build([{"text": "船坞"}])

    def test_stale_or_forged_timers_do_not_change_a_view(self):
        search = LoreContextBuilder([entry("dock", "港", sticky=1), entry("chart", "图", scope="gm", sticky=1)])
        state = search.build(["港"], turn=4)["state"]
        for bad in (dict(state, timers={"chart": 4}), dict(state, timers={"dock": True}),
                    dict(state, timers={"dock": 6}), dict(state, turn=True),
                    dict(state, view=dict(state["view"], gm=0)), dict(state, view=dict(state["view"], scene=3))):
            with self.subTest(state=bad), self.assertRaises(ValueError):
                search.build([], turn=5, state=bad)
        self.assertEqual(ids(search.build([], turn=5, state=state)), ["dock"])

    def test_clipping_json_escapes_and_replayable_timers(self):
        body = ('"斜线\\换行\n📔' * 200).strip()
        notes = [entry("sticky", "重放", text=body, sticky=5, priority=2),
                 entry("cool", "重放", text=body, cooldown=2, priority=1),
                 entry("brief", "重放", text=body)]
        search = LoreContextBuilder(notes)
        for capacity in range(230, 820, 21):
            result = search.build(["重放"], context_tokens=capacity, reserve=50)
            self.assertEqual(result["state"]["timers"], {})
            self.assertLessEqual(result["diagnostics"]["tokens"]["used"], capacity - 50)
            self.assertEqual(ids(search.build([], context_tokens=capacity, reserve=50,
                                              state=result["state"], turn=1)), [])
        with self.assertRaises(ContextBudgetError):
            LoreContextBuilder([entry("a", constant=True), entry("b", constant=True)]).build([], max_hits=1)

    def test_short_scan_prefers_available_partial_match(self):
        entries = [entry("quick", "港口", scan_depth=1), entry("exact", "港口"),
                   entry("loose", "ring", whole_words=False)]
        result = LoreContextBuilder(entries).build(["港口", "spring 港口"])
        self.assertEqual(ids(result), ["exact", "loose", "quick"])

    def test_bad_types_bad_scopes_and_disabled_entries_fail_closed(self):
        for fields in (dict(visibility="private"), dict(scope="gm-only"), dict(scope="scene"),
                       dict(visibility="character"), dict(scope="campaign"), dict(scope="world"),
                       dict(visibility="gm", actor="1"), dict(constant=1), dict(priority=False),
                       dict(cooldown=True), dict(sticky=-1), dict(enabled="false")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                LoreContextBuilder([entry("bad", "x", **fields)])
        with self.assertRaises(ValueError):
            LoreContextBuilder([entry("a", "old"), entry("a", "new")])
        search = LoreContextBuilder([entry("public", "船")])
        for kwargs in (dict(gm=1), dict(turn=True), dict(reserve=True), dict(state={"active": True})):
            with self.assertRaises(ValueError):
                search.build(["船"], **kwargs)


class ImportTests(unittest.TestCase):
    def test_raw_hash_and_canonical_hash_are_distinct_and_declared(self):
        row = dict(uid=99, key="传闻, Tide", content="潮汐记录", constant=False,
                   characterFilter={"names": [], "tags": [], "isExclude": False},
                   sticky=None, cooldown=None, delay=None)
        doc = {"entries": [row]}
        raw = b"\xef\xbb\xbf" + json.dumps(doc, indent=2).encode()
        loaded = import_book(raw, namespace="local", visibility="public")
        self.assertEqual(loaded["report"]["source_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(loaded["report"]["hash_basis"], "raw-bytes")
        self.assertEqual(loaded["report"]["canonical_sha256"],
                         import_book(doc, namespace="local")["report"]["source_sha256"])
        self.assertEqual(ids(LoreContextBuilder(loaded["entries"]).build(["ＴＩＤＥ"])), ["local:99"])

    def test_external_constraints_and_links_are_never_widened(self):
        doc = {"entries": {
            "a": {"key": ["船"], "content": "航线", "links": ["b", "c", "d"]},
            "b": {"content": "暗号", "visibility": "gm"},
            "c": {"content": "目的地", "extensions": {"scope": "character", "actor": "p2"}},
            "d": {"content": "未核实", "extensions": {"agentboard": {"scope": "unknown"}}}}}
        items = import_book(doc, namespace="book", visibility="public")
        self.assertEqual(items["report"]["disabled"], 1)
        search = LoreContextBuilder(items["entries"])
        self.assertEqual(ids(search.build(["船"])), ["book:a"])
        self.assertEqual(ids(search.build(["船"], gm=True)), ["book:a", "book:b"])
        self.assertEqual(ids(search.build(["船"], actor="p2")), ["book:a", "book:c"])
        with self.assertRaises(ValueError):
            import_book({"visibility": "gm", "entries": [{"content": "x", "visibility": "public"}]},
                        namespace="local")
        with self.assertRaises(ValueError):
            import_book({"entries": [{"content": "x", "uid": 4}, {"content": "y", "uid": "4"}]},
                        namespace="local")

    def test_existing_public_books_and_constants(self):
        root = Path(__file__).with_name("trpg_library") / "public"
        count = 0
        for path in sorted(root.glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            loaded = import_book(raw, namespace=path.stem)
            search = LoreContextBuilder(loaded["entries"])
            self.assertEqual([h["text"] for h in search.build([])["hits"]],
                             [raw["always"]] if "always" in raw else [])
            for row in raw["entries"]:
                count += 1
                for keyword in row["keywords"]:
                    result = search.build([keyword])
                    self.assertIn(f"{path.stem}:{row['id']}", ids(result))
        self.assertEqual(count, 94)

    def test_map_array_ids_inert_fields_and_visibility(self):
        row = dict(uid=0, comment="区域", key=["驻地"], content="码头", disable=False, constant=True,
                   order=90, scanDepth=None, caseSensitive=False, matchWholeWords=False,
                   useProbability=True, probability=100, automationId="不执行", future={"secret": "隐藏字段"},
                   extensions={"agentboard": {"scope": "campaign_sharing", "stable_id": "x"}})
        for entries in ([row], {"0": row}):
            doc = {"entries": entries, "custom": 0}
            book = import_book(doc, namespace="local", visibility="public")
            item, = book["entries"]
            self.assertEqual((item["id"], item["uid"]), ("local:0", 0))
            self.assertEqual(book["inert"]["entries"]["local:0"]["future"], row["future"])
            self.assertIn("future", book["report"]["unsupported"])
            result = LoreContextBuilder(book["entries"]).build([])
            self.assertEqual(ids(result), ["local:0"])
            self.assertNotIn("隐藏字段", str(result))
            self.assertNotIn("不执行", str(result))
            restricted = LoreContextBuilder(import_book(doc, namespace="other")["entries"])
            self.assertEqual(ids(restricted.build([])), [])
            self.assertEqual(ids(restricted.build([], gm=True)), ["other:0"])

    def test_st_logic_and_unimplemented_activations(self):
        rows = [dict(uid=i, key=["gate"], content=str(i), keysecondary=["船", "桥"],
                     selective=True, selectiveLogic=i) for i in range(4)]
        rows.extend([dict(uid=4, keys=["gate"], content="disabled", enabled=False),
                     dict(uid=5, key=["/(.+)/i"], content="regex"),
                     dict(uid=6, key=["gate"], content="random", probability=50, useProbability=True),
                     dict(uid=7, key=["gate"], content="{{macro}}"),
                     dict(uid=8, key=["gate"], content="private", characterFilter={"names": ["A"]}),
                     dict(uid=9, key="gate, /a,b/i", content="regex"),
                     dict(uid=10, key=["gate"], content="restricted", isPrivate=True)])
        book = import_book(json.dumps({"entries": rows}), namespace="WI", visibility="public")
        search = LoreContextBuilder(book["entries"])
        self.assertEqual(set(ids(search.build(["gate"]))), {"WI:1", "WI:2"})
        self.assertEqual(set(ids(search.build(["gate 船"]))), {"WI:0", "WI:1"})
        self.assertEqual(set(ids(search.build(["gate 船 桥"]))), {"WI:0", "WI:3"})
        self.assertEqual(book["report"]["disabled"], 7)

    def test_invalid_json_and_ambiguous_controls(self):
        for malformed in ('{"entries":[],"entries":[]}', '{"entries": [NaN]}',
                          {"entries": "abc"}, {"entries": [5]}, {"visibility": "unknown", "entries": []}):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                import_book(malformed, namespace="test")
        for fields in (dict(uid=False), dict(visibility="unknown"), dict(scope="character"),
                       dict(disable=1), dict(enabled=None), dict(order=True),
                       dict(extensions={"visibility": "unknown"})):
            row = dict(dict(uid=4, key=["a"], content="x"), **fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                import_book({"entries": [row]}, namespace="test", visibility="public")

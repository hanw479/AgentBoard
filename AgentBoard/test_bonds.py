"""Relationship storage and audience boundaries using only synthetic conversations."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

import bonds


class BondsTest(unittest.TestCase):
    def connect(self, path=":memory:"):
        c = sqlite3.connect(path)
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        return c

    def setUp(self):
        self.c = self.connect()
        bonds.initialize(self.c)
        self.data = dict(source="room", origin={"topic": 1, "line": 2},
                         witnesses=["A", "B", "C"], kind="event", body="三人一起点亮灯塔")

    def save(self, **changes):
        return bonds.save(self.c, **{**self.data, **changes})

    def opinion(self, owner="A", peer="B", **changes):
        return self.save(kind="impression", owner=owner, peer=peer,
                         **{"body": f"{owner} 对 {peer} 的看法", "writer": "agent", **changes})

    def test_shared_experience_and_directed_views_are_distinct(self):
        event, ab, ba, ac = self.save(), self.opinion(), self.opinion("B", "A"), self.opinion("A", "C")
        self.assertEqual(bonds.for_source(self.c, "room", event["origin"]), [ac, ba, ab, event])
        self.assertEqual(bonds.history(self.c, "A"), {"items": [ac, ab, event], "more": False})
        self.assertEqual(bonds.history(self.c, "A", peer="B")["items"], [ab, event])
        self.assertEqual(bonds.history(self.c, "B", peer="A")["items"], [ba, event])
        self.assertEqual(bonds.history(self.c, "C")["items"], [event])
        self.assertEqual(bonds.history(self.c, "A", peer="D")["items"], [])
        self.assertEqual(bonds.history(self.c, "D")["items"], [])
        for agent, group, visible in (("A", None, [ac, ab, event]), ("B", None, [ba, event]),
                                      ("A", ["B", "A"], [ab, event]), ("B", ["A", "B"], [ba, event]),
                                      ("A", ["A", "C"], [ac, event]), ("C", ["A", "C"], [event]),
                                      ("A", ["A", "B", "D"], []), ("D", None, [])):
            with self.subTest(agent=agent, group=group):
                payload = bonds.context(self.c, agent, group)
                self.assertEqual(payload, [{k: v for k, v in r.items() if k not in ("created", "updated")}
                                           for r in visible])
                self.assertTrue(bonds.current(self.c, payload))

    def test_retry_keeps_first_witness_order_and_manual_revision(self):
        ab = self.opinion()
        self.assertEqual(ab, bonds.get(self.c, ab["id"]))
        self.assertRaises(ValueError, bonds.get, self.c, True)
        self.assertEqual(ab, self.opinion(witnesses=["C", "B", "A"]))
        with self.assertRaises(ValueError):
            self.opinion(witnesses=["A", "B"])
        self.assertRaises(ValueError, self.opinion, body="相同来源但不同内容")
        previous = bonds.context(self.c, "A")
        changed = bonds.revise(self.c, ab["id"], ab["rev"], " 修正想法 ")
        self.assertEqual((changed["body"], changed["rev"], changed["writer"]), ("修正想法", 2, "user"))
        self.assertFalse(bonds.current(self.c, previous))
        self.assertRaises(ValueError, self.opinion)
        self.assertRaises(ValueError, bonds.revise, self.c, ab["id"], 1, "迟到修订")
        self.assertRaises(ValueError, bonds.forget, self.c, ab["id"], 1)
        self.assertEqual(bonds.history(self.c, "A")["items"], [changed])

    def test_explicit_tags_belong_to_one_private_version_only(self):
        tags = {"trust": 1, "cooperation": -1}
        opinion = self.opinion(writer="user", tags=tags)
        reverse = self.opinion("B", "A", writer="user", tags={"competition": 1})
        self.assertEqual(bonds.history(self.c, "A", peer="B")["items"], [opinion])
        self.assertEqual(opinion["tags"], tags)
        self.assertEqual(bonds.history(self.c, "B")["items"], [reverse])
        self.assertEqual(bonds.history(self.c, "C")["items"], [])
        self.assertEqual(self.opinion(writer="user", tags=dict(reversed(tags.items()))), opinion)
        self.assertRaises(ValueError, self.opinion, writer="user", tags={"trust": -1})
        used = bonds.context(self.c, "A", ["A", "B"])
        self.assertNotIn("tags", used[0])
        self.assertTrue(bonds.current(self.c, used))
        revised = bonds.revise(self.c, opinion["id"], 1, opinion["body"], tags={"trust": -1})
        self.assertFalse(bonds.current(self.c, used))
        self.assertEqual((revised["rev"], revised["tags"]), (2, {"trust": -1}))
        changed = bonds.revise(self.c, opinion["id"], 2, "旧客户端只更新正文")
        self.assertFalse(changed.get("tags"))
        self.assertRaises(ValueError, bonds.revise, self.c, opinion["id"], 2, "过期", tags=tags)
        self.assertEqual(bonds.get(self.c, reverse["id"]), reverse)

    def test_tag_validation_rejects_noncanonical_and_untrusted_values(self):
        for bad in ({"trust": 0}, {"trust": 2}, {"trust": True}, {"competition": 1.0},
                    {"cooperation": "1"}, {"familiarity": 1}, {"extra": {}}, [], "trust", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.opinion(writer="user", tags=bad)
        self.assertRaises(ValueError, self.opinion, tags={"trust": -1})
        self.assertRaises(ValueError, self.save, tags={"trust": 1})
        event = self.save()
        self.assertRaises(ValueError, bonds.revise, self.c, event["id"], 1, "变化", tags={"trust": 1})
        self.assertEqual(bonds.get(self.c, event["id"]), event)

    def test_legacy_impressions_migrate_in_place_and_invalid_tags_fail_backup(self):
        with self.c:
            old = self.opinion()
            self.c.execute("ALTER TABLE bond_memories DROP COLUMN tags")
        profiles = dict.fromkeys("ABC", {})
        bonds.validate(self.c, profiles, lambda r: r == old)
        self.assertNotIn("tags", {r["name"] for r in self.c.execute("PRAGMA table_info(bond_memories)")})
        with self.c:
            bonds.initialize(self.c)
            bonds.initialize(self.c)
            self.assertEqual(bonds.get(self.c, old["id"]), old)
            self.save()
            self.opinion("C", "A", writer="user", tags={"cooperation": 1})
        bonds.validate(self.c, profiles, lambda r: True)
        for key, raw in [(1, '{"trust":1}'), (2, '{"trust":-1}'), (3, '{"trust":true}'),
                         (3, '{"trust":1,"trust":-1}'), (3, '[]'), (3, '{"trust":0}'), (3, 'bad')]:
            with self.subTest(key=key, raw=raw), self.assertRaises(ValueError), self.c:
                self.c.execute("UPDATE bond_memories SET tags=? WHERE id=?", (raw, key))
                bonds.validate(self.c, profiles, lambda r: True)

    def test_origin_kind_source_and_exact_identifier_matching(self):
        first = self.save()
        table = self.save(source="game", origin={"room": 1, "round": 2},
                          witnesses=["A", "B", "AA", "A%", "A_"], body="第二轮达标")
        self.assertNotEqual(table["id"], first["id"])
        self.assertEqual(bonds.for_source(self.c, "game", table["origin"]), [table])
        self.assertEqual(bonds.for_source(self.c, "game", {"room": 1, "round": 1}), [])
        self.assertEqual(bonds.history(self.c, "AA")["items"], [table])
        self.assertEqual(bonds.history(self.c, "A%")["items"], [table])
        self.assertEqual(bonds.history(self.c, "A", peer="A_")["items"], [table])
        self.assertEqual(bonds.history(self.c, "a")["items"], [])

    def test_game_opinions_need_a_verified_earlier_event_before_inserting(self):
        origin = dict(room=4, round=1)
        data = dict(source="game", origin=origin, writer="user")
        self.assertRaises(ValueError, self.opinion, **data)
        self.assertFalse(self.c.execute("SELECT 1 FROM bond_memories").fetchone())
        event = self.save(**data)
        self.assertRaises(ValueError, self.opinion, **data, witnesses=["A", "B"])
        self.assertRaises(ValueError, self.opinion, **dict(data, writer="agent"))
        self.assertEqual(bonds.for_source(self.c, "game", origin), [event])

    def restored(self, *replacements):
        """Rebuild both tables with the same rows but potentially different affinity or collation."""
        snapshot = self.connect()
        for table in ("bond_memories", "bond_witnesses"):
            sql = self.c.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            for old, new in replacements:
                sql = sql.replace(old, new)
            snapshot.execute(sql)
            for row in self.c.execute(f"SELECT * FROM {table}"):
                marks = ",".join("?" for _ in row)
                snapshot.execute(f"INSERT INTO {table} VALUES({marks})", tuple(row))
        bonds.initialize(snapshot)
        snapshot.commit()
        return snapshot

    def test_nonbinary_witness_cannot_grant_access_to_a_different_id(self):
        event = self.save()
        self.opinion()
        c = self.restored(("agent TEXT", "agent TEXT COLLATE NOCASE"))
        self.assertRaises(ValueError, bonds.validate, c, dict.fromkeys("AaBbC"), lambda r: True)
        self.assertEqual(bonds.history(c, "a")["items"], [])
        self.assertEqual(bonds.history(c, "A", peer="b")["items"], [])
        self.assertEqual(bonds.context(c, "a"), [])
        self.assertEqual(bonds.context(c, "A", ["A", "b"]), [])
        self.assertEqual(bonds.history(c, "B")["items"], [event])

    def test_case_variant_owner_peer_and_write_conflict(self):
        self.data["witnesses"] = ["A", "a", "B", "b"]
        ab = self.opinion()
        c = self.restored(("owner TEXT", "owner TEXT COLLATE NOCASE"), ("peer TEXT", "peer TEXT COLLATE NOCASE"))
        self.assertRaises(ValueError, bonds.validate, c, dict.fromkeys("AaBb"), lambda r: True)
        self.assertEqual(bonds.history(c, "a")["items"], [])
        self.assertEqual(bonds.history(c, "A", peer="b")["items"], [])
        self.assertEqual(bonds.context(c, "a"), [])
        self.assertEqual(bonds.context(c, "A", ["A", "b"]), [])
        for owner, peer in (("a", "B"), ("A", "b")):
            with self.assertRaises((ValueError, sqlite3.IntegrityError)), c:
                bonds.save(c, **{**self.data, "kind": "impression", "owner": owner, "peer": peer,
                                 "writer": "agent", "body": ab["body"]})
        self.assertEqual(bonds.for_source(c, "room", self.data["origin"]), [ab])
        self.assertNotEqual(ab["id"], self.opinion("a", "B")["id"])
        self.assertNotEqual(ab["id"], self.opinion("A", "b")["id"])

    def test_backup_rejects_incompatible_keys_even_with_empty_tables(self):
        for change in (("agent TEXT", "agent NUMERIC"), ("owner TEXT", "owner INTEGER"),
                       ("peer TEXT", "peer TEXT COLLATE RTRIM"), ("memory INTEGER", "memory TEXT"),
                       ("source TEXT", "source TEXT COLLATE NOCASE"), ("kind TEXT", "kind TEXT COLLATE NOCASE"),
                       ("memory,agent)", "memory,agent COLLATE NOCASE)")):
            with self.subTest(change=change):
                c = self.restored(change)
                self.assertRaises(ValueError, bonds.validate, c, {}, lambda r: True)

    def test_discriminator_lookups_cannot_match_damaged_rows_by_collation(self):
        event = self.save()
        c = self.restored(("source TEXT", "source TEXT COLLATE NOCASE"), ("kind TEXT", "kind TEXT COLLATE NOCASE"))
        c.execute("UPDATE bond_memories SET kind='EVENT'")
        self.assertEqual(bonds.history(c, "A")["items"], [])
        self.assertEqual(bonds.context(c, "A"), [])
        c.execute("UPDATE bond_memories SET kind='event',source='ROOM'")
        self.assertEqual(bonds.for_source(c, "room", event["origin"]), [])

    def test_forget_removes_text_and_old_handle_never_revives(self):
        for foreign_keys in (False, True):
            self.c.execute(f"PRAGMA foreign_keys={int(foreign_keys)}")
            with self.c:
                initial = self.save()
                old = bonds.context(self.c, "A")
                receipt = bonds.forget(self.c, initial["id"], initial["rev"])
                self.assertEqual(receipt, dict(id=initial["id"], rev=2, deleted=True))
                self.assertFalse(bonds.current(self.c, old))
                self.assertRaises(ValueError, bonds.get, self.c, initial["id"])
                self.assertFalse(self.c.execute("SELECT * FROM bond_memories").fetchall())
                self.assertFalse(self.c.execute("SELECT * FROM bond_witnesses").fetchall())
            with self.c:
                fresh = self.save()
                self.assertGreater(fresh["id"], initial["id"])
                self.assertFalse(bonds.current(self.c, old))
                self.assertRaises(ValueError, bonds.forget, self.c, initial["id"], initial["rev"])
                self.assertRaises(ValueError, bonds.revise, self.c, initial["id"], initial["rev"], "旧手柄")
                bonds.forget(self.c, fresh["id"], fresh["rev"])

    def test_pagination_filters_before_limit_and_uses_stable_id(self):
        originals = []
        for i in range(1, 9):
            origin = {"topic": 1, "line": i}
            originals.append(self.save(origin=origin))
            self.opinion("C", "A", origin=origin)
        first = bonds.history(self.c, "A", peer="B", limit=3)
        self.assertEqual(first, {"items": originals[::-1][:3], "more": True})
        self.save(origin={"topic": 1, "line": 9})
        last = first["items"][-1]
        bonds.forget(self.c, last["id"], last["rev"])
        self.assertEqual(bonds.history(self.c, "A", before=last["id"], limit=5),
                         {"items": originals[:5][::-1], "more": False})

    def test_prompt_uses_separate_limits_after_audience_filter(self):
        shared, personal = [], []
        for i in range(1, 8):
            origin = {"topic": 1, "line": i}
            shared.append(self.save(origin=origin)["id"])
            personal.append(self.opinion(origin=origin)["id"])
        for i in range(8, 30):
            origin = {"topic": 1, "line": i}
            self.save(origin=origin, witnesses=["A", "C"])
            self.opinion(peer="C", origin=origin, witnesses=["A", "C"])
        ids = [r["id"] for r in bonds.context(self.c, "A", ["A", "B"])]
        self.assertEqual(ids, sorted(shared[-3:] + personal[-3:], reverse=True))

    def test_malformed_inputs_cannot_widen_scope(self):
        invalid = [dict(kind="secret"), dict(source="private"), dict(source="game"),
                   dict(origin={"topic": 1, "line": True}), dict(origin={"topic": 0, "line": 1}),
                   dict(origin={"topic": 1, "line": 2, "extra": "x"}), dict(origin=None),
                   dict(witnesses=["A", "A"]), dict(witnesses=["A"]), dict(witnesses=["A", "我"]),
                   dict(witnesses=["A", []]), dict(witnesses=["A", ""]), dict(witnesses="AB"),
                   dict(witnesses=[str(i) for i in range(13)]), dict(owner="A"), dict(peer="B"),
                   dict(writer="agent"), dict(writer="admin"), dict(kind="impression"),
                   dict(kind="impression", owner="A", peer="A"), dict(kind="impression", owner="A", peer="D"),
                   dict(body="   "), dict(body=None), dict(body="x" * 241), dict(body="x\x00y")]
        for entry in invalid:
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.save(**entry)
        self.assertFalse(bonds.history(self.c, "A")["items"])
        self.save(body="字" * 240)
        for group in ([], ["A"], ["B", "C"], ["A", "A"], "AB"):
            self.assertRaises(ValueError, bonds.context, self.c, "A", group)
        for args in (dict(peer="A"), dict(limit=True), dict(limit=0), dict(limit=101), dict(before=-1)):
            self.assertRaises(ValueError, bonds.history, self.c, "A", **args)
        self.assertRaises(ValueError, bonds.revise, self.c, True, 1, "伪造")
        self.assertRaises(ValueError, bonds.forget, self.c, 1, False)
        self.assertFalse(bonds.current(self.c, [{"id": 1, "rev": True}]))

    def test_caller_owns_transaction_including_initialization(self):
        with self.assertRaises(RuntimeError), self.c:
            self.save()
            bonds.initialize(self.c)
            self.opinion()
            raise RuntimeError("发言写入失败")
        self.assertEqual(bonds.context(self.c, "A"), [])
        with self.c:
            row = self.save()
        with self.assertRaises(RuntimeError), self.c:
            changed = bonds.revise(self.c, row["id"], row["rev"], "不应保存")
            bonds.forget(self.c, changed["id"], changed["rev"])
            raise RuntimeError("回滚")
        self.assertEqual(bonds.history(self.c, "B")["items"], [row])

    def test_revalidate_on_another_connection_and_rolled_back_version_reuse(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "synthetic.db"
        self.c, reader = self.connect(path), self.connect(path)
        bonds.initialize(self.c)
        with self.c:
            row = self.save()
        sent = bonds.context(reader, "A")
        with self.c:
            bonds.revise(self.c, row["id"], 1, "新内容")
            self.assertTrue(bonds.current(reader, sent))
        self.assertFalse(bonds.current(reader, sent))
        bonds.revise(self.c, row["id"], 2, "未提交内容")
        stale = bonds.context(self.c, "A")
        self.c.rollback()
        with self.c:
            bonds.revise(self.c, row["id"], 2, "同一版本，不同正文")
        self.assertFalse(bonds.current(reader, stale))

    def test_simultaneous_retries_and_opposing_edits(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "lock.db"
            with closing(sqlite3.connect(path)) as c:
                bonds.initialize(c)
            start = Barrier(2)

            def run(edit):
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.row_factory = sqlite3.Row
                    start.wait(timeout=5)
                    if not edit:
                        return bonds.save(conn, **self.data)
                    try:
                        return bonds.revise(conn, first["id"], first["rev"], edit)
                    except ValueError:
                        return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = pool.map(run, ["", ""])
                self.assertEqual(first, second)
                accepted = [rev for rev in pool.map(run, ["修订一", "修订二"]) if rev]
            self.assertEqual(len(accepted), 1)
            with closing(sqlite3.connect(path)) as c:
                c.row_factory = sqlite3.Row
                self.assertEqual(bonds.history(c, "A")["items"], accepted)

    def test_backup_validation_handles_legacy_missing_and_changed_sources(self):
        old = self.connect()
        profiles = {"A": {}, "B": {}, "C": {}}
        received = []
        bonds.validate(old, profiles, received.append)
        row = self.save()
        bonds.validate(self.c, profiles, received.append)
        self.assertEqual(received, [row])
        self.assertRaises(ValueError, bonds.validate, self.c, {"A": {}, "B": {}}, received.append)
        self.assertRaises(ValueError, bonds.validate, self.c, profiles, lambda record: False)
        self.c.execute("DELETE FROM bond_witnesses WHERE agent='B'")
        self.assertRaises(ValueError, bonds.validate, self.c, profiles, received.append)
        self.c.execute("DROP TABLE bond_witnesses")
        self.assertRaises(ValueError, bonds.validate, self.c, profiles, received.append)

    def test_readonly_backup_checks_every_page_and_orphans(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.db"
            profiles = dict.fromkeys(self.data["witnesses"], {})
            data = [{**self.data, "origin": {"topic": 1, "line": i}} for i in range(1, 116)]
            with closing(sqlite3.connect(path)) as c, c:
                c.row_factory = sqlite3.Row
                bonds.initialize(c)
                saved = [bonds.save(c, **entry) for entry in data]
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as c:
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA trusted_schema=OFF")
                seen = []
                bonds.validate(c, profiles, seen.append)
                self.assertEqual(saved, seen)
            with closing(sqlite3.connect(path)) as c:
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA foreign_keys=OFF")
                for sql in ("INSERT INTO bond_witnesses VALUES(500,'A',0)",
                            "UPDATE bond_memories SET updated='bad' WHERE id=104",
                            "UPDATE bond_memories SET writer='agent' WHERE id=112",
                            "UPDATE bond_memories SET body='' WHERE id=105"):
                    with self.subTest(sql=sql), self.assertRaises(ValueError), c:
                        c.execute(sql)
                        bonds.validate(c, profiles, seen.append)

    def test_ignored_writes_cannot_issue_a_receipt(self):
        for table in ("bond_memories", "bond_witnesses"):
            self.c.execute(f"""CREATE TRIGGER ignored BEFORE INSERT ON {table}
                               BEGIN SELECT RAISE(IGNORE); END""")
            with self.assertRaises(sqlite3.IntegrityError), self.c:
                self.save()
            self.c.execute("DROP TRIGGER ignored")
            self.assertEqual(self.c.execute("SELECT count(*) FROM bond_memories").fetchone()[0], 0)
        with self.c:
            row = self.save()
        for op, table in (("UPDATE", "bond_memories"), ("DELETE", "bond_memories"),
                          ("DELETE", "bond_witnesses")):
            self.c.execute(f"""CREATE TRIGGER ignored BEFORE {op} ON {table}
                               BEGIN SELECT RAISE(IGNORE); END""")
            with self.assertRaises(sqlite3.IntegrityError), self.c:
                if op == "UPDATE":
                    bonds.revise(self.c, row["id"], row["rev"], "无法落库")
                else:
                    bonds.forget(self.c, row["id"], row["rev"])
            self.c.execute("DROP TRIGGER ignored")
            self.assertEqual(bonds.get(self.c, row["id"]), row)

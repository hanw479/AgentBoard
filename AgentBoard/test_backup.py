"""Only isolated synthetic SQLite workspaces are touched by these backup tests."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from board import encode
from server import Workspace
from game_registry import GAMES


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "工作区 #1.db"
        self.profiles = self.root / "roles.json"
        self.roles = {a: dict(name=a, task_tools=[]) for a in ("Alpha", "Beta")}
        self.profiles.write_text(encode(self.roles), encoding="utf-8-sig")
        self.ws = Workspace(self.db, self.profiles)
        self.backups = self.root / "backups"
        self.destination = self.root / "恢复副本"
        with self.ws.conn() as c:
            c.execute("INSERT INTO conversations(id,agent,title) VALUES(1,'Beta','私人标题')")
            c.execute("INSERT INTO messages(chat,role,body) VALUES(1,'user','私密正文')")
            c.execute("CREATE TABLE old_table(old_data BLOB)")
            c.execute("INSERT INTO old_table VALUES(X'0001FF')")
            for kind, count in (("wolf", 9), ("millions", 3)):
                seats = [dict(agent=None, peer=f"p{i}", name=f"玩家{i}") for i in range(1, count+1)]
                t = GAMES[kind].create(seats, {})
                if kind == "wolf":
                    t.finish("旧局保存")
                    # A pre-version spectator table has no independent actor records.
                    vars(t).pop("snapshot_version", None)
                    vars(t).pop("social", None)
                    del t.minds, t.turn_key
                else:
                    t.act(1, "护航:1")
                c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type)
                             VALUES(?,?,?,?,?)""", (len(t.players), t.status, t.result, encode(vars(t)), kind))

    def create(self):
        import backup
        return backup.create_local_backup(self.db, self.profiles)

    def test_unmapped_legacy_topic_points_to_the_original_profiles_and_extension(self):
        import backup
        with self.ws.conn() as c:
            c.execute("INSERT INTO discussions(id,title,status,speaker,budget) VALUES(1,'原话题','paused','Alpha',1)")
        with patch("room_turns.DEFAULT_PAIR", ("Alpha", "Beta")):
            self.assertTrue(self.create()["verified"])
        with patch("room_turns.DEFAULT_PAIR", ("Old-A", "Old-B")):
            with self.assertRaisesRegex(backup.BackupError, "原成员档案.*本机扩展"):
                self.create()

    def test_partial_afterparty_history_or_broken_receipts_cannot_reopen_a_paid_operation(self):
        import backup
        changes = (
            "DROP TABLE ap_host_requests",
            "DROP TABLE ap_action_requests",
            "DROP TABLE ap_feed_marks",
            "DROP TABLE discussion_interviews",
            "DROP INDEX ap_feed_origin",
            "INSERT INTO ap_feed_ended(room) VALUES(2)",  # still playing
            "INSERT INTO ap_feed_ended(room) VALUES(9999)",
            "INSERT INTO ap_host_requests VALUES('try-again','game.new','bad',2,NULL,NULL)",
        )
        for index, change in enumerate(changes):
            db = self.root / f"broken-{index}.db"
            with self.ws.conn() as source, closing(sqlite3.connect(db)) as dest, dest:
                source.backup(dest)
                dest.execute(change)
            with self.subTest(change=change), self.assertRaises(backup.BackupError):
                backup.create_local_backup(db, self.profiles)

    def remembered_beacon(self):
        from game_archive import dump_table
        from public_rounds import options
        from test_public_rounds import deal, play_round

        table = deal("beacon", ["Alpha", "Beta", None])
        while table.status == "playing":
            play_round(table)
        table.skip_review()
        party = self.ws.afterparty
        with self.ws.conn() as c:
            room = c.execute("""INSERT INTO wolf_rooms(size,status,result,data,game_type) VALUES(?,?,?,?,?)""",
                             (3, table.status, table.result, dump_table(table), "beacon")).lastrowid
            party.on_ended(c, room)
            choice = options(c, self.roles, room)[0]
        saved = self.ws.bonds(dict(agent="Beta", kind="event", source="game", action="save",
                                   origin=dict(room=room, round=1), body=choice["body"],
                                   request_id=f"save-{room}"), writing=True)
        return room, dict(memory_id=saved["id"], rev=saved["rev"])

    def test_damaged_game_with_a_post_and_both_review_states_is_quarantined(self):
        import backup
        import game_review
        from public_rounds import personal_options

        broken, ref = self.remembered_beacon()
        healthy, _ = self.remembered_beacon()
        with self.ws.conn() as c:
            for room in (broken, healthy):
                for agent in ("Alpha", "Beta"):
                    fact = personal_options(c, self.roles, room, agent)[0]
                    game_review.record(c, room, agent, fact, "先核对缺口再决定如何分工。")
                data = c.execute("SELECT CAST(data AS BLOB) FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0]
                game_review.seal(c, room, data)
                game_review.confirm(c, self.roles, dict(action="confirm_review", room=room, agent="Alpha",
                                                        rev=1, request_id=f"accept-{room}"))
        result = self.ws.afterparty.handle(dict(action="feed.post", request_id="together", ref=ref,
                                                payload={"body":"记下大家的合作。"}))
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.create()["verified"])
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET data=X'FF00' WHERE id=?", (broken,))
        report = self.create()
        self.assertEqual(report["damaged_rooms"], [broken])
        self.assertFalse(report["verified"])
        self.assertEqual(backup.trial_local_backup(self.db, report["id"]), report)
        with self.assertRaises(backup.BackupError):
            backup.restore_backup(self.backups / report["id"], self.destination)
        self.assertFalse(self.destination.exists())
        with self.ws.conn() as c:
            c.execute("""UPDATE game_review_candidates SET body='不同的建议'
                         WHERE room=? AND agent='Beta'""", (healthy,))
        with self.assertRaises(backup.BackupError):
            self.create()

    def test_archive_afterparty_and_withdrawal_recover_without_replaying_an_interview(self):
        import backup
        party = self.ws.afterparty
        _, ref = self.remembered_beacon()
        draft = party.handle(dict(action="interview.prepare", ref=ref, request_id="draft",
                                  payload=dict(host=None, question="我们下一次怎么配合？")))
        self.assertTrue(draft["ok"], draft)
        start = dict(action="interview.start", payload=dict(id=draft["data"]["id"]),
                     expected_rev=draft["data"]["rev"], request_id="start")
        with patch.object(self.ws.room, "after_interview"):
            opened = party.handle(start)
        self.assertTrue(opened["ok"], opened)
        post = party.handle(dict(action="feed.post", request_id="post", ref=ref, payload=dict(body="记录一下。")))
        self.assertTrue(post["ok"], post)
        original = self.create()
        self.assertTrue(backup.trial_local_backup(self.db, original["id"])["verified"])
        backup.restore_backup(self.backups / original["id"], self.destination)
        restored = Workspace(self.destination / "project.db", self.destination / "profiles.json")
        with patch.object(restored.room, "after_interview") as launch:
            self.assertEqual(restored.afterparty.handle(start), opened)
            launch.assert_not_called()
        with restored.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM discussion_interviews").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT status FROM discussions").fetchone()[0], "paused")
        self.ws.bonds(dict(agent="Beta", id=ref["memory_id"], rev=ref["rev"], action="forget",
                           request_id="remove-17"), writing=True)
        self.assertTrue(self.create()["verified"])
        with self.ws.conn() as c:
            c.execute("UPDATE discussion_interviews SET memory_id=memory_id+1")
        with self.assertRaises(backup.BackupError):
            self.create()

    def test_action_and_feed_receipts_cannot_share_an_id_after_recovery(self):
        import backup
        _, ref = self.remembered_beacon()
        self.assertTrue(self.ws.afterparty.handle(dict(action="interview.prepare", ref=ref,
                                                     request_id="draft"))["ok"])
        self.assertTrue(self.ws.afterparty.handle(dict(action="feed.post", payload={"body":"留个记录"},
                                                     request_id="post"))["ok"])
        self.assertTrue(self.create()["verified"])
        with self.ws.conn() as c:
            c.execute("UPDATE ap_feed_requests SET request_id='draft' WHERE request_id='post'")
        with self.assertRaises(backup.BackupError):
            self.create()

    def cli(self, *args):
        return subprocess.run([sys.executable, "-X", "utf8", "-B", "backup.py", *map(str, args)],
                              timeout=20, capture_output=True, encoding="utf8")

    def test_fresh_workspace_has_no_legacy_notebook_and_restores_both_archive_versions(self):
        import backup

        with self.ws.conn() as c:
            tables = {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertFalse({"wolf_lessons", "wolf_lesson_versions"} & tables)
            source = [row[0] for row in c.execute("SELECT data FROM wolf_rooms ORDER BY id")]
            self.assertNotIn("snapshot_version", json.loads(source[0]))
            self.assertEqual(json.loads(source[1])["snapshot_version"], 2)
        item = self.create()
        before = self.db.read_bytes()
        self.assertTrue(backup.trial_local_backup(self.db, item["id"])["verified"])
        self.assertEqual(self.db.read_bytes(), before)
        backup.restore_backup(self.backups / item["id"], self.destination)
        restored = Workspace(self.destination / "project.db", self.destination / "profiles.json")
        with restored.conn() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT data FROM wolf_rooms ORDER BY id")], source)
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'wolf_lesson%'").fetchone())

    def test_cli_creates_verifies_and_restores_only_to_a_new_directory(self):
        created = self.cli("create", "--db", self.db, "--profiles", self.profiles)
        self.assertEqual(created.returncode, 0, created.stderr)
        item = json.loads(created.stdout)
        folder = self.backups / item["id"]
        self.assertTrue(item["verified"])
        self.assertEqual((item["rooms"], item["profiles"]), (2, 2))
        self.assertGreaterEqual(item["tables"], 15)
        self.assertEqual(self.cli("verify", folder).returncode, 0)
        self.assertEqual(self.cli("restore", folder, self.destination).returncode, 0)
        before = self.destination.joinpath("project.db").read_bytes()
        self.assertNotEqual(self.cli("restore", folder, self.destination).returncode, 0)
        self.assertEqual(self.destination.joinpath("project.db").read_bytes(), before)
        self.assertEqual(self.destination.joinpath("profiles.json").read_bytes(), self.profiles.read_bytes())
        restored = Workspace(self.destination / "project.db", self.destination / "profiles.json")
        self.assertEqual(restored.games.state(selected=1)["game"]["result"], "旧局保存")
        self.assertTrue(restored.games.state()["game"]["paused"])
        self.assertEqual(restored.games.table.players[0]["escrow"], 1)
        with restored.conn() as c:
            self.assertEqual(c.execute("SELECT old_data FROM old_table").fetchone()[0], b"\x00\x01\xff")
            self.assertEqual(c.execute("SELECT body FROM messages").fetchone()[0], "私密正文")

    def test_trial_is_independent_of_live_files_and_leaves_the_source_untouched(self):
        import backup
        before = self.db.read_bytes(), self.profiles.read_bytes()
        self.assertEqual(backup.list_local_backups(self.db), [])
        item = self.create()
        self.assertEqual((self.db.read_bytes(), self.profiles.read_bytes()), before)
        original = self.backups / item["id"]
        files = {p.name: p.read_bytes() for p in original.iterdir()}
        self.assertEqual(set(files), {"profiles.json", "project.db", "manifest.json"})
        self.assertEqual(files["profiles.json"], before[1])
        self.assertFalse(self.db.samefile(original / "project.db"))
        self.assertFalse(self.profiles.samefile(original / "profiles.json"))
        self.profiles.write_text("{}", encoding="utf8")
        with self.ws.conn() as c:
            c.execute("UPDATE messages SET body='后台新消息'")
        live = self.db.read_bytes()
        self.assertEqual(backup.trial_local_backup(self.db, item["id"]), item)
        self.assertEqual({p.name: p.read_bytes() for p in original.iterdir()}, files)
        self.assertEqual(self.db.read_bytes(), live)
        self.assertEqual(self.profiles.read_text("utf8"), "{}")
        self.assertEqual(backup.list_local_backups(self.db), [item["id"]])
        self.assertNotIn("私密", encode(item))
        self.assertNotIn(str(self.root), encode(item))


    def test_invalid_usage_is_preserved_as_incomplete_and_never_restored(self):
        import backup
        from game_usage import Attempt, INSERT
        with self.ws.conn() as c:
            sample = Attempt(2, {"model": "fixture"}, "seal", False)
            sample.succeed()
            c.execute(INSERT, sample.result())
        self.assertTrue(self.create()["verified"])
        for problem in ("outcome='missing'", "input_chars=-1", "retry=2",
                        "provider=CAST(x'ff' AS TEXT)", "total_tokens='oops'"):
            with self.subTest(problem=problem):
                with self.ws.conn() as c:
                    c.execute("DELETE FROM game_usage")
                    c.execute(INSERT, sample.result())
                    c.execute(f"UPDATE game_usage SET {problem}")
                item = self.create()
                self.assertFalse(item["verified"])
                self.assertIn("用量", item["warning"])
                self.assertFalse(item["damaged_rooms"])
                folder = self.backups / item["id"]
                self.assertEqual(backup.verify_backup(folder), item)
                with self.assertRaises(backup.BackupError):
                    backup.restore_backup(folder, self.destination)
                self.assertFalse(self.destination.exists())

    def test_restored_cli_uses_only_the_matching_profiles(self):
        import backup, server
        from unittest.mock import patch
        folder = self.backups / self.create()["id"]
        backup.restore_backup(folder, self.destination)
        default = self.profiles
        initial = default.read_bytes()
        config = patch("server.PROFILES", default)
        config.start()
        self.addCleanup(config.stop)
        # The actual CLI gets its own ephemeral socket. No browser or model runs.
        db = self.destination / "project.db"
        with patch("sys.argv", ["server.py", "--db", str(db), "--port", "0"]), \
                patch.object(server.ThreadingHTTPServer, "serve_forever", autospec=True) as serve:
            server.main()
            w = serve.call_args[0][0].workspace
        self.assertEqual(w.profiles, self.destination / "profiles.json")
        self.assertEqual(w.config(), self.roles)
        p = w.config()
        p["Alpha"]["name"] = "副本测试"
        w._store(p)
        self.assertEqual(default.read_bytes(), initial)
        self.assertEqual(json.loads(self.profiles.read_text("utf-8-sig")), self.roles)
        self.assertEqual(w.config()["Alpha"]["name"], "副本测试")
        with patch("sys.argv", ["server.py", "--db", str(db), "--profiles", str(self.profiles),
                                 "--port", "0"]), \
                patch.object(server.ThreadingHTTPServer, "serve_forever", autospec=True) as explicit:
            server.main()
            self.assertEqual(explicit.call_args[0][0].workspace.profiles, self.profiles)

    def test_note_receipts_require_matching_agent_identity_and_revision(self):
        import backup
        from test_private_turns import PrivateTurns, Model, action, FINISH
        f = PrivateTurns()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.send(Model(action("remember", key="小记", body="内部文本", source="笔记"), FINISH))
        self.assertTrue(backup.create_local_backup(f.db, f.profiles)["verified"])
        original = f.db.read_bytes()
        for sql in ("UPDATE private_operations SET object_id=999 WHERE name='remember'",
                    "UPDATE private_operations SET result='{\"rev\":2}' WHERE name='remember'",
                    "UPDATE private_operations SET result='{\"rev\":true}' WHERE name='remember'",
                    "UPDATE private_operations SET op_id=6 WHERE name='remember'",
                    "UPDATE private_operations SET name='other' WHERE name='remember'",
                    "UPDATE private_operations SET signature='' WHERE name='remember'",
                    "UPDATE private_operations SET signature='abc' WHERE name='finish'",
                    "UPDATE private_turns SET request_id=''",
                    "UPDATE private_operations SET result='{\"rev\":1,\"body\":\"内容\"}' WHERE name='remember'",
                    "DELETE FROM states",
                    "UPDATE private_turns SET status='interrupted'"):
            with self.subTest(sql=sql):
                with f.ws.conn() as c:
                    c.execute(sql)
                with self.assertRaises(backup.BackupError):
                    backup.create_local_backup(f.db, f.profiles)
                f.db.write_bytes(original)
        with f.ws.conn() as c:
            c.execute("INSERT INTO notes SELECT 'Beta',key,body,source,rev,updated FROM notes")
            c.execute("UPDATE private_note_ids SET agent='Beta'")
        with self.assertRaises(backup.BackupError):
            backup.create_local_backup(f.db, f.profiles)

    def test_mismatched_strategy_room_is_rejected_for_every_game(self):
        import backup
        from test_legacy_tables import seed_notebook

        for kind in ("wolf", "beacon", "millions"):
            with self.subTest(kind=kind):
                db = self.root / f"mixed-{kind}.db"
                ws = Workspace(db, self.profiles)
                with ws.conn() as c:
                    first, second, key = seed_notebook(c, kind)
                source = db.read_bytes()
                item = backup.create_local_backup(db, self.profiles)
                self.assertTrue(item["verified"])
                folder = self.root / f"restore-{kind}"
                backup.restore_backup(self.backups / item["id"], folder)
                restored = Workspace(folder / "project.db", folder / "profiles.json")
                with restored.conn() as c:
                    rows = c.execute("SELECT room,instance FROM wolf_lessons").fetchall()
                    self.assertEqual([tuple(row) for row in rows], [(first, key)])
                    self.assertGreater(c.execute("SELECT count(*) FROM wolf_lesson_versions").fetchone()[0], 1)
                self.assertEqual(db.read_bytes(), source)
                with ws.conn() as c:
                    c.execute("UPDATE wolf_lessons SET room=? WHERE instance=?", (second, key))
                with self.assertRaises(backup.BackupError):
                    backup.create_local_backup(db, self.profiles)

    def test_optional_legacy_tables_cannot_lose_their_source_or_parent_table(self):
        import backup
        from test_legacy_tables import seed_notebook

        with self.ws.conn() as c:
            first, _, _ = seed_notebook(c, "beacon")
        self.assertTrue(self.create()["verified"])
        original = self.db.read_bytes()
        for change in ("UPDATE wolf_lessons SET room=2",
                       "UPDATE wolf_lessons SET room=888",
                       "UPDATE wolf_lesson_versions SET body='篡改' WHERE version=1",
                       "DELETE FROM wolf_lesson_versions WHERE version=1",
                       "DROP TABLE wolf_lessons"):
            with self.subTest(change=change):
                with self.ws.conn() as c:
                    c.execute("PRAGMA foreign_keys=OFF")
                    c.execute(change)
                with self.assertRaises(backup.BackupError):
                    self.create()
                self.db.write_bytes(original)
        with self.ws.conn() as c:
            self.assertEqual(c.execute("SELECT room FROM wolf_lessons").fetchone()[0], first)

    def test_single_legacy_table_and_new_room_round_trip_without_adding_history(self):
        import backup
        from test_legacy_tables import seed_notebook

        with self.ws.conn() as c:
            seed_notebook(c, "millions", versions=False)
        item = self.create()
        self.assertTrue(item["verified"])
        backup.restore_backup(self.backups / item["id"], self.destination)
        restored = Workspace(self.destination / "project.db", self.destination / "profiles.json")
        with restored.conn() as c:
            self.assertIsNone(c.execute(
                "SELECT name FROM sqlite_master WHERE name='wolf_lesson_versions'").fetchone())
            self.assertEqual(c.execute("SELECT count(*) FROM wolf_lessons").fetchone()[0], 1)

    def test_wal_backup_includes_committed_rows_without_pending_writes(self):
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            c.execute("INSERT INTO messages(chat,role,body) VALUES(1,'assistant','刚提交')")
            c.commit()
            c.execute("INSERT INTO messages(chat,role,body) VALUES(1,'assistant','未提交')")
            folder = self.backups / self.create()["id"]
            with closing(sqlite3.connect(folder / "project.db")) as restored:
                self.assertEqual(restored.execute("SELECT body FROM messages ORDER BY id").fetchall(),
                                 [("私密正文",), ("刚提交",)])
            self.assertTrue(c.in_transaction)

    def test_a_broken_room_is_preserved_but_not_reported_as_restorable(self):
        import backup
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET data='私密坏记录' WHERE id=1")
        item = self.create()
        self.assertFalse(item["verified"])
        self.assertEqual(item["damaged_rooms"], [1])
        self.assertTrue(item["warning"])
        self.assertNotIn("私密", encode(item))
        folder = self.backups / item["id"]
        self.assertEqual(backup.verify_backup(folder), item)
        with self.assertRaises(backup.BackupError):
            backup.restore_backup(folder, self.destination)
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.cli("verify", folder).returncode, 2)
        with closing(sqlite3.connect(folder / "project.db")) as c:
            self.assertEqual(c.execute("SELECT data FROM wolf_rooms WHERE id=1").fetchone()[0], "私密坏记录")

    def test_invalid_tables_foreign_keys_and_profile_links_cannot_pass(self):
        import backup
        invalid = [
            "DROP TABLE notes",
            "ALTER TABLE conversations RENAME COLUMN title TO bad",
            "INSERT INTO messages(chat,role,body) VALUES(888,'user','无法关联')",
            "UPDATE conversations SET agent='私密未知成员'",
            "INSERT INTO states(agent,task,rev) VALUES('Beta',888,1)",
        ]
        original = self.db.read_bytes()
        for query in invalid:
            with self.subTest(query=query):
                with self.ws.conn() as c:
                    c.execute("PRAGMA foreign_keys=OFF")
                    c.execute(query)
                with self.assertRaises(backup.BackupError) as caught:
                    self.create()
                self.assertNotIn("私密", str(caught.exception))
                self.assertEqual(backup.list_local_backups(self.db), [])
                self.db.write_bytes(original)

    def test_missing_unique_indexes_are_rebuildable_only_without_conflicts(self):
        import backup
        with self.ws.conn() as c:
            for index in ("one_active", "private_running"):
                c.execute(f"DROP INDEX {index}")
            c.execute("INSERT INTO messages(chat,role,body) VALUES(1,'user','另一个请求')")
        self.assertTrue(self.create()["verified"])
        samples = (
            ("tasks", """INSERT INTO tasks(owner,status,goal)
                         VALUES('Beta','doing','甲'),('Beta','doing','乙')"""),
            ("private_turns", """INSERT INTO private_turns(message,agent,chat,request_id,status)
                                 VALUES(1,'Beta',1,'one','running'),(2,'Beta',1,'two','running')"""),
        )
        for table, query in samples:
            with self.subTest(table=table):
                with self.ws.conn() as c:
                    c.execute(query)
                try:
                    with self.assertRaisesRegex(backup.BackupError, "重复"):
                        self.create()
                finally:
                    with self.ws.conn() as c:
                        c.execute(f"DELETE FROM {table}")

    def test_duplicate_legacy_advice_is_detected_even_without_its_unique_index(self):
        import backup
        from test_legacy_tables import seed_notebook

        with self.ws.conn() as c:
            first, _, key = seed_notebook(c, "wolf", versions=False)
            c.execute("DROP INDEX wolf_lesson_auto")
        self.assertTrue(self.create()["verified"])
        with self.ws.conn() as c:
            c.execute("INSERT INTO wolf_lessons(instance,body,source,room) VALUES(?,?,'agent',?)",
                      (key, "同一角色和同一局的另一条经验", first))
        with self.assertRaisesRegex(backup.BackupError, "重复"):
            self.create()

    def test_invalid_empty_instance_cannot_pass_backup_or_room_load(self):
        from game_archive import ArchiveError, load_table
        with self.ws.conn() as c:
            data = json.loads(c.execute("SELECT data FROM wolf_rooms WHERE id=1").fetchone()[0])
        player = data["players"][0]
        player["instance"] = ""
        load_table(data)
        for bad in ([], {}, 0, False, None):
            with self.subTest(value=bad):
                player["instance"] = bad
                with self.assertRaises(ArchiveError):
                    load_table(data)
        with self.ws.conn() as c:
            c.execute("UPDATE wolf_rooms SET data=? WHERE id=1", (encode(data),))
        item = self.create()
        self.assertFalse(item["verified"])
        self.assertEqual(item["damaged_rooms"], [1])

    def test_mismatched_config_or_invalid_source_file_is_never_accepted(self):
        import backup
        for profiles in ("[", "{}", encode({"Alpha": self.roles["Alpha"]}),
                         encode({**self.roles, "Alpha": {"name": "无权限表"}}),
                         encode({**self.roles, "Beta": {"name": [], "task_tools": []}})):
            with self.subTest():
                self.profiles.write_text(profiles, "utf8")
                with self.assertRaises(backup.BackupError):
                    self.create()
        missing = self.root / "missing.db"
        with self.assertRaises(backup.BackupError):
            backup.create_local_backup(missing, self.profiles)
        self.assertFalse(missing.exists())
        self.assertEqual(backup.list_local_backups(self.db), [])

    def test_changed_backup_and_unsupported_manifest_are_detected_before_restore(self):
        import backup
        for target, raw in [("profiles.json", encode(self.roles).encode("utf8")), ("project.db", b"oops"),
                            ("manifest.json", b'{"version":999}'), ("manifest.json", None)]:
            with self.subTest(target=target):
                item = self.create()
                folder = self.backups / item["id"]
                if raw is None:
                    (folder / target).unlink()
                else:
                    (folder / target).write_bytes(raw)
                with self.assertRaises(backup.BackupError):
                    backup.trial_local_backup(self.db, item["id"])
                with self.assertRaises(backup.BackupError):
                    backup.restore_backup(folder, self.destination)
                self.assertFalse(self.destination.exists())

    def test_local_id_cannot_select_paths_and_restore_cannot_overwrite_files(self):
        import backup
        item = self.create()
        folder = self.backups / item["id"]
        for value in (None, 1, [], "", ".", "..", str(folder), "../" + item["id"], item["id"] + "/"):
            with self.subTest(value=value), self.assertRaises(backup.BackupError):
                backup.trial_local_backup(self.db, value)
        before = self.db.read_bytes(), self.profiles.read_bytes()
        self.destination.mkdir()
        for path in (self.root, self.db, self.profiles, self.destination, folder, folder / "nested"):
            with self.subTest(path=path), self.assertRaises(backup.BackupError):
                backup.restore_backup(folder, path)
        self.assertEqual((self.db.read_bytes(), self.profiles.read_bytes()), before)
        self.assertFalse((folder / "nested").exists())

    def test_note_epochs_and_future_tables_roundtrip_and_keep_member_boundaries(self):
        import backup
        with self.ws.conn() as c:
            c.execute("CREATE TABLE future_data(id INTEGER PRIMARY KEY, payload BLOB)")
            c.execute("INSERT INTO future_data VALUES(42,X'01FF')")
            c.execute("INSERT INTO notes(agent,key,body,rev) VALUES('Beta','旧键','原文',1)")
            generation = c.execute("SELECT generation FROM note_epochs WHERE agent='Beta'").fetchone()[0]
        item = self.create()
        backup.restore_backup(self.backups / item["id"], self.destination)
        with closing(sqlite3.connect(self.destination / "project.db")) as c:
            self.assertEqual(c.execute("SELECT * FROM future_data").fetchall(), [(42, b"\x01\xff")])
            self.assertEqual(c.execute("SELECT generation FROM note_epochs WHERE agent='Beta'").fetchone()[0],
                             generation)
            c.execute("UPDATE notes SET body='新文字' WHERE agent='Beta'")
            self.assertNotEqual(c.execute("SELECT generation FROM note_epochs WHERE agent='Beta'").fetchone()[0],
                                generation)
        with self.ws.conn() as c:
            c.execute("INSERT INTO note_epochs VALUES('无此角色',randomblob(16))")
        with self.assertRaises(backup.BackupError):
            self.create()

    def test_tools_never_follow_junctions_to_another_folder(self):
        import backup
        target = self.root / "other"
        target.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(self.backups))
        else:
            self.backups.symlink_to(target, target_is_directory=True)
        with self.assertRaises(backup.BackupError):
            self.create()
        with self.assertRaises(backup.BackupError):
            backup.list_local_backups(self.db)
        self.assertEqual(list(target.iterdir()), [])

    def test_a_reconstructed_table_must_retain_the_original_foreign_keys(self):
        import backup
        with self.ws.conn() as c:
            c.execute("DROP TABLE messages")
            c.execute("""CREATE TABLE messages(id INTEGER PRIMARY KEY, chat INTEGER NOT NULL,
                         role TEXT NOT NULL, body TEXT NOT NULL, ts TEXT)""")
        with self.assertRaisesRegex(backup.BackupError, "外键"):
            self.create()

    def test_same_chat_reply_cannot_be_reassigned_to_a_different_question(self):
        import backup
        from test_private_turns import Model, FINISH
        from unittest.mock import patch
        from time import monotonic, sleep
        with patch("server.model_for", return_value=Model(FINISH)):
            self.ws.send("Beta", 1, "第二个问题", "r-new")
            deadline = monotonic() + 5
            while self.ws.running and monotonic() < deadline:
                sleep(.005)
        self.assertFalse(self.ws.running)
        self.assertTrue(self.create()["verified"])
        with self.ws.conn() as c:
            c.execute("UPDATE messages SET reply_to=1 WHERE role='assistant'")
        with self.assertRaises(backup.BackupError):
            self.create()

    def test_receipt_cannot_reference_another_members_chat_or_answer(self):
        import backup
        with self.ws.conn() as c:
            c.execute("INSERT INTO conversations(id,agent,title) VALUES(2,'Alpha','另一会话')")
            c.execute("INSERT INTO messages(chat,role,body) VALUES(1,'assistant','当前回复')")
            c.execute("INSERT INTO messages(chat,role,body) VALUES(2,'assistant','另一个成员的回复')")
            # A completed turn always commits its checkpoint with the reply.
            c.execute("INSERT INTO states(agent,rev) VALUES('Beta',1)")
            c.execute("""INSERT INTO private_turns(message,agent,chat,request_id,status)
                         VALUES(1,'Beta',1,'id-one','completed')""")
            c.execute("""INSERT INTO private_operations(message,op_id,step,name,object_id,signature,result)
                         VALUES(1,1,1,'finish',1,'',?)""", (encode({"rev": 1, "message": 2}),))
        self.assertTrue(self.create()["verified"])
        with self.ws.conn() as c:
            c.execute("UPDATE private_operations SET result=?", (encode({"rev": 1, "message": 3}),))
        with self.assertRaises(backup.BackupError):
            self.create()
        with self.ws.conn() as c:
            c.execute("UPDATE private_operations SET result=?", (encode({"rev": 1, "message": 2}),))
            c.execute("UPDATE private_turns SET agent='Alpha'")
        with self.assertRaises(backup.BackupError):
            self.create()

    def test_missing_or_malformed_source_fails_without_an_incomplete_public_backup(self):
        import backup
        self.db.write_bytes(b"private source text")
        with self.assertRaises(backup.BackupError) as caught:
            self.create()
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(backup.list_local_backups(self.db), [])
        self.assertEqual(self.db.read_bytes(), b"private source text")
        result = self.cli("create", "--db", self.root.anchor)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)

    def test_pre_game_type_database_is_validated_without_a_migration_on_the_original(self):
        import backup
        with self.ws.conn() as c:
            c.execute("DELETE FROM wolf_rooms WHERE id=2")
            c.execute("ALTER TABLE wolf_rooms DROP COLUMN game_type")
            c.execute("DROP TABLE private_operations")
            c.execute("DROP TABLE private_turns")
            c.execute("DROP TABLE chat_list_versions")
            c.execute("DROP TABLE note_epochs")
        before = self.db.read_bytes()
        item = self.create()
        self.assertEqual(item["rooms"], 1)
        self.assertTrue(backup.trial_local_backup(self.db, item["id"])["verified"])
        self.assertEqual(before, self.db.read_bytes())

    def test_unversioned_file_pairs_require_explicit_legacy_mode(self):
        import backup
        pair = self.root / "旧副本"
        pair.mkdir()
        (pair / "project.db").write_bytes(self.db.read_bytes())
        (pair / "profiles.json").write_bytes(self.profiles.read_bytes())
        with self.assertRaises(backup.BackupError):
            backup.verify_backup(pair)
        self.assertTrue(backup.verify_backup(pair, legacy=True)["verified"])
        backup.restore_backup(pair, self.destination, legacy=True)
        self.assertEqual((self.destination / "project.db").read_bytes(), self.db.read_bytes())
        (pair / "project.db-wal").write_bytes(b"incomplete")
        with self.assertRaises(backup.BackupError):
            backup.verify_backup(pair, legacy=True)

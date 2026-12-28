"""Small deterministic cases for the per-speaker reset rule."""
import sqlite3
import unittest
from unittest.mock import patch

import backup
import bonds
import room_presence
import room_turns
import test_social_http
import test_social_recovery
from board import encode
from server import Workspace


class Frequency(unittest.TestCase):
    def play(self, sequence):
        p = room_presence.Presence(list("ABCD"))
        for speaker in sequence:
            p.advance(speaker, True)
        return p

    def test_coverage_and_six_are_independent_reset_conditions(self):
        for sequence, count in (("A", 1), ("ABC", 1), ("ABCD", 0),
                                ("ABCBCB", 1), ("ABCBCBC", 0),
                                ("ABCBCBA", 2), ("ABCBCBAD", 2),
                                ("ABCBCBADCB", 0), ("ABCBCBACBCBC", 2),
                                ("ABCBCBACBCBCB", 0)):
            with self.subTest(sequence=sequence):
                self.assertEqual(self.play(sequence).frequency("A"), count)

    def test_only_the_member_whose_condition_is_met_is_cleared(self):
        p = self.play("ABCDB")
        self.assertEqual([p.frequency(k) for k in p.active], [0, 2, 1, 1])
        for _ in range(20):
            p.advance("A", False)
        self.assertEqual([p.frequency(k) for k in p.active], [0, 2, 1, 1])
        p.advance("A", True)
        self.assertEqual([p.frequency(k) for k in p.active], [1, 2, 0, 1])

    def test_count_can_exceed_six_and_stops_admission_at_the_numeric_ceiling(self):
        p = self.play("AB" * 8)
        self.assertEqual(p.frequency("A"), 8)
        self.assertEqual(room_turns.willingness(5, 7), 1.5)
        self.assertEqual(room_turns.willingness(5, 8), 1)
        for invalid in (-1, True, 1.5, None):
            self.assertRaises(ValueError, room_turns.willingness, 5, invalid)

    def test_departure_releases_peers_and_return_does_not_revive_a_cleared_count(self):
        p = self.play("ABC")
        p.depart({"D"})
        self.assertEqual([p.frequency(k) for k in p.active], [0, 1, 1])
        p.invite("D", list("ABCD"))
        self.assertEqual([p.frequency(k) for k in p.active], [0, 1, 1, 0])
        p.depart({"C"})
        p.invite("C", list("ABCD"))
        for speaker in "DA":
            p.advance(speaker, True)
        self.assertEqual(p.frequency("B"), 1)
        p.advance("C", True)
        self.assertEqual(p.frequency("B"), 0)

    def test_leave_and_rejoin_never_reprice_closed_rounds(self):
        p = room_presence.Presence(list("ABC"), rounds=3)
        for who in "ABCA":
            p.advance(who, True)
        p.depart({"A"})
        self.assertEqual((p.completed, p.partial, p.limit(4, 9, "ABC")), (1, [], 8))
        p.advance("B", True)
        self.assertEqual((p.number(True), p.limit(5, 8, "ABC")), (2, 8))
        p.invite("A", list("ABC"))
        self.assertEqual((p.completed, p.partial, p.limit(5, 8, "ABC")), (1, ["B"], 9))
        for cap in (0, 7):
            p = room_presence.Presence(list("ABC"))
            p.advance("A", True)
            p.depart({"A"})
            self.assertEqual(p.limit(1, cap, "ABC"), cap)


class PresenceRecovery(unittest.TestCase):
    setUp = test_social_recovery.SocialRecovery.setUp
    create = test_social_recovery.SocialRecovery.create

    def legacy_free(self):
        # Match a pre-presence archive. The topic was continued before its
        # current run, and the first two lines belong to the old run.
        with self.ws.conn() as c:
            c.execute("ALTER TABLE discussions DROP COLUMN presence")
            c.execute("ALTER TABLE discussion_lines DROP COLUMN present")
            c.execute("ALTER TABLE discussion_lines DROP COLUMN rejoined")
            c.execute("""INSERT INTO discussions(id,title,status,speaker,budget,count,roster_kind)
                         VALUES(1,'早期自由聊天','paused','C',9,1,'group')""")
            c.execute("INSERT INTO discussion_rosters VALUES(1,?,'free')", (encode(self.team[:3]),))
            for who in ("Alpha", "Beta", "Alpha"):
                c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(1,?,'公开发言')", (who,))

    def test_upgrade_only_replays_current_run_and_preserves_legacy_witnesses(self):
        self.legacy_free()
        result = self.create()
        self.assertTrue(result["verified"])
        target = self.root / "old-free"
        backup.restore_backup(self.root / "backups" / result["id"], target)
        recovered = Workspace(target / "project.db", target / "profiles.json")
        with recovered.conn() as c:
            room = recovered.room.latest(c)
            self.assertEqual([room["presence"].frequency(k) for k in self.team[:3]], [1, 0, 0])
            self.assertEqual(room["budget"], 9)
            self.assertEqual(room["roster_kind"], "free")
        page = recovered.state("C", 1, "room")
        self.assertTrue(all(m["witnesses"] == self.team[:3] for m in page["items"]))
        self.assertTrue(recovered.backup({"action": "create", "agent": "C"})["verified"])
        with self.ws.conn() as c:
            c.execute("UPDATE discussions SET count=0")
        empty = Workspace(self.ws.db, self.ws.profiles)
        with empty.conn() as c:
            self.assertFalse(empty.room.latest(c)["presence"].recent)

    def test_failed_presence_backfill_is_atomic_and_retryable(self):
        self.legacy_free()
        with self.ws.conn() as c:
            c.execute("""CREATE TRIGGER ignore_presence BEFORE UPDATE ON discussion_lines
                         BEGIN SELECT RAISE(IGNORE); END""")
        self.assertRaises(ValueError, Workspace, self.ws.db, self.ws.profiles)
        with self.ws.conn() as c:
            self.assertNotIn("presence", [r[1] for r in c.execute("PRAGMA table_info(discussions)")])
            self.assertNotIn("present", [r[1] for r in c.execute("PRAGMA table_info(discussion_lines)")])
            self.assertEqual(c.execute("SELECT roster_kind FROM discussions").fetchone()[0], "group")
            c.execute("DROP TRIGGER ignore_presence")
        restarted = Workspace(self.ws.db, self.ws.profiles)
        self.assertEqual(restarted.state("C", 1, "room")["room"]["active_members"], self.team[:3])
        self.assertTrue(self.create()["verified"])

    def test_quarantine_broken_legacy_free_room_without_blocking_other_history(self):
        self.legacy_free()
        with self.ws.conn() as c:
            c.execute("""INSERT INTO discussions(id,title,status,speaker,budget,roster_kind)
                         VALUES(2,'名单损坏','paused','C',3,'group')""")
            c.execute("INSERT INTO discussion_rosters VALUES(2,'[','free')")
            c.execute("INSERT INTO discussion_lines(topic,author,body) VALUES(2,'我','保留原话')")
        restarted = Workspace(self.ws.db, self.ws.profiles)
        original = restarted.state("C", 1, "room")
        self.assertEqual(original["room"]["active_members"], self.team[:3])
        self.assertTrue(original["latest"]["invalid_roster"])
        self.assertEqual(restarted.state("C", 2, "room")["items"][0]["body"], "保留原话")
        self.assertRaises(ValueError, restarted.room.change, "resume", 2)
        self.assertRaises(backup.BackupError, self.create)
        restarted.room.change("stop", 2)
        with restarted.conn() as c:
            c.execute("UPDATE discussion_rosters SET members=? WHERE topic=2", (encode(self.team[:3]),))
            c.execute("UPDATE discussions SET presence='{' WHERE id=2")
        self.assertTrue(restarted.state("C", 1, "room")["latest"]["invalid_roster"])

    def test_new_free_room_can_never_be_downgraded_by_missing_columns(self):
        self.legacy_free()
        self.ws = Workspace(self.ws.db, self.ws.profiles)
        with self.ws.conn() as c:
            c.execute("ALTER TABLE discussion_lines DROP COLUMN present")
        self.assertRaises(backup.BackupError, self.create)
        self.assertRaises(ValueError, Workspace, self.ws.db, self.ws.profiles)
        with self.ws.conn() as c:
            c.execute("ALTER TABLE discussion_lines DROP COLUMN rejoined")
            c.execute("ALTER TABLE discussions DROP COLUMN presence")
        self.assertRaises(backup.BackupError, self.create)
        self.assertRaises(ValueError, Workspace, self.ws.db, self.ws.profiles)

    def departing(self):
        def scripted(board):
            def call(messages, tools):
                if tools[0]["name"] == "rate_interest":
                    return dict(name="rate_interest", arguments=dict(motivation=1 if board.me == "Alpha" else 5,
                                                                    leave=board.me == "Alpha"))
                return dict(name="speak", arguments=dict(text="小组交流", done=True))
            return call
        with patch("discussion.model_for", scripted):
            self.ws.room.change("send", text="原始话题", mode="free", members=self.team[:3], rounds=1)
            worker = self.ws.room.worker
            if worker:
                worker.join(6)
                self.assertFalse(worker.is_alive())
        self.assertEqual(self.ws.state("C", 1, "room")["room"]["active_members"], self.team[1:3])

    def test_restore_departed_audience_and_reject_tampered_snapshots(self):
        self.departing()
        record = self.ws.bonds(dict(agent="C", action="save", source="room", kind="event",
                               origin=dict(topic=1, line=2), body="两人共同经历"), writing=True)
        result = self.create()
        target = self.root / "restored-active"
        backup.restore_backup(self.root / "backups" / result["id"], target)
        recovered = Workspace(target / "project.db", target / "profiles.json")
        self.assertEqual(recovered.state("C", 1, "room")["room"]["active_members"], self.team[1:3])
        self.assertRaises(ValueError, recovered.bonds, dict(agent="Alpha", topic="1", line="2"))
        with recovered.conn() as c:
            self.assertEqual(bonds.get(c, record["id"])["witnesses"], self.team[1:3])
            self.assertFalse(bonds.context(c, "Alpha"))
        for bad in (None, "[", "[]", '["Beta","Beta"]', '["C","Beta"]', encode(self.team[:3])):
            with self.subTest(bad=bad):
                with self.ws.conn() as c:
                    c.execute("UPDATE discussion_lines SET present=? WHERE id=2", (bad,))
                self.assertRaises(backup.BackupError, self.create)
        with self.ws.conn() as c:
            c.execute("UPDATE discussion_lines SET present=? WHERE id=2", (encode(self.team[1:3]),))
            c.execute("UPDATE discussion_rosters SET mode='round'")
        self.assertRaises(ValueError, self.ws.bonds, dict(agent="Alpha", topic="1", line="2"))
        self.assertRaises(backup.BackupError, self.create)

    def test_an_at_sign_alone_cannot_expand_the_recorded_audience(self):
        self.departing()
        with self.ws.conn() as c:
            c.execute("""INSERT INTO discussion_lines(topic,author,body,present)
                         VALUES(1,'我','@C 私密补充',?)""", (encode(self.team[:3]),))
            c.execute("UPDATE discussions SET ready=0")
        self.assertRaises(backup.BackupError, self.create)
        self.assertRaises(ValueError, self.ws.bonds, dict(agent="Alpha", topic="1", line="4"))
        with self.ws.conn() as c:
            c.execute("UPDATE discussion_lines SET rejoined='Alpha' WHERE id=4")
        self.assertRaises(backup.BackupError, self.create)


class PresenceHTTP(unittest.TestCase):
    setUp = test_social_http.SocialHTTP.setUp
    request = test_social_http.SocialHTTP.request
    join = test_social_http.SocialHTTP.join

    def test_free_cannot_send_private_signals_or_invite_a_departed_member_on_the_models_behalf(self):
        start = dict(agent="C", action="send", text="向大家问好", members=self.group, mode="free", rounds=1)
        calls = []
        def model(board):
            def speak(messages, tools):
                tool = tools[0]["name"]
                calls.append((board.me, tool))
                if tool == "rate_interest":
                    if len(calls) <= 3:
                        return dict(name=tool, arguments=dict(motivation=5, leave=board.me == "C"))
                    return dict(name=tool, arguments=dict(motivation=2))
                return dict(name=tool, arguments=dict(text="@C 能否补充？", next_speaker="C", done=True))
            return speak
        with patch("discussion.model_for", model):
            self.request("room", start)
            self.join()
            state = self.request("state?view=room")
            self.assertEqual(state["room"]["active_members"], self.group[:2])
            self.assertEqual(state["room"]["count"], 2)
            self.assertEqual([r["witnesses"] for r in state["items"]], [self.group, self.group[:2], self.group[:2]])
            for field in ("motivation", "recent_count", "leave", "presence", "rejoined"):
                self.assertNotIn(field, encode(state))
            self.request("bonds?agent=C&topic=1&line=2", status=400)
            self.request("room", dict(agent="C", action="send", topic=1, text="普通留言里有 @C",
                                      active_members=self.group, leave=True, motivation=5))
            self.join()
            self.assertEqual(self.request("state?view=room")["room"]["active_members"], self.group[:2])
            self.assertEqual([k for k, _ in calls[5:]], self.group[:2])
            self.request("room", dict(agent="C", action="send", topic=1, text="@丙 回来吧"))
            self.join()
        after = self.request("state?view=room")
        self.assertEqual(after["room"]["active_members"], self.group)
        self.assertEqual(after["room"]["count"], 0)
        self.assertEqual(after["items"][-1]["witnesses"], self.group)
        self.assertEqual([who for who, tool in calls if tool == "speak"], self.group[:2])
        self.assertEqual([r["body"] for r in after["items"]][1:3], ["@C 能否补充？"]*2)
        self.request("bonds?agent=C&topic=1&line=4", status=400)

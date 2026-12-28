"""Offline integration of game transactions with public facts and optional private suggestions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
from threading import Barrier, RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from board import encode
from game_service import Games
import game_review
from test_game_catalog import table_db, team_of


TIP = "下次先核对每项的缺口，再决定如何分工。"
CONFIRM = dict(action="confirm_review", room=1, agent="Alpha", rev=1, request_id="review-fixture-0001")


class Host:
    """Observe transaction boundaries. Invitation policy belongs to the host."""
    def __init__(self, db):
        db.executescript("""
            CREATE TABLE test_host_receipts(request TEXT PRIMARY KEY, room INTEGER, data TEXT);
            CREATE TABLE endings(room INTEGER PRIMARY KEY);
        """)
        self.fail = ""
        self.calls = []

    def _trace(self, c, step):
        if not c.in_transaction:
            raise AssertionError("unlocked")
        self.calls.append(step)
        if self.fail == step:
            raise ValueError("fixture interrupted")

    def replay_game(self, c, data):
        self._trace(c, "replay")
        old = c.execute("SELECT * FROM test_host_receipts WHERE request=?", (data.get("request_id"),)).fetchone()
        if old:
            if json.loads(old["data"]) != data:
                raise ValueError("请求已变化")
            return {"room":old["room"]}

    def check_game(self, c, data, seats):
        self._trace(c, "check")
        self.seats = deepcopy(seats)

    def record_game(self, c, data, seats, room):
        if data.get("request_id"):
            c.execute("INSERT INTO test_host_receipts VALUES(?,?,?)", (data["request_id"], room, encode(data)))
        self._trace(c, "record")

    def on_ended(self, c, room):
        status = c.execute("SELECT status FROM wolf_rooms WHERE id=?", (room,)).fetchone()[0]
        if status != "ended":
            raise AssertionError("event prior to successful update")
        c.execute("INSERT INTO endings VALUES(?)", (room,))
        self._trace(c, "ended")


class GameReview(unittest.TestCase):
    def setUp(self):
        self.db = table_db(self)
        self.team = team_of("Alpha", "Beta", "Elsewhere")
        self.host = Host(self.db)
        self.ws = SimpleNamespace(lock=RLock(), conn=lambda:self.db, config=lambda:self.team, afterparty=self.host)
        self.g = Games(self.ws)
        start = patch.object(Games, "start")
        start.start()
        self.addCleanup(start.stop)
        self.deal = dict(action="new", game_type="beacon", seats=["Alpha", {"agent":"Beta"}])

    def count(self, name):
        return self.db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]

    def scoring(self, *, solo=False):
        finished = self.count("endings")
        self.g.change(dict(self.deal, seats=["Alpha", None]) if solo else self.deal)
        draft = deepcopy(self.g.table)
        while draft.status == "playing":
            op, seat = draft.queue[0]
            draft.act(seat, next(iter(draft.options())), "原局发言不应进入建议" if op=="talk" else "",
                      note="私人局内判断")
        self.g.commit(draft)
        self.assertEqual(self.g.table.status, "scoring")
        self.assertEqual(self.count("endings"), finished)

    def finish(self, *, solo=False):
        finished = self.count("endings")
        self.scoring(solo=solo)
        with patch("game_service.play", return_value=dict(choice="review", round=1, suggestion=TIP)) as play:
            self.g.loop()
        self.assertEqual(play.call_count, 1 if solo else 2)
        self.assertEqual(self.g.table.status, "ended", self.g.table.error)
        self.assertEqual(self.count("endings"), finished + 1)

    def test_invitation_and_new_room_commit_once_and_replay_before_lobby_checks(self):
        data = dict(self.deal, request_id="new-fixture-0001", invite={"id":6, "rev":1}, current=0, social=True)
        for step in ("check", "record"):
            self.host.fail = step
            with self.assertRaises(ValueError):
                self.g.change(data)
            self.assertEqual((self.g.id, self.g.table), (0, None))
            self.assertFalse(self.count("wolf_rooms"))
            self.assertFalse(self.count("test_host_receipts"))
        self.host.fail = ""
        self.host.calls.clear()
        self.assertEqual(self.g.change(data), {"room":1})
        self.assertEqual(self.host.calls, ["replay", "check", "record"])
        self.assertEqual([p["agent"] for p in self.host.seats], ["Alpha", "Beta"])
        self.assertTrue(self.g.table.social)
        self.assertTrue(Games(self.ws).table.social)
        self.assertEqual(self.g.change(data), {"room":1})
        self.assertEqual(self.host.calls[-1], "replay")
        with self.assertRaises(ValueError):
            self.g.change(dict(data, social=False))
        self.g.change(dict(action="finish", room=1))
        self.g.change(dict(self.deal, current=1))
        self.assertEqual(Games(self.ws).change(data), {"room":1})
        self.assertEqual(self.count("wolf_rooms"), 2)
        self.assertEqual(self.count("test_host_receipts"), 1)

    def test_ambiguous_or_legacy_commands_cannot_consume_an_invite(self):
        for extra in (dict(invite={"id":1,"rev":2}), dict(instances=[]), dict(lesson="伪造"),
                      dict(social=1), dict(current=False), dict(current=2),
                      dict(current=0, request_id="abcd", invite={"id":True,"rev":2})):
            with self.subTest(fields=extra), self.assertRaises(ValueError):
                self.g.change(dict(self.deal, **extra))
        del self.ws.afterparty
        with self.assertRaises(ValueError):
            self.g.change(dict(self.deal, current=0, request_id="fixture", invite={"id":1,"rev":1}))
        self.assertFalse(self.count("wolf_rooms"))
        self.assertFalse(self.count("test_host_receipts"))
        self.assertEqual(self.g.change(self.deal), {"room":1})

    def test_terminal_update_and_event_roll_back_together_without_get_side_effects(self):
        self.g.change(self.deal)
        before = self.g.saved
        self.host.fail = "ended"
        with self.assertRaises(ValueError):
            self.g.change(dict(action="finish", room=1))
        self.assertEqual(self.g.table.status, "playing")
        self.assertEqual(Games(self.ws).saved, before)
        self.assertFalse(self.count("endings"))
        self.host.fail = ""
        self.db.execute("""CREATE TRIGGER fail_update BEFORE UPDATE ON wolf_rooms
                           BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(ValueError):
            self.g.change(dict(action="finish", room=1))
        self.assertEqual(self.host.calls.count("ended"), 1)
        self.db.execute("DROP TRIGGER fail_update")
        self.g.change(dict(action="finish", room=1))
        for _ in range(3):
            self.assertEqual(Games(self.ws).state()["game"]["status"], "ended")
        self.assertEqual(self.host.calls.count("ended"), 2)
        self.assertEqual(self.count("endings"), 1)

    def test_review_tool_contains_only_verified_aggregate_and_no_original_messages(self):
        self.scoring()
        adapter = Mock()
        adapter.return_value = dict(name="play", arguments=dict(choice="review", round=1, suggestion=TIP))
        with patch("game_service.model_for", return_value=adapter):
            self.g.loop()
        self.assertEqual(adapter.call_count, 2)
        for request in adapter.call_args_list:
            messages, tools = request.args
            self.assertEqual(set(tools[0]["parameters"]["required"]), {"choice", "round", "suggestion"})
            body = json.loads(messages[1]["content"])
            self.assertEqual(set(body), {"game_type", "seat", "action", "settlements"})
            self.assertTrue(all(set(f)=={"round","body"} and "供能" in f["body"] for f in body["settlements"]))
            for hidden in ("原局发言不应进入建议", "私人局内判断", "specialty", "ledger", TIP):
                self.assertNotIn(hidden, encode(messages))
        self.assertEqual(self.g.table.status, "ended")
        self.assertNotIn(TIP, self.g.saved.decode("utf8"))
        self.assertNotIn(TIP, encode(self.g.table.view(god=True)))
        self.assertEqual(self.g.state()["reviews"], [
            dict(room=1, agent=a, round=1, body=TIP, rev=1) for a in ("Alpha", "Beta")])

    def test_single_member_can_receive_personal_review_but_no_shared_record(self):
        import public_rounds
        self.finish(solo=True)
        self.assertEqual(len(self.g.state()["reviews"]), 1)
        with self.assertRaises(ValueError):
            public_rounds.options(self.db, self.team, 1)

    def test_missing_facts_or_ambiguous_legacy_controller_skips_without_payment(self):
        self.scoring()
        for seats, ledger in ((["Alpha", "Alpha"], self.g.table.ledger), (["Alpha", "Beta"], [])):
            table = SimpleNamespace(players=[{"agent":a} for a in seats], status="scoring", ledger=ledger)
            with patch("public_rounds.review_options") as fetch:
                self.assertEqual(game_review.options(table, self.team, "Alpha"), [])
            fetch.assert_not_called()
        with patch("game_review.options", return_value=[]), patch("game_service.play") as play:
            self.g.loop()
        play.assert_not_called()
        self.assertEqual(self.g.table.status, "ended")
        self.assertFalse(self.count("game_usage"))
        self.assertFalse(self.count("game_review_candidates"))

    def test_skipped_reviews_keep_already_committed_suggestions_and_no_partial_visibility(self):
        self.scoring()
        with patch("game_service.play", side_effect=[
                dict(choice="review", round=1, suggestion=TIP), RuntimeError("offline")]):
            self.g.loop()
        self.assertTrue(self.g.table.paused)
        self.assertEqual(self.count("game_review_candidates"), 1)
        self.assertFalse(self.g.state()["reviews"])
        with self.assertRaises(ValueError):
            self.g.change(CONFIRM)
        game_review.validate(self.db, self.team)
        self.g.change(dict(action="skip_review", room=1))
        self.assertEqual([r["agent"] for r in self.g.state()["reviews"]], ["Alpha"])
        self.assertEqual(self.count("endings"), 1)
        game_review.validate(self.db, self.team)

    def test_discard_invalid_round_or_blank_suggestion(self):
        self.scoring()
        with patch("game_service.play", side_effect=[
                dict(choice="review", round=True, suggestion=TIP), dict(choice="review", round=1, suggestion=""),
                dict(choice="review", round=999, suggestion=TIP), dict(choice="review", round=2, suggestion="")]):
            self.g.loop()
        self.assertEqual(self.g.table.status, "ended")
        self.assertFalse(self.count("game_review_candidates"))
        self.assertEqual(self.g.state()["usage"]["total"]["failed"], 2)

    def test_last_review_and_terminal_event_cannot_outlive_a_failed_candidate_insert(self):
        self.scoring(solo=True)
        before = self.g.saved
        self.db.execute("""CREATE TRIGGER ignore_tip BEFORE INSERT ON game_review_candidates
                           BEGIN SELECT RAISE(IGNORE); END""")
        with patch("game_service.play", return_value=dict(choice="review", round=1, suggestion=TIP)) as play:
            self.g.loop()
        play.assert_called_once()
        self.assertEqual(Games(self.ws).saved, before)
        self.assertEqual(self.g.table.status, "scoring")
        self.assertTrue(self.g.table.paused)
        self.assertFalse(self.count("endings"))
        self.assertFalse(self.count("game_review_candidates"))
        self.assertEqual(self.count("game_usage"), 1)

    def test_host_only_confirmation_is_source_bound_replayable_and_cannot_restore_erased_text(self):
        self.finish()
        saved = dict(key="复盘 #1 · 1", rev=1)
        with patch("member_context.confirm_review", return_value=saved) as write:
            with self.assertRaises(ValueError):
                self.g.change(CONFIRM, peer="guest")
            for change in (dict(agent="Elsewhere"), dict(rev=2), dict(body="替代策略"),
                           dict(request_id=""), dict(round=1), dict(room=True), dict(rev=False)):
                with self.assertRaises(ValueError):
                    self.g.change(dict(CONFIRM, **change))
            self.team["Alpha"]["enabled"] = False
            self.assertEqual([r["agent"] for r in self.g.state()["reviews"]], ["Beta"])
            with self.assertRaises(ValueError):
                self.g.change(CONFIRM)
            self.team["Alpha"]["enabled"] = True
            write.assert_not_called()
            receipt = self.g.change(CONFIRM)
            self.assertEqual(receipt, dict(room=1, agent="Alpha", **saved))
            write.assert_called_once_with(self.db, self.team, agent="Alpha", source="game",
                                          origin=dict(room=1, round=1), body=TIP, rev=0)
            self.assertEqual(Games(self.ws).change(CONFIRM), receipt)
            self.assertEqual(write.call_count, 1)
            for change in (dict(agent="Beta"), dict(request_id="other"), dict(room=2), dict(rev=2)):
                with self.assertRaises(ValueError):
                    self.g.change(dict(CONFIRM, **change))
        self.assertEqual([r["agent"] for r in self.g.state()["reviews"]], ["Beta"])
        consumed = self.db.execute("SELECT body FROM game_review_candidates WHERE request_id IS NOT NULL")
        self.assertEqual(consumed.fetchone()[0], "")
        game_review.validate(self.db, self.team)

    def test_stale_public_evidence_or_replaced_suggestion_never_reaches_the_card(self):
        self.finish()
        with patch("member_context.confirm_review") as write:
            with patch("public_rounds.personal_options", return_value=[
                    dict(round=1, body="其他房间的结算", witnesses=["Alpha", "Beta"])]):
                with self.assertRaises(ValueError):
                    self.g.change(CONFIRM)
            with self.db:
                self.db.execute("UPDATE game_review_candidates SET body='另一种策略' WHERE agent='Alpha'")
            with self.assertRaises(ValueError):
                self.g.change(CONFIRM)
            with self.assertRaises(ValueError):
                game_review.validate(self.db, self.team)
            self.assertEqual([r["agent"] for r in self.g.state()["reviews"]], ["Beta"])
            write.assert_not_called()

    def test_malformed_pending_row_cannot_block_other_suggestions_or_be_confirmed(self):
        self.finish()
        for assignment, rev in (("rev=2", 2), ("body=x'0102'", 1), ("saved_key='premature'", 1),
                                ("saved_rev=2", 1)):
            with self.subTest(assignment=assignment):
                self.db.execute("UPDATE game_review_candidates SET "+assignment+" WHERE agent='Alpha'")
                self.assertEqual([r["agent"] for r in self.g.state()["reviews"]], ["Beta"])
                with self.assertRaises(ValueError):
                    self.g.change(dict(CONFIRM, rev=rev))
                self.assertFalse(self.count("notes"))
                with self.db:
                    self.db.execute("""UPDATE game_review_candidates
                        SET rev=1,body=?,saved_key=NULL,saved_rev=NULL WHERE agent='Alpha'""", (TIP,))

    def test_ignored_consumption_rolls_back_the_unified_card_write(self):
        self.finish()
        def save(c, profiles, **kw):
            c.execute("INSERT INTO notes(agent,key,body) VALUES(?, 'fixture', ?)", (kw["agent"],kw["body"]))
            return {"key":"fixture", "rev":1}
        self.db.execute("""CREATE TRIGGER do_not_ack BEFORE UPDATE ON game_review_candidates
                           BEGIN SELECT RAISE(IGNORE); END""")
        with patch("member_context.confirm_review", side_effect=save):
            with self.assertRaises(sqlite3.IntegrityError):
                self.g.change(CONFIRM)
            self.assertFalse(self.count("notes"))
            self.assertEqual(len(self.g.state()["reviews"]), 2)
            self.db.execute("DROP TRIGGER do_not_ack")
            self.g.change(CONFIRM)
            self.assertEqual(self.count("notes"), 1)

    def test_backup_validation_rejects_missing_constraints_and_altered_metadata(self):
        self.finish()
        game_review.initialize(self.db)
        game_review.validate(self.db, self.team)
        for assignment in ("evidence=x'0102'", "round=99", "rev=0", "saved_key='unconfirmed'",
                           "request_id='message'", "agent='Outside'", "body=''", "room=9"):
            with self.subTest(assignment=assignment):
                with self.assertRaises((ValueError, sqlite3.IntegrityError)), self.db:
                    self.db.execute("UPDATE game_review_candidates SET "+assignment+" WHERE agent='Alpha'")
                    game_review.validate(self.db, self.team)
        self.db.executescript("""CREATE TABLE saved AS SELECT * FROM game_review_candidates;
                               DROP TABLE game_review_candidates;
                               ALTER TABLE saved RENAME TO game_review_candidates;""")
        with self.assertRaises(ValueError):
            game_review.validate(self.db, self.team)

    def test_real_card_confirm_forget_and_replay_preserve_source_and_tombstone(self):
        self.finish(solo=True)
        self.assertFalse(self.count("notes"))
        receipt = self.g.change(CONFIRM)
        note = self.db.execute("""SELECT n.*,m.scope,m.writer FROM notes n
                JOIN card_meta m USING(agent,key)""").fetchone()
        self.assertEqual((note["agent"], note["key"], note["body"]), ("Alpha", receipt["key"], TIP))
        self.assertEqual((note["scope"], note["writer"], note["rev"]), ("self", "agent", 1))
        self.assertIn("#1", note["source"])
        self.assertEqual(self.count("card_events"), 1)
        with self.db:
            self.db.execute("UPDATE notes SET body=NULL,rev=rev+1 WHERE key=?", (note["key"],))
        self.assertEqual(Games(self.ws).change(CONFIRM), receipt)
        self.assertIsNone(self.db.execute("SELECT body FROM notes").fetchone()[0])
        self.assertEqual(self.count("card_events"), 1)
        game_review.validate(self.db, self.team)

    def test_terminal_room_revision_is_bound_even_when_the_visible_fact_is_identical(self):
        self.finish()
        # A newly substituted, otherwise valid archive can have identical public totals.
        forged = json.loads(self.g.saved)
        forged["rev"] += 1
        with self.db:
            self.db.execute("UPDATE wolf_rooms SET data=? WHERE id=1", (encode(forged),))
        restored = Games(self.ws)
        self.assertEqual(restored.table.status, "ended")
        self.assertFalse(restored.state()["reviews"])
        with self.assertRaises(ValueError):
            restored.change(CONFIRM)
        self.assertFalse(self.count("notes"))
        with self.assertRaises(ValueError):
            game_review.validate(self.db, self.team)

    def test_a_changed_confirmation_receipt_is_rejected_by_backup_validation(self):
        self.finish()
        self.g.change(CONFIRM)
        game_review.validate(self.db, self.team)
        for field in ("saved_key='unrelated'", "saved_rev=10", "request_id='different'",
                      "saved_key=x'0102'", "request_id=x'1234'", "saved_rev=x'1234'"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError), self.db:
                    self.db.execute("UPDATE game_review_candidates SET "+field+" WHERE agent='Alpha'")
                    game_review.validate(self.db, self.team)

    def damage_room(self, room=1):
        import wolf_memory
        with self.db:
            self.db.execute("UPDATE wolf_rooms SET data=x'ff' WHERE id=?", (room,))
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        _, damaged = wolf_memory.verify_rooms(self.db, tables, self.team)
        self.assertEqual(damaged, [room])
        return damaged

    def test_only_confirmed_damage_skips_the_unreadable_origin(self):
        self.finish()
        receipt = self.g.change(CONFIRM)
        damaged = self.damage_room()
        before = self.db.total_changes
        with self.assertRaises(ValueError):
            game_review.validate(self.db, self.team)
        with self.assertRaises(ValueError):
            game_review.validate(self.db, self.team, damaged=[2])
        with patch("game_review.read_room", side_effect=AssertionError("damaged room reloaded")):
            game_review.validate(self.db, self.team, damaged=damaged)
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(self.count("game_review_candidates"), 2)
        self.assertFalse(Games(self.ws).state()["reviews"])
        with self.assertRaises(ValueError):
            self.g.change(dict(CONFIRM, agent="Beta", request_id="another-review"))
        with self.db:
            self.db.execute("UPDATE notes SET body=NULL,source=NULL,rev=rev+1 WHERE key=?", (receipt["key"],))
        game_review.validate(self.db, self.team, damaged=damaged)
        self.assertIsNone(self.db.execute("SELECT body FROM notes").fetchone()[0])

    def test_forgotten_revision_cannot_replace_the_original_review_receipt(self):
        self.finish()
        receipt = self.g.change(CONFIRM)
        damaged = self.damage_room()
        with self.db:
            self.db.execute("UPDATE notes SET body=NULL,source=NULL,rev=rev+1 WHERE key=?", (receipt["key"],))
        self.assertEqual(receipt["rev"], 1)
        self.assertEqual(self.g.change(CONFIRM), receipt)
        game_review.validate(self.db, self.team, damaged=damaged)
        with self.db:
            self.db.execute("UPDATE game_review_candidates SET saved_rev=2 WHERE agent='Alpha'")
        with self.subTest("backup"), self.assertRaises(ValueError):
            game_review.validate(self.db, self.team, damaged=damaged)
        with self.subTest("replay"), self.assertRaises(ValueError):
            self.g.change(CONFIRM)
        self.assertIsNone(self.db.execute("SELECT body FROM notes").fetchone()[0])

    def test_confirmation_never_points_at_the_same_members_other_room(self):
        self.finish()
        first = self.g.change(CONFIRM)
        self.finish()
        second = self.g.change(dict(CONFIRM, room=2, request_id="another-game"))
        self.assertNotEqual(first["key"], second["key"])
        damaged = self.damage_room()
        game_review.validate(self.db, self.team, damaged=damaged)
        with self.db:
            self.db.execute("""UPDATE game_review_candidates SET saved_key=?
                               WHERE room=1 AND agent='Alpha'""", (second["key"],))
        with self.assertRaises(ValueError):
            game_review.validate(self.db, self.team, damaged=damaged)
        with self.assertRaises(ValueError):
            self.g.change(CONFIRM)
        self.assertEqual(self.count("notes"), 2)

    def test_damaged_origin_does_not_exempt_other_rooms_or_share_their_facts(self):
        self.finish()
        self.finish()
        self.g.change(dict(CONFIRM, room=2))
        damaged = self.damage_room()
        game_review.validate(self.db, self.team, damaged=damaged)
        for change in ("body='改写原来的候选内容' WHERE agent='Beta'",
                       "request_id='valid-but-unrelated' WHERE agent='Alpha'",
                       "agent='Elsewhere' WHERE agent='Beta'"):
            with self.subTest(change=change), self.assertRaises(ValueError), self.db:
                self.db.execute("UPDATE game_review_candidates SET "+change+" AND room=2")
                game_review.validate(self.db, self.team, damaged=damaged)
        with self.db:
            self.db.execute("UPDATE wolf_rooms SET data='{' WHERE id=2")
        game_review.validate(self.db, self.team, damaged={1,2})

    def test_damaged_auction_retains_the_sixth_round_for_a_later_disabled_member(self):
        def automatic(team, agent, payload, cancel):
            op = payload["action"]["op"]
            if op == "review":
                return dict(choice="review", round=6, suggestion=TIP)
            return dict(choice="领航:0" if op == "seal" else "stay")

        self.g.change(dict(action="new", seats=list(self.team), game_type="millions", no_repeat=False))
        with patch("game_service.play", side_effect=automatic):
            self.g.loop()
        self.assertEqual(self.g.table.status, "ended")
        self.g.change(CONFIRM)
        self.team["Alpha"]["enabled"] = False
        damaged = self.damage_room()
        game_review.validate(self.db, self.team, damaged=damaged)
        with self.assertRaises(ValueError), self.db:
            self.db.execute("UPDATE game_review_candidates SET round=7 WHERE agent='Beta'")
            game_review.validate(self.db, self.team, damaged=damaged)

    def test_damaged_scoring_room_cannot_inherit_facts_or_a_receipt_from_an_earlier_game(self):
        self.finish()
        self.scoring()
        with patch("game_service.play", side_effect=[
                dict(choice="review", round=1, suggestion=TIP), RuntimeError("offline")]):
            self.g.loop()
        self.assertEqual(self.g.table.status, "scoring")
        self.assertEqual(self.count("game_review_candidates"), 3)
        damaged = self.damage_room(2)
        game_review.validate(self.db, self.team, damaged=damaged)
        with self.assertRaises(ValueError), self.db:
            self.db.execute("UPDATE game_review_candidates SET request_id='premature' WHERE room=2")
            game_review.validate(self.db, self.team, damaged=damaged)

    def test_damaged_room_still_needs_a_valid_review_header_member_body_and_receipt(self):
        self.finish()
        self.g.change(CONFIRM)
        damaged = self.damage_room()
        for field in ("game_type='wolf'", "status='playing'", "status='scoring'", "size=9"):
            with self.subTest(field=field), self.assertRaises(ValueError), self.db:
                self.db.execute("UPDATE wolf_rooms SET "+field+" WHERE id=1")
                game_review.validate(self.db, self.team, damaged=damaged)
        for agent, change in (
                ("Alpha", "request_id='!'"), ("Alpha", "saved_key='wrong'"), ("Alpha", "saved_rev=4"),
                ("Alpha", "body='不能恢复的原文'"), ("Alpha", "agent='Elsewhere'"),
                ("Beta", "agent='unknown'"), ("Beta", "round=4"), ("Beta", "rev=0"),
                ("Beta", "body='3 号是狼人，不能信。'"), ("Beta", "body=x'ff'"),
                ("Beta", "evidence='bad'"), ("Beta", "saved_key='unused'")):
            with self.subTest(change=change), self.assertRaises(ValueError), self.db:
                self.db.execute("UPDATE game_review_candidates SET "+change+" WHERE agent=?", (agent,))
                game_review.validate(self.db, self.team, damaged=damaged)
        with self.assertRaises(ValueError):
            game_review.validate(self.db, {"Alpha": self.team["Alpha"]}, damaged=damaged)
        with self.assertRaises(ValueError), self.db:
            self.db.execute("UPDATE notes SET rev='changed'")
            game_review.validate(self.db, self.team, damaged=damaged)
        with self.assertRaises(ValueError), self.db:
            self.db.execute("""INSERT INTO game_review_candidates(room,agent,round,body,rev,evidence)
                SELECT room,'Elsewhere',round,body,rev,evidence FROM game_review_candidates WHERE agent='Beta'""")
            game_review.validate(self.db, self.team, damaged=damaged)
        with self.assertRaises(ValueError), self.db:
            # Let the restore validator see the orphan, then roll back before committing it.
            self.db.execute("PRAGMA defer_foreign_keys=ON")
            self.db.execute("DELETE FROM wolf_rooms WHERE id=1")
            game_review.validate(self.db, self.team, damaged=damaged)

    def race(self, command):
        """Two independent workspaces share only the SQLite file, not a Python lock."""
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"concurrent.db"
            @contextmanager
            def connect():
                with closing(sqlite3.connect(file, timeout=5)) as c, c:
                    c.row_factory = sqlite3.Row
                    yield c
            with connect() as c:
                self.db.backup(c)
            managers = [Games(SimpleNamespace(lock=RLock(), conn=connect, config=lambda:self.team,
                                              afterparty=self.host)) for _ in range(2)]
            arrival = Barrier(2)
            def call(manager):
                arrival.wait(5)
                return manager.change(dict(command))
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(call, managers))
            self.assertEqual(results[0], results[1])
            expected = {"wolf_rooms", "test_host_receipts"}
            if command["action"] == "confirm_review":
                expected = {"notes", "card_events", "wolf_rooms", "game_review_candidates"}
            with connect() as c:
                for table in ("notes", "card_events", "wolf_rooms", "test_host_receipts", "game_review_candidates"):
                    count = c.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
                    self.assertEqual(count, int(table in expected), table)
            return results[0]

    def test_two_independent_writers_can_replay_the_same_invitation(self):
        result = self.race(dict(self.deal, request_id="invitation-0001", current=0, invite=dict(id=4,rev=2)))
        self.assertEqual(result, {"room":1})
        self.assertEqual(self.host.calls.count("record"), 1)

    def test_two_independent_writers_can_replay_the_same_review_confirmation(self):
        self.finish(solo=True)
        result = self.race(CONFIRM)
        self.assertEqual((result["room"], result["agent"], result["rev"]), (1, "Alpha", 1))

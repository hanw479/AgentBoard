"""Public turn continuity across seats, saves and branches, without model calls."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from board import encode
import trpg
from trpg_store import Archive


def campaign(count):
    c = trpg.create(dict(mode="demo", story=trpg.STORIES[0]["id"], title="记忆测试",
                         rounds=3, gm="demo", seats=["demo"] * count), {})
    c["seed"] = 0
    for _ in range(count + 1):
        trpg.advance(c, {}, None)
    return c


@patch("trpg.secrets.randbelow", return_value=19)
class CampaignMemory(unittest.TestCase):
    def test_previous_action_and_outcome_appear_once_for_each_seat(self, _die):
        for count in range(1, 7):
            c = campaign(count)
            for turn in range(3 * count):
                seat = turn % count + 1
                with self.subTest(players=count, turn=turn):
                    _, data = trpg.request(c)
                    self.assertEqual((data["task"], data["seat"]), ("act", seat))
                    if turn < count:
                        self.assertEqual(data["history"], c["history"][-10:])
                    else:
                        # Skip the opening, then locate this seat's previous pair.
                        first = 1 + 2 * (turn - count)
                        previous = c["history"][first:first+2]
                        self.assertEqual([e["kind"] for e in previous], ["act", "outcome"])
                        for event in previous:
                            self.assertEqual(data["history"].count(event), 1)
                        self.assertEqual(len(data["history"]), min(len(c["history"]), max(10, 2 * count)))
                    self.assertEqual(data["goal"], c["goals"][seat-1])
                    self.assertNotIn(c["truth"], encode(data))
                    for i, goal in enumerate(c["goals"], 1):
                        if i != seat:
                            self.assertNotIn(goal, encode(data))
                trpg.advance(c, {}, None)
                self.assertEqual(trpg.request(c)[1]["history"], c["history"][-10:])
                trpg.advance(c, {}, None)
            self.assertEqual(trpg.request(c)[1]["history"], c["history"][-10:])

    def test_saved_branches_keep_distinct_commitments_and_complete_clues(self, _die):
        with TemporaryDirectory() as tmp:
            archive = Archive(Path(tmp) / "board.db")
            key = archive.create(campaign(6))
            with archive.open(key, write=True) as db:
                archive.bookmark(db, "开场")
                fork = archive.create(archive.rewind(db, 1))
            for k, mark in ((key, "纸鹤"), (fork, "风筝")):
                with archive.open(k, write=True) as db:
                    rev, _, c = archive.read(db)
                    for _ in range(12):
                        trpg.advance(c, {}, None)
                    c["history"][1]["text"] = "我许诺归还" + mark
                    c["history"][2]["text"] = "潮" * 64 + "线索" + mark
                    archive.commit(db, rev, c)
            for k, mark, other in ((key, "纸鹤", "风筝"), (fork, "风筝", "纸鹤")):
                with archive.open(k) as db:
                    _, _, saved = archive.read(db)
                before = encode(saved)
                _, data = trpg.request(saved)
                self.assertEqual(data["history"], saved["history"][-12:])
                self.assertEqual(data["earlier"], [saved["history"][0]["text"][:64]])
                self.assertIn("我许诺归还" + mark, encode(data))
                self.assertIn("线索" + mark, encode(data))
                self.assertNotIn(other, encode(data))
                data["history"][0]["text"] = "编辑"
                self.assertEqual(encode(saved), before)

"""World Info operator and portable-snapshot tests. No real profiles or archives."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from board import encode
import lore_shelf
import pf_campaign
import pf_world
import trpg_lore


def book(*entries, **options):
    return json.dumps(dict(entries=list(entries), **options), ensure_ascii=False).encode()


def sample():
    return book(
        dict(uid="出发点的原编号", key=["星渡", "Star Ferry"], aliases=["旧码头"], links=[1, 2, 3],
             content="星渡的蓝旗迎风展开。", comment="条目的外部标题", source="file:///PRIVATE-PATH",
             extra_inert="未知扩展中的秘密"),
        dict(uid=1, content="守桥人的秘密口令是水银。", visibility="gm", comment="不能公开的标题"),
        dict(uid=2, content="一席带着一册暗纹手记。", extensions={"actor": "p1"}),
        dict(uid=3, content="二席藏了三枚小小的漆印。", scope="character", actor="p2"),
        dict(uid=4, key=["星渡"], content="共用航行图", visibility="public"),
        dict(uid=5, content="禁用正文哨兵", disable=True),
        name="文件内的私有书名", **{"敏感的未知字段名": True})


def ref(item):
    return dict(id=item["id"], rev=item["rev"])


def publish(shelf, raw=None, *, shared=True, title="测试卷"):
    staged = shelf.upload(raw or sample())
    if shared:
        shelf.command(dict(action="book_preview", token=staged["token"], shared=True))
    return shelf.command(dict(action="book_import", token=staged["token"], title=title, shared=shared))


class ShelfTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "fixture.db.campaigns"
        self.shelf = lore_shelf.Shelf(self.root)
        self.other = lore_shelf.Shelf(self.root)

    def test_unpublished_drafts_are_ephemeral_private_and_never_write(self):
        self.assertEqual(self.shelf.command(dict(action="book_list"))["books"], [])
        staged = self.shelf.upload(sample())
        token = staged["token"]
        self.assertEqual(staged["summary"]["counts"], {"gm": 2, "character": 2, "public": 1})
        self.assertEqual(staged["summary"]["skipped"], {"disabled": 1})
        self.assertEqual(staged["summary"]["source_sha256"], hashlib.sha256(sample()).hexdigest())
        self.assertIn("水银", encode(staged))
        for label in ("PRIVATE-PATH", "原编号", "私有书名", "未知扩展中的秘密", "敏感的未知字段名", "禁用正文哨兵"):
            self.assertNotIn(label, encode(staged))
        with self.assertRaises(ValueError):
            self.other.command(dict(action="book_preview", token=token))
        with self.assertRaises(ValueError):
            self.shelf.command(dict(action="book_import", token=token, title="未确认公开", shared=True))
        self.shelf.command(dict(action="book_discard", token=token))
        with self.assertRaises(ValueError):
            self.shelf.command(dict(action="book_preview", token=token))
        with patch.object(lore_shelf.time, "monotonic", return_value=0):
            token = self.shelf.upload(sample())["token"]
        with patch.object(lore_shelf.time, "monotonic", return_value=901):
            with self.assertRaisesRegex(ValueError, "过期"):
                self.shelf.command(dict(action="book_preview", token=token))
        self.assertFalse(self.root.exists())

    def test_common_editor_defaults_deactivated_rows_and_ambiguous_inputs(self):
        row = dict(uid=0, name="展柜", comment="备用标签", content="一个带锁展柜", key=["", "藏馆", " "],
                   keysecondary=None, sticky=None, delay=None, cooldown=None, scanDepth=None,
                   character_filter={"names": [], "tags": [], "isExclude": False})
        rows = [row, {"content": "", "disable": True}, {"content": "  "},
                {"content": "整本不可用", "extensions": {"character_filter": {"names": ["someone"]}}},
                {"content": "A", "extensions": {"delay_until_recursion": 2}},
                {"content": "B", "key": ["/test/i"]}, {"content": "{{macro}}"},
                {"content": "C", "vectorized": True}, {"content": "D", "probability": 45}]
        for source in (dict(enumerate(rows)), rows):
            raw = b"\xef\xbb\xbf" + json.dumps({"entries": source}, indent=1).encode()
            preview = self.shelf.upload(raw)
            self.assertEqual(preview["summary"]["skipped"], dict(
                disabled=1, empty=1, unsupported_filter=3, regex=1, macro_or_script=1, probability=1))
            self.assertEqual(preview["rows"][0]["keywords"], ["藏馆"])
            self.assertEqual(preview["rows"][0]["title"], "展柜")
        for raw in (b"", b"0", b"[]", b"\xff", b'{"entries": [', b'{"entries":[],"entries":{}}',
                    b'{"entries":[{"uid":0,"content":"aa","content":"bb"}]}',
                    book(dict(uid=2, content="A"), dict(uid="2", content="B")),
                    book(dict(content="A", visibility="public"), visibility="gm"),
                    book(dict(content="A", scope="character")), book(dict(content="A", enabled=1))):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                self.shelf.upload(raw)
        for raw in (book(), book({"content": "", "disabled": True}), book({"content": "{{macro}}"})):
            with self.assertRaisesRegex(ValueError, "没有可导入"):
                publish(self.shelf, raw)
        self.assertFalse(self.root.exists())

    def test_search_pagination_and_saved_preview_cannot_surface_secrets(self):
        text = "条目分段" * 150
        raw = book(*[dict(uid=i, key=["River"], content=text + str(i)) for i in range(14)],
                   dict(uid="PRIVATE-ID", key=["OnlyGM"], visibility="gm", content="从未公开的词句"),
                   dict(content="内部场景哨兵", scene="train"), dict(content="仅席位私密", actor="p4"))
        item = publish(self.shelf, raw)["book"]
        listing = self.other.command(dict(action="book_list"))
        self.assertEqual(listing["books"], [item])
        self.assertNotIn("条目分段", encode(listing))
        request = dict(action="book_preview", **ref(item))
        first = self.other.command(request)
        self.assertEqual((first["count"], len(first["rows"])), (14, 12))
        self.assertTrue(first["rows"][0]["more"])
        second = self.shelf.command(dict(request, page=1, query="ＲｉＶｅＲ"))
        self.assertEqual(len(second["rows"]), 2)
        article = self.shelf.command(dict(request, page=1, detail=1))
        self.assertEqual(article["rows"][0]["text"], text + "13")
        for secret in ("OnlyGM", "从未公开", "内部场景", "仅席位私密", "PRIVATE-ID"):
            self.assertNotIn(secret, encode(first))
            self.assertEqual(self.shelf.command(dict(request, query=secret))["count"], 0)
        for arg in ({"gm": True}, {"reveal": True}, {"actor": "p4"}, {"shared": True}, {"page": True},
                    {"detail": -1}, {"query": "\ud800"}, {"query": "x"*101}, {"path": "f.json"}):
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                self.shelf.command(dict(request, **arg))

    def test_two_hosts_deduplicate_and_reject_stale_disabled_and_deleted_selections(self):
        first = publish(self.shelf)
        item = first["book"]
        self.assertFalse(first["duplicate"])
        new_raw = json.dumps(json.loads(sample()), indent=2).encode()
        second = publish(self.other, new_raw, title="另一个书名")
        self.assertEqual(second, dict(book=item, duplicate=True))
        differently_shared = publish(self.shelf, shared=False)["book"]
        for selection in ([], [ref(item), ref(item)], [ref(item), ref(differently_shared)], ["bad"],
                          [ref(item)] * 5, [{"id": "../", "rev": 1}], [dict(ref(item), rev=True)],
                          [dict(ref(item), text="x")], [dict(ref(item), entries=[])], True):
            with self.subTest(value=selection), self.assertRaises(ValueError):
                self.shelf.select(selection)
        def edit(old, **fields):
            return self.other.command(dict(action="book_edit", **ref(old), **fields))
        for fields in (dict(active=1), dict(remove=False), dict(title=""), dict(title="x"*65),
                       dict(title="改名", active=False), dict(shared=True)):
            with self.assertRaises(ValueError):
                edit(item, **fields)
        changed = edit(item, title="更名")["book"]
        self.assertEqual(changed["rev"], 2)
        self.assertRaises(ValueError, edit, item, remove=True)
        self.assertRaises(ValueError, self.shelf.select, [ref(item)])
        paused = edit(changed, active=False)["book"]
        self.assertRaises(ValueError, self.shelf.select, [ref(paused)])
        active = edit(paused, active=True)["book"]
        old = self.shelf.select([ref(active)])
        edit(active, remove=True)
        self.assertRaises(ValueError, self.other.select, [ref(active)])
        self.assertIn("星渡", old.files[0].decode())
        self.assertNotIn("星渡", encode(old))

    def test_imported_snapshots_survive_removal_with_checksums_and_independent_links(self):
        refs = [ref(publish(self.shelf, source)["book"]) for source in
                (book(dict(uid=1, key=["星渡"], content="第一航线", links=[2]), dict(uid=2, content="渡船")),
                 book(dict(uid=1, key=["另一"], content="第二航线"), dict(uid=2, content="飞船")))]
        binding = self.shelf.select(refs)
        state = {"lore": {"shelf": binding}}
        self.assertEqual(deepcopy(state), state)
        for key in refs:
            self.shelf.command(dict(action="book_edit", remove=True, **key))
        manifest = json.loads(encode(state))
        self.assertRaises(ValueError, lore_shelf.restore, manifest)
        with closing(sqlite3.connect(":memory:")) as db:
            lore_shelf.save(db, state)
            lore_shelf.restore(manifest, db=db)
            self.assertEqual(manifest, state)
            from lore_context import LoreContextBuilder
            builder = LoreContextBuilder(lore_shelf.entries(lore_shelf.files(manifest["lore"]), "classic", "train"))
            hits = builder.build(["星渡"])["hits"]
            self.assertEqual([x["text"] for x in hits], ["第一航线", "渡船"])
            db.execute("UPDATE worldbook_snapshots SET body=? WHERE position=0", (b"{}",))
            self.assertRaises(ValueError, lore_shelf.restore, json.loads(encode(state)), db=db)

    def test_concurrent_import_and_correctness_of_cached_previews(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(publish, [self.shelf, self.other]))
        self.assertEqual(sum(not result["duplicate"] for result in results), 1)
        self.assertEqual(results[0]["book"], results[1]["book"])
        selected = ref(results[0]["book"])
        preview = dict(action="book_preview", **selected)
        self.assertIn("蓝旗", encode(self.shelf.command(preview)))
        with closing(sqlite3.connect(self.other.path)) as db, db:
            db.execute("UPDATE shelf SET raw=?", (sample().replace("蓝旗".encode(), "红旗".encode()),))
        with self.assertRaisesRegex(ValueError, "变化"):
            self.shelf.command(preview)
        with self.assertRaisesRegex(ValueError, "变化"):
            self.shelf.select([selected])

    def test_size_limits_and_draft_eviction_do_not_create_an_archive(self):
        with patch.object(lore_shelf, "MAX_BYTES", 100):
            self.assertRaises(ValueError, self.shelf.upload, sample())
        first = self.shelf.upload(sample())
        for _ in range(3):
            self.shelf.upload(sample())
        with self.assertRaisesRegex(ValueError, "过期"):
            self.shelf.command(dict(action="book_preview", token=first["token"]))
        self.assertFalse(self.root.exists())

    def test_pf_uses_only_scoped_lore_never_rules_or_external_metadata(self):
        selected = ref(publish(self.shelf)["book"])
        binding = self.shelf.select([selected])
        base = pf_world.lock()
        data = dict(title="演武", mode="demo", gm="demo", seats=[None, "demo"],
                    builds=["scholar", "sentinel"], pin=base)
        c = pf_campaign.create(data, {}, shelf=binding)
        self.assertNotEqual(c["pin"]["worldbook_hash"], base["worldbook_hash"])
        self.assertEqual(c["pin"]["dataset_fingerprint"], base["dataset_fingerprint"])
        self.assertNotIn("shelf", pf_campaign.view(c)["pf"]["pin"])
        self.assertNotIn("guard_title", encode(pf_campaign.view(c)))
        search = pf_world.browse(c, "星渡")
        self.assertEqual(len(search["worldbook"]), 2)
        self.assertTrue(all(not r["rule_ids"] and not r["references"] for r in search["worldbook"]))
        for label in ("PRIVATE", "条目的外部标题", "口令", "暗纹", "漆印", "原编号", "未知扩展"):
            self.assertNotIn(label, encode(search))
        self.shelf.command(dict(action="book_edit", remove=True, **selected))
        with pf_world.using(c["pin"]):
            projection = dict(c, premise="星渡")
            for viewer, own in (("public", ""), ("narrator", ""), ("gm", "口令"), ("p1", "暗纹"),
                                ("p2", "漆印"), ("foe", "")):
                result = encode(pf_world.context(projection, viewer)["hits"])
                for label in ("口令", "暗纹", "漆印"):
                    self.assertEqual(label in result, label == own)
        pf_campaign.advance(c, {}, threading.Event())
        self.assertEqual(pf_campaign.validate(c), c)
        self.assertEqual(pf_world.lock(), base)
        self.assertRaises(ValueError, pf_world.verify, json.loads(encode(c["pin"])))
        self.assertRaises(ValueError, pf_campaign.create, dict(data, shelf=[]), {})

    def test_private_conflicts_and_oversized_constant_slices_refuse_creation(self):
        data = dict(title="演武", mode="demo", gm="demo", seats=[None], builds=["scholar"])
        with self.assertRaisesRegex(ValueError, "重合"):
            publish(self.shelf, book(dict(content="独有的私密情报", visibility="gm"),
                                     dict(content="这本含独有的私密情报", visibility="public")))
        self.assertFalse(self.root.exists())
        for raw in (book(dict(content="封存的候补名册", key=["物品"])),
                    book(*[dict(content=f"本席私密记录{i}", constant=True, actor="p1") for i in range(11)])):
            binding = self.shelf.select([ref(publish(self.shelf, raw)["book"])])
            with self.assertRaises(ValueError):
                pf_campaign.create(data, {}, shelf=binding)
        refs = [ref(publish(self.shelf, book(dict(content="另一份重要的记录", visibility=visibility)))["book"])
                for visibility in ("gm", "public")]
        with self.assertRaises(ValueError):
            pf_campaign.create(data, {}, shelf=self.shelf.select(refs))

    def test_failed_preview_does_not_publish_a_new_visibility_policy(self):
        staged = self.shelf.upload(book(dict(key=["笔记"], content="默认主持档案。")))
        ticket = staged["token"]
        with self.assertRaises(ValueError):
            self.shelf.command(dict(action="book_preview", token=ticket, shared=True, page=-1))
        request = dict(action="book_import", token=ticket, title="试读卷")
        self.assertRaises(ValueError, self.shelf.command, dict(request, shared=True))
        saved = self.shelf.command(dict(request, shared=False))["book"]
        self.assertEqual(saved["visible"], 0)

    def test_scope_restrictions_also_protect_cross_references_on_public_pages(self):
        for key in ("world", "scene", "campaign"):
            for field in ("keysecondary", "aliases", "content"):
                hidden = dict(content="不应提前公开的完整事实。", key=["夜市"], **{key: "abc"})
                public = dict(content="集市", key=["夜市"])
                public[field] = hidden["content"] if field == "content" else [hidden["content"]]
                with self.subTest(scope=key, field=field), self.assertRaisesRegex(ValueError, "重合"):
                    publish(self.shelf, book(hidden, public))
        saved = publish(self.shelf, book(hidden, dict(key=["夜市"], content="集市")))["book"]
        page = self.other.command(dict(action="book_preview", **ref(saved)))
        self.assertEqual([r["text"] for r in page["rows"]], ["集市"])

    def test_foreign_titles_are_never_sent_or_treated_as_forbidden_game_terms(self):
        raw = book(dict(key=["潮汐"], aliases=["海图"], comment="海图", visibility="gm",
                        content="深蓝色灯火是船长的私人信号。"),
                   name="秘密文件名哨兵", always="这是本地笔记中的常驻信息。")
        self.assertNotIn("秘密文件名哨兵", encode(self.shelf.upload(raw)))
        selected = self.shelf.select([ref(publish(self.shelf, raw, shared=False)["book"])])
        self.assertNotIn("秘密文件名哨兵", selected.files[0].decode())
        data = dict(title="打开海图", mode="demo", gm="demo", seats=["demo"], builds=["sentinel"])
        c = pf_campaign.create(data, {}, shelf=selected)
        with pf_world.using(c["pin"]):
            pf_campaign._check_text(c, "我正翻看海图")
            with self.assertRaises(ValueError):
                pf_campaign._check_text(c, "深蓝色灯火是船长的私人信号。")

    def test_first_write_is_invisible_until_commit_and_damage_is_not_an_empty_shelf(self):
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with self.shelf._open(write=True, create=True):
                self.assertEqual(self.other.command(dict(action="book_list"))["books"], [])
                raise RuntimeError("abort")
        self.assertEqual(self.other.command(dict(action="book_list"))["books"], [])
        with closing(sqlite3.connect(self.shelf.path)) as db, db:
            db.execute("CREATE TABLE different (v)")
        with self.assertRaises((sqlite3.Error, ValueError)):
            self.other.command(dict(action="book_list"))

    def test_damage_does_not_consume_fresh_upload_on_duplicate_detection(self):
        original = ref(publish(self.other, shared=False)["book"])
        with closing(sqlite3.connect(self.other.path)) as db, db:
            db.execute("UPDATE shelf SET raw=?", (b"not JSON",))
        token = self.shelf.upload(sample())["token"]
        again = dict(action="book_import", token=token, title="好副本", shared=False)
        with self.assertRaisesRegex(ValueError, "移除"):
            self.shelf.command(again)
        self.other.command(dict(action="book_edit", **original, remove=True))
        saved = self.shelf.command(again)
        self.assertNotEqual(saved["book"]["id"], original["id"])
        self.assertEqual(saved["book"]["source_sha256"], hashlib.sha256(sample()).hexdigest())

    def test_snapshot_budget_applies_before_expansion_and_across_selections(self):
        def linked(n):
            return book(*[dict(uid=i, content="通道", links=list(range(128))) for i in range(n)])
        raw = linked(400)
        with patch("lore_import._convert", side_effect=AssertionError("converted before bounding links")):
            with self.assertRaisesRegex(ValueError, "关联"):
                self.shelf.upload(raw)
        selected = [ref(publish(self.shelf, linked(n))["book"]) for n in (220, 221)]
        with patch("lore_shelf._snapshot", side_effect=AssertionError("expanded too soon")):
            with self.assertRaisesRegex(ValueError, "关联"):
                self.shelf.select(selected)
        with patch.object(lore_shelf, "MAX_BYTES", 99):
            with self.assertRaisesRegex(ValueError, "32 MiB"):
                self.shelf.select(selected[:1])

    def test_pf_delayed_mandatory_entries_and_sticky_never_strand_a_saved_roll(self):
        data = dict(title="演武", mode="demo", gm="demo", seats=["demo", "demo"], builds=["scholar", "sentinel"])
        def bind(rows):
            return self.shelf.select([ref(publish(self.shelf, book(*rows))["book"])])
        late = [dict(content=f"新一轮信息{i}", constant=True, delay=1) for i in range(11)]
        with self.assertRaisesRegex(ValueError, "常驻"):
            pf_campaign.create(data, {}, shelf=bind(late))
        base = pf_campaign.create(data, {})
        with pf_world.using(base["pin"]):
            count = max(sum(h["reason"] == "constant" for h in pf_world.context(base, v)["hits"])
                        for v in ("public", *base["roles"]))
        rows = late[:10-count] + [dict(key=["铜钟"], sticky=2, content=f"钟上缠了红绸{i}。", order=5000) for i in range(2)]
        c = pf_campaign.create(data, {}, shelf=bind(rows))
        pf_campaign.advance(c, {}, threading.Event())
        before = encode(c)
        with patch("pf_campaign.secrets.randbelow", side_effect=AssertionError("rolled before preflight")):
            with self.assertRaisesRegex(ValueError, "常驻"):
                pf_campaign.advance(c, {}, threading.Event())
        self.assertEqual(before, encode(c))


    def test_same_model_player_and_host_receive_distinct_upload_projections(self):
        import trpg
        from test_classic_lore import BASE, CARD, JUDGE, OPEN, TEAM, play
        rows = [dict(content="岩岸旁停着蓝船。", constant=True),
                dict(content="一号的私人刻度尺。", actor="p1", constant=True),
                dict(content="二号私藏的浅绿瓶。", actor="p2", constant=True),
                dict(content="主持掌握潮门秘钥。", scope="gm", constant=True),
                dict(content="◆◇◆○", actor="p1", constant=True)]
        binding = self.shelf.select([ref(publish(self.shelf, book(*rows))["book"])])
        c = trpg.create(dict(BASE, story="train", books=[], reference=False), TEAM, shelf=binding)
        first_card = play(c, dict(CARD, name="向导"))
        second_card = play(c, dict(CARD, name="船工"))
        host = play(c, OPEN)
        first = play(c, dict(text="检查系缆。"))
        judge = play(c, JUDGE)
        for hidden in rows[1:]:
            with self.assertRaises(ValueError):
                play(c, dict(text=hidden["content"]))
        second = play(c, dict(text="寻找脚印。"))
        for view, allowed in ((first_card, ()), (second_card, ()), (host, (3,)), (first, (1, 4)),
                              (judge, (3,)), (second, (2,)), (trpg.view(c, True), ())):
            visible = encode(view)
            self.assertIn(rows[0]["content"], visible)
            for i in range(1, 5):
                self.assertEqual(rows[i]["content"] in visible, i in allowed)
        self.assertNotIn("私人刻度尺", encode(c))
        with self.assertRaises(ValueError):
            publish(self.shelf, book(rows[-1], dict(content="这是◆◇◆○", visibility="public")))
        pf_data = dict(title="演武", mode="demo", gm="demo", seats=["demo", "demo"],
                       builds=["scholar", "sentinel"])
        pf = pf_campaign.create(pf_data, {}, shelf=binding)
        with pf_world.using(pf["pin"]):
            with self.assertRaises(ValueError):
                pf_campaign._check_text(pf, "这是◆◇◆○")
            for viewer, allowed in (("narrator", ()), ("p1", (1, 4)), ("p2", (2,)), ("foe", ())):
                payload = encode(pf_campaign._projection(pf, viewer, pf_world.DEFAULT_TOKENS)[1])
                for i in range(1, 5):
                    self.assertEqual(rows[i]["content"] in payload, i in allowed)

    def test_shelf_only_classic_checks_both_successors_before_sampling(self):
        import trpg
        from test_classic_lore import BASE, CARD, JUDGE, OPEN, TEAM, play
        row = dict(constant=True, scope="gm", delay=1, content="甲" * 42000)
        binding = self.shelf.select([ref(publish(self.shelf, book(row))["book"])])
        for longer in ("success", "failure", None):
            with self.subTest(longer=longer), patch.dict(TEAM["shared"], context_tokens=131072):
                c = trpg.create(dict(BASE, story="train", seats=["shared"], reference=False), TEAM, shelf=binding)
                self.assertFalse(c["lore"]["local"])
                play(c, CARD)
                play(c, dict(scene=OPEN["scene"], truth=OPEN["truth"], goal_1=OPEN["goal_1"]))
                play(c, dict(text="我去查票。"))
                reply = dict(JUDGE)
                before = deepcopy(c)
                with patch("trpg.secrets.randbelow", return_value=19) as die:
                    if longer:
                        reply[longer] = "湖" * 240
                        with self.assertRaises(pf_campaign.ContextBudgetError):
                            play(c, reply)
                        self.assertEqual(c, before)
                        die.assert_not_called()
                    else:
                        play(c, reply)
                        die.assert_called_once_with(20)

    def test_pf_shelf_checks_real_host_capacity_and_evidence_before_draw(self):
        from test_pf_campaign import AI, TEAM
        binding = self.shelf.select([ref(publish(self.shelf, book(
            dict(constant=True, delay=1, content="谷" * 1900)))["book"])])
        with patch.dict(TEAM["shared"], context_tokens=7500), self.assertRaises(pf_campaign.ContextBudgetError):
            pf_campaign.create(AI, TEAM, shelf=binding)
        for human in (True, False):
            data = dict(AI, seats=[None if human else "shared", "shared"])
            c = pf_campaign.create(data, TEAM, shelf=binding)
            with patch("trpg_model.invoke", return_value=dict(scene="主持举起旗子。")):
                pf_campaign.advance(c, TEAM, threading.Event())
            before = encode(c)
            team = {"shared": dict(TEAM["shared"], context_tokens=11600)}
            with pf_world.using(c["pin"]):
                # Opening plus the delayed fact fits. The action proof must also fit.
                later = dict(c, combat=dict(c["combat"], sequence=1))
                pf_campaign._projection(later, "narrator", 11600)
            with (patch("pf_campaign.secrets.randbelow", side_effect=AssertionError("used randomness")),
                  patch("trpg_model.invoke", return_value={"id": "barrage.2"}),
                  self.assertRaises(pf_campaign.ContextBudgetError)):
                if human:
                    pf_campaign.propose(c, "barrage.2", team=team)
                else:
                    pf_campaign.advance(c, team, threading.Event())
            self.assertEqual(encode(c), before)

    def test_full_pf_constant_set_does_not_consume_explicit_search_results(self):
        from test_pf_campaign import DEMO
        base = pf_campaign.create(DEMO, {})
        with pf_world.using(base["pin"]):
            used = max(sum(h["reason"] == "constant" for h in pf_world.context(base, v)["hits"])
                       for v in ("public", *base["roles"]))
        rows = [dict(content=f"覆雪的城门{i}", constant=True) for i in range(10 - used)]
        rows.extend(dict(key=["铜松林"], content=f"铜松林以北的第{i}处白沙。") for i in range(10))
        binding = self.shelf.select([ref(publish(self.shelf, book(*rows))["book"])])
        c = pf_campaign.create(DEMO, {}, shelf=binding)
        before = encode(c)
        matches = pf_world.browse(c, "铜松林")["worldbook"]
        self.assertEqual(len(matches), 10)
        self.assertTrue(all("白沙" in row["text"] for row in matches))
        self.assertEqual(encode(c), before)

    def test_one_broken_summary_is_removable_and_cannot_poison_the_shelf(self):
        good = publish(self.shelf, sample())["book"]
        raw = book(dict(content="旧船在港口停泊。"))
        bad = ref(publish(self.shelf, raw)["book"])
        with closing(sqlite3.connect(self.shelf.path)) as db, db:
            db.execute("UPDATE shelf SET summary=? WHERE id=?", ('{"title":"不可公开的字段"}', bad["id"]))
        shown = self.other.command(dict(action="book_list"))["books"]
        self.assertNotIn("不可公开", encode(shown))
        self.assertEqual(shown[1], good)
        self.assertEqual(ref(shown[0]), bad)
        self.assertTrue(shown[0]["damaged"])
        self.assertFalse(shown[0]["active"])
        with self.assertRaises(ValueError):
            self.other.select([bad])
        self.other.command(dict(action="book_edit", remove=True, **bad))
        self.assertFalse(publish(self.other, raw)["duplicate"])

    def test_shutdown_prevents_late_upload_and_stale_cache_writes(self):
        item = ref(publish(self.shelf)["book"])
        with self.shelf._open() as db:
            row = self.shelf._row(db, item)
        self.shelf.close()
        for operation in (lambda: self.shelf.upload(sample()), lambda: self.shelf._stored(row),
                          lambda: self.shelf.command(dict(action="book_edit", **item, remove=True))):
            with self.assertRaisesRegex(ValueError, "关闭"):
                operation()
        self.assertIsNone(self.shelf._recent)
        self.assertFalse(self.shelf._drafts)
        self.assertEqual(len(self.other.command(dict(action="book_list"))["books"]), 1)

    def test_switching_across_three_classic_books_reuses_the_compiled_index(self):
        import trpg
        from test_trpg_http import DEMO
        sessions = []
        for i in range(3):
            raw = book(dict(key=["落叶"], content=f"这里有第{i}枚风铃。"))
            binding = self.shelf.select([ref(publish(self.shelf, raw)["book"])])
            sessions.append(trpg.create(DEMO, {}, shelf=binding))
        with patch("lore_shelf.entries", side_effect=AssertionError("reparsed a warm book")):
            for c in sessions:
                self.assertTrue(trpg.view(c)["books"])

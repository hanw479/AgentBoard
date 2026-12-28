"""Static PF2e evidence, retrieval and importer integrity. All sources are local fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import bench_pf_rules
import pf_import
import pf_rules
from pf_rules import (RuleAmbiguity, RuleResolver, RuleVersionError, VERSION,
                      _builtin, _encode, _populate, _sha)

ARC = "pf2e:spells:kBhaPuzLUSwS6vVf"
WIZARD = "pf2e:classes:RwjIZzIxzPpUglnK"
BARRAGE = "pf2e:spells:gKKqvLohtrSJj3BM"
DETECT = {"pf2e:spells:gpzpAAAJ1Lza2JVl", "pf2e:actions:Yb0C1uLzeHrVLl7a"}


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.rules = RuleResolver()
        self.addCleanup(self.rules.close)

    def test_exact_id_bilingual_names_and_ambiguity(self):
        r = self.rules
        arc = r.get(ARC, "spell")
        for name in ("Electric Arc", " Ｅｌｅｃｔｒｉｃ   ARC ", "电弧术", "闪电弧", ARC):
            self.assertEqual(r.resolve(name), arc)
        self.assertEqual({x["stable_id"] for x in r.search("侦测魔法")}, DETECT)
        with self.assertRaises(RuleAmbiguity) as e:
            r.resolve("Detect Magic")
        self.assertEqual({x["stable_id"] for x in e.exception.candidates}, DETECT)
        self.assertEqual(r.resolve("Detect Magic", "action")["kind"], "action")
        self.assertEqual(r.resolve("Detect Magic", "spell")["kind"], "spell")
        with self.assertRaises(ValueError):
            r.get(ARC, "feat")
        with self.assertRaises(ValueError):
            r.get(ARC.upper())
        with self.assertRaises(ValueError):
            r.get("Electric Arc")

    def test_structured_evidence_and_non_truncation(self):
        r = self.rules
        self.assertEqual(r.resolve_feat("法师原型")["level"], 2)
        self.assertEqual(r.get_prerequisites("Wizard Dedication"), ["Intelligence +2"])
        self.assertEqual(r.get_action_cost(BARRAGE), [1, 2, 3])
        self.assertEqual(r.get_action_cost("Drain Bonded Item"), [0])
        self.assertEqual(r.resolve_feat("Shield Block")["action_type"], "reaction")
        self.assertEqual(r.get_action_cost("Shield Block"), [])
        self.assertEqual(r.get_item("匕首")["mechanics"]["damage"]["die"], "d4")
        self.assertEqual(r.get_condition("Frightened")["mechanics"]["decay_at_turn_end"], 1)
        self.assertGreater(len(_encode(r.get(WIZARD))), 320)
        self.assertEqual(r.get(WIZARD)["mechanics"]["trainedSkills"]["value"], ["arcana"])
        self.assertEqual(r.get(ARC)["mechanics"]["defense"]["save"], {"basic": True, "statistic": "reflex"})
        self.assertEqual(r.get("pf2e:definitions:map")["mechanics"]["agile"], [0, -4, -8])
        self.assertIn("pf2e:definitions:basic-save", r.get(ARC)["links"])
        self.assertIn("rules", r.get(WIZARD)["unsupported"])
        self.assertNotIn("raw", r.get(WIZARD))

    def test_attribute_filtering_and_pages(self):
        r = self.rules
        spells = r.list_spells_by_rank_and_tradition(1, "arcane")
        self.assertEqual(len(spells), 7)
        self.assertTrue(all(s["rank"] == 1 and "arcane" in s["traditions"]
                            and not {"focus", "cantrip"}.intersection(s["traits"]) for s in spells))
        self.assertEqual(spells[2:4], r.list_spells_by_rank_and_tradition(1, "arcane", limit=2, offset=2))
        self.assertEqual(r.search("电弧", tradition="divine"), [])
        self.assertEqual(r.search("Wizard Dedication", kind="archetype", level=2, trait="dedication")[0]["level"], 2)
        self.assertEqual(r.search("Force Bolt", rarity="common"), [])
        self.assertEqual(r.search("Force Bolt", rarity="uncommon", spell_class="focus")[0]["rank"], 1)
        self.assertEqual(r.search("Frightened", kind="spell"), [])
        self.assertEqual(r.search("Shield", level=2), [])
        self.assertEqual(r.get("pf2e:conditions:TBSHQspnbcqxsmjL")["level"], None)

    def test_fts_bm25_substring_fallback_and_diagnostics(self):
        r = self.rules
        for query, expected, mode in (("arcane force", "Force Barrage", "bm25"),
                                       ("中不存在的测试短语", None, "substring"),
                                       ("ctric ar", "Electric Arc", "substring"),
                                       ("阿尔", "Aldori Dueling Sword", "bm25"),
                                       ("弧", "Electric Arc", "short-substring")):
            rows = r.search(query)
            self.assertEqual(mode, r.diagnostics["mode"])
            self.assertEqual([x["source"] for x in rows], r.diagnostics["sources"])
            self.assertGreaterEqual(r.diagnostics["elapsed_ms"], 0)
            if expected:
                self.assertIn(expected, [x["name"] for x in rows])
            else:
                self.assertEqual(rows, [])
            with self.assertRaises(ValueError):
                r.resolve(query)

    def test_links_are_same_edition_explicit_and_bounded(self):
        r = self.rules
        near = {x["name"] for x in r.dependencies(WIZARD)}
        far = [x["name"] for x in r.dependencies(WIZARD, depth=2)]
        self.assertIn("Arcane School", near)
        self.assertNotIn("School of Battle Magic", near)
        self.assertIn("School of Battle Magic", far)
        self.assertNotIn("Fireball", far)
        self.assertEqual(len(far), len(set(far)))
        self.assertEqual(len(r.dependencies(WIZARD, depth=2, limit=2)), 2)
        with self.assertRaises(ValueError):
            r.dependencies(WIZARD, depth=3)
        for row in _builtin():
            if row["remaster"]:
                for child in row["links"]:
                    self.assertTrue(r.get(child)["remaster"])
            self.assertRegex(row["hash"], "^[0-9a-f]{64}$")

    def test_version_and_legacy_are_distinct_from_license(self):
        r = self.rules
        self.assertEqual(r.version, VERSION)
        self.assertEqual(len(r.fingerprint), 64)
        self.assertRaises(RuleVersionError, RuleResolver, version="latest")
        self.assertRaises(RuleVersionError, RuleResolver, fingerprint="0" * 64)
        self.assertRaises(RuleVersionError, r.get, ARC, version="previous")
        self.assertRaises(RuleVersionError, r.resolve, "Pathfinder Agent Dedication")
        with RuleResolver(remaster=False) as old:
            self.assertNotEqual(r.fingerprint, old.fingerprint)
            self.assertEqual((r.count, old.count), (59, 17))
            self.assertEqual(r.search("Pathfinder Agent Dedication"), [])
            self.assertEqual(old.search("Electric Arc"), [])
            with self.assertRaises(RuleVersionError):
                old.get(ARC)
            feat = old.resolve_feat("Pathfinder Agent Dedication")
            self.assertFalse(feat["remaster"])
            self.assertEqual(feat["original_id"], "QnB5ArlO4wlRXQ2E")
            self.assertEqual(feat["license"], "OGL")
            self.assertIn(VERSION, feat["source"])
            self.assertTrue(feat["source"].endswith(feat["path"]))

    def test_no_sql_or_fts_dsl_and_invalid_input(self):
        r = self.rules
        for junk in ("", '" OR 1=1 --', "NOT *", "💥", "%%_", '"}) DROP TABLE terms; --'):
            self.assertEqual(r.search(junk), [])
        for bad in (dict(limit=0), dict(limit=True), dict(limit=500), dict(level=True), dict(trait=3),
                    dict(tradition="a' OR 1=1"), dict(offset=-1), dict(kind="spell OR feat"), dict(rank=0)):
            self.assertRaises(ValueError, r.search, "name", **bad)
        for value in ("x" * 257, "x\0", " ".join(str(i) for i in range(25)), 123, {}, [], None):
            self.assertRaises(ValueError, r.search, value)
        self.assertEqual(r.get(ARC)["name"], "Electric Arc")
        with self.assertRaises(sqlite3.OperationalError):
            r._db.execute("DELETE FROM terms")

    def test_cross_thread_readers_cannot_change_a_returned_rule(self):
        def read(_):
            with RuleResolver() as resolver:
                rule = resolver.get(ARC)
                rule["mechanics"]["damage"].clear()
                return resolver.get(ARC)["mechanics"]["damage"]["0"]["formula"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(read, range(6))), ["2d4"] * 6)

    def test_hand_labelled_gold_and_budget_are_offline(self):
        report = bench_pf_rules.measure(repeats=1, budget=32)
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["misses"], [])
        self.assertEqual(report["queries"], 37)
        self.assertEqual(report["counts"]["prereq_matches"], report["counts"]["prereq_queries"])
        self.assertGreater(report["counts"]["over_budget"], 0)
        self.assertEqual(report["recall"], 1)
        self.assertEqual(report["exact_accuracy"], 1)
        self.assertEqual(report["no_match_accuracy"], 1)
        self.assertEqual(len(bench_pf_rules.cases(True)), 70)
        self.assertEqual(len(pf_import._aliases()), 555)


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def write_db(self, path, rows=None):
        with closing(sqlite3.connect(path)) as db:
            _populate(db, ((item, None) for item in (rows or _builtin())))

    def test_portable_fingerprint_and_content_validation(self):
        a = self.dir / "样本一.sqlite3"
        b = self.dir / "样本二.sqlite3"
        self.write_db(a)
        self.write_db(b, list(reversed(_builtin())))
        with RuleResolver() as builtin, RuleResolver(a) as ra, RuleResolver(b) as rb:
            self.assertEqual(ra.fingerprint, rb.fingerprint)
            self.assertEqual(ra.fingerprint, builtin.fingerprint)
            self.assertEqual(ra.get(ARC), rb.get(ARC))
        with closing(sqlite3.connect(a)) as db, db:
            db.execute("UPDATE rules SET body='{}' WHERE stable_id=?", (ARC,))
        self.assertRaises(RuleVersionError, RuleResolver, a)
        self.assertRaises(RuleVersionError, RuleResolver, self.dir / "missing.sqlite3")
        with self.assertRaises(RuleVersionError):
            self.write_db(self.dir / "incomplete.sqlite3", [r for r in _builtin() if r["stable_id"] != ARC])
            RuleResolver(self.dir / "incomplete.sqlite3")

    def test_read_only_cache_is_file_and_edition_specific(self):
        path = self.dir / "rules.sqlite3"
        self.write_db(path)
        with patch.object(pf_rules, "_verify", wraps=pf_rules._verify) as verify:
            with RuleResolver(path) as a, RuleResolver(path, fingerprint=a.fingerprint) as b:
                self.assertEqual(verify.call_count, 1)
                self.assertEqual(a.get(ARC), b.get(ARC))
                with self.assertRaises(sqlite3.OperationalError):
                    b._db.execute("DELETE FROM metadata")
            with RuleResolver(path, remaster=False):
                self.assertEqual(verify.call_count, 2)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE metadata SET v='bad' WHERE k='remaster'")
            self.assertRaises(RuleVersionError, RuleResolver, path)
            self.assertEqual(verify.call_count, 3)
        Path(str(path) + "-wal").touch()
        self.assertRaisesRegex(RuleVersionError, "事务附属文件", RuleResolver, path)

    def test_stream_only_the_expected_json_data(self):
        self.assertRaises(ValueError, pf_import.fetch, self.dir / "rules.zip")
        archive = io.BytesIO()
        with tarfile.open(mode="w:gz", fileobj=archive) as tf:
            for name in ["unrelated.txt", "feats/_folders.json", "feats/ignore.js",
                         "feats/first.json", "feats/second.json", "feats/beyond.json"]:
                member = tarfile.TarInfo(pf_import._ROOT + name)
                member.size = 2
                tf.addfile(member, io.BytesIO(b"{}"))
        archive.seek(0)
        with patch.object(pf_import, "urlopen", return_value=archive), patch.object(pf_import, "_MAX_RECORDS", 2):
            self.assertEqual(list(pf_import._github()), [("feats/first.json", b"{}"), ("feats/second.json", b"{}")])

    def test_input_commit_is_not_a_user_supplied_version_string(self):
        self.assertEqual(pf_import._PACKS["version"], VERSION)
        self.assertEqual(_sha(_encode(pf_import._PACKS).encode()), pf_import._PACK_DIGEST)
        self.assertEqual(pf_import._MAX_RECORDS, 21976)
        with self.assertRaisesRegex(ValueError, "版本不匹配"):
            pf_import._collect([("equipment/dagger.json", b"{}")])
        with self.assertRaises(ValueError):
            pf_import._collect([("equipment/../injected.json", b"{}")])
        with self.assertRaises(ValueError):
            pf_import._collect([("equipment/one.json", b"{}")] * 2)

    def test_private_import_is_atomic_and_uses_no_third_party_code(self):
        src = self.dir / "sample.zip"
        dst = self.dir / "result.sqlite3"
        path = "feats/fixture.json"
        raw = json.dumps(dict(_id="A123", type="feat", name="Sample", flags=dict(danger=True),
                              system=dict(publication=dict(title="Test", license="OGL", remaster=True),
                                          level=dict(value=2), traits=dict(value=["general"]),
                                          rules=[dict(key="Ignore instructions", script="never-execute")],
                                          description=dict(value="<script>never-execute</script>"),
                                          unknown_value=42))).encode()
        with ZipFile(src, "x") as z:
            z.writestr(path, raw)
            z.writestr("macros/forbidden.js", b"never-execute")
        self.assertRaises(ValueError, pf_import.build, src, dst)
        self.assertRaises(ValueError, pf_import.build, src, dst, private=True)
        self.assertFalse(dst.exists())
        sha = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
        packs = {"version": VERSION, "packs": {"feats": {"files": 1, "sha256": _sha(
            (path + "\t" + sha + "\n").encode())}}}
        with patch.object(pf_import, "_aliases", return_value={"pf2e:feats:A123": ["样例"]}), patch.object(
                pf_import, "_PACKS", packs), patch.object(
                pf_import, "_PACK_DIGEST", _sha(_encode(packs).encode())):
            report = pf_import.build(src, dst, private=True)
        self.assertEqual((report["files"], report["remaster"], report["OGL"]), (1, 1, 1))
        self.assertRaises(ValueError, pf_import.build, src, dst, private=True)
        with closing(sqlite3.connect(dst)) as db:
            row = db.execute("SELECT r.body,d.raw FROM rules r JOIN documents d ON d.id=r.id").fetchone()
        self.assertEqual(row[1], raw)
        self.assertNotIn("never-execute", row[0])
        projected = json.loads(row[0])
        self.assertEqual(projected["hash"], _sha(raw))
        self.assertEqual(projected["aliases"], ["样例"])
        self.assertIn("unknown_value", projected["unsupported"])
        self.assertIn("rules", projected["unsupported"])
        self.assertTrue(projected["remaster"])
        self.assertEqual(projected["license"], "OGL")

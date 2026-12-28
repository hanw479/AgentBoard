"""Private library ingestion tests use small original fixtures, no original user file or network."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lore_context import LoreContextBuilder
import pf_geo
import pf_library as library


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "lore.json"
        self.target = self.root / "index.sqlite3"
        self.write(dict(entries={"a": dict(keys=["烽火"], content="旗手挥动一面青色小旗。", extra=123),
                                 "b": dict(key=["火"], content="只给主持阅读的备用暗号。", visibility="gm"),
                                 "c": dict(key=["火"], content="{{run:never}}"),
                                 "d": dict(key=["火"], content="停用的资料。", disabled=True)}))

    def write(self, data):
        self.source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_default_scope_unknown_metadata_and_host_only_entries(self):
        before = self.source.read_bytes()
        manifest = library.build(self.target, book=self.source)
        self.assertEqual(manifest["access"], "private")
        self.assertEqual(manifest["count"], 2)
        report = manifest["book"]["report"]
        self.assertEqual(report["skipped"], {"disabled": 1, "macro_or_script": 1})
        self.assertEqual(report["unsupported"], ["extra"])
        rows, fingerprint = library.read(self.target)
        self.assertEqual(fingerprint, manifest["fingerprint"])
        self.assertEqual({r["visibility"] for r in rows}, {"gm"})
        self.assertNotIn("extra", rows[0])
        self.assertRaises(FileExistsError, library.build, self.target, book=self.source)
        with closing(sqlite3.connect(self.target)) as db:
            self.assertEqual(db.execute("SELECT original_book FROM manifest").fetchone()[0], before)
        self.assertEqual(before, self.source.read_bytes())
        shared = self.root / "shared.sqlite3"
        library.build(shared, book=self.source, public=True)
        public_rows, second = library.read(shared)
        self.assertNotEqual(fingerprint, second)
        builder = LoreContextBuilder(public_rows)
        self.assertEqual([r["id"] for r in builder.build(["烽火"], world="golarion")["hits"]], ["local:a"])
        self.assertEqual(len(builder.build(["烽火"], world="golarion", gm=True)["hits"]), 2)

    def test_reject_malformed_duplicate_unverified_and_foreign_bindings(self):
        for data in (
            dict(entries=[dict(content="x", world="other")]),
            dict(extensions=[], entries=[]),
            dict(extensions={"agentboard": {"world_id": "unknown"}}, entries=[]),
            dict(extensions={"agentboard": {"world_id": "golarion", "ruleset": "PF2e",
                "rules_source": {"commit": library.starter()["rules_source"]},
                "geography_source": {"commit": pf_geo.REVISION}}}, entries={}),
            dict(entries=[dict(content="x", visibility="character")]),
        ):
            self.write(data)
            self.assertRaises(ValueError, library.build, self.target, book=self.source)
            self.assertFalse(self.target.exists())
        for raw in (b'{"entries":[],"entries":[]}', b'{"entries":[NaN]}', b'[]'):
            self.assertRaises(ValueError, library.parse if raw != b'[]' else self._import_bytes, raw)

    def _import_bytes(self, raw):
        self.source.write_bytes(raw)
        library.import_worldbook(self.source)

    def test_tamper_in_any_row_or_original_is_detected_and_sidecars_rejected(self):
        for index, sql in enumerate(("UPDATE world SET id='changed' WHERE id='local:a'",
                                     "UPDATE world SET category='unknown'",
                                     "UPDATE world SET data=replace(data,'旗手','更改')",
                                     "UPDATE manifest SET original_book=x'01'",
                                     "UPDATE manifest SET body=replace(body,'private','public')")):
            target = self.root / f"fixture{index}.sqlite3"
            library.build(target, book=self.source)
            with closing(sqlite3.connect(target)) as db, db:
                db.execute(sql)
            self.assertRaises(ValueError, library.read, target)
        library.build(self.target, book=self.source)
        Path(str(self.target) + "-wal").touch()
        self.assertRaises(ValueError, library.read, self.target)

    def test_pinned_geo_projection_and_local_cache(self):
        feature = dict(type="Feature", properties=dict(labels="Absalom", link="javascript:never", text="<script>"),
                       geometry=dict(type="Point", coordinates=[185.7, 5.2]))
        raw = json.dumps(dict(type="FeatureCollection", features=[feature])).encode()
        data = self.root / "cities.geojson"
        data.write_bytes(raw)
        expected = hashlib.sha256(raw).hexdigest()
        with patch.dict(pf_geo.FILES, {"cities": (expected, 1)}, clear=True), \
                patch("pf_geo.urlopen", side_effect=AssertionError("no download")):
            metadata = library.build(self.target, geo=self.root, download=True)
            self.assertEqual(metadata["mapping"], pf_geo.REVISION)
            rows, _ = library.read(self.target)
            self.assertEqual(rows[0]["id"], "geo:cities:0")
            self.assertIn("阿布萨洛姆", rows[0]["aliases"])
            self.assertNotIn("script", json.dumps(rows))
            self.assertEqual(pf_geo.record(feature, "cities", 0)["url"], "")
            self.assertEqual(data.read_bytes(), raw)
            data.write_bytes(raw+b" ")
            self.assertRaises(ValueError, pf_geo.source, self.root, "cities", download=True)
            self.assertEqual(data.read_bytes(), raw+b" ")
        for invalid in ([True, 0], [361, 4], [1, 91], [float("nan"), 0], [3]):
            feature["geometry"]["coordinates"] = invalid
            self.assertRaises(ValueError, pf_geo.record, feature, "cities", 0)


if __name__ == "__main__":
    unittest.main()

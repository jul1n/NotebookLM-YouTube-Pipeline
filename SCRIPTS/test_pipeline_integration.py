"""Offline integration checks using disposable SQLite, real USearch and synthetic embeddings."""
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pipeline_core as core
from generate_thematic_packs import generate_family_packs

try:
    import numpy as np
    import usearch.index
    import rag_web_app as web
    import vector_rag as vr
    import summarize_corpus as summaries
except ModuleNotFoundError as exc:
    if exc.name not in {"usearch", "numpy"}:
        raise
    vr = None


class Corpus(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        folder = self.root / "DATABASE"
        folder.mkdir()
        self.db = folder / "test #1.db"
        self.local = self.root / "local"
        core.atomic_json(folder / "local-runtime.json", {"LocalRoot": str(self.local), "DatabasePath": str(self.db)})
        self.runtime = core.Runtime(self.root)
        with core.closing_database(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE channels(id INTEGER PRIMARY KEY, prefix TEXT, lang_config TEXT);
                CREATE TABLE videos(id INTEGER PRIMARY KEY, channel_id INTEGER, youtube_id TEXT UNIQUE,
                                    title TEXT, upload_date TEXT, transcript TEXT, word_count INTEGER, status TEXT);
                INSERT INTO channels VALUES(1,'Test','fr');
                INSERT INTO videos VALUES(1,1,'abcdefghijk','Base','20260301','bleu ciel',2,'SUCCESS');
                INSERT INTO videos VALUES(2,1,'lmnopqrstuv','Suite','20260302','rouge vif',2,'SUCCESS');
                CREATE VIRTUAL TABLE videos_fts USING fts5(title,transcript);
                INSERT INTO videos_fts(rowid,title,transcript) SELECT id,title,transcript FROM videos;
            """)

    def update(self, sql):
        with core.closing_database(core.connect(self.db)) as db:
            db.execute(sql)


class PackTests(Corpus):
    def test_shared_pack_default_and_boundary(self):
        self.assertEqual(core.DEFAULT_PACK_WORDS, 495_000)
        self.assertEqual([core.estimate_pack_count(n) for n in (0, 1, 495_000, 495_001)], [0, 1, 1, 2])
        with core.closing_database(core.connect(self.db)) as db:
            db.execute("UPDATE videos SET transcript=? WHERE id=1", ("mot " * 495_000,))
        core.packs(self.runtime)
        generate_family_packs(self.runtime, "packs_test", ["Test"])
        for name in ("packs", "packs_test"):
            folder = self.root / "assets" / name
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["word_limit"], 495_000)
            self.assertEqual(len(manifest["packs"]), 2)
            self.assertEqual(manifest["packs"][0]["words"], 495_000)
            self.assertEqual(sum((folder / item["file"]).read_text(encoding="utf-8").split().count("mot")
                                 for item in manifest["packs"]), 495_000)

    def test_default_dashboard_uses_same_estimate(self):
        import dashboard_export
        self.update("ALTER TABLE videos ADD COLUMN duration REAL")
        self.update("UPDATE videos SET transcript=replace(hex(zeroblob(60000)), '0','mot ')")
        dashboard_export.export_dashboard(self.runtime)
        health = json.loads((self.runtime.database_dir / "health_report.json").read_text(encoding="utf-8"))
        self.assertGreater(health[0]["Word_Count"], 200_000)
        self.assertEqual(health[0]["Est_Packs"], 1)

    def test_equal_length_correction_rebuilds_and_cache_handles_damage(self):
        folder = self.root / "assets/packs"
        def build():
            core.packs(self.runtime, 20, merge_short=False)
            return next(folder.glob("*.txt"))
        build()
        self.update("UPDATE videos SET transcript='vert ciel',title='Titre',upload_date='20250301' WHERE id=1")
        self.assertIn("vert ciel", build().read_text(encoding="utf-8"))
        self.update("UPDATE videos SET transcript='noir ciel' WHERE id=1")
        path = build()
        self.assertIn("noir ciel", path.read_text(encoding="utf-8"))
        with patch.object(core, "_write_channel", side_effect=AssertionError):
            build()
        path.write_text("corrompu")
        self.assertIn("noir ciel", build().read_text(encoding="utf-8"))

    def test_merged_header_never_orphaned_and_thematic_equivalent(self):
        self.update("DELETE FROM videos WHERE id=2")
        for limit in (9, 10, 12, 14, 30):
            core.packs(self.runtime, limit)
            generate_family_packs(self.runtime, "packs_test", ["Test"], limit)
            outputs = []
            for name in ("packs", "packs_test"):
                folder = self.root / "assets" / name
                manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(len(manifest["packs"]), 1)
                pack = manifest["packs"][0]
                data = (folder / pack["file"]).read_text(encoding="utf-8")
                self.assertIn("bleu ciel", data)
                self.assertEqual(pack["words"], len(data.split()))
                self.assertLessEqual(pack["words"], limit)
                outputs.append(data)
            self.assertEqual(*outputs)

    def test_invalid_export_preserves_last_good_generation(self):
        for family in ("../other", "packs", "packs_../outside", "packs_a/b"):
            with self.assertRaises(ValueError):
                generate_family_packs(self.runtime, family, ["Test"])
        generate_family_packs(self.runtime, "packs_test", ["Test"])
        self.update("UPDATE videos SET transcript=NULL")
        with self.assertRaises(ValueError):
            generate_family_packs(self.runtime, "packs_test", ["Test"])
        self.assertTrue(list((self.root / "assets/packs_test").glob("*.txt")))

    def test_playlist_refresh_is_bounded_and_parameterized(self):
        self.update("ALTER TABLE channels ADD COLUMN yt_url TEXT")
        self.update("UPDATE channels SET yt_url='https://www.youtube.com/@Test/videos'")
        data = {"entries": [None, {"id": "01234567890", "title": "l'été [SEP] & hiver"}]}
        with patch.object(core, "run_yt", return_value=json.dumps(data)) as yt, patch.object(core.time, "sleep"):
            core.discover(self.runtime, "Test", playlist_only=True)
            self.assertIn("50", yt.call_args.args[2])
            self.update("UPDATE channels SET yt_url='https://example.test/'")
            with self.assertRaises(ValueError):
                core.discover(self.runtime, "Test", playlist_only=True)
            yt.assert_called_once()
        with closing(core.connect(self.db, True)) as db:
            row = db.execute("SELECT title,status FROM videos WHERE youtube_id='01234567890'").fetchone()
            self.assertEqual(tuple(row), ("l'été [SEP] & hiver", "PENDING"))

    def test_bare_channel_uses_video_tab_for_catchup(self):
        self.update("ALTER TABLE channels ADD COLUMN yt_url TEXT")
        channel = "https://www.youtube.com/channel/UC" + "a" * 22
        with core.closing_database(core.connect(self.db)) as db:
            db.execute("UPDATE channels SET yt_url=?", (channel + "/",))
        with patch.object(core, "run_yt", return_value='{"entries":[]}') as yt, patch.object(core.time, "sleep"):
            core.discover(self.runtime, "Test", playlist_only=True)
            self.assertEqual(yt.call_args.args[2][-1], channel + "/videos")

    def test_members_not_retried(self):
        self.update("UPDATE videos SET transcript=NULL,status='PENDING'")
        with patch.object(core, "run_yt", side_effect=RuntimeError("members_only")) as mock, patch.object(core.time, "sleep"):
            core.sync(self.runtime, captions={})
            core.sync(self.runtime, captions={})
            self.assertEqual(mock.call_count, 2)
            core.sync(self.runtime, captions={}, force=True, limit=1)
            self.assertEqual(mock.call_count, 3)


class Embed:
    def embed(self, texts, **kwargs):
        for text in texts:
            yield np.array([1, 0, 0, 0] if "bleu" in text else [0, 1, 0, 0], dtype=np.float32)


@unittest.skipIf(vr is None, "Install numpy and usearch for RAG tests")
class VectorTests(Corpus):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(vr, "get_embedder", return_value=Embed()))
        self.folder = vr.vector_dir_for(self.local, vr.DEFAULT_MODEL)

    def index(self, **kw):
        return vr.index_corpus(root=self.root, verbose=False, **kw)

    def test_limit_progress_metadata_and_removal(self):
        for _ in range(2):
            self.assertEqual(self.index(limit=1)["videos_indexed"], 1)
        self.assertEqual(self.index()["videos_skipped"], 2)
        self.update("UPDATE videos SET title='Nouveau' WHERE id=2")
        self.assertEqual(self.index()["videos_indexed"], 1)
        self.update("UPDATE videos SET transcript=NULL WHERE id=1")
        self.assertEqual(self.index(channel="Test")["total_vectors"], 2)
        self.assertEqual(self.index()["total_vectors"], 2)
        self.assertEqual(self.index(prune=True)["total_vectors"], 1)

    def test_save_failure_rolls_back_even_after_50(self):
        self.update("""WITH RECURSIVE seq(i) AS (SELECT 3 UNION ALL SELECT i+1 FROM seq WHERE i<53)
                       INSERT INTO videos SELECT i,1,printf('%011d',i),'T','2020','texte',1,'SUCCESS' FROM seq""")
        with patch.object(vr, "publish_index", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.index()
        self.assertEqual(self.index()["videos_indexed"], 53)

    def test_recover_replace_failure_and_reject_concurrent_writer(self):
        with patch.object(vr.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.index()
        self.assertEqual(self.index()["total_vectors"], 2)
        self.assertFalse((self.folder / "hnsw.usearch.tmp").exists())
        with vr.index_writer(self.folder), self.assertRaises(RuntimeError):
            self.index()

    def test_cli_web_rank_same_fts_and_vector(self):
        self.index()
        hits = vr.hybrid_search("bleu", root=self.root, channel="Test", top_k=2)
        self.assertEqual(hits[0]["fts_rank"], 1)
        self.assertEqual(hits[0]["vec_rank"], 1)
        with patch.object(web.threading.Thread, "start"):
            svc = web.RagService(root=self.root)
        self.assertEqual(svc.search("bleu", channel="Test", top_k=2)["hits"], hits)
        svc.index = None

    def test_snapshot_includes_uncheckpointed_rows(self):
        self.index()
        dest = self.root / "snapshot"
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("UPDATE videos SET status='new'")
            writer.commit()
            vr.export_snapshot(self.root, vr.DEFAULT_MODEL, dest)
        with closing(vr.open_main_db_ro(dest / "PIPELINE_V15.db")) as copy:
            self.assertEqual(copy.execute("SELECT status FROM videos").fetchone()[0], "new")
        with closing(vr.open_main_db_ro(dest / "chunks.db")) as copy:
            self.assertEqual(copy.execute("SELECT COUNT(*) FROM chunks").fetchone()[0], 2)
        self.assertEqual(len(list(dest.iterdir())), 3)
        with self.assertRaises(FileExistsError):
            vr.export_snapshot(self.root, vr.DEFAULT_MODEL, dest)

    def test_open_web_index_does_not_block_replacement(self):
        self.index()
        with patch.object(web.threading.Thread, "start"):
            svc = web.RagService(root=self.root)
        self.update("UPDATE videos SET title='Modifié'")
        self.assertEqual(self.index()["videos_indexed"], 2)
        svc.reload_index()
        self.assertEqual(svc.search("bleu")["hits"][0]["title"], "Modifié")
        svc.index = None

    def test_reviewed_text_excluded_until_corrected(self):
        self.index()
        self.update("CREATE TABLE pipeline_quality_exclusions(youtube_id TEXT,transcript_sha256 TEXT)")
        with core.closing_database(core.connect(self.db)) as db:
            db.execute("INSERT INTO pipeline_quality_exclusions VALUES('abcdefghijk',?)", (vr.sha256_text("bleu ciel"),))
        self.assertNotIn("abcdefghijk", [r["youtube_id"] for r in vr.hybrid_search("bleu", root=self.root)])
        self.update("UPDATE videos SET transcript='bleu clair' WHERE id=1")
        self.assertEqual(self.index()["videos_indexed"], 1)
        self.assertEqual(vr.hybrid_search("bleu", root=self.root)[0]["youtube_id"], "abcdefghijk")

    def test_summary_limit_offline(self):
        result = dict(ok=True, text="texte", model="test", tier_id="test", in_tokens=3, out_tokens=1, cost_usd=0)
        with patch.object(summaries.router_mod.CascadeRouter, "complete", return_value=result) as api:
            for _ in range(2):
                info = summaries.summarize_videos(root=self.root, verbose=False, limit=1)
                self.assertEqual(info["summarized"], 1)
            self.assertEqual(api.call_count, 2)


@unittest.skipIf(vr is None, "Install numpy and usearch for RAG tests")
class WebTests(Corpus):
    def setUp(self):
        super().setUp()
        with patch.object(web.RagService, "_load_engine"), patch.object(web.threading.Thread, "start"):
            self.svc = web.RagService(root=self.root, auth_token="test-token")
        self.svc.config["api_key"] = "private-test"
        self.svc.router.config["tiers"][0]["api_key"] = "private-test"
        server = web.ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(self.svc))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        self.port = server.server_port

    def request(self, path, body=None, auth=True, **extra):
        headers = {"Content-Type": "application/json", **extra}
        if auth:
            headers["Authorization"] = "Bearer test-token"
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)) as conn:
            conn.request("GET" if body is None else "POST", path, body, headers)
            r = conn.getresponse()
            raw = r.read()
            self.assertNotIn(b"private-test", raw)
            return r.status

    def test_redact_and_preserve_keys(self):
        for path in ("/api/config", "/api/router"):
            self.assertEqual(self.request(path), 200)
            self.assertEqual(self.request(path, "{}"), 200)
        self.assertEqual(self.svc.config["api_key"], "private-test")
        self.assertEqual(self.request("/api/config", '{"base_url":"https://example.test"}'), 200)
        self.assertFalse(self.svc.config["api_key"])

    def test_reject_bad_requests_and_key_redirection(self):
        self.assertEqual(self.request("/api/config?token=test-token", auth=False), 401)
        self.assertEqual(self.request("/api/config", "{}", Origin="https://example.test"), 403)
        for body in ("[1]", "{", '{"top_k":"x"}', '{"base_url":"file:///x"}', " " * 65537):
            self.assertEqual(self.request("/api/config", body), 400)
        self.assertEqual(self.request("/api/router", '{"tiers":[{"id":"groq_free","env_key":"OTHER"}]}'), 400)
        with patch.object(web.router_mod, "open_llm") as send:
            self.assertFalse(self.svc.list_llm_models(base_url="https://example.test")["ok"])
            send.assert_not_called()

    def test_unreadable_budget_never_resets_to_zero(self):
        state = self.local / "usage.json"
        state.parent.mkdir(exist_ok=True)
        state.write_text("{", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            web.router_mod.CascadeRouter(state)

    def test_loopback_local(self):
        self.svc.auth_token = ""
        self.assertEqual(self.request("/api/config", auth=False), 200)
        self.assertEqual(self.request("/api/config", auth=False, Host="example.test"), 403)

#!/usr/bin/env python3
"""Offline unit tests for V5 features:
- Portable DB bootstrap (ensure_db_schema)
- YouTube 2026 UI cleaning (clean_yt2026_ui)
- Async WAL ingest + permanent /skip + dynamic /api/queue + clip filtering
- Channel registration & custom NotebookLM topic pack export
- HTTP endpoints (/api/queue, /api/ingest, /api/skip, /tampermonkey/notebooklm-universal.user.js, CORS)
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ingest_engine as ing
import rag_web_app as webapp
import vector_rag as vrag


class TestV5IngestEngine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "DATABASE").mkdir(parents=True, exist_ok=True)
        (self.root / "SCRIPTS").mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "data" / "PIPELINE_V15.db"
        self.local_root = self.root / "data"
        self.engine = ing.IngestEngine(
            root=self.root,
            db_path=self.db_path,
            local_root=self.local_root,
            start_writer=True,
        )

    def tearDown(self) -> None:
        self.engine.stop()
        self._tmp.cleanup()

    def test_clean_yt2026_ui_strips_chrome_and_spoken_timestamps(self) -> None:
        raw = (
            "Transcription\n"
            "Rechercher dans la transcription\n"
            "Synchroniser avec la vidéo\n"
            "1 heure, 2 minutes et 15 secondes\n"
            "Voici le vrai contenu de la vidéo.\n"
            "53 minutes et 54 secondes\n"
            "Deuxième phrase utile ici.\n"
            "Sync to video\n"
        )
        cleaned = ing.clean_yt2026_ui(raw)
        self.assertEqual(cleaned, "Voici le vrai contenu de la vidéo.\nDeuxième phrase utile ici.")

    def test_add_channel_dynamic_queue_ingest_and_permanent_skip(self) -> None:
        # 1. Register two channels (one with 30m clip filter)
        r1 = self.engine.add_channel(
            prefix="TestPodcast",
            yt_url="https://www.youtube.com/@testpodcast",
            family="packs_sciences_sante",
            min_duration_min=30,
            auto_discover=False,
        )
        self.assertTrue(r1["ok"])

        # Seed discovery JSON with 1 short clip (10m) and 2 full episodes (45m, 60m)
        disc = {
            "TestPodcast": {
                "channel_id": "UCtest",
                "url": "https://www.youtube.com/@testpodcast/videos",
                "total": 3,
                "new": [
                    {"id": "clipShort01", "title": "Short Clip", "duration": 600},
                    {"id": "fullEp00001", "title": "Full Episode One", "duration": 2700},
                    {"id": "fullEp00002", "title": "Full Episode Two", "duration": 3600},
                ],
            }
        }
        (self.root / "DATABASE" / "new_channels_discovery.json").write_text(
            json.dumps(disc), encoding="utf-8"
        )

        # 2. Dynamic queue must filter out the 10m clip and return the 2 full episodes
        q = self.engine.build_queue()
        ids = [it["id"] for it in q["queue"]]
        self.assertEqual(ids, ["fullEp00001", "fullEp00002"])

        # 3. Async ingest episode 1 and permanently skip episode 2
        res_in = self.engine.enqueue_ingest(
            {
                "youtube_id": "fullEp00001",
                "channel": "TestPodcast",
                "title": "Full Episode One",
                "text": " ".join(["mot"] * 40),
            }
        )
        self.assertTrue(res_in["ok"])
        res_sk = self.engine.enqueue_skip(
            {
                "youtube_id": "fullEp00002",
                "channel": "TestPodcast",
                "title": "Full Episode Two",
                "reason": "no_transcript_button",
            }
        )
        self.assertTrue(res_sk["ok"])
        self.engine.wait_drained(timeout=5.0)

        # Verify SQLite state & flat file & permanently_skipped.json
        con = sqlite3.connect(str(self.db_path))
        rows = dict(con.execute("SELECT youtube_id, status FROM videos").fetchall())
        con.close()
        self.assertEqual(rows.get("fullEp00001"), "SUCCESS (tm-ui-full)")
        self.assertEqual(rows.get("fullEp00002"), "ERR_NO_SUBS")
        self.assertTrue((self.root / "assets" / "transcripts" / "fullEp00001.txt").is_file())
        self.assertTrue((self.root / "DATABASE" / "permanently_skipped.json").is_file())

        # 4. Dynamic queue is now empty!
        q_after = self.engine.build_queue()
        self.assertEqual(q_after["total_remaining"], 0)
        self.assertEqual(q_after["db_total"], 1)

        # 5. Custom Topic NotebookLM pack builds cleanly from the ingested episode
        fname, content, stats = self.engine.build_topic_pack(
            query="sommeil et longévité",
            hits=[{"youtube_id": "fullEp00001"}],
        )
        self.assertTrue(fname.endswith(".txt"))
        self.assertEqual(stats["videos"], 1)
        self.assertEqual(stats["words"], 40)
        self.assertIn("Full Episode One", content)
        self.assertIn("https://www.youtube.com/watch?v=fullEp00001", content)

    def test_portable_resolve_paths_fallback(self) -> None:
        with self.assertRaises(FileNotFoundError):
            vrag.resolve_paths(self.root, portable_fallback=False)
        dbp, lroot = vrag.resolve_paths(self.root, portable_fallback=True)
        self.assertEqual(lroot, self.root / "data")
        self.assertEqual(dbp, self.root / "data" / "PIPELINE_V15.db")


class TestV5HttpRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "DATABASE").mkdir(parents=True, exist_ok=True)
        # Mock _load_engine so tests stay 100% offline and instant (no model download)
        with mock.patch.object(webapp.RagService, "_load_engine", lambda s: None):
            self.service = webapp.RagService(root=self.root)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.make_handler(self.service))
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.service.ingest.stop()
        self._tmp.cleanup()

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def test_health_queue_ingest_skip_and_userscript_route(self) -> None:
        # 1. /health
        with urllib.request.urlopen(self._url("/health"), timeout=5) as r:
            h = json.loads(r.read().decode("utf-8"))
        self.assertTrue(h["ok"])
        self.assertIn("db_total", h)

        # 2. /tampermonkey/notebooklm-universal.user.js
        with urllib.request.urlopen(self._url("/tampermonkey/notebooklm-universal.user.js"), timeout=5) as r:
            js = r.read().decode("utf-8")
            self.assertIn("application/javascript", r.headers.get("Content-Type", ""))
        self.assertIn("@version      5.0", js)
        self.assertIn("/api/queue", js)

        # 3. /api/queue with YouTube Origin CORS header allowed on localhost
        req = urllib.request.Request(
            self._url("/api/queue"),
            headers={"Origin": "https://www.youtube.com"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "https://www.youtube.com")
            q = json.loads(r.read().decode("utf-8"))
        self.assertTrue(q["ok"])
        self.assertEqual(q["total_remaining"], 0)

        # 4. POST /api/ingest from YouTube origin
        payload = json.dumps({
            "youtube_id": "abc12345678",
            "channel": "DemoChan",
            "title": "Demo Title",
            "text": " ".join(["transcript"] * 25),
        }).encode("utf-8")
        req_in = urllib.request.Request(
            self._url("/api/ingest"),
            data=payload,
            headers={"Content-Type": "application/json", "Origin": "https://www.youtube.com"},
            method="POST",
        )
        with urllib.request.urlopen(req_in, timeout=5) as r:
            res = json.loads(r.read().decode("utf-8"))
        self.assertTrue(res["ok"])
        self.service.ingest.wait_drained(timeout=5.0)

        # 5. /api/channels/manage reflects the ingested channel
        with urllib.request.urlopen(self._url("/api/channels/manage"), timeout=5) as r:
            cm = json.loads(r.read().decode("utf-8"))
        self.assertTrue(cm["ok"])
        self.assertTrue(any(c["prefix"] == "DemoChan" and c["transcribed"] == 1 for c in cm["channels"]))


if __name__ == "__main__":
    unittest.main()

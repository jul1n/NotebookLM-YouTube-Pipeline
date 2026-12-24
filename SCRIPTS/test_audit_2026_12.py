#!/usr/bin/env python3
"""Essais hors ligne : capture sous Docker, recherche par mots-clés, origine des envois."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ingest_engine as ing
import local_ingest_server as old_server
import rag_web_app as webapp

VIDEO = {"youtube_id": "abcdefghijk", "channel": "Essai", "title": "Titre", "text": "barrage " * 30}


class DockerCapture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db = self.root / "data" / "PIPELINE_V15.db"

    def service(self, **kw) -> webapp.RagService:
        env = {"RAG_DB_PATH": str(self.db), "RAG_LOCAL_ROOT": str(self.root / "data")}
        with mock.patch.dict(os.environ, env):
            service = webapp.RagService(root=self.root, db_path=self.db, **kw)
        self.addCleanup(service.ingest.stop)
        return service

    def search(self, word: str) -> int:
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT count(*) FROM videos_fts WHERE videos_fts MATCH ?", (word,)).fetchone()[0]

    def test_capture_is_written_and_searchable(self) -> None:
        service = self.service()
        self.assertTrue(service.ingest.enqueue_ingest(VIDEO)["ok"])
        service.ingest._write_queue.join()
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM videos WHERE word_count = 30").fetchone()[0], 1)
        self.assertEqual(self.search("barrage"), 1)
        # Une transcription plus longue remplace l'ancienne, dans la recherche aussi.
        service.ingest.enqueue_ingest({**VIDEO, "text": "turbine " * 40})
        service.ingest._write_queue.join()
        self.assertEqual((self.search("barrage"), self.search("turbine")), (0, 1))

    def test_external_index_refuses_capture(self) -> None:
        ing.ensure_db_schema(self.db)
        with mock.patch.dict(os.environ, {"RAG_STATE_DIR": str(self.root / "etat")}):
            service = self.service(vector_dir=self.root / "vecteurs")
        self.assertFalse(service.ingest.enqueue_ingest(VIDEO)["ok"])
        self.assertFalse(service.ingest.enqueue_skip(VIDEO)["ok"])

    def test_search_table_is_added_to_an_older_database(self) -> None:
        ing.ensure_db_schema(self.db)
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(
                "DROP TRIGGER videos_ai; DROP TRIGGER videos_ad; DROP TRIGGER videos_au; DROP TABLE videos_fts;"
                "INSERT INTO channels(prefix) VALUES ('Essai');"
                "INSERT INTO videos(channel_id, youtube_id, title, transcript) VALUES (1, 'abcdefghijk', 't', 'ancien barrage');"
            )
        self.service()
        self.assertEqual(self.search("barrage"), 1)


class OldServerOrigin(unittest.TestCase):
    def test_only_youtube_and_extensions_can_send(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), old_server.IngestHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        def send(origin: str | None) -> int:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/ingest", json.dumps(VIDEO).encode(), {"Origin": origin} if origin else {}
            )
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                with error:
                    return error.code

        with mock.patch.object(old_server, "PORT", port), mock.patch.object(old_server, "_spool_local"):
            self.assertEqual(send("https://site-inconnu.example"), 403)
            self.assertEqual(send("null"), 403)
            self.assertEqual(old_server.WRITE_QUEUE.qsize(), 0)
            for origin in (None, "https://www.youtube.com", "chrome-extension://abc"):
                self.assertEqual(send(origin), 200)


if __name__ == "__main__":
    unittest.main()

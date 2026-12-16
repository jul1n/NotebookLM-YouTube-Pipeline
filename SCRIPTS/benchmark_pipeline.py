"""Benchmark local sur données synthétiques. Exécuter depuis SCRIPTS ou avec python SCRIPTS/benchmark_pipeline.py."""
import contextlib
import io
import hashlib
import json
import sqlite3
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path
from unittest.mock import patch

import pipeline_core as core


def measure(action, memory=False):
    times, peaks = [], []
    for _ in range(3):
        if memory:
            tracemalloc.start()
        start = time.perf_counter()
        with contextlib.redirect_stdout(io.StringIO()):
            action()
        times.append((time.perf_counter() - start) * 1000)
        if memory:
            peaks.append(tracemalloc.get_traced_memory()[1])
            tracemalloc.stop()
    return dict(ms=round(statistics.median(times), 1),
                peak_mib=round(max(peaks)/2**20, 2) if peaks else None)


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "DATABASE").mkdir()
        runtime = core.Runtime(root)
        with core.closing_database(sqlite3.connect(runtime.db)) as db:
            core.init_state(db)
            db.executescript("""
                CREATE TABLE channels(id INTEGER PRIMARY KEY,prefix TEXT,lang_config TEXT);
                CREATE TABLE videos(id INTEGER PRIMARY KEY,channel_id INTEGER,youtube_id TEXT UNIQUE,
                                    title TEXT,upload_date TEXT,transcript TEXT,status TEXT);
                INSERT INTO channels VALUES(1,'Test','fr');
            """)
            db.executemany("INSERT INTO videos VALUES(?,1,?,'Titre','20260101',NULL,'PENDING')",
                           ((i, f"{i:011d}") for i in range(2000)))
            db.executemany("INSERT INTO pipeline_caption_intel VALUES(?,?,?,NULL,NULL,0,'2026')",
                           ((str(i), i % 20 + 1, 'acquired:auto') for i in range(5000)))
        def queue():
            with patch.object(core, "run_yt", side_effect=AssertionError("network")):
                try:
                    core.sync(runtime, offline=True, captions={}, limit=500)
                except RuntimeError as err:
                    if "hors ligne" not in str(err):
                        raise
        selection = measure(queue)
        with core.closing_database(core.connect(runtime.db)) as db:
            db.execute("DELETE FROM videos WHERE id>=400")
            db.execute("UPDATE videos SET transcript=?", ("texte exemple vidéo parole " * 500,))
        def export():
            # Different source title on each run prevents cache reuse.
            with core.closing_database(core.connect(runtime.db)) as db:
                db.execute("UPDATE videos SET title=title||'a' WHERE id=1")
            core.packs(runtime, 20000)
        result = dict(queue=selection, export=measure(export))
        result["export"]["peak_mib"] = measure(export, True)["peak_mib"]
        packs = root / "assets/packs"
        entries = json.loads((packs / "manifest.json").read_text(encoding="utf-8"))["packs"]
        assert all(len((packs / p["file"]).read_text(encoding="utf-8").split()) == p["words"] <= 20000 for p in entries)
        result["words"] = sum(p["words"] for p in entries)
        result["files"] = len(entries)
        digest = hashlib.sha256()
        for p in entries:
            digest.update((packs / p["file"]).read_text(encoding="utf-8").encode())
        result["sha256_lf"] = digest.hexdigest()
        print(json.dumps(result))


if __name__ == "__main__":
    run()

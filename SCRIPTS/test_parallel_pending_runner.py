import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
import sqlite3,tempfile,threading,unittest
from unittest.mock import patch
import pipeline_core as core
import parallel_pending_runner as parallel

class ParallelTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);(self.root/'DATABASE').mkdir();self.runtime=core.Runtime(self.root)
        self.source=self.root/'DATABASE/pending_runs/old';self.source.mkdir(parents=True)
        self.ids=['abcdefghijk','lmnopqrstuv','12345678901','23456789012','34567890123','45678901234']
        with core.closing_database(sqlite3.connect(self.runtime.db)) as db:
            db.executescript("CREATE TABLE channels(id INTEGER PRIMARY KEY,prefix TEXT,lang_config TEXT);CREATE TABLE videos(id INTEGER PRIMARY KEY,channel_id INTEGER,youtube_id TEXT UNIQUE,title TEXT,upload_date TEXT,status TEXT,transcript TEXT);INSERT INTO channels VALUES(1,'Test','fr');")
            for i,ident in enumerate(self.ids):db.execute("INSERT INTO videos VALUES(?,1,?,'Title',?,'PENDING',NULL)",(i+1,ident,'202612'+str(i+1).zfill(2)))
        with core.closing_database(core.connect(self.runtime.db)) as db:core.init_state(db)
        core.atomic_json(self.source/'QUEUE.json',[{'youtube_id':i} for i in self.ids])
        self.job=parallel.ParallelJob(self.runtime,self.root/'DATABASE/pending_runs/new',self.source)

    def test_only_never_attempted_pending_from_original_queue(self):
        with core.closing_database(core.connect(self.runtime.db)) as db:
            db.execute("UPDATE videos SET transcript='Text' WHERE youtube_id=?",(self.ids[0],))
            db.execute("UPDATE videos SET status='ERR_NO_EN_FR' WHERE youtube_id=?",(self.ids[1],))
            db.execute("INSERT INTO pipeline_attempts VALUES(?,1,'ERR_DL_FAIL','2000','2000')",(self.ids[2],))
            db.execute("INSERT INTO videos VALUES(99,1,'56789012345','New','20261231','PENDING',NULL)")
        rows=parallel.pending_rows(self.runtime,self.source)
        self.assertEqual([x['youtube_id'] for x in rows],list(reversed(self.ids[3:])))

    def test_parallel_claims_are_unique(self):
        def claim(worker):
            found=[]
            while True:
                row=self.job.claim(worker)
                if row is None:return found
                found.append(row['youtube_id'])
        with ThreadPoolExecutor(max_workers=3) as pool:lists=list(pool.map(claim,[1,2,3]))
        result=[x for group in lists for x in group]
        self.assertCountEqual(result,self.ids);self.assertEqual(len(result),len(set(result)))

    def test_global_request_spacing_is_at_least_30_seconds(self):
        clock=[1000.0]
        class Event:
            def wait(self,seconds):clock[0]+=seconds;return False
        self.job.stop=Event()
        with patch.object(self.job,'wait_ready'),patch.object(parallel.time,'time',side_effect=lambda:clock[0]):
            self.job.reserve_request('metadata',self.ids[0],1);first=self.job.state['network']['last_call']
            self.job.reserve_request('subtitles',self.ids[0],2);second=self.job.state['network']['last_call']
        self.assertGreaterEqual(second-first,30)
        self.assertEqual(self.job.state['network']['calls'],2)

    def test_worker_starts_are_staggered(self):
        self.job.start_time=1000
        for worker in [1,2,3]:
            with patch.object(self.job,'wait_ready',side_effect=parallel.StopJob()) as wait:
                self.job.worker(worker,{})
            wait.assert_called_once_with(1000+(worker-1)*30)

    def test_429_sets_pause_shared_by_all_workers_once(self):
        before=datetime.now(timezone.utc)
        with core.closing_database(core.connect(self.runtime.db)) as db:
            with self.assertRaises(RuntimeError):self.job.rate_limit(db,'HTTP Error 429',self.ids[0])
            row=db.execute('SELECT attempts,last_error FROM pipeline_attempts WHERE youtube_id=?',(self.ids[0],)).fetchone()
            self.assertEqual(tuple(row),(1,'ERR_429_BLOCK'))
        delay,_=self.job.global_pause();self.assertGreater(delay,62*60-3);self.assertLessEqual(delay,62*60)
        self.assertEqual(self.job.state['status'],'paused')
        self.assertTrue(parallel.eligible(self.runtime,self.ids[1]))

    def test_server_longer_pause_not_shortened(self):
        with core.closing_database(core.connect(self.runtime.db)) as db:
            with self.assertRaises(RuntimeError):self.job.rate_limit(db,'HTTP 429',self.ids[0],retry_after_seconds=7200)
            with self.assertRaises(RuntimeError):self.job.rate_limit(db,'HTTP 429',self.ids[1])
        delay,_=self.job.global_pause();self.assertGreater(delay,7197)

    def test_three_workers_write_each_result_once(self):
        seen=[];guard=threading.Lock()
        def sync(rt,**kwargs):
            ident=kwargs['youtube_ids'][0]
            with guard:seen.append(ident)
            with core.closing_database(core.connect(rt.db)) as db:db.execute("UPDATE videos SET transcript='Text',status='SUCCESS' WHERE youtube_id=?",(ident,))
        with patch.object(self.job,'wait_ready'),patch.object(core,'sync',side_effect=sync):
            with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(lambda worker:self.job.worker(worker,{}),[1,2,3]))
        self.assertCountEqual(seen,self.ids);self.assertEqual(len(seen),len(set(seen)))
        self.assertEqual(len(self.job.state['results']),6)
        self.assertTrue(all(v['outcome']=='transcript_acquired' for v in self.job.state['results'].values()))

    def test_failed_call_records_only_one_attempt(self):
        self.job.local.worker=1
        def fail(*args):raise RuntimeError('unclassified_extractor_error')
        self.job.original_run=fail
        with core.closing_database(core.connect(self.runtime.db)) as db:
            with patch.object(self.job,'reserve_request'):
                with self.assertRaises(parallel.VideoFailure):self.job.run_yt(self.runtime,db,['--dump-single-json'],self.ids[0])
            self.assertEqual(db.execute('SELECT attempts FROM pipeline_attempts WHERE youtube_id=?',(self.ids[0],)).fetchone()[0],1)

if __name__=='__main__':unittest.main()

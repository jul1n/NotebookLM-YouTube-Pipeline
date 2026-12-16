"""One caption job, three workers, globally spaced requests and cooldown."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone, timedelta
import json, os, re, sys, threading, time
from pathlib import Path
import pipeline_core as core
from dashboard_export import export_dashboard
from night_runner import integrity

class StopJob(Exception):pass
class SharedPause(Exception):pass
class VideoFailure(Exception):pass

def pending_rows(runtime, source):
    previous=json.loads((Path(source)/'QUEUE.json').read_text(encoding='utf-8'));rows=[]
    with core.closing_database(core.connect(runtime.db,True)) as db:
        for item in previous:
            row=db.execute("SELECT v.youtube_id,v.title,v.upload_date,c.prefix FROM videos v JOIN channels c ON c.id=v.channel_id LEFT JOIN pipeline_attempts a ON a.youtube_id=v.youtube_id WHERE v.youtube_id=? AND v.status='PENDING' AND trim(coalesce(v.transcript,''))='' AND a.youtube_id IS NULL",(item['youtube_id'],)).fetchone()
            if row:rows.append(dict(row))
    if len({r['youtube_id'] for r in rows})!=len(rows):raise ValueError('Duplicate IDs')
    return sorted(rows,key=lambda r:(r.get('upload_date') or '',r['youtube_id']),reverse=True)

def eligible(runtime,ident):
    with core.closing_database(core.connect(runtime.db,True)) as db:
        row=db.execute("SELECT v.status,trim(coalesce(v.transcript,'')) t,a.youtube_id attempted FROM videos v LEFT JOIN pipeline_attempts a ON a.youtube_id=v.youtube_id WHERE v.youtube_id=?",(ident,)).fetchone()
    return bool(row and row['status']=='PENDING' and not row['t'] and not row['attempted'])

class ParallelJob:
    def __init__(self,runtime,folder,source,workers=3,stagger=30):
        if workers not in (1,2,3) or stagger<30:raise ValueError('At most three workers; minimum spacing 30 seconds')
        self.runtime=runtime;self.folder=Path(folder).resolve();self.source=Path(source).resolve()
        self.folder.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock();self.local=threading.local();self.stop=threading.Event()
        self.workers=workers;self.stagger=stagger;self.start_time=0
        self.original_run=core.run_yt;self.original_rate=core.rate_limit
        if (self.folder/'STATE.json').exists():self.state=json.loads((self.folder/'STATE.json').read_text(encoding='utf-8'))
        else:
            queue=pending_rows(runtime,source)
            self.state=dict(status='prepared',created_at=core.now(),source_job=str(self.source),total=len(queue),workers=workers,stagger_seconds=stagger,claimed=0,results={},active={},stages={},network=dict(calls=0,metadata=0,subtitles=0,last_call=0),consecutive_failures=0)
            core.atomic_json(self.folder/'QUEUE.json',queue);self.save()
        self.queue=json.loads((self.folder/'QUEUE.json').read_text(encoding='utf-8'))

    def save(self):
        with self.lock:
            self.state['updated_at']=core.now();core.atomic_json(self.folder/'STATE.json',self.state)
            counts=Counter(r['outcome'] for r in self.state['results'].values())
            lines=['# Reprise parallèle des sous-titres','',f"État : **{self.state['status']}**. Mise à jour UTC : {self.state['updated_at']}.",'',f"{len(self.state['results'])} vidéos terminées sur {self.state['total']}. Trois travailleurs, départs décalés de 30 secondes. Tous les démarrages yt-dlp sont espacés d’au moins {self.stagger} secondes.",'','| Résultat | Vidéos |','|---|---:|']
            lines.extend(f'| {k} | {v} |' for k,v in counts.items())
            if self.state.get('pause_until_utc'):lines.extend(['',f"Pause commune jusqu’au {self.state['pause_until_utc']} UTC."])
            if self.state.get('error'):lines.extend(['',f"Erreur : {self.state['error']}"])
            lines.extend(['','Sous-titres uniquement, sources locales prioritaires, aucun audio ni vidéo téléchargé. Les compteurs du lot précédent restent dans le dossier source.'])
            (self.folder/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')

    def global_pause(self):
        with core.closing_database(core.connect(self.runtime.db,True)) as db:row=db.execute("SELECT value FROM pipeline_control WHERE key='youtube_pause_until'").fetchone()
        if not row:return 0,None
        due=datetime.strptime(row[0],'%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc).timestamp()
        return max(0,due-time.time()),row[0]

    def wait_ready(self, earliest=0):
        while not self.stop.is_set():
            delay,due=self.global_pause()
            if delay>0:
                with self.lock:
                    if self.state.get('status')!='paused' or self.state.get('pause_until_utc')!=due:
                        self.state.update(status='paused',pause_until_utc=due);self.save()
            elif time.time()>=earliest:
                with self.lock:self.state['status']='running';self.state.pop('pause_until_utc',None)
                return
            self.stop.wait(min(5,max(0.1,delay if delay else earliest-time.time())))
        raise StopJob('Job stopped')

    def reserve_request(self,kind,ident,worker):
        while True:
            self.wait_ready()
            with self.lock:
                delay=self.stagger-(time.time()-self.state['network']['last_call'])
                if delay<=0:
                    net=self.state['network'];net['calls']+=1;net[kind]+=1;net['last_call']=time.time()
                    self.state['active'][str(worker)]=dict(youtube_id=ident,operation=kind,started_at=core.now());self.save();return
            if self.stop.wait(min(2,delay)):raise StopJob('Job stopped')

    def rate_limit(self,db,output,ident=None,retry_after_seconds=None):
        if not re.search(r'HTTP(?: Error)?\s*429|Too Many Requests',output,re.I):return
        with self.lock:
            seconds=max(62*60,int(retry_after_seconds or 0))
            due=(datetime.now(timezone.utc)+timedelta(seconds=seconds)).strftime('%Y-%m-%d %H:%M:%S')
            old=db.execute("SELECT value FROM pipeline_control WHERE key='youtube_pause_until'").fetchone()
            if old:due=max(due,old[0])
            if ident:core.record_failure(db,ident,'ERR_429_BLOCK',seconds/3600)
            with db:db.execute("INSERT OR REPLACE INTO pipeline_control VALUES ('youtube_pause_until',?)",(due,))
            with self.lock:
                self.state.update(status='paused',pause_until_utc=due)
                self.state.setdefault('rate_limit_events',[]).append(dict(youtube_id=ident,at=core.now(),pause_until_utc=due));self.save()
            raise RuntimeError(f'HTTP 429: pause commune jusqu’au {due} UTC')

    def run_yt(self,runtime,db,args,ident=None):
        kind='subtitles' if '--load-info-json' in args else 'metadata' if '--dump-single-json' in args else None
        if not kind:raise StopJob('Unplanned network operation')
        self.reserve_request(kind,ident,self.local.worker)
        try:return self.original_run(runtime,db,['--retries','0','--fragment-retries','0','--extractor-retries','0',*args],ident)
        except RuntimeError as error:
            if ident and 'members_only' in str(error):
                raise  # Let core.sync handle this terminal status without a network retry.
            if str(error).startswith('YouTube suspendu'):raise SharedPause() from error
            with core.closing_database(core.connect(runtime.db,True)) as check:row=check.execute('SELECT status FROM videos WHERE youtube_id=?',(ident,)).fetchone()
            if not row or row[0]!='ERR_429_BLOCK':
                status='UNAVAILABLE' if 'video_unavailable' in str(error) else 'ERR_DL_FAIL'
                core.record_failure(db,ident,status,24*30 if status=='UNAVAILABLE' else 24)
            raise VideoFailure(str(error)) from error
        except (OSError,ValueError) as error:
            core.record_failure(db,ident,'ERR_DL_FAIL',24);raise VideoFailure(type(error).__name__) from error

    def claim(self,worker):
        with self.lock:
            if self.stop.is_set() or self.state['claimed']>=len(self.queue):return None
            row=self.queue[self.state['claimed']];self.state['claimed']+=1
            self.state['active'][str(worker)]=dict(youtube_id=row['youtube_id'],operation='local_check');self.save();return row

    def finish(self,worker,ident,outcome,error=None):
        with self.lock:
            item=dict(outcome=outcome,completed_at=core.now(),worker=worker)
            if error:item['error']=error
            self.state['results'][ident]=item;self.state['active'].pop(str(worker),None)
            if outcome in {'download_failed','rate_limited'}:
                self.state['consecutive_failures']+=1
                if self.state['consecutive_failures']>=3:
                    self.state['error']='Trois erreurs réseau consécutives : passage arrêté pour diagnostic.';self.stop.set()
            else:self.state['consecutive_failures']=0
            self.save()
            print(json.dumps(dict(completed=len(self.state['results']),total=len(self.queue),youtube_id=ident,outcome=outcome,worker=worker),ensure_ascii=False),flush=True)

    def worker(self,worker,captions):
        self.local.worker=worker;rt=core.Runtime(self.runtime.root)
        rt.work=self.runtime.work/'parallel-caption-workers'/str(worker);rt.work.mkdir(parents=True,exist_ok=True);rt.network_timeout_seconds=180
        try:
            self.wait_ready(self.start_time+(worker-1)*self.stagger)
            while not self.stop.is_set():
                self.wait_ready();row=self.claim(worker)
                if row is None:return
                ident=row['youtube_id']
                if not eligible(rt,ident):self.finish(worker,ident,'already_processed_skipped');continue
                while True:
                    self.wait_ready()
                    try:
                        core.sync(rt,limit=1,youtube_ids=[ident],captions=captions)
                        with core.closing_database(core.connect(rt.db,True)) as db:result=db.execute("SELECT status,length(trim(coalesce(transcript,''))) n FROM videos WHERE youtube_id=?",(ident,)).fetchone()
                        self.finish(worker,ident,'transcript_acquired' if result['n'] else result['status']);break
                    except SharedPause:continue
                    except VideoFailure as error:
                        with core.closing_database(core.connect(rt.db,True)) as db:status=db.execute('SELECT status FROM videos WHERE youtube_id=?',(ident,)).fetchone()[0]
                        outcome='rate_limited' if status=='ERR_429_BLOCK' else 'unavailable' if status=='UNAVAILABLE' else 'download_failed'
                        self.finish(worker,ident,outcome,str(error));break
        except StopJob:return
        except BaseException as error:
            with self.lock:self.state['error']=f'Worker {worker}: {type(error).__name__}: {error}';self.save()
            self.stop.set();raise

    def run(self):
        if self.state['status']!='prepared':raise RuntimeError('Job already started; review saved state before restarting')
        with core.acquisition_lock(self.runtime):
            self.state.update(status='running',pid=os.getpid(),stage='integrity_before');self.save()
            try:
                with core.closing_database(core.connect(self.runtime.db)) as db:core.init_state(db)
                self.state['stages']['integrity_before']=integrity(self.runtime);self.save()
                self.state['stage']='backup_before';self.save();core.backup(self.runtime)
                self.state['stage']='local_inventory';self.save();captions=core.caption_inventory(self.runtime)
                core.run_yt=self.run_yt;core.rate_limit=self.rate_limit
                self.state['stage']='captions';self.start_time=time.time();self.save();checkpoint=0
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    futures=[pool.submit(self.worker,i+1,captions) for i in range(self.workers)]
                    while not all(f.done() for f in futures):
                        wait(futures,timeout=2)
                        with self.lock:completed=len(self.state['results'])
                        if completed>=checkpoint+50:core.backup(self.runtime);checkpoint=completed
                    for future in futures:future.result()
                core.run_yt=self.original_run;core.rate_limit=self.original_rate
                self.state['stage']='integrity_final';self.save();self.state['stages']['integrity_final']=integrity(self.runtime)
                if any(v['outcome']=='transcript_acquired' for v in self.state['results'].values()):
                    self.state['stage']='packs';self.save();core.packs(self.runtime)
                self.state['stage']='dashboard';self.save();self.state['stages']['dashboard']=export_dashboard(self.runtime);core.list_caption_followup(self.runtime)
                self.state['stage']='backup_final';self.save();core.backup(self.runtime)
                self.state.update(status='blocked' if self.stop.is_set() else 'done',completed_at=core.now(),local_bytes=self.runtime.usage());self.save()
            except BaseException as error:
                self.stop.set();self.state.update(status='error',error=f'{type(error).__name__}: {error}');self.save();raise
            finally:core.run_yt=self.original_run;core.rate_limit=self.original_rate

def main():
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8',errors='replace')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parent.parent)
    parser.add_argument('--job',type=Path,required=True);parser.add_argument('--source-job',type=Path,required=True);parser.add_argument('--prepare',action='store_true')
    args=parser.parse_args();runtime=core.Runtime(args.root);allowed=(runtime.database_dir/'pending_runs').resolve()
    if not args.job.resolve().is_relative_to(allowed) or not args.source_job.resolve().is_relative_to(allowed):raise ValueError('Jobs must remain in DATABASE/pending_runs')
    job=ParallelJob(runtime,args.job,args.source_job)
    if args.prepare:print(json.dumps(dict(total=job.state['total'],workers=3,stagger_seconds=30)),flush=True)
    else:job.run()
if __name__=='__main__':main()

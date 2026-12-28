"""Durable all-carrier collection, with immutable evidence for each online run.

Checkpoints are saved in small batches. Main reports can continue after a restart;
explicit pauses stay paused. Exports use the same price selection as route view.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import threading
import time
import uuid
import zipfile
import zlib
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from . import v42_engine as e
from .cities import city_names, MAIN_ORIGINS
from .tariff_model import tariff_value

ACTIVE={'queued','running','pausing'}
WEIGHTS=[p['id'] for p in e.COMMON_PROFILES if not p.get('is_minimum_profile')]
PART_SIZE=200
SINGLE_WORKBOOK_LIMIT=400
EXPORT_SCHEMA=700


def now():return datetime.now().astimezone().isoformat(timespec='seconds')


def plan_routes(scope='reference', origins=None, destinations=None):
    if scope in {'reference','extended_reference'}:
        rows=json.loads((e.DATA_DIR/'customer_routes.json').read_text(encoding='utf-8'))['routes']
        if scope=='reference':rows=[r for r in rows if e.normalize_city(r[0]) in MAIN_ORIGINS]
    elif scope in {'origins','all'}:
        def valid(raw):
            if not raw:raise ValueError('Выберите хотя бы один город отправления')
            names=list(dict.fromkeys(e.normalize_city(c) for c in raw))
            if any(c not in city_names() for c in names):raise ValueError('Неизвестный город')
            return names
        source=city_names() if scope=='all' else valid(origins)
        target=valid(destinations) if destinations else city_names()
        rows=[(o,d) for o in source for d in target if o!=d]
    else:raise ValueError('Неизвестный список маршрутов')
    result=list(dict.fromkeys(tuple(e.route_pair(*r)) for r in rows if e.is_supported_route(*r)))
    if not result:raise ValueError('Нет направлений: отправление и назначение должны различаться')
    return result


def route_plan(scope='reference', origins=None, destinations=None):
    routes=plan_routes(scope,origins,destinations)
    return {'scope':scope,'routes':len(routes),'companies':len(e.COMPANIES),
            'checks':len(routes)*len(e.COMPANIES),'weight_points':len(routes)*len(e.COMPANIES)*len(WEIGHTS),
            'cities':len(city_names()),'company_names':e.COMPANIES,
            'sample':[{'origin':o,'destination':d} for o,d in routes[:6]],
            'export_parts':1 if len(routes)<=SINGLE_WORKBOOK_LIMIT else (len(routes)+PART_SIZE-1)//PART_SIZE}


def capture_company(company, origin, destination, result, *, live=None):
    """Freeze the last known prices, keeping failed refreshes visibly distinct."""
    if live is None:live=e._live_pack(origin,destination)
    meta=(live.get('companies') or {}).get(company,{})
    aid=meta.get('current_attempt_id')
    clean={'companies':{company:deepcopy(meta)},'profiles':{}}
    if not result.get('ok') and not result.get('snapshot'):
        clean['companies'][company].update(attempt_status='failed',last_error=result.get('message'))
    for pid,companies in live.get('profiles',{}).items():
        row=companies.get(company)
        if row:
            clean['profiles'][pid]={company:deepcopy(row)}
    # Online checkpoints must not freeze a manual override as site evidence.
    packs=({'_manual':{'profiles':{}}},clean,{})
    items=[e._route_quote(company,origin,destination,p['id'],packs) for p in e.COMMON_PROFILES]
    for item in items:
        item['collected_online']=bool(item.get('online') and not result.get('snapshot'))
        item['checked_at']=meta.get('last_finished_at') or now()
    exact=sum(tariff_value(i,e.PROFILE_BY_ID[i['profile_id']]) is not None for i in items if i['profile_id']!='min')
    confirmed=sum(i.get('collected_online') and tariff_value(i,e.PROFILE_BY_ID[i['profile_id']]) is not None for i in items if i['profile_id']!='min')
    lower=sum(bool(i.get('price_is_minimum')) for i in items)
    request=sum(i.get('availability')=='on_request' for i in items if i['profile_id']!='min')
    error=result.get('message') if not result.get('ok') else meta.get('last_error')
    if not result.get('ok'):
        status='unavailable' if (result.get('error_info') or {}).get('code')=='route_unpublished' else 'failed'
    elif confirmed==len(WEIGHTS):status='complete'
    else:status='partial'
    if result.get('snapshot'):status='saved'
    return {'company':company,'origin':origin,'destination':destination,'status':status,
            'checked_at':now(),'exact_weights':exact,'on_request':request,'lower_bounds':lower,
            'message':error or result.get('message',''),'items':items}


class BusyError(ValueError):pass


class BulkManager:
    def __init__(self, directory=None, *, guard=None, route_busy=None, collector=None):
        self.directory=Path(directory or e.RUNTIME_DIR/'bulk')
        self.directory.mkdir(parents=True,exist_ok=True)
        self.path=self.directory/'jobs.sqlite3'
        self.guard=guard or threading.RLock()
        self.route_busy=route_busy or (lambda:False)
        self.collector=collector
        self.worker=None;self.export_worker=None;self._stop_event=threading.Event()
        with self.db() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS jobs (
                  id TEXT PRIMARY KEY,status TEXT,created_at TEXT,updated_at TEXT,
                  config TEXT,message TEXT,export_status TEXT,export_file TEXT);
                CREATE TABLE IF NOT EXISTS routes (
                  job TEXT,idx INTEGER,origin TEXT,destination TEXT,state TEXT DEFAULT 'pending',
                  PRIMARY KEY(job,idx));
                CREATE INDEX IF NOT EXISTS route_state ON routes(job,state,idx);
                CREATE TABLE IF NOT EXISTS results (
                  job TEXT,idx INTEGER,company TEXT,status TEXT,payload BLOB,
                  PRIMARY KEY(job,idx,company));
                CREATE INDEX IF NOT EXISTS result_status ON results(job,status);
            ''')
            self.interrupted=None
            last=db.execute("SELECT id,config FROM jobs WHERE status IN ('queued','running') ORDER BY updated_at DESC,rowid DESC LIMIT 1").fetchone()
            if last:
                # Only pick up an explicitly started, unfinished v70 update.
                cfg=json.loads(last['config'])
                if cfg.get('resume_on_restart') and cfg.get('restart_count',0)<2:
                    self.interrupted=last['id']
            db.execute("UPDATE jobs SET status='paused',message='Сервер перезапущен. Сохранённые цены доступны.' WHERE status IN ('queued','running','pausing')")
            db.execute("UPDATE routes SET state='pending' WHERE state='running'")
            for interrupted in db.execute("SELECT id,config FROM jobs WHERE export_status='running' OR (export_status='error' AND message LIKE ?)",('Выгрузка прервана перезапуском%',)).fetchall():
                config=json.loads(interrupted['config']);config['export_interrupted']=True
                db.execute("UPDATE jobs SET export_status='error',config=?,message='Сервер перезапустился при создании Excel. Цены сохранены; восстанавливаю выгрузку.' WHERE id=?",
                           (json.dumps(config,ensure_ascii=False),interrupted['id']))
            # Old work is preserved, but an export with old placeholders must
            # never remain downloadable after the comparison semantics change.
            for job in db.execute('SELECT id,config FROM jobs').fetchall():
                config=json.loads(job['config'])
                if config.get('tariff_schema')==53:continue
                convert_weights=config.get('tariff_schema') not in {50,51,52}
                config.update(companies=[c for c in config['companies'] if c in e.COMPANIES],tariff_schema=53)
                for result in (db.execute('SELECT idx,company,payload FROM results WHERE job=?',(job['id'],)).fetchall() if convert_weights else []):
                    if result['company'] not in e.COMPANIES:
                        db.execute('DELETE FROM results WHERE job=? AND idx=? AND company=?',(job['id'],result['idx'],result['company']));continue
                    payload=json.loads(zlib.decompress(result['payload']))
                    payload['exact_weights']=sum(tariff_value(i,e.PROFILE_BY_ID[i['profile_id']]) is not None for i in payload['items'] if i['profile_id']!='min')
                    if payload['status'] in {'complete','partial'}:payload['status']='complete' if payload['exact_weights']==len(WEIGHTS) else 'partial'
                    db.execute('UPDATE results SET status=?,payload=? WHERE job=? AND idx=? AND company=?',
                        (payload['status'],zlib.compress(json.dumps(payload,ensure_ascii=False).encode()),job['id'],result['idx'],result['company']))
                db.execute("UPDATE jobs SET config=?,export_status='idle',export_file=NULL,message='Формат выгрузки обновлён. Пересоберите Excel: отсутствующие цены будут пустыми.' WHERE id=?",(json.dumps(config,ensure_ascii=False),job['id']))

    @contextmanager
    def db(self):
        from .cloud_db import connect
        with connect(self.path,'bulk') as db:yield db

    def active(self):
        with self.db() as db:
            row=db.execute("SELECT id FROM jobs WHERE status IN ('queued','running','pausing') LIMIT 1").fetchone()
        if row:return row['id']
        # During the short collection → export hand-off the worker still owns
        # its slot even though the last result has been committed.
        if self.worker and self.worker.is_alive() and self.worker is not threading.current_thread():
            return self._worker_id
        return None

    def _job(self,job_id=None):
        with self.db() as db:
            # A resumed job can be older than a more recently created report.
            row=db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone() if job_id else db.execute(
                """SELECT * FROM jobs ORDER BY CASE WHEN status IN ('queued','running','pausing')
                OR export_status='running' THEN 0 ELSE 1 END,updated_at DESC,rowid DESC LIMIT 1""").fetchone()
        if row is None and job_id:raise ValueError('Сбор не найден')
        return dict(row) if row else None

    def status(self,job_id=None):
        job=self._job(job_id)
        if job is None:return {'status':'idle'}
        ident=job['id']
        with self.db() as db:
            counts={r['state']:r['n'] for r in db.execute('SELECT state,COUNT(*) n FROM routes WHERE job=? GROUP BY state',(ident,))}
            outcomes={r['status']:r['n'] for r in db.execute('SELECT status,COUNT(*) n FROM results WHERE job=? GROUP BY status',(ident,))}
            last=db.execute('SELECT idx,company,status,payload FROM results WHERE job=? ORDER BY rowid DESC LIMIT 18',(ident,)).fetchall()
            progress=db.execute('SELECT COUNT(*) AS started, SUM(CASE WHEN n=? THEN 1 ELSE 0 END) AS finished FROM (SELECT idx,COUNT(*) n FROM results WHERE job=? GROUP BY idx) AS checks',(len(json.loads(job['config'])['companies']),ident)).fetchone()
        config=json.loads(job['config'])
        from .document_imports import revision
        outdated=bool(job['export_status']=='ready' and (config.get('export_schema')!=EXPORT_SCHEMA or config.get('export_price_revision')!=e.price_revision() or (config.get('include_imports',True) and config.get('export_document_revision')!=revision())))
        from .data_store import exists
        if job['export_status']=='ready' and not exists(self._export_path(job)):
            job.update(export_status='error',message='Файл Excel не найден. Нажмите «Скачать Excel»: он будет создан из сохранённых цен.')
        job.pop('config');job.pop('export_file')
        total=sum(counts.values());done=counts.get('done',0)
        if config.get('mode')=='saved':
            outcomes={'saved':done*len(config['companies'])};started=done
        else:
            started=int(progress['started'] or 0);done=int(progress['finished'] or 0)
        job.update({'job_id':ident,'scope':config['scope'],'origins':config.get('origins'),'destinations':config.get('destinations'),'companies':config['companies'],
                    'price_dates':config.get('price_dates') if job['export_status']=='ready' and not outdated else None,
                    'collection_finished_at':config.get('collection_finished_at'),'collection_seconds':config.get('collection_seconds'),'pending_checks':max(0,total*len(config['companies'])-sum(outcomes.values())),
                    'collection_budget_seconds':480,'blocked_sources':config.get('blocked_sources',{}),
                    'coverage':config.get('coverage') if job['export_status']=='ready' and not outdated else None,
                    'mode':config.get('mode','online'),'include_imports':config.get('include_imports',True),
                    'total_routes':total,'started_routes':started,'completed_routes':done,'total_checks':total*len(config['companies']),
                    'routes_with_prices':config.get('routes_with_prices') if job['export_status']=='ready' and not outdated else None,
                    'pass_number':config.get('pass_number',1),'stop_reason':config.get('stop_reason'),
                    'completed_checks':sum(outcomes.values()),'outcomes':outcomes,'current':None,'parallel':True,
                    'percent':round(100*sum(outcomes.values())/(total*len(config['companies'])),2) if total else 0,
                    'recent':[],'poll_after_ms':5000 if job['export_status']=='running' else 10000,
                    'export_outdated':outdated,'download_url':f'/api/bulk/{ident}/download' if job['export_status']=='ready' and not outdated else None})
        for row in last:
            value=json.loads(zlib.decompress(row['payload']))
            job['recent'].append({k:v for k,v in value.items() if k!='items'})
        return job

    def prepare_download(self,scope='reference',origins=None,destinations=None,*,include_imports=True):
        """Reuse a current file, rebuild an outdated one, or create a saved-price job.

        Compare the actual route list, so changing a selector cannot download a
        previous report with a different set of destinations. Never collect online.
        """
        routes=plan_routes(scope,origins,destinations)
        with self.guard:
            if self.active() or self.route_busy():raise BusyError('Дождитесь обновления или нажмите «Остановить». Полученные цены сохранятся.')
            if self.export_worker and self.export_worker.is_alive():raise BusyError('Excel уже создаётся. Дождитесь готовности файла.')
            with self.db() as db:
                jobs=db.execute('SELECT id,config FROM jobs ORDER BY updated_at DESC,rowid DESC LIMIT 20').fetchall()
                match=None
                for job in jobs:
                    config=json.loads(job['config'])
                    if config.get('scope')!=scope:continue
                    if bool(config.get('include_imports',True))!=bool(include_imports):continue
                    actual=[(r['origin'],r['destination']) for r in db.execute('SELECT origin,destination FROM routes WHERE job=? ORDER BY idx',(job['id'],)).fetchall()]
                    if actual==routes:match=job['id'];break
            if match:
                status=self.status(match)
                if status.get('download_url'):return status
                return self.prepare_export(match)
            return self.start(scope,origins,destinations,mode='saved',include_imports=include_imports)

    def start(self,scope='reference',origins=None,destinations=None,*,mode='online',include_imports=True):
        if mode not in {'online','saved'}:raise ValueError('Неизвестный режим отчёта')
        routes=plan_routes(scope,origins,destinations)
        with self.guard:
            if self.active() or self.route_busy():raise BusyError('Дождитесь текущего обновления или приостановите общий сбор')
            if self.export_worker and self.export_worker.is_alive():raise BusyError('Дождитесь завершения создания Excel')
            ident='bulk-'+uuid.uuid4().hex
            config={'scope':scope,'origins':origins,'destinations':destinations,'companies':list(e.COMPANIES),'tariff_schema':53,
                    'mode':mode,'include_imports':bool(include_imports),
                    'resume_on_restart':mode=='online' and scope in {'reference','extended_reference'}}
            with self.db() as db:
                db.execute('INSERT INTO jobs(id,status,created_at,updated_at,config,message,export_status,export_file) VALUES (?,?,?,?,?,?,?,?)',
                           (ident,'queued',now(),now(),json.dumps(config,ensure_ascii=False),'В очереди','idle',None))
                db.executemany('INSERT INTO routes(job,idx,origin,destination) VALUES (?,?,?,?)',
                               ((ident,i,o,d) for i,(o,d) in enumerate(routes)))
            self._launch(ident)
        return self.status(ident)

    def _launch(self,ident):
        self._stop_event=threading.Event()
        self._worker_id=ident
        self.worker=threading.Thread(target=self._run,args=(ident,),daemon=True,name='tariffs-bulk')
        self.worker.start()

    def pause(self,ident):
        with self.guard,self.db() as db:
            self._job(ident)
            db.execute("UPDATE jobs SET status='pausing',message='Останавливаю новые компании. Текущие проверки будут сохранены.',updated_at=? WHERE id=? AND status IN ('queued','running')",(now(),ident))
        if getattr(self,'_worker_id',None)==ident:self._stop_event.set()
        return self.status(ident)

    def recover_collection(self):
        with self.guard:
            ident=self.interrupted
            self.interrupted=None
            if not ident or self.active() or self.route_busy():return
            if self._job(ident)['status']!='paused':return
            return self.resume(ident,automatic=True)

    def resume(self,ident,retry=False,*,automatic=False):
        with self.guard:
            job=self._job(ident)
            if self.active() or self.route_busy():raise BusyError('Обновление уже выполняется')
            if self.export_worker and self.export_worker.is_alive():raise BusyError('Дождитесь создания Excel')
            if retry:
                with self.db() as db:
                    db.execute("UPDATE routes SET state='pending' WHERE job=? AND idx IN (SELECT idx FROM results WHERE job=? AND status IN ('failed','partial'))",(ident,ident))
                    db.execute("DELETE FROM results WHERE job=? AND status IN ('failed','partial')",(ident,))
            elif job['status'] not in {'paused','error','partial'}:raise ValueError('Этот сбор уже завершён. Запустите новое обновление.')
            with self.db() as db:
                cfg=json.loads(job['config'])
                cfg.update(restart_count=cfg.get('restart_count',0)+1 if automatic else 0,
                           resume_on_restart=cfg.get('mode')!='saved' and cfg.get('scope') in {'reference','extended_reference'},
                           stop_reason=None,blocked_sources={},pass_number=1)
                db.execute("UPDATE jobs SET status='queued',export_status='idle',export_file=NULL,message='Продолжаю сбор',config=?,updated_at=? WHERE id=?",(json.dumps(cfg,ensure_ascii=False),now(),ident))
            self._launch(ident)
        return self.status(ident)

    def _save_result(self,ident,idx,o,d,result):
        company=result['company']
        payload=capture_company(company,o,d,result,live=result.pop('_live_snapshot',None))
        raw=zlib.compress(json.dumps(payload,ensure_ascii=False).encode('utf-8'))
        with self.db() as db:
            db.execute('INSERT INTO results(job,idx,company,status,payload) VALUES (?,?,?,?,?) ON CONFLICT(job,idx,company) DO UPDATE SET status=excluded.status,payload=excluded.payload',(ident,idx,company,payload['status'],raw))
            db.execute('UPDATE jobs SET updated_at=? WHERE id=?',(now(),ident))

    def _run(self,ident):
        from .document_cache import session
        # A time slice is not the end of a customer's main report. Only repeat
        # slices making progress. A blocked site must not create a retry loop.
        config=json.loads(self._job(ident)['config'])
        continuous=config.get('scope') in {'reference','extended_reference'} and config.get('mode')!='saved'
        try:seconds=max(.05,min(480,float(__import__('os').environ.get('BULK_COLLECTION_SECONDS','480'))))
        except (TypeError,ValueError):seconds=480
        self._started=time.monotonic()
        self._blocked_origins={};self._source_failures={};self._pass=0
        while True:
            self._pass+=1
            self._deadline=time.monotonic()+seconds
            with session(seconds=seconds,should_stop=self._stop_event.is_set,continuous=continuous):
                export_ready=self._run_with_documents(ident,continuous=continuous)
            if export_ready!='next':break
        # Close download/parser caches and worker contexts before opening the
        # large workbook. Their simultaneous peaks can restart a small server.
        if export_ready:
            import gc
            e._cached_json.cache_clear();gc.collect()
            try:
                self.prepare_export(ident)
            except Exception as exc:
                # Do not leave a report stuck in "creating" if another task
                # started before the export thread could take the lock.
                with self.db() as db:
                    db.execute("UPDATE jobs SET export_status='error',message=? WHERE id=? AND export_status='running'",
                               ('Excel: '+str(exc)[:800],ident))

    def _run_with_documents(self,ident,*,continuous=False):
        from concurrent.futures import ThreadPoolExecutor,as_completed
        from contextvars import copy_context
        from .v42_collectors import collect_selected
        from .network import connection_scope
        import inspect
        collector=self.collector or collect_selected
        try:
            with self.db() as db:
                db.execute("UPDATE jobs SET status=CASE WHEN status='pausing' THEN status ELSE 'running' END WHERE id=?",(ident,))
                routes=[dict(r) for r in db.execute('SELECT * FROM routes WHERE job=? ORDER BY idx',(ident,))]
                checks=db.execute('SELECT idx,company FROM results WHERE job=?',(ident,)).fetchall()
            config=json.loads(self._job(ident)['config']);companies=config['companies']
            if config.get('mode')=='saved':
                with self.db() as db:
                    db.execute("UPDATE routes SET state='done' WHERE job=?",(ident,))
                    db.execute("UPDATE jobs SET status='done',export_status='running',message='Создаю Excel из сохранённых цен. Запросов к сайтам нет.',updated_at=? WHERE id=?",(now(),ident))
                return True
            completed={r['idx']:set() for r in routes}
            for r in checks:completed[r['idx']].add(r['company'])
            stop_event=self._stop_event
            sync=threading.RLock();blocked=self._blocked_origins
            from .bulk_writer import BatchWriter
            from contextlib import nullcontext
            writer=BatchWriter(self,ident) if self.collector is None else None
            supports_stop='should_stop' in inspect.signature(collector).parameters
            def stop():
                return stop_event.is_set() or time.monotonic()>=self._deadline
            def pipeline(company):
                failures=self._source_failures.setdefault(company,{})
                with connection_scope(),(e.collect_deltas() if writer else nullcontext()):
                    for route in sorted(routes,key=lambda r:(r['origin'],r['idx'])):
                        idx,o,d=route['idx'],route['origin'],route['destination']
                        if company in completed[idx] or (company,o) in blocked:continue
                        if stop():break
                        seen=[]
                        def progress(result):
                            if result.get('company')!=company or seen:return
                            seen.append(result)
                            code=(result.get('error_info') or {}).get('code')
                            interrupted=stop() and (code=='timeout' or any(mark in str(result.get('message','')).lower()
                                for mark in ('время сбора истекло','сбор приостановлен','обновление остановлено')))
                            if not result.get('ok') and (code=='budget' or interrupted):
                                if code=='budget' and not stop():blocked[company,o]=str(result.get('message',''))[:600]
                                return
                            if writer:
                                delta=result.pop('_live_snapshot',None)
                                writer.submit((idx,o,d,result,delta))
                            else:self._save_result(ident,idx,o,d,result)
                            failures[o]=failures.get(o,0)+1 if not result.get('ok') and code in {'access','timeout','tls','dns','certificate','rate_limit','server'} else 0
                            if failures[o]>=3:
                                blocked[company,o]=str(result.get('message',''))[:600]
                            with sync:
                                completed[idx].add(company)
                        results=collector([company],o,d,'w100',on_progress=progress,full_grid=True,
                                          **({'should_stop':stop} if supports_stop else {}))
                        for result in results:progress(result)
                        if not seen and not stop():raise RuntimeError('Загрузчик не вернул результат компании '+company)
            # Document readers first; calculators must not occupy every slot.
            priority={'ПЭК':0,'Werner':1,'Главтрасса':2,'ДЛ':3,'Возовоз':4,'Байкал Сервис':98,'Пролайн':99}
            workers=max(1,min(7,int(__import__('os').environ.get('BULK_WORKERS','6'))))
            with (writer or nullcontext()),ThreadPoolExecutor(max_workers=workers,thread_name_prefix='bulk-company') as pool:
                futures=[pool.submit(copy_context().run,pipeline,c) for c in sorted(companies,key=lambda c:priority.get(c,10))]
                for future in as_completed(futures):
                    try:future.result()
                    except Exception:
                        stop_event.set();raise
            total=sum(len(v & set(companies)) for v in completed.values())
            full=total==len(routes)*len(companies)
            paused_by_user=stop_event.is_set()
            expired=time.monotonic()>=self._deadline
            remaining=any(c not in completed[r['idx']] and (c,r['origin']) not in blocked for r in routes for c in companies)
            more=continuous and remaining and expired and not paused_by_user and total>len(checks)
            only_blocked=continuous and not full and not remaining and not paused_by_user
            reason=('Сбор завершён.' if full else 'Сбор приостановлен пользователем.' if paused_by_user else
                    'Завершён быстрый проход (до 8 минут).' if expired else 'Доступные источники обработаны.')
            pending=len(routes)*len(companies)-total
            message=f'{reason} Проверок сохранено: {total}; осталось: {pending}.'
            failed_sources={f'{c} · {o}':err for (c,o),err in blocked.items()}
            if blocked:message+=' Недоступные источники: '+', '.join(failed_sources)+'.'
            if not full:message+=' Можно скачать полученные и ранее сохранённые цены или продолжить оставшиеся проверки.'
            with self.db() as db:
                db.execute("UPDATE routes SET state=CASE WHEN idx IN (SELECT idx FROM results WHERE job=? GROUP BY idx HAVING COUNT(*)=?) THEN 'done' ELSE 'pending' END WHERE job=?",(ident,len(companies),ident))
                config.update(pass_number=self._pass+int(more),stop_reason=('user' if paused_by_user else 'blocked' if only_blocked else 'deadline' if not full and not more else None))
                config.update(collection_seconds=round(time.monotonic()-self._started,2),
                              pending_checks=pending,blocked_sources=failed_sources)
                state='done' if full else 'running' if more else 'partial' if only_blocked else 'paused'
                # Mark the hand-off atomically. Otherwise a final poll while we
                # release parser memory can end monitoring before Excel starts.
                if not more:config['collection_finished_at']=now()
                exporting='idle' if more or paused_by_user else 'running'
                db.execute('UPDATE jobs SET status=?,export_status=?,config=?,message=?,updated_at=? WHERE id=?',
                           (state,exporting,json.dumps(config,ensure_ascii=False),message,now(),ident))
            if more:return 'next'
            return not paused_by_user
        except Exception as exc:
            with self.db() as db:
                db.execute("UPDATE routes SET state='pending' WHERE job=? AND state='running'",(ident,))
                db.execute("UPDATE jobs SET status='error',export_status='idle',message=?,updated_at=? WHERE id=?",(str(exc)[:1500],now(),ident))

    def _route_rows(self,ident,idx,o,d,imports=None,*,current=False,packs=None,stored=None):
        if stored is None:
            with self.db() as db:
                stored={r['company']:json.loads(zlib.decompress(r['payload'])) for r in db.execute('SELECT company,payload FROM results WHERE job=? AND idx=?',(ident,idx))}
        by={c:{i['profile_id']:i for i in row['items']} for c,row in stored.items()}
        if current:
            from . import cloud_db
            if packs is None:
                with (cloud_db.read_transaction() if cloud_db.enabled() else e.STATE_LOCK):
                    packs=(e._base_pack(o,d),e._live_pack(o,d),imports or {})
            output=[]
            for p in e.COMMON_PROFILES:
                items=[]
                for company in e.COMPANIES:
                    item=e._route_quote(company,o,d,p['id'],packs)
                    prior=by.get(company,{}).get(p['id'],{})
                    item['collected_online']=bool(not item.get('manual') and not item.get('uploaded')
                        and prior.get('collected_online') and item.get('refresh_status') in {'success','partial'}
                        and item.get('live_attempt_id') and item.get('live_attempt_id')==prior.get('live_attempt_id')
                        and all(item.get(k)==prior.get(k) for k in ('captured_at','price','published_rate_per_kg','minimum_charge','source_file','sha256')))
                    item['checked_at']=item.get('captured_at');item['bulk_status']='manual' if item.get('manual') else 'document' if item.get('uploaded') else 'saved'
                    items.append(item)
                output.append({'profile':deepcopy(p),'items':items})
            # Calculators may provide a total but no published RUB/kg rate.
            # A confirmed document can fill that Excel gap, while a published
            # online rate and an explicit manual override keep their priority.
            return output
        output=[]
        for p in e.COMMON_PROFILES:
            items=[]
            for company in e.COMPANIES:
                item=deepcopy(by.get(company,{}).get(p['id']))
                if item is None:
                    item={'company':company,'company_label':e.COMPANY_LABELS[company],'profile_id':p['id'],
                          'price':None,'comparison_value':None,'online':False,'uploaded':False,
                          'message':'Не проверено в этом сборе','bulk_status':'pending'}
                else:
                    item['bulk_status']=stored[company]['status']
                    item['message']=item.get('message') or stored[company]['message']
                    # Keep collection-time evidence accessible after the LIVE
                    # window. Never pretend a multi-day run is simultaneous.
                    item['online']=bool(item.get('collected_online') and e.age_seconds(item.get('captured_at'))<e.LIVE_TTL_SECONDS)
                items.append(item)
            output.append({'profile':deepcopy(p),'items':items})
        # Old jobs may contain a "minimum" derived from one heavy quote.
        first=next(r for r in output if r['profile']['id']=='w001')
        minimum=next(r for r in output if r['profile']['id']=='min')
        for pos,item in enumerate(minimum['items']):
            if (item.get('minimum_basis')=='lowest_available_shipment'
                and item.get('minimum_source_profile') not in {'min','w001'}
                and first['items'][pos].get('comparison_value') is None):
                minimum['items'][pos]={**item,'price':None,'comparison_value':None,'tariff_value':None,
                    'online':False,'collected_online':False,'message':'Минимум не подтверждён: нужен первый весовой диапазон или опубликованный минимум.'}
        if imports is not None:
            output=fill_document_gaps(output,imports,o,d)
        return output

    def recover_export(self):
        """One automatic retry of the latest interrupted export per job.

        Do not launch collection, or create an endless OOM/restart loop.
        Manual retry resets the allowance after the operator fixes the host.
        """
        with self.guard:
            if self.active() or self.route_busy() or self.export_worker and self.export_worker.is_alive():return None
            with self.db() as db:
                rows=db.execute("SELECT id,config FROM jobs WHERE export_status='error' ORDER BY created_at DESC,rowid DESC").fetchall()
                for row in rows:
                    config=json.loads(row['config'])
                    if not config.get('export_interrupted'):continue
                    if config.get('export_recovery_attempts',0)>=1:
                        db.execute("UPDATE jobs SET message='Сервер повторно прервал создание Excel. Цены сохранены. Нажмите «Скачать Excel»; при повторении проверьте память и перезапуски сервера в Render.' WHERE id=?",(row['id'],))
                        return None
                    ident=row['id'];break
                else:return None
            return self.prepare_export(ident,automatic=True)

    def prepare_export(self,ident,*,automatic=False):
        with self.guard:
            job=self._job(ident)
            if self.active() or self.route_busy():raise BusyError('Сначала дождитесь окончания обновления или остановите сбор')
            if self.export_worker and self.export_worker.is_alive():raise BusyError('Excel уже создаётся')
            with self.db() as db:
                config=json.loads(job['config'])
                config['export_interrupted']=False
                config['export_recovery_attempts']=config.get('export_recovery_attempts',0)+1 if automatic else 0
                db.execute("UPDATE jobs SET export_status='running',export_file=NULL,config=?,message=? WHERE id=?",
                           (json.dumps(config,ensure_ascii=False),'Восстанавливаю Excel из сохранённых цен. Загрузка прайсов не требуется.' if automatic else 'Создаю Excel из сохранённых цен.',ident))
            self.export_worker=threading.Thread(target=self._export,args=(ident,),daemon=True,name='tariffs-excel')
            self.export_worker.start()
        return self.status(ident)

    def _export(self,ident):
        from .excel_export import export_bytes
        try:
            with self.db() as db:
                all_routes=[dict(r) for r in db.execute('SELECT * FROM routes WHERE job=? ORDER BY idx',(ident,))]
            job=self.status(ident)
            config=json.loads(self._job(ident)['config'])
            from .document_imports import revision
            document_revision=revision()
            price_revision=e.price_revision()
            from .price_dates import PriceDates
            price_dates=PriceDates()
            routes=all_routes
            part_size=len(routes) if len(routes)<=SINGLE_WORKBOOK_LIMIT else PART_SIZE
            parts=[routes[i:i+part_size] for i in range(0,len(routes),part_size)]
            target=self.directory/ident;target.mkdir(exist_ok=True)
            info={k:job[k] for k in ('job_id','created_at','updated_at','status','total_routes','started_routes','completed_routes','completed_checks','total_checks','outcomes','blocked_sources','pending_checks')}
            info['include_imports']=config.get('include_imports',True);info['mode']=config.get('mode','online')
            files=[];priced_routes=0
            coverage={c:{'company':c,'online':0,'saved':0,'document':0,'manual':0,'missing':0} for c in e.COMPANIES}
            for number,part in enumerate(parts,1):
                index={(r['origin'],r['destination']):r['idx'] for r in part}
                # Freeze document inputs for this part. Revisions recorded
                # before export prevent downloading it if data changes mid-run.
                from .document_imports import pack as imported_pack
                from . import cloud_db,price_library
                if info['include_imports']:price_library.migrate_legacy()
                # Bound RAM on small Render instances, even for a fully filled book.
                remaining=iter(index);snapshots={};stored={}
                def matrix_for(o,d):
                    nonlocal snapshots,stored,priced_routes
                    if (o,d) not in snapshots:
                        from itertools import islice
                        batch=list(islice(remaining,16))
                        snapshots=e.route_packs_many(batch,include_imports=info['include_imports']);stored={}
                        if info['mode']!='saved':
                            with self.db() as db:
                                proofs=db.execute('SELECT idx,company,payload FROM results WHERE job=? AND idx>=? AND idx<=?',(ident,index[batch[0]],index[batch[-1]])).fetchall()
                            for proof in proofs:stored.setdefault(proof['idx'],{})[proof['company']]=json.loads(zlib.decompress(proof['payload']))
                    packs=snapshots[(o,d)]
                    rows=self._route_rows(ident,index[(o,d)],o,d,packs[2] if info['include_imports'] else None,
                        current=True,packs=packs,stored=stored.get(index[(o,d)],{}))
                    priced=False
                    for row in rows:
                        if row['profile']['id']=='min':continue
                        for item in row['items']:
                            key=('manual' if item.get('manual') else 'document' if item.get('uploaded') else 'online' if item.get('collected_online') else 'saved') if tariff_value(item,row['profile']) is not None else 'missing'
                            coverage[item['company']][key]+=1
                            if key!='missing':
                                price_dates.add(item.get('captured_at'));priced=True
                    if priced:priced_routes+=1
                    if (index[(o,d)]+1)%25==0:
                        with self.db() as db:
                            db.execute('UPDATE jobs SET message=? WHERE id=?',
                                (f'Создаю Excel: обработано {index[(o,d)]+1} из {len(all_routes)} маршрутов.',ident))
                    return rows
                content=export_bytes(*next(iter(index)),list(e.COMPANIES),live_only=False,include_imports=False,
                                     routes_override=list(index),matrix_provider=matrix_for,
                                     collection_info={**info,'part':number,'parts':len(parts)})
                file=target/f'tariffs_{number:03d}.xlsx'
                temp=file.with_suffix('.tmp');temp.write_bytes(content);temp.replace(file);files.append(file)
            if len(files)==1:
                output=files[0]
            else:
                output=target/'tariffs_all_routes.zip';temp=output.with_suffix('.tmp')
                manifest=io.StringIO();writer=csv.writer(manifest,delimiter=';')
                writer.writerow(['Откуда','Куда','Проверка','Excel'])
                part_by_route={r['idx']:files[i].name for i,part in enumerate(parts) for r in part}
                for route in all_routes:
                    writer.writerow([route['origin'],route['destination'],'Завершена' if route['state']=='done' else 'Не завершена',part_by_route.get(route['idx'],'Не проверено')])
                with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as out:
                    for file in files:out.write(file,file.name)
                    out.writestr('routes.csv',manifest.getvalue().encode('utf-8-sig'))
                    out.writestr('collection.json',json.dumps(info,ensure_ascii=False,indent=2).encode())
                    out.writestr('README.txt','Онлайн-данные на время проверки; пропуски дополнены подтверждёнными прайсами, если включены документы. Даты и источники — на листе Источники. Для обновления запустите новый общий сбор в приложении. Маршруты перечислены в routes.csv.'.encode('utf-8'))
                temp.replace(output)
            from .data_store import store_file
            store_file(output)
            with self.db() as db:
                config['export_document_revision']=document_revision
                config['export_price_revision']=price_revision
                config['export_schema']=EXPORT_SCHEMA
                config['coverage']=list(coverage.values())
                config['price_dates']=price_dates.summary()
                config['routes_with_prices']=priced_routes
                filled=sum(r[k] for r in coverage.values() for k in ('online','saved','document','manual'))
                missing=sum(r['missing'] for r in coverage.values())
                message=f'Excel готов. Заполнено {filled} из {filled+missing} тарифных ячеек (без МИН).'
                if config.get('pending_checks'):message+=f" Осталось {config['pending_checks']} проверок. Этот файл содержит частичный результат и ранее сохранённые цены; сбор можно продолжить."
                if missing:message+=' Пустые ячейки требуют онлайн-обновления или прайс-листов.'
                db.execute("UPDATE jobs SET export_status='ready',export_file=?,config=?,message=? WHERE id=?",(str(output.relative_to(self.directory)),json.dumps(config,ensure_ascii=False),message,ident))
        except Exception as exc:
            with self.db() as db:
                db.execute("UPDATE jobs SET export_status='error',message=? WHERE id=?",('Ошибка Excel: '+str(exc)[:1500],ident))

    def _export_path(self,job):
        # Store paths relative to TARIFF_DATA_DIR. Upgrade old absolute paths
        # (including Windows paths) using only a known job directory/basename.
        parts=str(job.get('export_file') or '').replace('\\','/').split('/')
        if len(parts)<2 or parts[-2]!=job['id'] or not re.fullmatch(r'tariffs_(?:\d{3,}|all_routes)\.(?:xlsx|zip)',parts[-1]):
            return self.directory/'__missing_export__'
        file=(self.directory/job['id']/parts[-1]).resolve()
        # Status polling must not download/hash the whole workbook from S3.
        # The download endpoint materializes it only on an explicit request.
        return file if file.is_relative_to(self.directory.resolve()) else self.directory/'__missing_export__'

    def download(self,ident):
        job=self._job(ident)
        if self.status(ident).get('export_outdated'):raise ValueError('Данные изменились. Пересоберите Excel, чтобы включить последние сохранённые цены.')
        if job['export_status']!='ready' or not job['export_file']:raise ValueError('Excel ещё не готов')
        file=self._export_path(job)
        from .data_store import managed,materialize
        if managed(file):file=materialize(file)
        if not file.is_relative_to(self.directory.resolve()) or not file.is_file():raise ValueError('Файл выгрузки не найден')
        return file


def fill_document_gaps(rows,imports,origin,destination):
    """Selected documents win; automatic documents fill missing online values."""
    rows=deepcopy(rows)
    for row in rows:
        pid=row['profile']['id']
        if pid=='min':continue
        for pos,item in enumerate(row['items']):
            if item.get('manual'):continue
            company=item['company'];value=imports.get('profiles',{}).get(pid,{}).get(company)
            pinned=bool(value and value.get('document_selected'))
            if not pinned and (item.get('collected_online') or item.get('online')) and tariff_value(item,row['profile']) is not None:continue
            if not value:continue
            imported=e._route_quote(company,origin,destination,pid,({}, {}, imports))
            if imported.get('comparison_value') is not None and (pinned or tariff_value(imported,row['profile']) is not None or item.get('comparison_value') is None):
                row['items'][pos]={**imported,'bulk_status':'document',
                                  'refresh_error':item.get('refresh_error'),'checked_at':item.get('checked_at')}
    minimum=next(r for r in rows if r['profile']['id']=='min')
    for pos,item in enumerate(minimum['items']):
        if item.get('manual'):continue
        company=item['company']
        candidates=[r['items'][pos] for r in rows if r['profile']['id']!='min' and r['items'][pos].get('comparison_value') is not None and not r['items'][pos].get('price_is_minimum')]
        if item.get('comparison_value') is not None and not item.get('price_is_minimum'):candidates.append(item)
        explicit=imports.get('profiles',{}).get('min',{}).get(company)
        if explicit and (explicit.get('document_selected') or not (item.get('collected_online') or item.get('online'))):
            candidates.append(e._route_quote(company,origin,destination,'min',({}, {}, imports),derive_minimum=False))
        pools=([c for c in candidates if c.get('document_selected')],
               [c for c in candidates if c.get('collected_online') or c.get('online')],
               [c for c in candidates if c.get('uploaded')],
               [c for c in candidates if not c.get('collected_online') and not c.get('uploaded')])
        pool=next((group for group in pools if any(c.get('profile_id') in {'min','w001'} for c in group)),[])
        if pool:
            chosen=min(pool,key=lambda x:x['price'])
            minimum['items'][pos]={**chosen,'profile_id':'min','comparison_value':chosen['price'],
                'tariff_value':chosen['price'],'tariff_unit':'₽',
                'effective_rate_per_kg':None,'published_rate_per_kg':None,'minimum_source_profile':chosen['profile_id'],
                'minimum_basis':'published_or_first_weight','price_is_minimum':False}
    return rows

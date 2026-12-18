"""One bounded writer for parallel carrier pipelines.

A failed/partial response updates attempt metadata, never removes a successful
price. PostgreSQL commits the route deltas, revision and job checkpoints together.
Local files are replaced before SQLite records the checks so a crash can at
worst repeat an unfinished check. No transaction is held during an HTTP request.
"""
import json
import queue
import threading
import time
import zlib

from . import v42_engine as engine, data_store, cloud_db


class BatchWriter:
    def __init__(self,manager,ident,limit=16):
        self.manager=manager
        self.ident=ident
        self.limit=limit
        self.pending=queue.Queue(limit*2)
        self.failure=None
        self.worker=threading.Thread(target=self._consume,name='bulk-checkpoints',daemon=True)

    def __enter__(self):
        self.worker.start()
        return self

    def submit(self,entry):
        while self.failure is None:
            try:self.pending.put(entry,timeout=.25);return
            except queue.Full:continue
        raise self.failure

    def __exit__(self,*args):
        try:self.submit(None)
        finally:self.worker.join()
        if self.failure:raise self.failure

    def _consume(self):
        try:
            while True:
                first=self.pending.get()
                if first is None:return
                batch=[first];deadline=time.monotonic()+1.0;last=False
                while len(batch)<self.limit:
                    try:item=self.pending.get(timeout=max(0,deadline-time.monotonic()))
                    except queue.Empty:break
                    if item is None:last=True;break
                    batch.append(item)
                self.flush(batch)
                if last:return
        except BaseException as exc:
            self.failure=exc
            self.manager._stop_event.set()

    def flush(self,batch):
        from .bulk_refresh import capture_company,now
        defaults={}
        for idx,o,d,result,delta in batch:
            defaults[engine.live_path_for(o,d)]={'schema':3,'route':{'origin':o,'destination':d},'profiles':{},'companies':{}}
        cloud=cloud_db.enabled()
        with engine.STATE_LOCK:
            routes=(data_store.read_json_many(defaults) if cloud
                    else {p:engine._read_json(p,v) for p,v in defaults.items()})
            checks=[]
            for idx,o,d,result,delta in batch:
                live=routes[engine.live_path_for(o,d)];company=result['company']
                if live.get('route') and (live['route'].get('origin'),live['route'].get('destination'))!=(o,d):
                    raise ValueError('Города в сохранённой записи не соответствуют запросу.')
                if delta and delta.get('route')!={'origin':o,'destination':d}:
                    raise ValueError('Получен ответ другого маршрута')
                if delta:
                    change=delta['companies'][company]
                    # Bulk is exclusive with route refreshes. Merge only the carrier
                    # that actually answered, retaining previous cells on a failure.
                    existing=live.setdefault('companies',{}).setdefault(company,{})
                    existing.update(change)
                    for pid,values in delta['profiles'].items():
                        if company in values:
                            live.setdefault('profiles',{}).setdefault(pid,{})[company]=values[company]
                payload=capture_company(company,o,d,result,live=live)
                raw=zlib.compress(json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode(),2)
                checks.append((self.ident,idx,company,payload['status'],raw))
            if cloud:data_store.write_json_many(routes)
            else:
                for path,live in routes.items():engine._robust_json_write(path,live)
            engine.bump_price_revision()
            with self.manager.db() as db:
                db.executemany('INSERT INTO results(job,idx,company,status,payload) VALUES (?,?,?,?,?) '
                               'ON CONFLICT(job,idx,company) DO UPDATE SET status=excluded.status,payload=excluded.payload',checks)
                db.execute('UPDATE jobs SET updated_at=? WHERE id=?',(now(),self.ident))


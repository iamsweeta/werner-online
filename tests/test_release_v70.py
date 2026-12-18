import os,tempfile,time,unittest,threading
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook
from app import bulk_refresh as bulk, v42_engine as e, price_library as lib, document_imports as imp, manual_prices, pek
from app.bulk_writer import BatchWriter

class Release70(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for key,value in [('RUNTIME_DIR',self.root),('ROUTE_CONFIG',{})]:
            ctx=patch.object(e,key,value);ctx.start();self.addCleanup(ctx.stop)
    def test_auto_slices_and_blocked_origin_are_independent(self):
        routes=[(o,d) for o in ['Москва','Санкт-Петербург'] for d in ['Казань','Омск','Уфа','Сочи','Абакан']]
        seen=[]
        def collect(companies,o,d,p,on_progress,*,full_grid,should_stop):
            time.sleep(.025);c=companies[0];seen.append((c,o,d))
            if o=='Москва' and c=='ДЛ':
                return [{'company':c,'ok':False,'error_info':{'code':'access'},'message':'HTTP 401'}]
            return [{'company':c,'ok':False,'error_info':{'code':'route_unpublished'},'message':'no route'}]
        with patch.object(bulk,'plan_routes',return_value=routes),patch.object(e,'COMPANIES',['ДЛ','Werner']),patch.dict(os.environ,{'BULK_COLLECTION_SECONDS':'0.16','BULK_WORKERS':'2'}),patch('app.excel_export.export_bytes',return_value=b'workbook'):
            m=bulk.BulkManager(collector=collect);m.start();m.worker.join(10)
            if m.export_worker:m.export_worker.join(10)
            s=m.status()
            self.assertGreater(s['pass_number'],1,s)
            self.assertEqual(s['status'],'partial');self.assertEqual(s['started_routes'],10)
            self.assertEqual(s['completed_routes'],8);self.assertEqual(s['pending_checks'],2)
            self.assertEqual(len(seen),len(set(seen)))
            self.assertEqual(sum(r[0]=='ДЛ' and r[1]=='Санкт-Петербург' for r in seen),5)

    def test_two_deltas_same_route_keep_saved_and_manual_prices(self):
        m=bulk.BulkManager();o,d='Москва','Казань'
        with patch.object(m,'_launch'):ident=m.start('origins',[o],[d])['job_id']
        aid=e.begin_live_attempt('ДЛ',o,d)
        e.save_live_update('ДЛ',o,d,{'w001':{'kind':'exact','price':812}}, {},aid)
        e.finish_live_attempt('ДЛ',o,d,aid,rows=1)
        batch=[]
        with e.collect_deltas():
            for c in ('ДЛ','КИТ'):
                with e.company_update_session(c,o,d) as change:
                    aid=e.begin_live_attempt(c,o,d)
                    if c=='КИТ':e.save_live_update(c,o,d,{'w001':{'kind':'exact','price':211}}, {},aid)
                    e.finish_live_attempt(c,o,d,aid,rows=int(c=='КИТ'),error=None if c=='КИТ' else 'HTTP 401')
                batch.append((0,o,d,{'company':c,'ok':c=='КИТ'},change['live']))
        manual_prices.put('Werner',o,d,'w001',111,'rub')
        BatchWriter(m,ident).flush(batch)
        self.assertEqual(m.status()['completed_checks'],2)
        self.assertEqual(e.quote('ДЛ',o,d,'w001')['price'],812)
        self.assertFalse(e.quote('ДЛ',o,d,'w001')['online'])
        self.assertEqual(e.quote('КИТ',o,d,'w001')['price'],211)
        self.assertEqual(e.quote('Werner',o,d,'w001')['price'],111)
        self.assertIsNone(e.quote('КИТ',d,o,'w001')['price'])

    def test_reuse_one_original_preserves_manual_cells_and_doc_date(self):
        from tests.test_library_v53 import document
        route=('Казань','Уфа')
        first=imp.commit(imp.preview(document(),'prices.csv','Werner',*route)['token'])
        manual_prices.put('Werner',*route[::-1],'w100',17,'rub_per_kg')
        job=lib.preview_remaining(first['document_id'])
        for _ in range(150):
            if job['status']!='parsing':break
            time.sleep(.03);job=lib.status(job['token'])
        self.assertEqual(job['status'],'ready',job)
        self.assertEqual(len(job['routes']),1)
        saved=lib.commit(job['token']);self.assertEqual(saved['added_routes'],1)
        self.assertEqual(len(lib.list_files()),1)
        self.assertEqual(e.quote('Werner',*route[::-1],'w100')['published_rate_per_kg'],17)
        self.assertEqual(e.quote('Werner',*route[::-1],'w001')['price'],800)
        self.assertEqual(e.quote('Werner',*route,'w001')['price'],600)

    def test_recovery_excludes_manual_pause_and_is_bounded(self):
        with patch.object(bulk.BulkManager,'_launch') as launch:
            m=bulk.BulkManager();ident=m.start()['job_id']
            launch.reset_mock()
            for n in range(3):
                m=bulk.BulkManager();m.recover_collection()
            self.assertEqual(launch.call_count,2)
            m.resume(ident);m.pause(ident)
            m=bulk.BulkManager();self.assertIsNone(m.recover_collection())
            self.assertEqual(m.status()['status'],'paused')

    def test_reopened_report_stays_current_during_export_handoff(self):
        manager=bulk.BulkManager(collector=lambda *a,**kw:[])
        waiting=threading.Event();release=threading.Event()
        def finish(ident):
            waiting.set()
            release.wait(5)
        with patch.object(manager,'_launch'):
            old=manager.start('origins',['Москва'],['Казань'],mode='saved')['job_id']
            with manager.db() as db:db.execute("UPDATE jobs SET status='paused' WHERE id=?",(old,))
            new=manager.start('origins',['Москва'],['Уфа'],mode='saved')['job_id']
            with manager.db() as db:db.execute("UPDATE jobs SET status='done' WHERE id=?",(new,))
        with patch.object(manager,'prepare_export',side_effect=finish):
            manager.resume(old)
            try:
                self.assertTrue(waiting.wait(5))
                latest=manager.status()
                self.assertEqual(latest['job_id'],old)
                self.assertEqual(latest['export_status'],'running')
                with self.assertRaises(bulk.BusyError):manager.start('origins',['Москва'],['Уфа'])
            finally:
                release.set();manager.worker.join(5)

    def test_pek_shifted_table_and_missing_tier(self):
        source=Path(__file__).parent/'fixtures'/'pek_cities.xlsx'
        book=load_workbook(source);s=book.active;s.title='Тарифы по России'
        s.insert_rows(3,amount=3);s['J25']=None
        p=self.root/'prices.xlsx';book.save(p);book.close()
        values,meta=pek.parse_route(p,'Екатеринбург','Казань')
        self.assertNotIn('w100',values);self.assertIn('w200',values)
        self.assertEqual(meta['source_row'],25)

if __name__=='__main__':unittest.main()


"""Pricing/service boundaries and the bounded carrier-parallel bulk scheduler.

Test-only prices never become installation data. CTS fixture is an original
official response, retained only for parser regression.
"""
import json,os,tempfile,threading,time,unittest
from pathlib import Path
from unittest.mock import patch
from app import city_sources as cs,city_tariffs as city,v42_engine as e,bulk_refresh as bulk
from app import document_cache as cache,online_tariffs as online
from app.tariff_documents import parsing_session

class CityServices(unittest.TestCase):
    def test_absent_service_is_never_copied(self):
        r=cs.row('до 100',1200)
        self.assertIsNone(r['delivery'])
        r=cs.service_row('до 100',1200,scope='delivery',basis='Перевозка до клиента')
        self.assertIsNone(city._lookup({'rows':[r]},50,'pickup')[0])
        self.assertEqual(city._lookup({'rows':[r]},50,'delivery')[0],1200)
        # Scope also protects against accidentally duplicated values in storage.
        r['pickup']=1200
        self.assertIsNone(city._lookup({'rows':[r]},50,'pickup')[0])

    def test_joint_is_explicit_and_independent_prices_remain_different(self):
        r=cs.service_row('до 100',1200,scope='joint',basis='Забор/доставка')
        self.assertEqual(r['pickup'],r['delivery'])
        data={'rows':[cs.row('до 100',1200,1800)],'captured_at':e._now()}
        a=city.city_quote('ПЭК','Москва','pickup',e.PROFILE_BY_ID['w100'],data)
        b=city.city_quote('ПЭК','Москва','delivery',e.PROFILE_BY_ID['w100'],data)
        self.assertEqual((a['city_rate_per_kg'],b['city_rate_per_kg']),(12,18))
        self.assertIn('Адрес отправителя → терминал',a['calculation_basis'])
        self.assertIn('Терминал → адрес получателя',b['calculation_basis'])

    def test_cts_spb_actual_header_and_variable_columns(self):
        raw=(Path(__file__).parent/'fixtures/v67/cts_spb_city.html').read_bytes()
        r=cs.parse_html(raw,'CTSgroup','Санкт-Петербург')
        self.assertEqual(len(r['rows']),13)
        self.assertEqual(cs.html_cities(raw,'CTSgroup'),['Санкт-Петербург'])
        self.assertEqual(r['rows'][0]['pickup'],860)
        self.assertEqual(r['rows'][0]['service_scope'],'joint')
        with self.assertRaises(ValueError):cs.parse_html(raw,'CTSgroup','Москва')
        # Collection gets the city ID from the published form, never a fixed ID.
        with patch('app.online_tariffs.fetch',return_value=(raw,{'source_url':cs.SOURCES['CTSgroup']})) as fetch:
            cs.collect('CTSgroup','Санкт-Петербург')
        self.assertTrue(fetch.call_args.args[3].endswith('?city=2'))

    def test_document_dom_is_read_once_for_many_routes(self):
        raw=b'<html><h1>Test only</h1></html>'
        from app.tariff_documents import html_tree
        with parsing_session():self.assertIs(html_tree(raw),html_tree(raw))

    def test_old_city_prices_reparsed_without_new_timestamp_or_price_copy(self):
        from app.city_service_migration import revalidate,_read
        import hashlib
        raw=(Path(__file__).parent/'fixtures/v67/cts_spb_city.html').read_bytes()
        with tempfile.TemporaryDirectory() as temp,patch.object(e,'RUNTIME_DIR',Path(temp)):
            digest=hashlib.sha256(raw).hexdigest();p=Path(temp)/'city/files'/(digest+'.html')
            p.parent.mkdir(parents=True);p.write_bytes(raw)
            saved={'rows':[{'weight':'до 100','pickup':999,'delivery':999}],
                   'source_file':p.name,'sha256':digest,'captured_at':'2026-01-01T00:00:00Z'}
            view=revalidate('CTSgroup','Санкт-Петербург',saved)
            self.assertEqual(len(view['rows']),13)
            self.assertEqual(view['rows'][0]['pickup'],860)
            self.assertEqual(view['rows'][0]['service_scope'],'joint')
            self.assertEqual(view['captured_at'],saved['captured_at'])
            self.assertEqual(saved['rows'][0]['pickup'],999,'Historical storage is not mutated')
            p.unlink();_read.cache_clear()
            view=revalidate('CTSgroup','Санкт-Петербург',saved)
            self.assertEqual(view['rows'][0]['service_scope'],'legacy_unverified')
            self.assertEqual(view['rows'][0]['pickup'],999,'Missing originals must not erase saved prices')

class BulkDeadline(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.patches=[patch.object(e,'RUNTIME_DIR',self.root),patch.object(e,'ROUTE_CONFIG',{})]
        for p in self.patches:p.start()
        self.calls=[];self.m=bulk.BulkManager(self.root/'bulk',collector=self.collect)
    def tearDown(self):
        for t in (self.m.worker,self.m.export_worker):
            if t:t.join(20)
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def collect(self,companies,o,d,p,on_progress,*,full_grid,should_stop):
        result=[]
        for c in companies:
            if should_stop():break
            time.sleep(.025)
            self.calls.append((c,o,d))
            with e.company_update_session(c,o,d):
                aid=e.begin_live_attempt(c,o,d)
                e.save_live_update(c,o,d,{'w001':{'kind':'exact','price':123},'w100':{'kind':'exact','price':1000,'rate_per_kg':10}}, {'source_url':'https://example.invalid/test-only'},aid)
                e.finish_live_attempt(c,o,d,aid,rows=2)
            r={'company':c,'ok':True,'rows':2};on_progress(r);result.append(r)
        return result
    def test_deadline_exports_partial_then_resumes_without_repeating_successes(self):
        with patch.dict(os.environ,{'BULK_COLLECTION_SECONDS':'0.09','BULK_WORKERS':'2'}),patch('app.excel_export.export_bytes',return_value=b'Test workbook'):
            job=self.m.start('origins',['Москва'],['Санкт-Петербург','Казань','Омск'])
            self.m.worker.join(10)
            if self.m.export_worker:self.m.export_worker.join(10)
            paused=self.m.status();done=paused['completed_checks']
            self.assertEqual(paused['status'],'paused',paused)
            self.assertGreater(done,0);self.assertLess(done,paused['total_checks'])
            self.assertEqual(paused['pending_checks'],paused['total_checks']-done)
            self.assertEqual(paused['export_status'],'ready')
            self.assertEqual(len(self.calls),len(set(self.calls)))
        before=set(self.calls)
        with patch.dict(os.environ,{'BULK_COLLECTION_SECONDS':'5'}),patch('app.excel_export.export_bytes',return_value=b'Test workbook'):
            self.m.resume(job['job_id']);self.m.worker.join(10)
            if self.m.export_worker:self.m.export_worker.join(10)
            final=self.m.status();self.assertEqual(final['status'],'done',final)
            self.assertEqual(final['completed_checks'],51)
            self.assertEqual(len(self.calls),len(set(self.calls)))
            self.assertTrue(before<=set(self.calls))

    def test_timeout_prevents_new_network_operations(self):
        with cache.session(seconds=.01):
            time.sleep(.015)
            with self.assertRaises(TimeoutError):cache.bounded_timeout(30)
        self.assertEqual(cache.bounded_timeout(30),30)

    def test_freeze_committed_snapshot_does_not_read_route_again(self):
        live={'companies':{},'profiles':{}}
        with patch.object(e,'_live_pack',side_effect=AssertionError('redundant database read')):
            r=bulk.capture_company('Werner','Москва','Казань',{'ok':False,'message':'test'},live=live)
        self.assertEqual(len(r['items']),len(e.COMMON_PROFILES))

if __name__=='__main__':unittest.main()

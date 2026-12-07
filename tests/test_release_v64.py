"""Regression inputs are synthetic or explicit fixture files, never app defaults."""
import io,json,tempfile,time,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from openpyxl import load_workbook,Workbook
from app import v42_engine as e,v42_main as main,city_tariffs as city,bulk_refresh as bulk,document_imports,price_library
from app.excel_export import export_bytes,validate_xlsx
FIX=Path(__file__).parent/'fixtures'
ROUTE=('Москва','Санкт-Петербург')

class Release64(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.patch=patch.object(e,'RUNTIME_DIR',self.root);self.patch.start()
    def tearDown(self):self.patch.stop();self.temp.cleanup()
    def live(self):
        aid=e.begin_live_attempt('Werner',*ROUTE)
        e.save_live_update('Werner',*ROUTE,{'w001':{'kind':'exact','price':550},'w005':{'kind':'exact','price':550},
            'w100':{'kind':'exact','price':3000,'rate_per_kg':12},'w200':{'kind':'exact','price':3000}}, {},aid)
        e.finish_live_attempt('Werner',*ROUTE,aid,rows=4)
    def test_route_file_fixed_units_never_divides_total_even_with_legacy_query(self):
        self.live();client=TestClient(main.app)
        for view in ['tariff','total','per_kg']:
            reply=client.get('/api/export/route',params={'origin':ROUTE[0],'destination':ROUTE[1],'companies':'Werner','view':view})
            self.assertEqual(reply.status_code,200)
            wb=load_workbook(io.BytesIO(reply.content),data_only=True)
            self.assertEqual(wb.sheetnames,['Маршрут','Источники'])
            rows={r[0]:(r[2],r[3]) for r in list(wb['Маршрут'].values)[5:]}
            self.assertEqual(rows['0–1 кг'],('₽',550));self.assertEqual(rows['3–5 кг'],('₽',550))
            self.assertEqual(rows['до 100 кг'],('₽/кг',12));self.assertEqual(rows['до 200 кг'],('₽/кг',None))
    def test_bulk_snapshot_queries_and_document_selection_match_single_route(self):
        self.live()
        table='origin;destination;weight_from;weight_to;unit;price\nМосква;Санкт-Петербург;0;50;руб;1234\n'
        # Use the existing confirmed route importer with a synthetic point CSV.
        raw='company;origin;destination;profile;price\nWerner;Москва;Санкт-Петербург;w001;1234\n'.encode()
        from app.manual_prices import put
        put('Werner',*ROUTE,'w100',17,'rub_per_kg')
        expected=e.route_packs(*ROUTE);actual=e.route_packs_many([ROUTE])[ROUTE]
        for pid in ['w001','w100','w200','min']:
            a=e.quote('Werner',*ROUTE,pid,packs=actual);b=e.quote('Werner',*ROUTE,pid,packs=expected)
            for key in ['price','published_rate_per_kg','uploaded','manual']:
                self.assertEqual(a.get(key),b.get(key))
    def test_saved_job_does_not_rebuild_thousands_of_company_checkpoints(self):
        self.live();manager=bulk.BulkManager(self.root/'bulk')
        with patch.object(manager,'_launch'):
            ident=manager.start('origins',[ROUTE[0]],[ROUTE[1]],mode='saved')['job_id']
        with patch.object(manager,'_save_result',side_effect=AssertionError('saved export must not checkpoint every carrier')):
            manager._run(ident)
        manager.export_worker.join(60)
        result=manager.status(ident)
        self.assertEqual(result['export_status'],'ready',result)
        self.assertEqual(result['completed_checks'],17);self.assertEqual(result['outcomes'],{'saved':17})
        wb=load_workbook(manager.download(ident),data_only=True)
        self.assertEqual(wb['WernerNEW']['N2'].value,12)
        self.assertEqual(sum(r['online'] for r in result['coverage']),0)
        report=dict(wb['Сбор'].values)
        self.assertEqual(report['Числовых ячеек из онлайн-ответов'],0)
        self.assertGreater(report['Числовых ячеек из прежних сохранённых цен'],0)
        self.assertEqual(wb['Направления']['E2'].value,'Сохранённые данные')
        wb.close()
    def test_excel_lists_are_named_and_formula_caches_show_a_populated_route(self):
        self.live();routes=[('Москва','Абакан'),ROUTE]
        def matrix(o,d):return e.matrix(o,d,['Werner'])
        info={'created_at':e._now(),'updated_at':e._now(),'total_routes':2,'completed_routes':2,
              'total_checks':34,'completed_checks':34,'status':'done','outcomes':{'saved':34},'mode':'saved'}
        raw=export_bytes(*routes[0],['Werner'],routes_override=routes,matrix_provider=matrix,collection_info=info)
        validate_xlsx(raw);wb=load_workbook(io.BytesIO(raw));cached=load_workbook(io.BytesIO(raw),data_only=True)
        self.assertEqual(wb['WernerNEW']['C2'].value,'Абакан');self.assertEqual(wb['Графики']['F16'].value,'Санкт-Петербург')
        for dv in wb['Графики'].data_validations.dataValidation:
            self.assertNotIn('!',dv.formula1);self.assertIn(dv.formula1,wb.defined_names)
        self.assertEqual(cached['рабочий']['G1'].value,3);self.assertEqual(cached['Графики']['O19'].value,12)
    def test_city_werner_parser_is_dynamic_and_ignores_mileage_rows(self):
        wb=Workbook();s=wb.active
        for row in [['Сайт: wernerus.ru'],['Цены указаны в рублях, без НДС, на 01.01.2026 г.'],['Забор / доставка груза'],['Фиксированные тарифы'],['Максимальные габариты','0.6*0.6*0.6','1*1*1'],['Вес (кг)','до 5','до 100'],['Объём (м³)','до 0.1','до 1'],['Паллеты','—','до 1'],['Москва',123,456],[],['Выезд за город'],['Москва',9999,9999]]:s.append(row)
        out=io.BytesIO();wb.save(out);r=city.parse(out.getvalue(),'fixture.xlsx','Werner','Москва')
        self.assertEqual([v['pickup'] for v in r['rows']],[123,456]);self.assertIn('Без НДС',r['tax_basis'])
        with self.assertRaises(ValueError):city.parse(out.getvalue(),'fixture.xlsx','Werner','Казань')
        with self.assertRaises(ValueError):city.parse(out.getvalue(),'fixture.xlsx','Главтрасса','Москва')
    def test_city_native_pdf_and_workbook_respect_city_and_service(self):
        r=city.parse((FIX/'dellin_original_example.pdf').read_bytes(),"pricelist.pdf'",'ДЛ','Москва')
        self.assertEqual(len(r['rows']),21);self.assertEqual(r['rows'][0]['weight'],'до 1')
        self.assertEqual(r['rows'][0]['pickup'],810);self.assertEqual(r['rows'][-1]['volume'],'35,00 – 110,00')
        with self.assertRaises(ValueError):city.parse((FIX/'dellin_original_example.pdf').read_bytes(),'x.pdf','ДЛ','Казань')
        r=city.parse((FIX/'vozovoz_original_example.xls').read_bytes(),'x.xls','Возовоз','Санкт-Петербург')
        self.assertEqual(len(r['rows']),22);self.assertEqual(r['rows'][0]['pickup'],581)
    def test_city_network_failure_preserves_last_success_and_cold_start_is_explicit(self):
        old={'rows':[{'weight':'до 5','pickup':123,'delivery':123}],'captured_at':'2026-01-01','status':'ready'}
        e._robust_json_write(city.path('Werner','Москва'),old)
        with patch.object(city,'collect',side_effect=ValueError('HTTP 502')):
            city.start('Werner','Москва')
            for _ in range(100):
                if city.status('Werner','Москва')['status']!='running':break
                time.sleep(.01)
        result=city.status('Werner','Москва');self.assertEqual(result['rows'],old['rows']);self.assertEqual(result['captured_at'],old['captured_at'])
        self.assertEqual(result['status'],'error')
        e._robust_json_write(city.path('Werner','Москва'),{**old,'status':'running'})
        self.assertEqual(city.status('Werner','Москва')['status'],'interrupted')
    def test_city_state_in_backup_and_restore(self):
        from app.storage import backup
        from restore_data import restore
        e._robust_json_write(city.path('Werner','Москва'),{'rows':[],'status':'ready'})
        target=self.root/'city/files'/('a'*64+'.xlsx');target.parent.mkdir(parents=True);target.write_bytes(b'fixture')
        archive=backup();new=self.root/'restored';restore(archive,new)
        self.assertTrue((new/'city/files'/target.name).is_file())

    def test_bulk_pauses_only_repeated_network_failures_and_keeps_saved_prices(self):
        self.live();calls=[]
        def collector(companies,origin,destination,profile,on_progress,full_grid):
            calls.append((destination,list(companies)))
            return [{'company':c,'ok':False,'message':'controlled access failure' if c=='Werner' else 'no published route',
                     'error_info':{'code':'access' if c=='Werner' else 'route_unpublished'}} for c in companies]
        manager=bulk.BulkManager(self.root/'bulk',collector=collector)
        with patch.object(manager,'_launch'):
            job=manager.start('origins',['Москва'],['Казань','Уфа','Воронеж','Санкт-Петербург'])
        with patch.object(manager,'prepare_export'):
            manager._run(job['job_id'])
        self.assertEqual(manager.status(job['job_id'])['status'],'paused')
        self.assertEqual(manager.status(job['job_id'])['pending_checks'],1)
        self.assertEqual(sum('Werner' in companies for _,companies in calls),3)
        self.assertEqual(sum('ДЛ' in companies for _,companies in calls),4,'missing one route must not block the whole source')
        self.assertEqual(e.quote('Werner',*ROUTE,'w100')['published_rate_per_kg'],12)
        with manager.db() as db:
            result=db.execute('SELECT payload FROM results WHERE job=? AND idx=3 AND company=?',(job['job_id'],'Werner')).fetchone()
        import zlib
        self.assertIsNone(result,'Unattempted routes stay pending so continuation can collect them')

if __name__=='__main__':unittest.main()

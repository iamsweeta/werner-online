import io,json,tempfile,unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from unittest.mock import patch
from openpyxl import Workbook,load_workbook
from app import bulk_refresh as bulk,city_tariffs as city,city_index,v42_engine as e
from app.pek_city_documents import parse_workbook
from app.excel_export import export_bytes
from app.price_dates import PriceDates

def workbook(rows,title='Городские тарифы'):
    w=Workbook();s=w.active;s.title=title
    for row in rows:s.append(row)
    out=io.BytesIO();w.save(out);return out.getvalue()

class PekDocuments(unittest.TestCase):
    def rows(self):
        return [['ПЭК pecom.ru'],['Забор и доставка по городу Москва'],
                ['Вес, кг','до 5','до 50','до 100'],['Объём, м³',.02,.2,.4],
                ['Габарит, м',.5,1,1.8],['Цена по городу, руб.',101,202,303],
                ['Цена за городом, руб/км',9999,9999,9999]]
    def test_explicit_city_and_weight_columns_only(self):
        r=parse_workbook(workbook(self.rows()),'Москва')
        self.assertEqual([x['delivery'] for x in r['rows']],[101,202,303])
        self.assertEqual([x['pickup'] for x in r['rows']],[101,202,303])
        self.assertEqual(city._lookup(r,50,'delivery')[0],202)
        self.assertIsNone(city._lookup(r,1000,'delivery')[0])
        self.assertEqual(r['rows'][2]['volume'],'0.4')
        with self.assertRaises(ValueError):parse_workbook(workbook(self.rows()),'Казань')
    def test_separate_rows_do_not_copy_gaps(self):
        rows=self.rows()[:5]+[['Забор по городу, руб.',101,None,303],['Доставка по городу, руб.',404,505,None]]
        r=parse_workbook(workbook(rows),'Москва')
        self.assertEqual(city._lookup(r,1,'pickup')[0],101)
        self.assertEqual(city._lookup(r,1,'delivery')[0],404)
        self.assertIsNone(city._lookup(r,50,'pickup')[0])
        self.assertIsNone(city._lookup(r,100,'delivery')[0])
    def test_intercity_currency_per_km_and_duplicate_sections_rejected(self):
        for rows in [self.rows()[2:], [['ПЭК'],['Межтерминальная перевозка по городу Москва']]+self.rows()[2:],
                     self.rows()[:5]+[self.rows()[-1]],self.rows()+self.rows(),
                     self.rows()[:5]+[['Цена по городу, USD',101,202,303]]]:
            with self.subTest(rows=rows),self.assertRaises(ValueError):parse_workbook(workbook(rows),'Москва')
    def test_one_file_indexes_multiple_explicit_city_rows(self):
        raw=workbook([['ПЭК pecom.ru'],['Забор и доставка'],['Вес, кг','до 5','до 100'],['Москва',123,456],['Казань',789,987]])
        with patch.object(city_index,'city_names',return_value=['Москва','Казань','Омск']):
            cities=city_index.parse_cities(raw,'city.xlsx','ПЭК')
        self.assertEqual(set(cities),{'Москва','Казань'})
        self.assertEqual(city._lookup(cities['Казань'],100,'delivery')[0],987)

class SavedDownload(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.runtime=patch.object(e,'RUNTIME_DIR',self.root);self.runtime.start()
        self.config=patch.object(e,'ROUTE_CONFIG',{});self.config.start()
        self.m=bulk.BulkManager(self.root/'bulk')
    def tearDown(self):
        for worker in (self.m.worker,self.m.export_worker):
            if worker:worker.join(30)
        self.config.stop();self.runtime.stop();self.tmp.cleanup()
    def finish(self,job):
        if self.m.worker:self.m.worker.join(20)
        if self.m.export_worker:self.m.export_worker.join(20)
        result=self.m.status(job['job_id']);self.assertEqual(result['export_status'],'ready',result)
        return result
    def test_download_builds_saved_then_reuses_and_rebuilds_after_edit(self):
        from app import manual_prices
        o,d='Москва','Казань'
        with patch('app.excel_export.export_bytes',return_value=b'Workbook') as writer,patch('app.v42_collectors.collect_selected',side_effect=AssertionError('No collection on download')):
            job=self.finish(self.m.prepare_download('origins',[o],[d]))
            self.assertEqual(job['mode'],'saved');self.assertEqual(writer.call_count,1)
            same=self.m.prepare_download('origins',[o],[d]);self.assertEqual(same['job_id'],job['job_id']);self.assertEqual(writer.call_count,1)
            manual_prices.put('Werner',o,d,'w100',17.5,'rub_per_kg')
            changed=self.finish(self.m.prepare_download('origins',[o],[d]));self.assertEqual(changed['job_id'],job['job_id']);self.assertEqual(writer.call_count,2)
            other=self.finish(self.m.prepare_download('origins',[o],['Омск']));self.assertNotEqual(other['job_id'],job['job_id'])
    def test_city_choices_depend_on_full_grid_not_one_weight(self):
        data={'status':'ready','captured_at':e._now(),'rows':[{'weight':'до 50','pickup':500,'delivery':500,'service_scope':'joint'},
           {'weight':'до 100','pickup':700,'delivery':800,'service_scope':'separate'}]}
        e._robust_json_write(city.path('ПЭК','Москва'),data)
        r=city.comparison('Москва','delivery',['ПЭК'],'w001')
        self.assertEqual(r['comparison']['items'][0]['price'],500)
        self.assertFalse(r['service_summary']['identical'])
        self.assertEqual(r['service_summary']['different_companies'],['ПЭК'])
        data['rows'][1]['pickup']=800;e._robust_json_write(city.path('ПЭК','Москва'),data)
        self.assertTrue(city.comparison('Москва','delivery',['ПЭК'])['service_summary']['identical'])
        data['rows'][1]['pickup']=None;e._robust_json_write(city.path('ПЭК','Москва'),data)
        self.assertFalse(city.comparison('Москва','delivery',['ПЭК'])['service_summary']['identical'])

class ExportDates(unittest.TestCase):
    def test_age_comes_from_evidence_not_file_generation_time(self):
        stats=PriceDates();old=datetime.now(timezone.utc)-timedelta(days=70)
        stats.add(old.isoformat());stats.add(datetime.now(timezone.utc).isoformat());stats.add(None)
        self.assertEqual(stats.summary()['older_30_days'],1);self.assertEqual(stats.summary()['unknown'],1)
        def matrix(o,d):return [{'profile':p,'items':[{'company':'Werner','price':123,'comparison_value':123,'published_rate_per_kg':12,'captured_at':old.isoformat()}]} for p in e.COMMON_PROFILES]
        info={'created_at':e._now(),'updated_at':e._now(),'total_routes':1,'completed_routes':1,'total_checks':17,'completed_checks':17,'status':'done','mode':'saved','outcomes':{'saved':17}}
        raw=export_bytes('Москва','Казань',['Werner'],routes_override=[('Москва','Казань')],matrix_provider=matrix,collection_info=info)
        w=load_workbook(io.BytesIO(raw),data_only=True);report=dict(w['Сбор'].values)
        self.assertEqual(report['Самые ранние данные получены'],old.isoformat())
        self.assertEqual(report['Цен, полученных больше 30 дней назад (без МИН)'],28)
        self.assertEqual(report['Числовых ячеек из онлайн-ответов'],0)
        self.assertIn('Сетевые запросы не выполнялись',report['Завершение'])
        self.assertGreater(w.properties.created,old.replace(tzinfo=None));w.close()

if __name__=='__main__':unittest.main()

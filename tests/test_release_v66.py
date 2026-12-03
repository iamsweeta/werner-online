"""Real document regressions. Fixture tariffs are never runtime defaults."""
import io,json,time,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from app import v42_engine as e,city_tariffs as city,city_sources as cs,city_index,city_imports as ci,price_library as lib
from app import tariff_documents as td,baikal,v42_main as main
FIX=Path(__file__).parent/'fixtures'/'v66'

class Release66(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.ps=[patch.object(e,'RUNTIME_DIR',self.root),patch.object(e,'ROUTE_CONFIG',{})]
  for p in self.ps:p.start()
  self.client=TestClient(main.app)
 def tearDown(self):
  for t in ci._WORKERS.values():t.join(5)
  for p in reversed(self.ps):p.stop()
  self.tmp.cleanup()
 def await_preview(self,j):
  deadline=time.monotonic()+15
  while j['status']=='parsing' and time.monotonic()<deadline:time.sleep(.03);j=lib.status(j['token'])
  self.assertEqual(j['status'],'ready',j.get('message'));return j
 def test_dellin_both_text_pdfs_index_all_routes_without_ocr(self):
  for name,origin,dest,small,rate in [('dellin_spb.pdf','Санкт-Петербург','Москва',610,14.9),('dellin_moscow.pdf','Москва','Санкт-Петербург',590,15.1)]:
   with self.subTest(origin=origin),patch('app.scan_ocr.prepare',side_effect=AssertionError('text PDF must never use OCR')):
    rows,errors=lib.parse_routes((FIX/name).read_bytes(),name+"'",'ДЛ')
    self.assertEqual(len(rows),219);self.assertEqual(errors,[])
    selected=rows[(origin,dest)];self.assertEqual(selected['values']['w001']['price'],small)
    self.assertEqual(selected['values']['w100']['rate_per_kg'],rate);self.assertNotIn('w20000',selected['values'])
    self.assertEqual(selected['meta']['document_date'],'2026-11-05')
    with self.assertRaisesRegex(ValueError,'Выберите'):lib.parse_routes((FIX/name).read_bytes(),name,'ДЛ',dest)
 def test_two_pdfs_one_library_original_feed_routes_cities_and_excel(self):
  files=[(f.name,f.read_bytes()) for f in [FIX/'dellin_spb.pdf',FIX/'dellin_moscow.pdf']]
  j=self.await_preview(lib.start_many(files,'ДЛ'));self.assertEqual(len(j['routes']),438)
  self.assertEqual(set(j['city_results']),{'Москва','Санкт-Петербург'})
  r=lib.commit(j['token']);self.assertEqual(r['route_count'],438);self.assertEqual(r['city_count'],2)
  self.assertEqual(len(lib.list_files()),1)
  for origin,dest,small,rate,local in [('Москва','Санкт-Петербург',590,15.1,810),('Санкт-Петербург','Москва',610,14.9,600)]:
   response=self.client.get('/api/route-view',params={'origin':origin,'destination':dest,'profile':'w100','companies':'ДЛ'});self.assertEqual(response.status_code,200,response.text)
   rows=response.json()['matrix']['profiles'];by={row['profile']['id']:row['items'][0] for row in rows}
   self.assertEqual(by['w001']['comparison_value'],small);self.assertEqual(by['w100']['published_rate_per_kg'],rate)
   self.assertTrue(by['w100']['uploaded']);self.assertIsNone(by['w20000']['comparison_value'])
   self.assertEqual(city.comparison(origin,companies=['ДЛ'],profile='w001')['comparison']['items'][0]['price'],local)
  from app.excel_export import export_bytes
  wb=load_workbook(io.BytesIO(export_bytes('Москва','Санкт-Петербург',['ДЛ'],all_loaded=False)),data_only=True)
  self.assertEqual(wb['ДЛ']['D2'].value,590);self.assertEqual(wb['ДЛ']['N2'].value,15.1)
  self.assertIsNone(wb['ДЛ']['AF2'].value)
  lib.remove(r['id']);self.assertIsNone(city.comparison('Москва',companies=['ДЛ'],profile='w001')['comparison']['items'][0]['price'])
 def test_native_city_index_currency_and_published_magic_sheet(self):
  raw=(FIX/'voz_currencies.zip').read_bytes();r=city_index.parse_cities(raw,'price.zip','Возовоз')
  self.assertGreaterEqual(len(r),72);self.assertIn('Екатеринбург',r);self.assertIn('Казань',r)
  with zipfile.ZipFile(io.BytesIO(raw)) as z:
   foreign=next(i for i in z.namelist() if 'Казахстан' in i)
   with self.assertRaisesRegex(ValueError,'RUB'):city.parse(z.read(foreign),foreign,'Возовоз','Казань')
  m=city.parse((FIX/'magic_kazan.xlsx').read_bytes(),'price.xlsx','Мейджик','Казань')
  self.assertEqual(m['sheet'],'для размещения на сайте');self.assertEqual(m['rows'][0]['pickup'],550)
 def test_expedition_headers_all_city_sections_and_shared_boundaries(self):
  r=city_index.parse_cities((FIX/'exp_city.xlsx').read_bytes(),'price.xlsx','ЭкспедицияПлюс')
  self.assertGreaterEqual(len(r),20)
  for name,value in [('Санкт-Петербург',1300),('Казань',1100),('Екатеринбург',1500),('Абакан',1000)]:self.assertEqual(city._lookup(r[name],1,'pickup')[0],value)
  self.assertIn('районы',r['Казань']['rows'][0]['area']);self.assertNotIn('Агрыз',r)
  rows={'rows':[cs.row('до 10',100),cs.row('10-20',200),cs.row('20-50',300)]}
  self.assertEqual([city._lookup(rows,w,'pickup')[0] for w in [10,20,50]],[100,200,300])
 def test_html_city_index_reads_dom_once_and_only_explicit_city_sections(self):
  raw=(FIX.parent/'v65'/'bsk.html').read_bytes()
  with patch.object(cs,'BeautifulSoup',wraps=cs.BeautifulSoup) as dom:
   r=city_index.parse_cities(raw,'source.html','БСК')
   self.assertEqual(dom.call_count,1)
  self.assertEqual(set(r),{'Москва','Санкт-Петербург'})
  self.assertEqual(city._lookup(r['Москва'],1,'pickup')[0],1200)
  self.assertNotIn('Казань',r)
 def test_baikal_extracts_only_local_legs_and_rejects_mismatched_cargo(self):
  f=json.loads((FIX/'baikal_city.json').read_text());r=baikal.parse_city_reply(f['response'],f['request'])
  self.assertEqual(r['pickup'],2391.2);self.assertEqual(r['delivery'],2391.2);self.assertEqual(r['weight_exact'],100)
  self.assertIsNone(city._lookup({'rows':[r]},50,'pickup')[0]);self.assertEqual(city._lookup({'rows':[r]},100,'pickup')[0],2391.2)
  wrong={**f['request'],'cargo[summarycargo][weight]':'50'}
  with self.assertRaises(ValueError):baikal.parse_city_reply(f['response'],wrong)
 def test_multi_city_import_once_and_partial_refresh_keeps_original_provenance(self):
  raw=(';'.join(ci.HEADER)+'\nWerner;Москва;0;50;321;432;0.2;Тест\nWerner;Казань;0;50;654;765;0.2;Тест\n').encode()
  p=ci.start('Werner','Москва',raw=raw,filename='cities.csv');ci._WORKERS[p['token']].join(10)
  self.assertEqual(set(ci.status(p['token'])['cities']),{'Москва','Казань'});r=ci.commit(p['token'],True)
  self.assertEqual(r['city_count'],2);self.assertEqual(city.comparison('Казань',companies=['Werner'],profile='w001')['comparison']['items'][0]['price'],654)
  old={'rows':[{'weight':'100 кг','weight_exact':100,'pickup':1000}],'captured_at':'2026-01-01T00:00:00+00:00','source_file':'old.json','source_url':'https://example.test/old','sha256':'old'}
  e._robust_json_write(city.path('Байкал Сервис','Москва'),old)
  city_index.save_online('Байкал Сервис',{'Москва':{'rows':[{'weight':'50 кг','weight_exact':50,'pickup':800}],'partial_errors':['timeout']}},{'captured_at':e._now(),'source_file':'new.json','source_url':'https://example.test/new'})
  q=city.comparison('Москва',companies=['Байкал Сервис'],profile='w100')['comparison']['items'][0]
  self.assertEqual(q['price'],1000);self.assertFalse(q['online']);self.assertEqual(q['source_file'],'old.json');self.assertEqual(q['captured_at'],old['captured_at'])

if __name__=='__main__':unittest.main()

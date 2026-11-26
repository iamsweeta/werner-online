"""Version 65 regression tests. Fixture values are never application defaults."""
import io,json,os,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from app import v42_engine as e,v42_main as main,city_tariffs as city,city_imports as ci,city_sources as cs,price_library as lib
from app import document_cache as cache,online_tariffs as online
FIX=Path(__file__).parent/'fixtures'/'v65'
ROOT=Path(__file__).resolve().parent.parent

class Release65(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.patches=[patch.object(e,'RUNTIME_DIR',self.root),patch.object(e,'ROUTE_CONFIG',{})]
  for p in self.patches:p.start()
  self.client=TestClient(main.app)
 def tearDown(self):
  for thread in list(ci._WORKERS.values()):thread.join(5)
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def template(self):
  return (';'.join(ci.HEADER)+'\nWerner;Москва;0;50;111;;0.2;Тест\nWerner;Москва;50;20000;7770;8880;20;Тест\nWerner;Казань;0;20000;222;333;10;Тест\n').encode()
 def preview(self,**kw):
  r=ci.start('Werner',kw.pop('city','Москва'),**kw)
  ci._WORKERS[r['token']].join(10);r=ci.status(r['token']);self.assertEqual(r['status'],'ready',r)
  return r
 def test_native_city_parsers_keep_weight_and_amount_from_real_document(self):
  cases=[('Фортуна','fortuna_city.xlsx',15,650),('Рейл Континент','rail_msk.xls',14,520),('ЭкспедицияПлюс','exp_city.xlsx',14,1200),('Мейджик','magic_city.xlsx',19,550)]
  for c,f,n,v in cases:
   with self.subTest(company=c):
    r=cs.parse_workbook((FIX/f).read_bytes(),c,'Москва');self.assertEqual(len(r['rows']),n);self.assertEqual(r['rows'][0]['pickup'],v);self.assertTrue(r['rows'][0]['volume'])
  cases=[('Пролайн','proline.html',11,1000),('БСК','bsk.html',17,1200),('АТЭК','atec.html',13,1100),('Новая Линия','nl_city.html',13,1000),('ФастТранс','fast.html',25,600),('CTSgroup','cts_city.txt',10,1250)]
  for c,f,n,v in cases:
   with self.subTest(company=c):
    r=cs.parse_html((FIX/f).read_bytes(),c,'Москва');self.assertEqual(len(r['rows']),n);self.assertEqual(r['rows'][0]['pickup'],v)
  r=cs.parse_kit((FIX/'kit_city.pdf').read_bytes(),'Москва');self.assertEqual(r['rows'][0]['pickup'],730)
  with self.assertRaises(ValueError):cs.parse_html((FIX/'cts_city.txt').read_bytes(),'CTSgroup','Казань')
 def test_city_empty_price_is_not_copied_from_pickup(self):
  r=ci.parse_template(self.template(),'test.csv','Werner','Москва')
  self.assertIsNone(r['rows'][0]['delivery']);self.assertEqual(city._lookup(r,50,'pickup')[0],111)
  self.assertEqual(city._lookup(r,100,'delivery')[0],8880)
  self.assertIsNone(city._lookup(r,50,'delivery')[0])
 def test_strict_upper_bounds_have_no_boundary_hole(self):
  r={'rows':[cs.row('< 15',100),cs.row('< 30',200),cs.row('до 50',300)]}
  self.assertEqual(city._lookup(r,15,'pickup')[0],200)
  self.assertEqual(city._lookup(r,30,'pickup')[0],300)
  self.assertEqual(city._lookup(r,50,'pickup')[0],300)
  self.assertIsNone(city._lookup(r,51,'pickup')[0])
 def test_city_isolated_manual_prices_and_export(self):
  for c in e.COMPANIES:
   self.assertIn(c,city.SOURCES)
  r=self.client.post('/api/city/manual-price',json={'city':'Москва','company':'Werner','service':'pickup','profile':'w100','value':15})
  self.assertEqual(r.status_code,200,r.text)
  v=city.comparison('Москва',companies=['Werner']);self.assertEqual(v['comparison']['items'][0]['city_rate_per_kg'],15)
  self.assertIsNone(e.quote('Werner','Москва','Санкт-Петербург','w100')['price'])
  self.assertIsNone(city.comparison('Казань',companies=['Werner'])['comparison']['items'][0]['price'])
  r=self.client.get('/api/city/export',params={'city':'Москва','service':'pickup','companies':'Werner'})
  self.assertEqual(r.status_code,200,r.text if r.status_code!=200 else '')
  wb=load_workbook(io.BytesIO(r.content),data_only=True)
  self.assertEqual(wb.worksheets[0].max_column,3)
  self.assertTrue(any(15 in r for r in wb.worksheets[0].values))
  self.assertFalse(any('нет данных'==x for ws in wb for r in ws.values for x in r))
 def test_same_original_reused_in_multiple_cities_then_restart_and_disable(self):
  a=self.preview(raw=self.template(),filename='test.csv');r=ci.commit(a['token'],True);ident=r['id']
  self.assertEqual(ci.commit(a['token'],True),r)
  b=self.preview(city='Казань',document_id=ident);ci.commit(b['token'],True)
  self.assertEqual(len(lib.list_files()),1)
  self.assertEqual(city.comparison('Москва',companies=['Werner'],profile='w001')['comparison']['items'][0]['price'],111)
  self.assertEqual(city.comparison('Казань',companies=['Werner'],profile='w001')['comparison']['items'][0]['price'],222)
  code="from app.city_tariffs import comparison;print(comparison('Казань',companies=['Werner'],profile='w001')['comparison']['items'][0]['price'])"
  r=subprocess.run([sys.executable,'-c',code],cwd=ROOT,env={**os.environ,'TARIFF_DATA_DIR':str(self.root)},capture_output=True,text=True,check=True)
  self.assertEqual(float(r.stdout.strip()),222)
  self.client.delete('/api/price-documents/'+ident)
  self.assertIsNone(city.comparison('Москва',companies=['Werner'])['comparison']['items'][0]['price'])
 def test_city_import_requires_confirmation_and_preserves_online_on_failure(self):
  a=self.preview(raw=self.template(),filename='test.csv')
  with self.assertRaises(ValueError):ci.commit(a['token'])
  ci.commit(a['token'],True)
  e._robust_json_write(city.path('Werner','Москва'),{**e._read_json(city.path('Werner','Москва'),{}),'rows':[cs.row('до 50',999)],'captured_at':'2025-01-01','status':'ready'})
  with patch.object(city,'collect',side_effect=RuntimeError('HTTP 503')):city._work('Werner','Москва',None)
  q=city.comparison('Москва',companies=['Werner'],profile='w001')['comparison']['items'][0]
  self.assertEqual(q['price'],111);self.assertTrue(q['uploaded']);self.assertEqual(q['refresh_status'],'failed')
 def test_fastrans_all_destinations_keeps_direction(self):
  a=online.parse_fastrans((FIX/'fast.html').read_bytes(),'Москва','Санкт-Петербург')
  b=online.parse_fastrans((FIX/'fast_spb_all.html').read_bytes(),'Санкт-Петербург','Москва')
  self.assertEqual(a['w100']['rate_per_kg'],15.7);self.assertEqual(b['w100']['rate_per_kg'],16.4)
  with self.assertRaises(ValueError):online.parse_fastrans((FIX/'fast.html').read_bytes(),'Москва','Атлантида')
 def test_atec_current_site_fixed_and_weight_units(self):
  from app.atec import parse
  r=parse((FIX/'atec.html').read_bytes())
  self.assertEqual(r['w001']['price'],700);self.assertEqual(r['w050']['price'],700)
  self.assertEqual(r['w100']['rate_per_kg'],13.9)
 def test_network_errors_are_not_classified_by_transport_label(self):
  from app.network import explain_error
  for detail,code in [('curl-tls12: Operation timed out','timeout'),('curl-tls12: HTTP 503','server'),('curl-tls12: Could not resolve host','dns'),('SSLError: UNEXPECTED_EOF','tls')]:
   self.assertEqual(explain_error(detail)['code'],code,detail)
 def test_single_download_including_error_per_bulk_session(self):
  with cache.session():
   with patch('builtins.input',return_value=b'current') as read:
    self.assertEqual(cache.once(('x',),read),b'current');cache.once(('x',),read);self.assertEqual(read.call_count,1)
   with patch('builtins.input',side_effect=RuntimeError('HTTP 503')) as read:
    for _ in range(4):
     with self.assertRaises(RuntimeError):cache.once(('err',),read)
    self.assertEqual(read.call_count,1)
  with cache.session():
   with patch('builtins.input',return_value=b'new') as read:self.assertEqual(cache.once(('x',),read),b'new')
 def test_common_document_reading_does_not_exhaust_calculator_budget(self):
  with cache.session():
   cache.spend('КИТ',3600);cache.check_budget('КИТ')
   cache.spend('Байкал Сервис',3600)
   with self.assertRaisesRegex(RuntimeError,'Лимит времени'):cache.check_budget('Байкал Сервис')
 def test_voz_city_overlapping_vehicle_classes_preserve_conditions(self):
  small=cs.row('0-50',620,volume='0.1');large=cs.row('0-100',1930,volume='1.0')
  data={'rows':[small,large],'column_selection':'lowest_price_matching_weight'}
  value,source=city._lookup(data,30,'pickup')
  self.assertEqual(value,620);self.assertEqual(source['volume'],'0.1')
  self.assertEqual(city._lookup(data,100,'pickup')[0],1930)
  self.assertIsNone(city._lookup({'rows':[small,large]},30,'pickup')[0])
 def test_bulk_newline_does_not_quote_unpublished_heavy_rates_per_route(self):
  from app import v42_collectors as collectors
  source=self.root/'source.pdf';source.write_bytes(b'%PDF-test')
  dl={'status':'downloaded','path':str(source),'file':source.name,'sha256':'test-only'}
  with patch.object(collectors.carrier_catalogs,'newline_origin',return_value=('123','Москва')),\
       patch.object(collectors,'_bounded_source_download',return_value=dl),\
       patch.object(collectors,'_confirm_pdf_origin'),\
       patch.object(collectors,'_newline_pdf_values',return_value=(600,[(5000,12)],'Казань')),\
       patch('app.newline_calculator.collect_missing',return_value=({}, {}, {})) as calc,\
       patch.object(collectors,'save_live_update') as save:
   with cache.session():collectors.collect_newline('Москва','Казань')
   calc.assert_not_called();values=save.call_args.args[3]
   self.assertEqual(values['w100']['rate_per_kg'],12);self.assertNotIn('w20000',values)
   collectors.collect_newline('Москва','Казань');self.assertEqual(calc.call_count,1)
 def test_atomic_company_updates_persist_once_and_do_not_erase_other_carriers(self):
  route=('Москва','Санкт-Петербург')
  def update(c,value):
   with e.company_update_session(c,*route):
    a=e.begin_live_attempt(c,*route);e.save_live_update(c,*route,{'w001':{'kind':'exact','price':value}}, {},a);e.finish_live_attempt(c,*route,a,rows=1)
  with patch.object(e,'_robust_json_write',wraps=e._robust_json_write) as write:
   with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda args:update(*args),[('Werner',321),('КИТ',654)]))
   livewrites=[c for c in write.call_args_list if c.args[0]==e.live_path_for(*route)]
   self.assertEqual(len(livewrites),2)
  self.assertEqual(e.quote('Werner',*route,'w001')['price'],321);self.assertEqual(e.quote('КИТ',*route,'w001')['price'],654)

if __name__=='__main__':unittest.main()

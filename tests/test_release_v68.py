from copy import copy
import json,tempfile,unittest,io
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook
from app import bulk_refresh as b,v42_engine as e
from app.excel_export import export_bytes,build_workbook,SHEETS
from test_bulk_recovery_v661 import BulkRecovery

class ExportRestart(BulkRecovery):
 def test_restart_rebuilds_saved_report_once_without_collection(self):
  with self.m.db() as db:db.execute("UPDATE jobs SET export_status='running' WHERE id=?",(self.job,))
  restarted=b.BulkManager(self.root/'bulk');self.m=restarted
  with patch('app.excel_export.export_bytes',return_value=b'Workbook test'),patch('app.v42_collectors.collect_selected',side_effect=AssertionError('Must not recollect')):
   started=restarted.recover_export();self.assertIsNotNone(started)
   restarted.export_worker.join(20);self.assertEqual(restarted.status(self.job)['export_status'],'ready')
   self.assertIsNone(restarted.recover_export())
  config=json.loads(restarted._job(self.job)['config']);self.assertEqual(config['export_recovery_attempts'],1)
  with restarted.db() as db:db.execute("UPDATE jobs SET export_status='running' WHERE id=?",(self.job,))
  restarted=b.BulkManager(self.root/'bulk');self.m=restarted
  self.assertIsNone(restarted.recover_export());self.assertIsNone(restarted.export_worker)
  self.assertIn('повторно',restarted.status(self.job)['message'])
  with patch('app.excel_export.export_bytes',return_value=b'Workbook test'):
   restarted.prepare_export(self.job);restarted.export_worker.join(20)
  self.assertEqual(json.loads(restarted._job(self.job)['config'])['export_recovery_attempts'],0)

 def test_legacy_interrupted_message_is_recoverable(self):
  with self.m.db() as db:db.execute("UPDATE jobs SET export_status='error',message='Выгрузка прервана перезапуском. Повторите создание Excel.' WHERE id=?",(self.job,))
  self.m=b.BulkManager(self.root/'bulk')
  self.assertTrue(json.loads(self.m._job(self.job)['config'])['export_interrupted'])

class StreamedGrid(unittest.TestCase):
 def test_styles_headers_notes_empty_cells_and_route_count(self):
  routes=[('Москва','Казань'),('Санкт-Петербург','Москва')]
  def matrix(o,d):
   return [{'profile':p,'items':[{'company':c,'profile_id':p['id'],'price':100,'comparison_value':100,'published_rate_per_kg':12 if p['weight_kg']>=100 else None,'rate_basis':'calculated_intercity_total_divided_by_weight' if c=='Байкал Сервис' and p['weight_kg']>=100 else None,'calculated_rate_per_kg':1 if c=='Байкал Сервис' and p['weight_kg']>=100 else None,'calculation_basis':'Test quote','data_origin':'last_good'} for c in e.COMPANIES if c!='ПЭК']} for p in e.COMMON_PROFILES]
  info={'created_at':e._now(),'updated_at':e._now(),'total_routes':2,'completed_routes':2,'total_checks':34,'completed_checks':34,'status':'done','mode':'saved','outcomes':{'saved':34}}
  raw=export_bytes(*routes[0],e.COMPANIES,routes_override=routes,matrix_provider=matrix,collection_info=info)
  actual=load_workbook(io.BytesIO(raw),data_only=False)
  reference=load_workbook(e.DATA_DIR/'export_template.xlsx')
  for c in e.COMPANIES:
   name=SHEETS.get(c,c);ws=actual[name];source=reference[name if name in reference else 'ДЛ']
   self.assertEqual(ws.max_row,3,(c,ws.max_row))
   for pos in ['D1','N1','AF1','D2','N2','AF2']:
    self.assertEqual(ws[pos].number_format,source[pos].number_format,(c,pos))
    self.assertEqual(ws[pos].fill,copy(source[pos].fill),(c,pos))
    self.assertEqual(ws[pos].border,copy(source[pos].border),(c,pos))
   self.assertEqual(ws['B3'].value,routes[1][0]);self.assertEqual(ws['C3'].value,routes[1][1])
   self.assertIsNone(ws['AH2'].value)
  self.assertIsNone(actual['ПЭК']['D2'].value)
  self.assertIn('Калькулятор',actual['Байкал Сервис']['N2'].comment.text)
  self.assertTrue(actual['Графики']['E19'].value.startswith('='))
  self.assertIn('TariffOrigins',actual.defined_names)
  actual.close();reference.close()

if __name__=='__main__':unittest.main()

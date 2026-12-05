import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from app import bulk_refresh as b, v42_engine as e, data_store
from app.excel_export import validate_xlsx


class StreamingValidation(unittest.TestCase):
    def archive(self,xml,rels=None):
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('xl/worksheets/sheet1.xml',xml)
            if rels:z.writestr('xl/_rels/workbook.xml.rels',rels)
        return out.getvalue()
    def test_large_sheet_uses_streaming_not_full_tree(self):
        xml='<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'+('<row><c><v>42</v></c></row>'*50000)+'</sheetData></worksheet>'
        with patch('lxml.etree.fromstring',side_effect=AssertionError('Do not build an XML tree')):
            validate_xlsx(self.archive(xml))
    def test_missing_relationship_and_invalid_validation_still_fail(self):
        rels='<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Target="worksheets/missing.xml" Type="x"/></Relationships>'
        with self.assertRaisesRegex(ValueError,'отсутствующий'):validate_xlsx(self.archive('<worksheet/>',rels))
        xml='<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dataValidations><dataValidation type="list"><formula1>Другой!A1:A5</formula1></dataValidation></dataValidations></worksheet>'
        with self.assertRaisesRegex(ValueError,'межлистовая'):validate_xlsx(self.archive(xml))
        from lxml.etree import XMLSyntaxError
        with self.assertRaises(XMLSyntaxError):validate_xlsx(self.archive('<worksheet><broken></worksheet>'))


class BulkRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.runtime=patch.object(e,'RUNTIME_DIR',self.root);self.runtime.start()
        self.config=patch.object(e,'ROUTE_CONFIG',{});self.config.start()
        self.m=b.BulkManager(self.root/'bulk')
        with patch.object(self.m,'_launch'):self.job=self.m.start('origins',['Москва'],['Казань'])['job_id']
        with self.m.db() as db:db.execute("UPDATE jobs SET status='paused' WHERE id=?",(self.job,))
    def tearDown(self):
        if self.m.export_worker:self.m.export_worker.join(30)
        self.config.stop();self.runtime.stop();self.tmp.cleanup()
    def test_status_checks_cloud_metadata_without_downloading_workbook(self):
        with self.m.db() as db:
            config=json.loads(self.m._job(self.job)['config']);config.update(export_schema=b.EXPORT_SCHEMA,export_price_revision=e.price_revision(),export_document_revision=0)
            db.execute("UPDATE jobs SET export_status='ready',export_file=?,config=? WHERE id=?",(self.job+'/tariffs_001.xlsx',json.dumps(config),self.job))
        def materialize(path):Path(path).parent.mkdir(parents=True,exist_ok=True);Path(path).write_bytes(b'test');return Path(path)
        with patch.object(data_store,'exists',return_value=True),patch.object(data_store,'managed',side_effect=lambda p:str(p).endswith('.xlsx')),patch.object(data_store,'materialize',side_effect=materialize) as download:
            status=self.m.status(self.job);self.assertEqual(status['export_status'],'ready');download.assert_not_called()
            self.assertEqual(self.m.download(self.job).read_bytes(),b'test');download.assert_called_once()
    def test_export_failure_and_retry_keep_collection_results_and_never_fetch_prices(self):
        route=('Москва','Казань');aid=e.begin_live_attempt('Werner',*route)
        e.save_live_update('Werner',*route,{'w100':{'kind':'exact','price':1234,'rate_per_kg':12.34}}, {},aid)
        e.finish_live_attempt('Werner',*route,aid,rows=1)
        self.m._save_result(self.job,0,*route,{'company':'Werner','ok':True})
        with self.m.db() as db:before=[tuple(row) for row in db.execute('SELECT * FROM results WHERE job=?',(self.job,))]
        with patch('app.excel_export.export_bytes',side_effect=ValueError('test export failure')):
            self.m.prepare_export(self.job);self.m.export_worker.join(20)
        self.assertEqual(self.m.status(self.job)['export_status'],'error')
        with self.m.db() as db:self.assertEqual(before,[tuple(row) for row in db.execute('SELECT * FROM results WHERE job=?',(self.job,))])
        with patch('app.excel_export.export_bytes',return_value=b'test workbook'),patch.object(self.m,'collector',side_effect=AssertionError('No new collection')):
            self.m.prepare_export(self.job);self.m.export_worker.join(20)
        self.assertEqual(self.m.status(self.job)['export_status'],'ready')
        self.assertEqual(self.m.download(self.job).read_bytes(),b'test workbook')
        self.assertEqual(e.quote('Werner',*route,'w100')['published_rate_per_kg'],12.34)


if __name__=='__main__':unittest.main()

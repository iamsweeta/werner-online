"""Regression: carrier originals feed the same route pipeline as online documents."""
import unittest
from pathlib import Path
from unittest.mock import patch
from app import price_library, tariff_documents, official_documents, legacy, v42_collectors as c, document_cache

FIX=Path(__file__).parent/'fixtures'
class DocumentTests(unittest.TestCase):
    def test_south_header_wins_over_filename(self):
        raw=(FIX/'newline_south_example.pdf').read_bytes()
        parsed,errors=price_library.parse_routes(raw,'из Петербурга.pdf','Новая Линия')
        self.assertEqual(set(parsed),{('Москва','Казань'),('Москва','Самара')})
        a=parsed['Москва','Казань']
        self.assertEqual(a['values']['w100']['rate_per_kg'],21)
        self.assertEqual(a['values']['w001']['price'],750)
        self.assertNotIn('w20000',a['values'])
        self.assertEqual(a['meta']['origin_terminal'],'Москва-Юг')
        with self.assertRaises(ValueError):
            tariff_documents.parse_document(raw,'Петербург.pdf','Новая Линия','Санкт-Петербург','Казань')
        with self.assertRaises(ValueError):c._confirm_pdf_origin(raw,'Москва-Север','Новая Линия')

    def test_north_refusal_can_use_south_verified_file(self):
        path=FIX/'newline_south_example.pdf'
        reply={'status':'downloaded','file':path.name,'path':str(path),'sha256':'fixture'}
        with patch.object(c.carrier_catalogs,'newline_origin',side_effect=[('1','Москва-Север'),('2','Москва-Юг')]),patch.object(c,'_bounded_source_download',side_effect=[{'status':'failed','error':'HTTP 503'},reply]),patch.object(c,'save_live_update') as save,document_cache.session():
            c.collect_newline('Москва','Самара')
        self.assertEqual(save.call_args.args[4]['origin_terminal'],'Москва-Юг')
        self.assertEqual(save.call_args.args[3]['w100']['rate_per_kg'],24)

    def test_pek_original_xls_and_wrong_direction(self):
        raw=(FIX/'pek_branch_example.xls').read_bytes()
        parsed,_=price_library.parse_routes(raw,'прайс.xls','ПЭК')
        self.assertEqual(set(parsed),{('Москва','Казань')})
        values=parsed['Москва','Казань']['values']
        self.assertEqual(values['w100']['rate_per_kg'],22.3)
        self.assertEqual(values['w001']['price'],700)
        with self.assertRaises(ValueError):tariff_documents.parse_document(raw,'прайс.xls','ПЭК','Казань','Москва')

    def test_pek_branch_after_503(self):
        path=FIX/'pek_branch_example.xls'
        with patch.object(legacy,'DOWNLOAD_DIR',FIX),patch.object(official_documents,'fetch',side_effect=[RuntimeError('HTTP 503'),(path.read_bytes(),{'source_file':path.name})]):
            vals,meta=official_documents.collect('ПЭК','Москва','Казань')
        self.assertEqual(vals['w100']['rate_per_kg'],22.3)
        self.assertEqual(meta['source_row'],6)

    def test_only_outgoing_pek_link_for_selected_city(self):
        links='<a href="/upload/tarifi/v_g_sankt_peterburg.xls">В</a><a href="/upload/tarifi/iz_g_sankt_peterburg.xls">Из</a><a href="https://other.invalid/upload/tarifi/iz_g_sankt_peterburg.xls">X</a>'
        with patch.object(official_documents.carrier_catalogs,'catalog_bytes',return_value=links.encode()):
            self.assertEqual(official_documents._pek_branch('Санкт-Петербург'),'https://pecom.ru/upload/tarifi/iz_g_sankt_peterburg.xls')

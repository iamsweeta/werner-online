import copy
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import pek_city as p, city_tariffs as city, city_index, city_sources, v42_engine as e
from app.cities import UnpublishedTariff
from container_entrypoint import prepare_data


# Controlled responses exercise the documented contract, not production prices.
CATALOG = {'Регион': {'101': 'Москва', '202': 'Санкт-Петербург', '303': 'Московский'}}
REPLY = {'take': ['Забор груза', 'В черте города', 1234.5],
         'deliver': ['Доставка груза', 'В черте города', '2345.67'],
         'auto': ['Автоперевозка', '', 90000], 'ADD_3': ['Страхование', '', 1000]}


class PekCity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runtime = patch.object(e, 'RUNTIME_DIR', self.root); self.runtime.start()
    def tearDown(self):
        self.runtime.stop(); self.tmp.cleanup()
    def test_exact_cities_and_ambiguity(self):
        self.assertEqual(p.select_city(CATALOG, 'МСК'), '101')
        with self.assertRaises(UnpublishedTariff): p.select_city(CATALOG, 'Казань')
        with self.assertRaises(UnpublishedTariff): p.select_city({**CATALOG, 'Другой': {'404': 'Москва'}}, 'Москва')
    def test_request_pieces_and_only_city_service_prices(self):
        params, cargo = p.make_request('101', 20000)
        self.assertEqual(dict(params)['take[town]'], dict(params)['deliver[town]'])
        self.assertEqual(cargo['units'], 20)
        self.assertEqual(sum(float(v) for i, (k, v) in enumerate(params) if k.startswith('places[') and (i-4) % 7 == 4), 20000)
        r = p.parse_reply(REPLY, 20000, cargo)
        self.assertEqual(r['pickup'], 1234.5); self.assertEqual(r['delivery'], 2345.67)
        self.assertEqual(r['weight_exact'], 20000)
        self.assertIsNone(city._lookup({'rows': [r]}, 100, 'pickup')[0])
    def test_reject_error_currency_wrong_weight_and_service(self):
        _, cargo = p.make_request('101', 100)
        for mutate in ('error', 'service', 'currency', 'weight', 'volume'):
            r = copy.deepcopy(REPLY)
            r['params_request'] = {'totalWeight': 100, 'totalVolume': .5, 'calculationCurrencyCode': 810}
            if mutate == 'error': r['error'] = ['Ошибка расчета']
            elif mutate == 'service': r['take'][0] = 'Межтерминальная перевозка'
            else: r['params_request'][{'currency': 'calculationCurrencyCode', 'weight': 'totalWeight', 'volume': 'totalVolume'}[mutate]] = 999
            with self.subTest(mutate=mutate), self.assertRaises(ValueError): p.parse_reply(r, 100, cargo)
    def test_negative_bool_nan_lower_bound_and_intercity_only_never_prices(self):
        _, cargo = p.make_request('101', 100)
        for invalid in (False, -5, float('nan'), 'от 500', 0):
            with self.subTest(invalid=invalid), self.assertRaises(UnpublishedTariff):
                p.parse_reply({'take': ['Забор', '', invalid], 'auto': REPLY['auto']}, 100, cargo)
    def test_adapter_collects_exact_weights_saves_evidence_and_routes_dispatch(self):
        calls = []
        def fake(client, url, params=None):
            calls.append((url, params)); return CATALOG if url == p.TOWNS else REPLY
        with patch.object(p.PublicClient, 'get', fake):
            result, meta, raw, ext = city_sources.collect('ПЭК', 'Москва')
        self.assertEqual(len(result['rows']), 28)
        self.assertEqual(sum(url == p.TOWNS for url, _ in calls), 1)
        proof = json.loads(raw)
        self.assertEqual(proof['city_id'], '101'); self.assertEqual(ext, 'json')
        self.assertEqual(proof['quotes'][9]['cargo']['weight'], 100)
        self.assertIn('публичный калькулятор', meta['source_type'])
    def test_network_failure_stops_and_keeps_completed_weights(self):
        calls = []
        def fake(client, url, params=None):
            if url == p.TOWNS: return CATALOG
            calls.append(params)
            if len(calls) == 3: raise TimeoutError('test timeout')
            return REPLY
        with patch.object(p.PublicClient, 'get', fake):
            result, _, _, _ = p.collect_city('Москва')
        self.assertEqual(len(result['rows']), 2); self.assertEqual(len(calls), 3)
        self.assertTrue(result['partial_errors'])
    def test_partial_service_retains_other_service_original_and_date(self):
        old = {'rows': [{'weight_exact': 100, 'weight': '100 кг', 'pickup': 500, 'delivery': 600}],
               'captured_at': '2026-01-01T00:00:00+00:00', 'source_file': 'old.json', 'source_url': p.PAGE}
        e._robust_json_write(city.path('ПЭК', 'Москва'), old)
        city_index.save_online('ПЭК', {'Москва': {'rows': [{'weight_exact': 100, 'weight': '100 кг', 'pickup': 700}], 'partial_errors': ['delivery missing']}},
                               {'captured_at': e._now(), 'source_file': 'new.json', 'source_url': p.PAGE})
        data = city.status('ПЭК', 'Москва')
        a = city.city_quote('ПЭК', 'Москва', 'pickup', e.PROFILE_BY_ID['w100'], data)
        b = city.city_quote('ПЭК', 'Москва', 'delivery', e.PROFILE_BY_ID['w100'], data)
        self.assertEqual(a['price'], 700); self.assertEqual(a['source_file'], 'new.json')
        self.assertEqual(b['price'], 600); self.assertEqual(b['source_file'], 'old.json')
        self.assertEqual(b['captured_at'], old['captured_at']); self.assertFalse(b['online'])


class ContainerRestore(unittest.TestCase):
    def test_container_requires_real_mount_for_local_storage(self):
        env={'TARIFF_STORAGE':'local','TARIFF_REQUIRE_PERSISTENT_VOLUME':'1','TARIFF_DATA_DIR':'/data/tariff-app'}
        with patch('os.path.ismount',return_value=False),self.assertRaisesRegex(ValueError,'постоянный диск'):prepare_data(env)
        with patch('os.path.ismount',side_effect=lambda p:str(p)=='/data'):
            self.assertEqual(prepare_data(env),'existing')
    def test_restore_once_restart_does_not_replace_changes_and_refuses_other_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); archive = root / 'backup.zip'; target = root / 'prices'
            payload = b'{"profiles": {}}'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('routes/test.json', payload)
                z.writestr('manifest.json', json.dumps({'schema': 2, 'type': 'tariff_data_backup', 'sha256': {'routes/test.json': hashlib.sha256(payload).hexdigest()}}))
            env = {'TARIFF_STORAGE': 'local', 'TARIFF_RESTORE_ARCHIVE': str(archive), 'TARIFF_DATA_DIR': str(target)}
            self.assertEqual(prepare_data(env), 'restored')
            (target / 'routes/test.json').write_text('updated')
            self.assertEqual(prepare_data(env), 'already_restored')
            self.assertEqual((target / 'routes/test.json').read_text(), 'updated')
            archive.write_bytes(b'wrong backup')
            with self.assertRaises(ValueError): prepare_data(env)
            self.assertEqual((target / 'routes/test.json').read_text(), 'updated')
    def test_existing_directory_and_cloud_mode_are_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); archive = root / 'backup.zip'; archive.write_bytes(b'invalid')
            target = root / 'prices'; target.mkdir(); (target / 'important.json').write_text('keep')
            env = {'TARIFF_RESTORE_ARCHIVE': str(archive), 'TARIFF_DATA_DIR': str(target)}
            with self.assertRaises(ValueError): prepare_data(env)
            self.assertEqual((target / 'important.json').read_text(), 'keep')
            with self.assertRaises(ValueError): prepare_data({**env, 'TARIFF_STORAGE': 'cloud'})


class BaikalCalculatedPrices(unittest.TestCase):
    def test_saved_quote_exports_calculated_rate_with_note_and_original_total(self):
        import io
        from openpyxl import load_workbook
        from app import baikal as b
        from app.excel_export import export_bytes
        from app.tariff_model import tariff_value
        from test_baikal_v633 import fixture, request
        with tempfile.TemporaryDirectory() as temp,patch.object(e,'RUNTIME_DIR',Path(temp)),patch.object(e,'ROUTE_CONFIG',{}):
            route=('Москва','Санкт-Петербург')
            row=b.parse_reply(fixture('calculator-100'),request())
            aid=e.begin_live_attempt('Байкал Сервис',*route)
            e.save_live_update('Байкал Сервис',*route,{'w100':row},{'source_url':b.PAGE,'captured_at':e._now()},aid)
            q=e.quote('Байкал Сервис',*route,'w100')
            self.assertEqual(q['comparison_value'],3029.26)
            self.assertIsNone(q['published_rate_per_kg'])
            self.assertEqual(tariff_value(q,e.PROFILE_BY_ID['w100']),30.2926)
            self.assertIn('0.5 м³',q['calculation_basis'])
            wb=load_workbook(io.BytesIO(export_bytes(*route,['Байкал Сервис'],all_loaded=False)),data_only=True)
            try:
                cell=wb['Байкал Сервис']['N2']
                self.assertEqual(cell.value,30.2926);self.assertIn('Калькулятор',cell.comment.text)
                records=[r for r in wb['Источники'].values if r[0]=='Байкал Сервис' and r[3]=='до 100 кг']
                self.assertEqual(len(records),1);self.assertEqual(records[0][4],3029.26)
                self.assertIn('калькулятор',records[0][5]);self.assertIsNone(records[0][14])
            finally:wb.close()
            from app.v42_main import export_route
            response=export_route(*route,companies='Байкал Сервис')
            single=load_workbook(io.BytesIO(response.body),data_only=True)
            try:
                self.assertEqual(single.sheetnames,['Маршрут','Источники'])
                target=next(cells for cells in single['Маршрут'] if cells[0].value=='до 100 кг')[3]
                self.assertEqual(target.value,30.2926)
                self.assertIn('Калькулятор',target.comment.text)
                record=next(r for r in single['Источники'].values if r[1]=='до 100 кг')
                self.assertIn('калькулятор',record[2]);self.assertIn('3029.26',record[5])
            finally:single.close()
    def test_no_generic_total_or_wrong_volume_becomes_calculated_tariff(self):
        from app.baikal import calculated_weight_rate
        row={'kind':'exact','tariff_kind':'calculator_shipment','price':1234,'volume_m3':.5}
        self.assertEqual(calculated_weight_rate(row,100),12.34)
        for variant in ({**row,'kind':'lower_bound'},{**row,'tariff_kind':'fixed'},{**row,'volume_m3':9},{**row,'price':False}):
            self.assertIsNone(calculated_weight_rate(variant,100))
        self.assertIsNone(calculated_weight_rate(row,50))


if __name__ == '__main__': unittest.main()

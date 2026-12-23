from unittest import TestCase
from unittest.mock import patch
from app import pek,pek_city,official_documents,v42_engine as engine

class FallbackTests(TestCase):
    def test_no_city_fees_or_wrong_cargo(self):
        params={'totalWeight':100,'totalVolume':.5,'calculationCurrencyCode':810}
        cargo={'weight':100,'volume':.5}
        data={'params_request':params,'take':['Забор','',700],'auto':['Автоперевозка','',2500]}
        self.assertEqual(pek.auto_amount(data,cargo),2500)
        for override in [{'auto':data['take']},{'error':['Ошибка']},{'params_request':dict(params,totalWeight=99)},{'auto':None}]:
            with self.assertRaises(ValueError):pek.auto_amount(dict(data,**override),cargo)

    def test_503_then_calculator(self):
        def answer(client,url,params):
            self.assertEqual(dict(params)['deliver[town]'],'23')
            self.assertEqual(dict(params)['take[town]'],'11')
            parts=[float(v) for k,v in params if k.startswith('places')]
            return {'params_request':{'totalWeight':sum(parts[4::7]),'totalVolume':sum(parts[3::7]),'calculationCurrencyCode':810},
                    'auto':['Автоперевозка','',1777],'deliver':['Доставка','',1200]}
        with patch.object(pek,'saved_book',return_value=None),patch.object(official_documents,'collect',side_effect=RuntimeError('503')),patch.object(pek_city.PublicClient,'towns',return_value={'r':{'11':'Москва','23':'Казань'}}),patch.object(pek_city.PublicClient,'get',answer):
            values,meta=pek.collect_route('Москва','Казань',lambda:False)
        self.assertEqual(len(values),28)
        self.assertEqual(values['w005']['price'],1777)
        packs=({'_manual':{}},{'profiles':{'w100':{'ПЭК':values['w100']}}},{})
        result=engine._route_quote('ПЭК','Москва','Казань','w100',packs)
        self.assertEqual(result['calculated_rate_per_kg'],17.77)
        self.assertIsNone(result['published_rate_per_kg'])

    def test_book_reuse_verified_direction_and_freshness(self):
        from pathlib import Path
        import hashlib
        f=Path(__file__).parent/'fixtures'/'pek_branch_example.xls'
        row={'source_file':f.name,'source_url':'https://pecom.ru/upload/tarifi/iz_g_moskva.xls',
             'sha256':hashlib.sha256(f.read_bytes()).hexdigest(),'captured_at':engine._now()}
        def state(o,d):
            return {'profiles':{'w001':{'ПЭК':row}}} if d=='Санкт-Петербург' else {}
        with patch.object(engine,'_live_pack',state),patch('app.data_store.materialize',return_value=f):
            values,meta=pek.saved_book('Москва','Казань')
            self.assertIsNone(pek.saved_book('Казань','Москва'))
            row['sha256']='bad'
            self.assertIsNone(pek.saved_book('Москва','Казань'))
        item=dict(values['w100'],attempt_id='a',captured_at=row['captured_at'])
        packs=({'_manual':{}},{'profiles':{'w100':{'ПЭК':item}},'companies':{'ПЭК':{'current_attempt_id':'a','attempt_status':'partial'}}},{})
        result=engine._route_quote('ПЭК','Москва','Казань','w100',packs)
        self.assertFalse(result['online'])
        self.assertEqual(result['published_rate_per_kg'],22.3)

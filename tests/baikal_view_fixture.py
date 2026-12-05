"""Captured public calculator response -> engine -> API, without network."""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import baikal as b, v42_engine as e, v42_main as main
from test_baikal_v633 import fixture, request

with tempfile.TemporaryDirectory() as temp, patch.object(e, 'RUNTIME_DIR', Path(temp)), patch.object(e, 'ROUTE_CONFIG', {}):
    client = TestClient(main.app)
    route = {'origin': 'Москва', 'destination': 'Санкт-Петербург', 'companies': 'Байкал Сервис', 'profile': 'w100'}
    value = b.parse_reply(fixture('calculator-100'), request())
    small = fixture('calculator-100'); small['transport']['auto']['cargo']['description'] = 'Мест 1, вес 1 кг, объем 0.005 м³'
    small['transport']['auto']['cargo']['services'][0]['cost'] = 500
    values = {'w100': value, 'w001': b.parse_reply(small, request(1))}
    aid = e.begin_live_attempt('Байкал Сервис', route['origin'], route['destination'])
    e.save_live_update('Байкал Сервис', route['origin'], route['destination'], values, {'source_url': b.PAGE, 'captured_at': e._now(), 'source_type': 'Официальный публичный калькулятор Байкал Сервис'}, aid)
    print(json.dumps({'options': client.get('/api/options', params={**route, 'include_status': 'false'}).json(),
                      'view': client.get('/api/route-view', params=route).json()}, ensure_ascii=False))

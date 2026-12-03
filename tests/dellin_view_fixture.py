"""Real uploaded DL PDF -> API payloads used by the browser regression."""
import json,tempfile
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import v42_engine as e,v42_main as main,document_imports as imports,price_library as lib

with tempfile.TemporaryDirectory() as temp,patch.object(e,'RUNTIME_DIR',Path(temp)),patch.object(e,'ROUTE_CONFIG',{}):
    c=TestClient(main.app)
    route={'origin':'Санкт-Петербург','destination':'Москва','companies':'ДЛ','profile':'w100'}
    options=c.get('/api/options',params={**route,'include_status':'false'}).json()
    before=c.get('/api/route-view',params=route).json()
    preview=imports.preview((Path(__file__).parent/'fixtures/v66/dellin_spb.pdf').read_bytes(),"pricelist.pdf'",'ДЛ',route['origin'],route['destination'])
    receipt=imports.commit(preview['token'])
    after=c.get('/api/route-view',params=route).json()
    print(json.dumps({'options':options,'before':before,'after':after,'preview':preview,'receipt':receipt,'files':lib.list_files()},ensure_ascii=False))

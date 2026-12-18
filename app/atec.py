"""АТЭК's current public tariff form. No legacy-domain or bundled-price fallback."""
import hashlib,json,re
from bs4 import BeautifulSoup
from urllib.parse import urljoin,urlsplit
from .cities import normalize_city,UnpublishedTariff
from .online_tariffs import fetch,values_from_tiers,bounds,text,number
from .network import post_form

PAGE='https://atec-logistic.ru/tariffs/'

def route_document(origin,destination):
    origin=normalize_city(origin);destination=normalize_city(destination)
    raw,meta=fetch('АТЭК',origin,destination,PAGE)
    from .tariff_documents import html_tree
    soup=html_tree(raw);node=soup.select_one('[data-tariff-routes-json]')
    if node is None:raise ValueError('АТЭК: не найден справочник действующих направлений')
    routes=json.loads(node.get_text())
    matches=[r for r in routes if normalize_city(r.get('originLabel'))==origin and normalize_city(r.get('destinationLabel'))==destination]
    if len(matches)!=1:raise UnpublishedTariff(f'АТЭК: направление {origin} → {destination} отсутствует в опубликованном прайсе')
    route=matches[0];form=soup.select_one('[data-tariff-form]')
    fields={n.get('name'):n.get('value','') for n in form.select('input[name]')} if form else {}
    if fields.get('tariffs_ot')==route['origin'] and fields.get('tariffs_do')==route['destination']:
        return raw,{**meta,'route_verified':True}
    config='\n'.join(n.get_text() for n in soup.select('script'))
    endpoint=re.search(r'formsUrl\s*:\s*"([^"]+)"',config)
    if not endpoint or not form:raise ValueError('АТЭК: изменился адрес формы тарифа')
    url=urljoin(PAGE,json.loads('"'+endpoint[1]+'"'))
    if urlsplit(url).hostname!=urlsplit(PAGE).hostname:raise ValueError('АТЭК: форма ведёт на другой сайт')
    fields.update(tariffs_ot=route['origin'],tariffs_do=route['destination'],form_id=form.get('id'))
    reply=post_form(url,fields,referer=PAGE);data=json.loads(reply.content)
    if data.get('status')!='succes' or not isinstance(data.get('data'),str):raise ValueError('АТЭК: форма не вернула тариф выбранного направления')
    raw=data['data'].encode()
    from . import legacy
    digest=hashlib.sha256(raw).hexdigest();name='atec-'+digest[:20]+'.html'
    legacy.DOWNLOAD_DIR.mkdir(parents=True,exist_ok=True);(legacy.DOWNLOAD_DIR/name).write_bytes(raw)
    # Save the exact form response and selection, not the default-page prices.
    return raw,{**meta,'source_url':url,'source_file':name,'sha256':digest,'route_verified':True,'request_fields':fields}

def parse(raw):
    soup=BeautifulSoup(raw,'lxml');section=soup.select_one('.tariff-matrix--interterminal')
    if section is None:raise ValueError('АТЭК: межтерминальная таблица не найдена')
    rows={text(r.find('th')):[text(c) for c in r.find_all('td',recursive=False)] for r in section.select('tr')}
    headers=rows.get('Весовой груз, кг',[]);prices=rows.get('Межтерминальная перевозка',[])
    if not headers or len(headers)!=len(prices):raise ValueError('АТЭК: изменились весовые колонки')
    fixed=[];tiers=[];previous=0
    for h,p in zip(headers,prices):
        lo,hi=bounds(h);lo=max(previous,lo)
        # Subsequent intervals exclude their previous upper limit.
        if lo:lo+=1e-7
        m=re.fullmatch(r'([\d\s.,]+)\s*₽\s*(/кг)?',p)
        if not m:raise ValueError('АТЭК: не подтверждены цена и единица измерения')
        (tiers if m[2] else fixed).append((lo,hi,number(m[1])));previous=hi
    return values_from_tiers(tiers,fixed=fixed,minimum=min(v for _,_,v in fixed) if fixed else None)

def collect(origin,destination):
    raw,meta=route_document(origin,destination)
    return parse(raw),meta

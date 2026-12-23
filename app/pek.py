"""Strict, bounded-memory reader for the current official PEK workbook."""
from __future__ import annotations
import hashlib
import math
import re
import threading
from collections import OrderedDict
from openpyxl import load_workbook
from .cities import normalize_city,UnpublishedTariff
from .online_tariffs import number,norm,values_from_tiers
from .source_conditions import tax_basis

_CACHE=OrderedDict()
_LOCK=threading.Lock()

def parse_route(path,origin,destination):
    origin=normalize_city(origin);destination=normalize_city(destination)
    from .document_cache import once
    stamp=path.stat()
    digest=once(('pek-hash',str(path),stamp.st_mtime_ns,stamp.st_size),lambda:hashlib.sha256(path.read_bytes()).hexdigest())
    key=(digest,origin)
    with _LOCK:
        cached=_CACHE.get(key)
        if cached is None:
            cached=once(('pek-index',key),lambda:_read_origin(path,origin))
            _CACHE[key]=cached
            while len(_CACHE)>4:_CACHE.popitem(last=False)
        else:_CACHE.move_to_end(key)
    return _quote(cached,destination)


def _quote(cached,destination):
    found=cached.get(destination,[])
    if not found:raise UnpublishedTariff('ПЭК: нет строки выбранного направления в Excel')
    if len(found)!=1:raise ValueError('ПЭК: повторяется направление с неоднозначными ценами')
    row_no,row,columns,mi,conditions=found[0]
    def price(i):
        if i>=len(row) or norm(row[i]) in ('','-','—','–','по запросу','нет'):return None
        try:return number(re.sub(r'\s*(?:руб\.?|₽)$','',norm(row[i])))
        except ValueError:return None
    minimum=price(mi)
    tiers=[];fixed=[]
    for i,small,lo,hi in columns:
        v=price(i)
        if v is not None:(fixed if small else tiers).append((lo,hi,v))
    if not tiers and not fixed:raise UnpublishedTariff('ПЭК: нет числовых тарифов в строке')
    if minimum is None and tiers:
        # Without a floor the published rate is valid but a calculated
        # shipment amount cannot be confirmed.
        if not fixed:raise ValueError('ПЭК: отсутствует минимальная плата в строке '+str(row_no))
        tiers=[]
    values=values_from_tiers(tiers,fixed=fixed,minimum=minimum)
    return values,{**conditions,'source_row':row_no,'route_verified':True,
        'calculation_basis':'ПЭК · '+conditions['sheet']+' · строка '+str(row_no)+'. Фиксированный тариф малого груза, далее максимум из минимальной платы и веса × ставки. Без дополнительных услуг.'}


def _header(rows):
    from .cities import city_names,city_pattern
    from .legacy_backend import _strict_weight_range
    previous=[]
    for n,row in enumerate(rows,1):
        if n>85:break
        names=[re.sub(r'[\s–—-]+',' ',norm(v)).strip(' .:') for v in row]
        dst=[i for i,v in enumerate(names) if v in {'город получатель','город получения','город назначения','пункт назначения','куда','город доставки','пункт получения','город назначения груза','получатель'}]
        src=[i for i,v in enumerate(names) if v in {'город отправитель','город отправления','пункт отправления','откуда','отправитель','город отправки'}]
        if not dst and not src:dst=[i for i,v in enumerate(names) if v in {'город','город филиала'}]
        if len(dst)==1 and len(src)<=1 and previous:
            dest=dst[0];dep=src[0] if src else None
            if dep is None:
                title=' '.join(str(v) for r in previous for v in r if v)
                cities=[c for c in city_names() if re.search(r'\bиз\s+(?:филиала\s+)?(?:г(?:орода)?\.?\s*)?[«"]?'+city_pattern(c)+r'(?=\s|[»,.;"]|$)',title,re.I)]
                if len(cities)!=1:return None
                branch=cities[0]
            else:branch=None
            for group in reversed(previous[-3:]):
                labels=[norm(v).replace('₽','руб') for v in group]
                minimums=[i for i,v in enumerate(labels) if 'мин' in v and 'руб' in v and i>dest]
                if len(minimums)!=1:continue
                mi=minimums[0]
                rates=[i for i,v in enumerate(labels) if i>mi and 'руб' in v and re.search(r'(?:1\s*|за\s+|/\s*)кг\b',v)]
                fixed=[i for i,v in enumerate(labels) if dest<i<mi and 'руб' in v and not re.search(r'км|м³|м3|за 1 кг',v)]
                if not rates or not fixed:continue
                columns=[]
                for start,end,small in [(fixed[0],mi,True),(rates[0],len(row),False)]:
                    last=0
                    for i in range(start,end):
                        label=norm(row[i]) if i<len(row) else ''
                        if 'кг' not in label:break
                        label=re.sub(r'(\d)\s*кг\s*(?=до\b|[-–—])',r'\1 ',label)
                        if not re.search(r'кг\s*(?:и более|и выше|\+)',label):
                            label=label.split('кг')[0].strip()+' кг'
                        limits=_strict_weight_range(re.sub(r'^от\s+([\d ]+)\s+до\s+',r'\1-',label))
                        if not limits:raise ValueError('ПЭК: непонятная граница веса '+label)
                        low,high=limits
                        if high is None:high=math.inf
                        if high<=last or (low and low<last):raise ValueError('ПЭК: пересекающиеся весовые диапазоны')
                        if not low and (last or not small):
                            low=math.nextafter(last or columns[-1][3],math.inf) if columns else 0
                        if low>high:raise ValueError('ПЭК: границы веса не согласованы')
                        columns.append((i,small,low,high));last=high
                if any(c[1] for c in columns) and any(not c[1] for c in columns):
                    return n,dep,dest,branch,columns,mi,previous
        previous.append(row)


def _records(sheets):
    from .tariff_documents import dated
    for title,source in sheets:
        rows=iter(source);layout=_header(rows)
        if not layout:continue
        n,dep,dest,branch,columns,mi,header=layout
        text='\n'.join(' '.join(str(v or '') for v in r) for r in header)
        meta={'tax_basis':tax_basis(text),'document_date':dated(text),'sheet':title}
        for no,row in enumerate(rows,n+1):
            if len(row)<=max(mi,dest,dep or 0) or not row[dest]:continue
            o=branch if dep is None else normalize_city(str(row[dep] or '').strip(' *'))
            d=normalize_city(str(row[dest]).strip(' *'))
            if o and d and o!=d:yield o,d,(no,row,columns,mi,meta)


def _index(sheets,origin):
    routes={}
    for o,d,entry in _records(sheets):
        if o==origin:routes.setdefault(d,[]).append(entry)
    if not routes:raise UnpublishedTariff('ПЭК: в Excel нет подтверждённого раздела перевозки из '+origin)
    return routes


def _read_origin(path,origin):
    with path.open('rb') as f:signature=f.read(8)
    if signature.startswith(bytes.fromhex('d0cf11e0')):
        from .tariff_documents import workbook_rows
        return _index(workbook_rows(path.read_bytes()),origin)
    from io import BytesIO
    wb=load_workbook(path if path.suffix.lower()==".xlsx" else BytesIO(path.read_bytes()),read_only=True,data_only=True)
    try:return _index(((ws.title,ws.iter_rows(max_col=40,values_only=True)) for ws in wb),origin)
    finally:wb.close()


def uploaded(raw):
    from .tariff_documents import workbook_rows,parsed_once
    from .cities import route_supported
    def read():
        result={}
        for o,d,entry in _records(workbook_rows(raw)):
            if route_supported(o,d):result.setdefault(o,{}).setdefault(d,[]).append(entry)
        return result
    return parsed_once('pek-routes',raw,read)


def parse_bytes(raw,origin,destination):
    data=uploaded(raw)
    if not data:raise ValueError('ПЭК: нужен Excel «Тарифы на услуги перевозки» или «Из филиала» с городами и ставками в рублях. Проверьте раздел и направление.')
    values,meta=_quote(data.get(normalize_city(origin),{}),normalize_city(destination))
    return values,dict(meta,parser='ПЭК · таблица межтерминальных перевозок')


def auto_amount(reply, cargo):
    """Only direct, terminal-to-terminal road transport, never door services."""
    if not isinstance(reply,dict) or any(reply.get(k) for k in ('error','errors','Error','hasError')):
        raise ValueError('ПЭК не подтвердил автоперевозку')
    echo=reply.get('params_request')
    if not isinstance(echo,dict) or str(echo.get('calculationCurrencyCode')) not in ('643','810'):
        raise ValueError('ПЭК: не подтверждена валюта')
    for key,field in [('totalWeight','weight'),('totalVolume','volume')]:
        if not math.isclose(number(echo.get(key)),cargo[field],rel_tol=1e-5,abs_tol=1e-6):
            raise ValueError('ПЭК: другие параметры груза')
    auto=reply.get('auto')
    if isinstance(auto,list) and len(auto)==1:auto=auto[0]
    if not isinstance(auto,list) or len(auto)!=3 or not isinstance(auto[0],str):
        raise ValueError('ПЭК: нет отдельной стоимости автоперевозки')
    label=norm(auto[0])
    if not re.search('авто|перевозк|межтерминальн',label) or re.search('забор|адрес|страх|упаков|авиа|надбав|скидк|сбор за',label):
        raise ValueError('ПЭК: неоднозначная услуга')
    return round(number(auto[2]),2)


def calculator(origin,destination,missing,should_stop):
    from . import pek_city as api
    from datetime import datetime
    import time
    deadline=time.monotonic()+65
    rows={};errors=[]
    with api.PublicClient(timeout=8) as client:
        towns=client.towns()
        dep,arr=(api.select_city(towns,c) for c in (origin,destination))
        if dep==arr:raise ValueError('ПЭК: совпали коды филиалов')
        failed=0
        for p in missing:
            left=deadline-time.monotonic()
            if left<1 or should_stop():break
            client.timeout=min(8,left)
            weight=p['weight_kg']
            params,cargo=api.make_request(dep,weight)
            params=[(k,arr if k=='deliver[town]' else v) for k,v in params if k not in ('take[moscow]','deliver[moscow]')]
            try:
                reply=client.get(api.ENDPOINT,params)
                price=auto_amount(reply,cargo)
            except ValueError as exc:
                errors.append(str(exc));failed+=1
                if failed>=3:break
                continue
            except Exception:
                errors.append('ПЭК: калькулятор недоступен');break
            failed=0
            rows[p['id']]={'kind':'exact','tariff_kind':'calculator_shipment','price':price,
                'volume_m3':cargo['volume'],'source_url':api.PAGE,'source_type':'Калькулятор ПЭК',
                'captured_at':datetime.now().astimezone().isoformat(timespec='seconds'),
                'source_file':None,'sha256':None,'document_date':None,'source_row':None,
                'transport':'requests','tax_basis':'См. калькулятор ПЭК',
                'calculation_basis':f'ПЭК, авто, терминал {origin} ({dep}) → {destination} ({arr}), {weight:g} кг, {cargo["volume"]:g} м³, мест: {cargo["units"]}. Сумма: {price:g} ₽ без городских услуг.'}
    if not rows:raise ValueError(errors[0] if errors else 'ПЭК: расчёт остановлен')
    return rows


def saved_book(origin,destination):
    """Reuse a previously downloaded workbook, never a price from another pair."""
    from . import v42_engine as e, data_store, document_cache, official_documents
    from pathlib import Path
    def books():
        result=[]
        for a,b in [('Москва','Санкт-Петербург'),('Санкт-Петербург','Москва')]:
            live=e._live_pack(a,b)
            result.extend(r['ПЭК'] for r in live.get('profiles',{}).values() if r.get('ПЭК'))
        return sorted(result,key=lambda r:e.age_seconds(r.get('captured_at')))
    seen=set()
    for row in document_cache.once(('pek-archive',),books):
        name=row.get('source_file') or ''
        digest=row.get('sha256')
        if not digest or digest in seen or not row.get('captured_at'):continue
        if Path(name).name!=name or Path(name).suffix.lower() not in {'.xls','.xlsx'}:continue
        if not re.fullmatch(r'https://(?:www[.])?pecom[.]ru/upload/tarifi/[^/?]+[.]xlsx?(?:[?].*)?',row.get('source_url') or '',re.I):continue
        seen.add(digest)
        try:
            def verified():
                path=data_store.materialize(e.RUNTIME_DIR/'downloads'/name)
                if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:raise ValueError('Хеш файла не совпадает')
                return path
            path=document_cache.once(('pek-local',digest),verified)
            prices,parsed=parse_route(path,origin,destination)
            official_documents._check_current_document(parsed)
        except Exception:continue
        existing=e._live_pack(origin,destination).get('profiles',{})
        prices={k:dict(v,archive_only=True) for k,v in prices.items() if not existing.get(k,{}).get('ПЭК',{}).get('price')}
        if not prices:return None
        meta={k:row[k] for k in ('captured_at','source_file','source_url','sha256')}
        return prices,dict(meta,**parsed,origin=origin,destination=destination,archive_only=True,
            source_type='Сохранённый Excel ПЭК',partial_errors=['ПЭК: использован сохранённый прайс от '+row['captured_at'][:10]])
    return None


def collect_route(origin,destination,should_stop):
    from . import official_documents,document_cache
    from .v42_engine import COMMON_PROFILES
    error="ПЭК: нет цен в документе"
    try:
        values,meta=official_documents.collect('ПЭК',origin,destination)
    except (ValueError,RuntimeError,OSError) as exc:
        if document_cache.active():
            archive=None if should_stop() else saved_book(origin,destination)
            if archive:return archive
            raise
        error=str(exc)
        values={};meta={'origin':origin,'destination':destination}
    missing=[p for p in COMMON_PROFILES if not p.get('is_minimum_profile') and p['id'] not in values]
    if missing and not document_cache.active() and not should_stop():
        try:
            extra=calculator(origin,destination,missing,should_stop)
            if not values:
                first=next(iter(extra.values()))
                meta.update({k:first[k] for k in ('source_url','source_type','captured_at','calculation_basis')})
            values.update(extra)
        except Exception as exc:
            if not values and not should_stop():
                archive=saved_book(origin,destination)
                if archive:return archive
            if not values:raise RuntimeError(error+' Калькулятор ПЭК: '+str(exc).split(' В «Прайсы')[0][:150]) from exc
    gaps=[p['range_weight'] for p in missing if p['id'] not in values]
    if gaps:meta['partial_errors']=['ПЭК: '+', '.join(gaps)]
    return values,meta

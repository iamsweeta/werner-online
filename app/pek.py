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
    routes,group,header,conditions=cached
    found=routes.get(destination,[])
    if not found:raise UnpublishedTariff('ПЭК: нет строки выбранного направления в свежем XLSX')
    if len(found)!=1:raise ValueError('ПЭК: повторяется направление с неоднозначными ценами')
    row_no,row=found[0];tiers=[];fixed=[];active=''
    from .legacy_backend import _strict_weight_range
    minimum=number(row[8]) if row[8] not in ('',None) else None
    for i in range(3,21):
        if group[i]:active=norm(group[i])
        if i==8:continue
        limits=_strict_weight_range(str(header[i] or ''))
        if not limits:raise ValueError('ПЭК: не распознан весовой заголовок')
        target=tiers if i>=9 else fixed
        # A column labelled 'до 200 кг' starts above the preceding upper
        # boundary even when that earlier cell has no number.
        low,high=limits[0] or 0,limits[1] if limits[1] is not None else math.inf
        if not low and i not in (3,9):low=math.nextafter(previous,math.inf)
        previous=high
        if row[i] in ('',None,'-','—','–'):continue
        target.append((low,high,number(row[i])))
    if not tiers and not fixed:raise UnpublishedTariff('ПЭК: строка не содержит числовых тарифов')
    values=values_from_tiers(tiers,fixed=fixed,minimum=minimum)
    return values,{**conditions,'source_row':row_no,'route_verified':True,
                   'calculation_basis':'Фиксированный тариф малого груза с ограничением объёма по прайсу; далее max(минимальная плата, вес × ₽/кг). Допуслуги не включены.'}

def _header(rows):
    # The published file can be renamed and can have additional introductory
    # rows. Verify both city columns, shipment/minimum/kg blocks and currency.
    preamble=[]
    for i,row in enumerate(rows,1):
        preamble.append(row)
        city=lambda j:re.sub(r'[\s–—-]+',' ',norm(row[j])).strip()
        if i>=2 and len(row)>=21 and city(1)=='город отправитель' and city(2)=='город получатель':
            group=preamble[-2]
            if len(group)<21 or not all('руб' in norm(group[k]) for k in (3,8,9)):return None
            if 'мин' not in norm(group[8]) or not re.search(r'1\s*кг',norm(group[9])):return None
            if any(not re.search(r'кг',norm(row[k])) for k in [3,4,5,6,7,9,10]):return None
            return preamble
        if i>=65:break
    return None


def _index(sheets,origin):
    from .tariff_documents import dated
    matches=[]
    for title,source in sheets:
        rows=iter(source);preamble=_header(rows)
        if not preamble:continue
        group,header=preamble[-2:]
        routes={}
        for row_no,row in enumerate(rows,len(preamble)+1):
            if len(row)>=21 and normalize_city(row[1])==origin:
                routes.setdefault(normalize_city(row[2]),[]).append((row_no,row))
        if not routes:continue
        text='\n'.join(' '.join(str(v or '') for v in r) for r in preamble)
        matches.append((routes,group,header,{'tax_basis':tax_basis(' '.join(str(v or '') for v in group)),
                                            'document_date':dated(text),'sheet':title}))
    if not matches:raise UnpublishedTariff('ПЭК: нет подтверждённого раздела перевозки с отправлением из '+origin)
    if len(matches)!=1:raise ValueError('ПЭК: найдено несколько подходящих таблиц перевозки. Выберите один прайс.')
    return matches[0]


def _read_origin(path,origin):
    wb=load_workbook(path,read_only=True,data_only=True)
    try:return _index(((ws.title,ws.iter_rows(max_col=21,values_only=True)) for ws in wb),origin)
    finally:wb.close()


def parse_bytes(raw,origin,destination):
    from .tariff_documents import workbook_rows,parsed_once
    key=('pek-upload',normalize_city(origin))
    cached=parsed_once(key,raw,lambda:_index(workbook_rows(raw),normalize_city(origin)))
    values,meta=_quote(cached,normalize_city(destination))
    return values,dict(meta,parser='ПЭК · таблица межтерминальных перевозок')

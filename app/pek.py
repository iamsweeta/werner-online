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
        return number(re.sub(r'\s*(?:руб\.?|₽)$','',norm(row[i])))
    minimum=price(mi)
    tiers=[];fixed=[]
    for i,small,lo,hi in columns:
        v=price(i)
        if v is not None:(fixed if small else tiers).append((lo,hi,v))
    if not tiers and not fixed:raise UnpublishedTariff('ПЭК: нет числовых тарифов в строке')
    if minimum is None and tiers:
        # Without a floor the published rate is valid but a calculated
        # shipment amount cannot be confirmed.
        raise ValueError('ПЭК: отсутствует минимальная плата в строке '+str(row_no))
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
        dst=[i for i,v in enumerate(names) if v in {'город получатель','город получения','город назначения','пункт назначения','куда','город доставки'}]
        src=[i for i,v in enumerate(names) if v in {'город отправитель','город отправления','пункт отправления','откуда'}]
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
    if path.suffix.lower()=='.xls':
        from .tariff_documents import workbook_rows
        return _index(workbook_rows(path.read_bytes()),origin)
    wb=load_workbook(path,read_only=True,data_only=True)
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

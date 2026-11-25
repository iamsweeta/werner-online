"""City pickup/delivery tariffs from official documents, separate from intercity prices.

Preserve the carrier's weight, volume and dimensional columns. A local service
is never inferred from an interterminal quote or treated as two address legs.
"""
from __future__ import annotations
import hashlib,io,json,re,threading,uuid
from datetime import date
from pathlib import Path
from . import v42_engine as e,data_store
from .cities import city_names,city_pattern,normalize_city
from .tariff_documents import workbook_rows,pdf_reader,dated,normalize_filename
from .source_conditions import tax_basis
from .business_time import tariff_today

SOURCES={
    'Werner':'https://wernerus.ru/clients/prices/',
    'Главтрасса':'https://glavtrassa.ru/clients/prices/',
    'ДЛ':'https://www.dellin.ru/documents/',
    'Возовоз':'https://vozovoz.ru/tariffs/',
}
_LOCK=threading.RLock();_WORKERS={}


def clean(value):return ' '.join(str(value or '').replace('\u00a0',' ').split())

def number(value):
    from .online_tariffs import number as n
    try:return n(value)
    except ValueError:return None


def validate(company,city):
    city=normalize_city(city)
    if company not in SOURCES:raise ValueError('Выберите компанию с подключённым городским прайсом')
    if city not in city_names():raise ValueError('Выберите город из списка')
    return city


def path(company,city):
    key=hashlib.sha256(json.dumps([company,city],ensure_ascii=False).encode()).hexdigest()[:32]
    return e.RUNTIME_DIR/'city'/(key+'.json')


def options():return {'cities':city_names(),'companies':[{'id':c,'label':e.COMPANY_LABELS[c],'source_url':u} for c,u in SOURCES.items()]}


def status(company,city):
    city=validate(company,city)
    result=e._read_json(path(company,city),{})
    result={'company':company,'city':city,'rows':[],'status':'idle','source_url':SOURCES[company],**result}
    with _LOCK:
        if result['status']=='running' and not _WORKERS.get((company,city),None):
            result.update(status='interrupted',message='Загрузка прервана перезапуском. Сохранённые цены показаны; повторите обновление.')
    return result


def parse_fixed_workbook(raw,company,city):
    domain='wernerus.ru' if company=='Werner' else 'glavtrassa.ru'
    matches=[]
    for title,rows in workbook_rows(raw):
        rows=list(rows);intro='\n'.join(' '.join(clean(v) for v in r) for r in rows[:12])
        if domain not in intro.lower() or not re.search(r'забор\s*/\s*доставка',intro,re.I):continue
        start=next((i for i,r in enumerate(rows) if clean(r[0]).lower()=='вес (кг)'),None)
        if start is None or start<1:continue
        volume=rows[start+1];pallets=rows[start+2];dims=rows[start-1]
        # Stop at the next service table: later city rows contain out-of-city
        # mileage / unloading costs and must not be confused with this tariff.
        end=next((i for i in range(start+3,len(rows)) if not clean(rows[i][0]) or 'выезд' in clean(rows[i][0]).lower()),len(rows))
        found=[(i,r) for i,r in enumerate(rows[start+3:end],start+3) if normalize_city(r[0])==city]
        if len(found)!=1:continue
        i,row=found[0];result=[]
        for col in range(1,min(len(row),len(rows[start]))):
            weight=clean(rows[start][col]);cost=number(row[col])
            if not weight or cost is None:continue
            if not re.fullmatch(r'до\s+\d+(?:[.,]\d+)?',weight,re.I):raise ValueError('Изменился весовой заголовок городского прайса')
            result.append({'weight':weight,'volume':clean(volume[col]),'dimensions':clean(dims[col]),
                'pallets':clean(pallets[col]),'pickup':cost,'delivery':cost,'source_row':i+1,'source_column':col+1})
        if result:matches.append({'rows':result,'sheet':title,'document_date':dated(intro),'tax_basis':tax_basis(intro),
            'conditions':'Забор или доставка — один участок между адресом и терминалом. Все ограничения столбца (вес, объём, габариты и паллеты) учитываются совместно. Въезд в специальные зоны, выезд за город и дополнительные услуги оплачиваются отдельно.'})
    if len(matches)!=1:raise ValueError(f'{company}: в первой таблице забора/доставки нет однозначной строки города {city}')
    return matches[0]


def parse_vozovoz(raw,city):
    matches=[]
    for title,rows in workbook_rows(raw):
        if clean(title).lower()!='тарифы на доставку':continue
        rows=list(rows);start=next((i for i,r in enumerate(rows) if any(clean(v).lower()=='вес, кг' for v in r)),None)
        if start is None:continue
        candidates=[(i,r) for i,r in enumerate(rows) if any(normalize_city(v)==city for v in r[:3])
            and any('автодоставка по городу, руб' in clean(v).lower() for v in r[:4])]
        if len(candidates)!=1:continue
        i,row=candidates[0];result=[]
        # Carry merged category headers only. Never carry missing prices.
        category=''
        for col,cost in enumerate(row):
            if col<len(rows[start-1]) and clean(rows[start-1][col]):category=clean(rows[start-1][col])
            price=number(cost)
            if price is None:continue
            weight=clean(rows[start][col]);volume=clean(rows[start+1][col])
            if not re.search(r'\d',weight+volume):raise ValueError('Возовоз: не распознан заголовок городской цены')
            if not weight and 'кг' in volume:weight=volume;volume=''
            result.append({'weight':weight,'volume':volume,'dimensions':category,'pallets':'см. оригинал',
                'pickup':price,'delivery':price,'source_row':i+1,'source_column':col+1})
        if result:
            alltext='\n'.join(' '.join(clean(v) for v in r) for r in rows)
            matches.append({'rows':result,'sheet':title,'document_date':dated(alltext),'tax_basis':tax_basis(alltext),
                'conditions':'Автодоставка по городу, базовый тариф одного забора или отвоза. Категория транспорта, объём, габариты и паллеты — по условиям оригинала. ТТК, срочность, время подачи и выезд за город в эту строку не включены.'})
    if len(matches)!=1:raise ValueError('Возовоз: нет однозначной строки «Автодоставка по городу» для '+city)
    return matches[0]


def parse_dellin(raw,city):
    reader=pdf_reader(raw)
    first=reader.pages[0].extract_text() or ''
    if not re.search(r'тарифы на межтерминальную перевозку из\s+'+city_pattern(city)+r'(?![а-яё])',clean(first),re.I):
        raise ValueError('ДЛ: город в заголовке PDF не совпадает с выбранным городом')
    for page_no,page in enumerate(reader.pages,1):
        text=page.extract_text(extraction_mode='layout') or ''
        marker=re.search('Тарифы на доставку от адреса и до адреса',text,re.I)
        if not marker:continue
        lines=text[marker.start():].splitlines()
        pickup=next((line for line in lines if re.match(r'\s*Забор,?\s+руб',line)),None)
        delivery=next((line for line in lines if re.match(r'\s*Отвоз,?\s+руб',line)),None)
        wi=next((i for i,line in enumerate(lines) if 'Весовой груз' in line),None)
        vi=next((i for i,line in enumerate(lines) if 'Объемный груз' in line or 'Объёмный груз' in line),None)
        if not pickup or not delivery or wi is None or vi is None:continue
        rx=r'\d+(?:[ \u00a0]\d{3})*(?:[,.]\d+)?'
        a=list(re.finditer(rx,pickup));b=list(re.finditer(rx,delivery))
        if len(a)<6 or len(a)!=len(b):raise ValueError('ДЛ: столбцы забора и отвоза не совпадают')
        centers=[(m.start()+m.end())/2 for m in a];edges=[max(0,int(a[0].start()-6))]+[int((x+y)/2) for x,y in zip(centers,centers[1:])]+[len(pickup)+50]
        result=[]
        for i,(pm,dm) in enumerate(zip(a,b)):
            lo,hi=edges[i:i+2]
            weight=clean(' '.join(line[lo:hi] for line in lines[wi:vi] if line.strip()))
            volume=clean(' '.join(line[lo:hi] for line in lines[vi:vi+2]))
            if not re.search(r'\d',weight) or not re.search(r'\d',volume):raise ValueError('ДЛ: не сопоставлены границы столбцов')
            result.append({'weight':weight,'volume':volume,'dimensions':'категория по оригиналу','pallets':'—',
                'pickup':number(pm[0]),'delivery':number(dm[0]),'source_page':page_no})
        condition_start=next((i for i,line in enumerate(lines) if line.strip().startswith('Расчет стоимости')),None)
        conditions=clean(' '.join(lines[condition_start:])) if condition_start else 'Условия габаритов, времени и дополнительных услуг — в оригинале.'
        return {'rows':result,'source_page':page_no,'document_date':dated(first),'tax_basis':tax_basis(first),
            'conditions':conditions[:6000]}
    raise ValueError('ДЛ: текстовая таблица доставки от адреса и до адреса не распознана. Скан городского раздела пока не поддерживается.')


def parse(raw,filename,company,city):
    from .tariff_documents import validate_file
    filename=normalize_filename(filename);validate_file(raw,filename)
    if filename.lower().endswith('.zip'):
        import zipfile
        found=[]
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members=archive.infolist()
            if len(members)>30 or sum(m.file_size for m in members)>40*1024*1024:raise ValueError('Архив превышает предел распаковки')
            for member in members:
                if not member.filename.lower().endswith(('.xls','.xlsx')):continue
                try:
                    item=parse(archive.read(member),Path(member.filename).name,company,city)
                    item['archive_member']=member.filename;found.append(item)
                except ValueError:continue
        if not found or any(item['rows']!=found[0]['rows'] for item in found[1:]):raise ValueError('В архиве нет однозначного городского прайса')
        return found[0]
    if company in {'Werner','Главтрасса'}:result=parse_fixed_workbook(raw,company,city)
    elif company=='Возовоз':result=parse_vozovoz(raw,city)
    elif company=='ДЛ':result=parse_dellin(raw,city)
    else:raise ValueError('Неизвестная компания')
    if result.get('document_date') and date.fromisoformat(result['document_date'])>tariff_today():raise ValueError('Документ содержит будущие тарифы')
    if any(number(r[k]) is None for r in result['rows'] for k in ('pickup','delivery')):raise ValueError('В строке городского прайса нет подтверждённой цены')
    return result


def collect(company,city):
    from .network import download
    from .official_documents import dellin_city,vozovoz_city_ids,vozovoz_generate
    if company in {'Werner','Главтрасса'}:
        domain='wernerus.ru' if company=='Werner' else 'glavtrassa.ru'
        urls=[f'https://{domain}/prices/autoforwarding_RUB.xlsx']
    elif company=='ДЛ':urls=[f'https://www.dellin.ru/pricelist_pdf/?city={dellin_city(city)}&is_region=0&is_future=0']
    else:urls=vozovoz_generate(*vozovoz_city_ids(city,city))
    candidates=[];errors=[]
    from urllib.parse import urlsplit
    for url in urls:
        fmt='PDF' if company=='ДЛ' else Path(urlsplit(url).path).suffix[1:].upper()
        try:
            reply=download(url,referer=SOURCES[company],expected=fmt,timeout=45)
            # Evidence URL must stay on the declared carrier's document host.
            if urlsplit(reply.url).hostname!=urlsplit(url).hostname:raise ValueError('Документ перенаправлен на другой сайт')
            raw=reply.content;filename='city.'+fmt.lower()
            result=parse(raw,filename,company,city)
            digest=hashlib.sha256(raw).hexdigest();source=e.RUNTIME_DIR/'city'/'files'/(digest+'.'+fmt.lower())
            result.update(source_url=reply.url,source_file=source.name,sha256=digest,captured_at=e._now(),uploaded=False)
            candidates.append((result,source,raw))
        except Exception as exc:errors.append(str(exc))
    if not candidates:raise ValueError('; '.join(errors)[:1200] or 'Городской прайс не получен')
    if any(c[0]['rows']!=candidates[0][0]['rows'] for c in candidates[1:]):raise ValueError('Источники вернули разные городские цены; выберите документ из библиотеки')
    result,source,raw=candidates[0];data_store.write_bytes(source,raw) if data_store.managed(source) else data_store._atomic_bytes(source,raw)
    return result


def _work(company,city,document_id):
    try:
        if document_id:
            from .price_library import original
            meta,source=original(document_id)
            if meta['company']!=company:raise ValueError('Документ принадлежит другой компании')
            raw=data_store.read_bytes(source) if data_store.managed(source) else source.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=meta['sha256']:raise ValueError('Не совпадает контрольная сумма документа')
            result=parse(raw,meta['original_filename'],company,city)
            result.update(document_id=document_id,source_url=meta.get('source_url') or SOURCES[company],
                source_file=meta['source_file'],original_filename=meta['original_filename'],sha256=meta['sha256'],uploaded=True,captured_at=e._now())
        else:result=collect(company,city)
        with e.STATE_LOCK:
            e._robust_json_write(path(company,city),{'company':company,'city':city,**result,'status':'ready','last_attempt_at':e._now(),'message':f'Сохранено {len(result["rows"])} городских тарифов.'})
    except Exception as exc:
        with e.STATE_LOCK:
            old=e._read_json(path(company,city),{})
            e._robust_json_write(path(company,city),{**old,'status':'error','last_attempt_at':e._now(),'message':str(exc)[:1200]})
    finally:
        with _LOCK:_WORKERS.pop((company,city),None)


def start(company,city,document_id=None):
    city=validate(company,city)
    if document_id:
        from .price_library import original
        meta,_=original(document_id)
        if meta['company']!=company:raise ValueError('Выберите документ этой компании')
    with _LOCK:
        if _WORKERS.get((company,city)):return status(company,city)
        if len(_WORKERS)>=2:raise ValueError('Дождитесь текущего обновления городских тарифов')
        with e.STATE_LOCK:
            old=e._read_json(path(company,city),{})
            e._robust_json_write(path(company,city),{**old,'company':company,'city':city,'status':'running','last_attempt_at':e._now(),'message':'Читаю городской прайс…'})
        worker=threading.Thread(target=_work,args=(company,city,document_id),daemon=True,name='city-tariffs')
        _WORKERS[(company,city)]=worker;worker.start()
    return status(company,city)

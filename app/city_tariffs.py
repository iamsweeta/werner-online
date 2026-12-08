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


def status(company,city,stored=None):
    city=validate(company,city)
    result=e._read_json(path(company,city),{}) if stored is None else stored
    result={'company':company,'city':city,'rows':[],'status':'idle','source_url':SOURCES[company],**result}
    with _LOCK:
        if result['status']=='running' and not _WORKERS.get((company,city),None) and not (_JOBS.get(city) and _JOBS[city].is_alive()):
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
                'pallets':clean(pallets[col]),'pickup':cost,'delivery':cost,'source_row':i+1,'source_column':col+1,
                'service_scope':'joint','service_basis':'Единая таблица «Забор/доставка» в исходном прайсе'})
        if result:matches.append({'rows':result,'sheet':title,'document_date':dated(intro),'tax_basis':tax_basis(intro),
            'conditions':'Забор или доставка — один участок между адресом и терминалом. Все ограничения столбца (вес, объём, габариты и паллеты) учитываются совместно. Въезд в специальные зоны, выезд за город и дополнительные услуги оплачиваются отдельно.'})
    if len(matches)!=1:raise ValueError(f'{company}: в первой таблице забора/доставки нет однозначной строки города {city}')
    return matches[0]


def parse_vozovoz(raw,city):
    # The generator packages RUB, BYN and KZT variants together. Delivery
    # headers in foreign variants still say «руб»; only the currency declaration
    # in the interterminal sheet identifies Russian roubles reliably.
    sheets=list(workbook_rows(raw))
    currency=' '.join(clean(v) for title,rows in sheets if clean(title).lower()=='тарифы межтерм.перевозок' for r in rows for v in r).lower()
    if 'vozovoz.ru' not in currency or 'российских рублях' not in currency:
        raise ValueError('Возовоз: валюта RUB не подтверждена в документе')
    matches=[]
    for title,rows in sheets:
        if clean(title).lower()!='тарифы на доставку':continue
        rows=list(rows);start=next((i for i,r in enumerate(rows) if any(clean(v).lower()=='вес, кг' for v in r)),None)
        alltext='\n'.join(' '.join(clean(v) for v in r) for r in rows)
        from .city_sources import service_scope
        scope=service_scope(alltext)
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
                'pickup':price if scope in {'joint','pickup'} else None,'delivery':price if scope in {'joint','delivery'} else None,
                'service_scope':scope,'service_basis':'Тарифы на доставку; область действия по тексту исходного листа',
                'source_row':i+1,'source_column':col+1})
        if result:
            alltext='\n'.join(' '.join(clean(v) for v in r) for r in rows)
            matches.append({'rows':result,'sheet':title,'document_date':dated(alltext),'tax_basis':tax_basis(alltext),
                'column_selection':'lowest_price_matching_weight',
                'conditions':'Автодоставка по городу, один забор или отвоз. Показана наименьшая опубликованная цена среди категорий, подходящих по весу. Она действует только при соблюдении объёма и габаритов выбранного столбца. ТТК, срочность и выезд за город не включены.'})
    if len(matches)!=1:raise ValueError('Возовоз: нет однозначной строки «Автодоставка по городу» для '+city)
    return matches[0]


def parse_dellin(raw,city):
    from .dellin_text import city as parse_city
    return parse_city(raw,city)


def parse(raw,filename,company,city):
    from .tariff_documents import validate_file
    filename=normalize_filename(filename)
    from .city_imports import parse_template,parse_docx
    if filename.lower().endswith('.docx'):return parse_docx(raw,company,city)
    validate_file(raw,filename)
    if filename.lower().endswith(('.xlsx','.xls','.csv')):
        generic=parse_template(raw,filename,company,city)
        if generic is not None:return generic
    if filename.lower().endswith('.zip'):
        import zipfile
        found=[]
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members=archive.infolist()
            if len(members)>30 or sum(m.file_size for m in members)>40*1024*1024:raise ValueError('Архив превышает предел распаковки')
            for member in members:
                if not member.filename.lower().endswith(('.xls','.xlsx','.pdf','.csv','.docx')):continue
                try:
                    item=parse(archive.read(member),Path(member.filename).name,company,city)
                    item['archive_member']=member.filename;found.append(item)
                except ValueError:continue
        if not found or any(item['rows']!=found[0]['rows'] for item in found[1:]):raise ValueError('В архиве нет однозначного городского прайса')
        return found[0]
    if company in {'Werner','Главтрасса'}:result=parse_fixed_workbook(raw,company,city)
    elif company=='Возовоз':result=parse_vozovoz(raw,city)
    elif company=='ДЛ':result=parse_dellin(raw,city)
    elif company=='ПЭК':
        if not filename.lower().endswith(('.xls','.xlsx')):raise ValueError('ПЭК: для городских тарифов нужен Excel с разделом «Забор и доставка» или городской шаблон Excel/CSV. Этот формат PDF пока не подтверждён.')
        from .pek_city_documents import parse_workbook
        result=parse_workbook(raw,city)
    else:
        from .city_sources import parse_workbook,parse_kit
        result=parse_kit(raw,city) if company=='КИТ' else parse_workbook(raw,company,city)
    if result.get('document_date') and date.fromisoformat(result['document_date'])>tariff_today():raise ValueError('Документ содержит будущие тарифы')
    if not result.get('rows'):raise ValueError('Не найдено городских тарифов')
    return result


def collect(company,city):
    from .network import download
    if company not in {'Werner','Главтрасса','ДЛ','Возовоз'}:
        from .city_sources import collect as current_city
        result,meta,raw,ext=current_city(company,city,should_stop=lambda:bool(_STOP.get(city) and _STOP[city].is_set()))
        digest=hashlib.sha256(raw).hexdigest();source=e.RUNTIME_DIR/'city'/'files'/(digest+'.'+ext)
        data_store.write_bytes(source,raw) if data_store.managed(source) else data_store._atomic_bytes(source,raw)
        return {**result,**meta,'source_file':source.name,'sha256':digest,'uploaded':False}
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
        else:
            result=collect(company,city)
            from .city_index import index_online
            count=index_online(company,city,result)
            return
        with e.STATE_LOCK:
            prior=e._read_json(path(company,city),{})
            next_data={**prior,'document':result} if document_id else {**prior,**result}
            e._robust_json_write(path(company,city),{**next_data,'company':company,'city':city,'status':'partial' if result.get('partial_errors') else 'ready','last_attempt_at':e._now(),'message':f'Сохранено {len(result["rows"])} городских тарифов. Городов в файле: {result.get("indexed_city_count",1)}.'})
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

# Version 65: one comparison for all companies, plus shared-document imports.
from .city_sources import SOURCES

def comparison(city,service='pickup',companies=None,profile='w100'):
    from .tariff_model import tariff_unit
    from .network import explain_error
    city=validate('Werner',city)
    if service not in {'pickup','delivery'}:raise ValueError('Выберите забор или доставку')
    selected=companies if companies is not None else e.COMPANIES
    if any(c not in e.COMPANIES for c in selected):raise ValueError('Неизвестная компания')
    if profile not in e.PROFILE_BY_ID:raise ValueError('Неизвестный вес')
    from . import cloud_db
    from contextlib import nullcontext
    with (cloud_db.read_transaction() if cloud_db.enabled() else nullcontext()):
        stored=data_store.read_json_many({path(c,city):{} for c in selected}) if cloud_db.enabled() else None
        saved={c:status(c,city,stored[path(c,city)] if stored is not None else None) for c in selected}
    matrix=[];different=set();available=set()
    # Removing a file from the common library disables its city prices too.
    from . import price_library
    with price_library.db() as db:
        active={r['id'] for r in db.execute('SELECT id FROM files WHERE active=1').fetchall()}
    for data in saved.values():
        if data.get('document',{}).get('document_id') not in active:data.pop('document',None)
    from .city_service_migration import revalidate
    saved={c:revalidate(c,city,data) for c,data in saved.items()}
    for p in e.COMMON_PROFILES:
        items=[city_quote(c,city,service,p,saved[c]) for c in selected]
        opposite='delivery' if service=='pickup' else 'pickup'
        for item,c in zip(items,selected):
            other=city_quote(c,city,opposite,p,saved[c])
            if item['price'] is not None or other['price'] is not None:available.add(c)
            if item['price']!=other['price']:different.add(c)
        matrix.append({'profile':dict(p),'items':items})
    picked=next(r for r in matrix if r['profile']['id']==profile)
    return {'comparison':{'city':city,'service':service,'origin':city,'destination':city,'profile_id':profile,
        'city_services_equal':bool(available) and not different,
        'range_weight':picked['profile']['range_weight'],'items':picked['items']},
        'service_summary':{'has_prices':bool(available),'identical':bool(available) and not different,
                           'different_companies':[c for c in selected if c in different]},
        'matrix':{'city':city,'service':service,'profiles':matrix},
        'sources':[{'id':c,'label':e.COMPANY_LABELS[c],'status':saved[c]['status'],
             'rows':len(saved[c].get('rows',[])),'message':saved[c].get('message',''),
             'captured_at':saved[c].get('captured_at'),'source_url':SOURCES[c]} for c in selected],
        'job':job_status(city)}


def _weight_bounds(label,previous=0):
    import math
    label=clean(label).lower().replace('—','-').replace('–','-')
    # Strip units before reading numbers: м3 must not become a weight bound.
    label=label.split('кг')[0].strip()
    label=re.sub(r'(?<=\d) (?=\d{3}(?:\D|$))','',label)
    nums=[float(n.replace(',','.')) for n in re.findall(r'\d+(?:[,.]\d+)?',label)]
    if not nums:raise ValueError('Не распознан вес городского тарифа: '+label)
    if len(nums)>2:raise ValueError('Неоднозначный вес: '+label)
    if len(nums)==2:return nums[0],nums[1],True,True
    if re.search(r'свыше|более|^>',label):return nums[0],math.inf,False,True
    if re.search(r'^от\b|^≥',label):return nums[0],math.inf,True,True
    return previous,nums[0],previous==0,not (label.startswith('<') and not label.startswith('<='))


def _lookup(data,weight,service,minimum=False):
    candidates=[];previous=0;previous_inclusive=False
    for r in data.get('rows',[]):
        if r.get('service_scope') in {'pickup','delivery'} and r['service_scope']!=service:continue
        if r.get('weight_exact') is not None:
            price=number(r.get(service))
            if price is not None and (minimum or weight==r['weight_exact']):candidates.append((price,r))
            continue
        try:lo,hi,li,ui=_weight_bounds(r.get('weight',''),previous)
        except ValueError:continue
        # Adjacent published columns (до 10; 10–20) share a printed boundary.
        # It belongs to the preceding column, not to both or neither.
        if lo==previous and previous>0:li=not previous_inclusive
        if r.get('lower_exclusive'):li=False
        previous=hi;previous_inclusive=ui
        price=number(r.get(service))
        if price is None:continue
        if minimum or (weight>=lo if li else weight>lo) and (weight<=hi if ui else weight<hi):candidates.append((price,r))
    if minimum:return min(candidates,key=lambda pair:pair[0]) if candidates else (None,{})
    if len(candidates)>1 and data.get('column_selection')=='lowest_price_matching_weight':return min(candidates,key=lambda pair:pair[0])
    if len(candidates)!=1:return None,{}
    return candidates[0]


def city_quote(company,city,service,profile,data):
    from .network import explain_error
    # A chosen document takes priority but missing weights fall back to saved online data.
    layers=[data.get('document') or {},data]
    chosen={};amount=None;source_row={}
    for layer in layers:
        amount,source_row=_lookup(layer,profile['weight_kg'],service,profile.get('is_minimum_profile',False))
        if amount is not None:chosen={**layer,**source_row.get('saved_source',{})};break
    manual=(data.get('manual') or {}).get(service,{}).get(profile['id'])
    weight=profile['weight_kg'];rate=None
    if amount is not None and not profile.get('is_minimum_profile') and weight>=100:rate=round(amount/weight,6)
    if manual:
        rate=manual['value'] if weight>=100 and not profile.get('is_minimum_profile') else None
        amount=round(rate*weight,4) if rate is not None else manual['value'];chosen=manual
    captured=chosen.get('captured_at');failed=data.get('status') in {'error','interrupted'}
    uploaded=bool(chosen.get('uploaded'));online=bool(amount is not None and not manual and not uploaded and not failed and not source_row.get('saved_source') and captured and e.age_seconds(captured)<=1800)
    constraints=' · '.join(f'{label}: {clean(source_row[key])}' for key,label in [('weight','Вес'),('volume','Объём'),('dimensions','Габариты'),('pallets','Паллеты'),('area','Район')] if source_row.get(key))
    direction='Адрес отправителя → терминал' if service=='pickup' else 'Терминал → адрес получателя'
    scope='separate' if manual else source_row.get('service_scope','legacy_unverified')
    service_note=('Общий тариф забора и доставки в прайсе' if scope=='joint' else
                  'Сохранённый тариф: принадлежность услуги требует перепроверки' if scope=='legacy_unverified' else direction)
    if scope=='legacy_unverified':online=False
    return {'company':company,'company_label':e.COMPANY_LABELS[company],'city':city,'city_service':service,
        'service_scope':scope,'service_note':service_note,'service_basis':source_row.get('service_basis'),
        'profile_id':profile['id'],'price':amount,'comparison_value':amount,'city_rate_per_kg':rate,
        'status':'ok' if amount is not None else 'unavailable','availability':'exact' if amount is not None else 'missing','display_text':'нет данных' if amount is None else str(amount),
        'price_is_minimum':False,'manual':bool(manual),'uploaded':uploaded,'online':online,
        'data_origin':'manual' if manual else 'uploaded' if uploaded else 'live' if online else 'last_good' if amount is not None else 'missing',
        'source_type':'Введено вручную' if manual else 'Файл пользователя · городской тариф' if uploaded else 'Официальный городской прайс',
        'captured_at':captured,'document_date':chosen.get('document_date'),'source_url':chosen.get('source_url') or SOURCES[company],
        'source_file':chosen.get('source_file'),'source_download_url':'/api/city-prices/source?'+__import__('urllib.parse',fromlist=['urlencode']).urlencode({'company':company,'city':city,'document':str(uploaded).lower(),'file_name':chosen.get('source_file') or ''}),
        'tax_basis':chosen.get('tax_basis'),'calculation_basis':(direction+'. '+service_note+'. '+(source_row.get('service_basis') or '')+'. '+constraints+'. '+chosen.get('conditions',''))[:4000],
        'refresh_status':'failed' if failed else 'partial' if data.get('partial_errors') else 'running' if data.get('status')=='running' else 'success' if amount is not None else 'not_run',
        'refresh_error':data.get('message') if failed else '; '.join(data.get('partial_errors',[])) or None,'error_info':explain_error(data.get('message','')) if failed else None,
        'message':constraints,'rate_basis':'calculated_city_total_divided_by_weight' if rate is not None and not manual else None}


def job_path(city):return e.RUNTIME_DIR/'city'/'jobs'/(hashlib.sha256(city.encode()).hexdigest()+'.json')
_JOBS={};_STOP={}

def job_status(city):
    data=e._read_json(job_path(city),{'status':'idle','completed':0,'total':0})
    if data.get('status') in {'running','pausing'} and not (_JOBS.get(city) and _JOBS[city].is_alive()):
        data.update(status='interrupted',message='Обновление прервано перезапуском. Уже полученные цены сохранены.')
    return data

def start_all(city,companies):
    city=validate('Werner',city);companies=list(dict.fromkeys(companies))
    if not companies or any(c not in e.COMPANIES for c in companies):raise ValueError('Выберите компании')
    with _LOCK:
        if _JOBS.get(city) and _JOBS[city].is_alive():return job_status(city)
        if any(t.is_alive() for t in _JOBS.values()):raise ValueError('Дождитесь загрузки другого города или остановите её')
        stop=threading.Event();_STOP[city]=stop
        e._robust_json_write(job_path(city),{'status':'running','completed':0,'total':len(companies),'message':'Загружаю городские прайсы…'})
        def work():
            from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
            from .document_cache import session
            from contextvars import copy_context
            completed=0;iterator=iter(companies);futures={};exhausted=False
            try:
                with session(),ThreadPoolExecutor(max_workers=4) as pool:
                    while futures or not exhausted:
                        while not exhausted and len(futures)<4 and not stop.is_set():
                            c=next(iterator,None)
                            if c is None:exhausted=True;break
                            with e.STATE_LOCK:
                                old=e._read_json(path(c,city),{});e._robust_json_write(path(c,city),{**old,'status':'running','last_attempt_at':e._now()})
                            futures[pool.submit(copy_context().run,_work,c,city,None)]=c
                        if not futures:break
                        done,_=wait(futures,return_when=FIRST_COMPLETED)
                        for f in done:
                            f.result();futures.pop(f);completed+=1
                        e._robust_json_write(job_path(city),{'status':'pausing' if stop.is_set() else 'running','completed':completed,'total':len(companies),'message':f'Обработано компаний: {completed} из {len(companies)}'})
                e._robust_json_write(job_path(city),{'status':'paused' if stop.is_set() else 'done','completed':completed,'total':len(companies),'message':'Загрузка остановлена. Полученные цены сохранены.' if stop.is_set() else 'Проверка завершена. Доступные цены сохранены.'})
            except Exception as exc:e._robust_json_write(job_path(city),{'status':'error','completed':completed,'total':len(companies),'message':str(exc)[:1000]})
        t=threading.Thread(target=work,daemon=True,name='city-comparison');_JOBS[city]=t;t.start()
    return job_status(city)

def stop_all(city):
    if city in _STOP:_STOP[city].set()
    return job_status(city)


def save_manual(city,company,service,profile,value=None,remove=False):
    validate(company,city)
    if service not in {'pickup','delivery'} or profile not in e.PROFILE_BY_ID:raise ValueError('Некорректная ячейка')
    if not remove:
        value=number(value)
        if value is None or value>1e9:raise ValueError('Введите положительную цену не больше 1 млрд')
    with e.STATE_LOCK:
        data=e._read_json(path(company,city),{});manual=data.setdefault('manual',{}).setdefault(service,{})
        if remove:manual.pop(profile,None)
        else:manual[profile]={'value':value,'captured_at':e._now()}
        e._robust_json_write(path(company,city),data)
    return {'ok':True}

"""Preview/confirm city prices; originals live in the same durable file library."""
import csv,hashlib,io,json,re,threading,uuid
from pathlib import Path
from . import v42_engine as e,data_store
from .tariff_documents import workbook_rows,normalize_filename,checked_zip
from .cities import normalize_city,city_pattern
HEADER=['Компания','Город','Вес от, кг','Вес до, кг','Забор, руб','Доставка, руб','Объём до, м³','Условия']
_WORKERS={};_LOCK=threading.Lock()

def pending(token):
    if not re.fullmatch(r'[a-f0-9]{32}',str(token)):raise ValueError('Предпросмотр не найден')
    return e.RUNTIME_DIR/'city'/'pending'/(token+'.json')

def parse_template(raw,filename,company,city):
    from .city_sources import row,result,clean,num
    if filename.lower().endswith('.csv'):
        try:text=raw.decode('utf-8-sig')
        except UnicodeDecodeError:text=raw.decode('cp1251')
        try:dialect=csv.Sniffer().sniff(text[:8192],delimiters=';,\t')
        except csv.Error:dialect=csv.excel
        sheets=[('CSV',list(csv.reader(io.StringIO(text),dialect)))]
    else:sheets=workbook_rows(raw)
    values=[];found=False
    for title,rows in sheets:
        rows=list(rows);hi=next((i for i,r in enumerate(rows[:10]) if [clean(c).lower() for c in r[:8]]==[c.lower() for c in HEADER]),None)
        if hi is None:continue
        found=True
        for rn,r in enumerate(rows[hi+1:],hi+2):
            if len(r)<6 or clean(r[0])!=company or normalize_city(r[1])!=city:continue
            if r[4] in ('',None) and r[5] in ('',None):continue
            lo=0 if str(r[2]).strip() in {'0','0.0','', 'None'} else num(r[2]);high=num(r[3])
            if lo is None or high is None or lo>=high:raise ValueError(f'{title}, строка {rn}: проверьте границы веса')
            for price in r[4:6]:
                if price not in ('',None) and num(price) is None:raise ValueError(f'{title}, строка {rn}: цена должна быть числом')
            values.append(row(f'{lo:g}-{high:g}',r[4],r[5],weight_from=lo,weight_to=high,lower_exclusive=True,
                volume=clean(r[6]) if len(r)>6 else '',dimensions=clean(r[7]) if len(r)>7 else '',source_row=f'{title}!{rn}'))
    if not found:return None
    ordered=sorted(values,key=lambda r:r['weight_from'])
    if any(a['weight_to']>b['weight_from'] for a,b in zip(ordered,ordered[1:])):raise ValueError('В шаблоне перекрываются весовые интервалы')
    return result(ordered,conditions='Файл пользователя. Стоимость одного забора/отвоза. Нижняя граница исключена, верхняя включена. Проверьте ограничения в исходном документе.')


def parse_docx(raw,company,city):
    from xml.etree import ElementTree as ET
    from .city_sources import horizontal,result,clean,service_scope
    ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
    with checked_zip(raw) as z:
        if 'word/document.xml' not in z.namelist():raise ValueError('Это не документ DOCX')
        tree=ET.fromstring(z.read('word/document.xml'))
    city_context=False;found=[];context=''
    for child in tree.find('w:body',ns):
        txt=clean(' '.join(n.text or '' for n in child.findall('.//w:t',ns)))
        if child.tag.endswith('}p'):
            if re.search('экспедирован|по городу|забор.*доставк',txt,re.I):
                context=txt;city_context=bool(re.search(city_pattern(city),txt,re.I))
        elif child.tag.endswith('}tbl') and city_context:
            rr=[[clean(' '.join(n.text or '' for n in c.findall('.//w:t',ns))) for c in tr.findall('w:tc',ns)] for tr in child.findall('w:tr',ns)]
            try:rows=horizontal(rr,r'Цена за весь груз,?\s*руб\.?|Забор/доставка|Стоимость.*руб.*',scope=service_scope(context+' '+txt),basis=context)
            except ValueError:continue
            found.append(result(rows,context))
    if len(found)!=1:raise ValueError('DOCX: не найдена однозначная городская таблица. Используйте шаблон Excel.')
    return found[0]


def template(company,city):
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill
    from .city_tariffs import validate
    validate(company,city);wb=Workbook();ws=wb.active;ws.title='Городские тарифы';ws.append(HEADER)
    prev=0
    for p in e.COMMON_PROFILES:
        if p.get('is_minimum_profile'):continue
        w=p['weight_kg'];ws.append([company,city,prev,w,None,None,None,None]);prev=w
    ws.freeze_panes='C2';ws.auto_filter.ref=ws.dimensions
    for c in ws[1]:c.font=Font(bold=True,color='FFFFFF');c.fill=PatternFill('solid',fgColor='244E68')
    for col,width in {'A':24,'B':25,'C':15,'D':15,'E':19,'F':19,'G':20,'H':50}.items():ws.column_dimensions[col].width=width
    help=wb.create_sheet('Как заполнить');help.column_dimensions['A'].width=120
    for line in ['Цены в шаблоне отсутствуют. Перенесите только подтверждённые значения из прайса.',
      'Каждая строка: компания, город, нижняя граница (исключена), верхняя граница (включена), сумма в рублях за один забор/отвоз.',
      'Один файл может содержать несколько городов. Все распознанные города применяются вместе: повторно загружать файл не нужно.',
      'Пустая цена остаётся пустой. Это не ноль и не цена соседнего интервала.',
      'Укажите ограничения объёма, габаритов и условия. Стоимость между двумя адресами может включать два участка и дополнительные услуги.']:help.append([line])
    out=io.BytesIO();wb.save(out);return out.getvalue()


def start(company,city,*,raw=None,filename=None,document_id=None):
    from .city_tariffs import validate,parse
    from .price_library import original
    city=validate(company,city)
    if document_id:
        meta,source=original(document_id)
        if meta['company']!=company:raise ValueError('Выберите документ этой компании')
        raw=data_store.read_bytes(source);filename=meta['original_filename']
        if hashlib.sha256(raw).hexdigest()!=meta['sha256']:raise ValueError('Контрольная сумма оригинала не совпала')
    if not raw or len(raw)>20*1024*1024:raise ValueError('Выберите файл до 20 МБ')
    name=normalize_filename(filename or '');ext=Path(name).suffix.lower()
    if ext not in {'.pdf','.xlsx','.xls','.csv','.zip','.docx'}:raise ValueError('Поддерживаются PDF, Excel, CSV, DOCX и ZIP')
    with _LOCK:
        if sum(t.is_alive() for t in _WORKERS.values())>=2:raise ValueError('Дождитесь текущего распознавания')
        token=uuid.uuid4().hex;file=pending(token).with_suffix(ext);data_store.write_bytes(file,raw)
        meta={'company':company,'city':city,'document_id':document_id,'original_filename':name,'extension':ext,'sha256':hashlib.sha256(raw).hexdigest(),'created_at':e._now()}
        e._robust_json_write(pending(token),{'token':token,'status':'parsing','meta':meta,'message':'Распознаю городской раздел…'})
        def work():
            try:
                from .tariff_documents import parsing_session
                with parsing_session():
                    result=parse(raw,name,company,city)
                    from .city_index import parse_cities
                    city_results=parse_cities(raw,name,company,selected=city,selected_result=result)
                from .city_tariffs import _lookup
                weights=sum(_lookup(result,p['weight_kg'],'pickup')[0] is not None or _lookup(result,p['weight_kg'],'delivery')[0] is not None for p in e.COMMON_PROFILES if not p.get('is_minimum_profile'))
                if not weights:raise ValueError('Не удалось сопоставить городской прайс с весовыми строками. Используйте шаблон Excel.')
                e._robust_json_write(pending(token),{'token':token,'status':'ready','meta':meta,'result':result,'city_results':city_results,'rows':result['rows'],'weights':weights,'message':f'Распознано городов: {len(city_results)}. Для {city} — {weights} весов. При применении сохранятся все распознанные города.'})
            except Exception as exc:e._robust_json_write(pending(token),{'token':token,'status':'error','meta':meta,'message':str(exc)[:1500]})
        thread=threading.Thread(target=work,daemon=True,name='city-import');_WORKERS[token]=thread;thread.start()
    return status(token)


def status(token):
    data=e._read_json(pending(token),{})
    if not data:raise ValueError('Предпросмотр не найден')
    if data.get('status')=='parsing' and not (_WORKERS.get(token) and _WORKERS[token].is_alive()):data.update(status='interrupted',message='Распознавание прервано перезапуском. Повторите чтение файла.')
    results=data.get('city_results',{})
    return {**{k:v for k,v in data.items() if k not in {'result','city_results'}},'cities':list(results),'city_rows':{c:r['rows'] for c,r in results.items()}}


def commit(token,confirmed=False):
    from . import price_library,cloud_db
    from contextlib import nullcontext
    from .city_tariffs import path,_lookup
    if not confirmed:raise ValueError('Подтвердите проверку цен по исходному файлу')
    with e.STATE_LOCK,(cloud_db.transaction() if cloud_db.enabled() else nullcontext()):
        preview=e._read_json(pending(token),{})
        if preview.get('status')=='applied':return preview['receipt']
        if preview.get('status')!='ready':raise ValueError('Сначала распознайте городской раздел')
        meta=preview['meta'];raw=data_store.read_bytes(pending(token).with_suffix(meta['extension']))
        if hashlib.sha256(raw).hexdigest()!=meta['sha256']:raise ValueError('Оригинал изменился. Повторите распознавание.')
        ident=meta.get('document_id') or token
        if meta.get('document_id'):
            saved,_=price_library.original(ident)
        elif price_library.committed(ident):
            # A local process can stop after indexing the original but before
            # writing the city/receipt. Retrying must finish the same operation.
            saved,_=price_library.original(ident)
            if saved.get('sha256')!=meta['sha256']:raise ValueError('Оригинал изменился. Повторите распознавание.')
        else:
            source=price_library.root()/'files'/(ident+meta['extension']);data_store.write_bytes(source,raw)
            saved={**meta,'source_file':source.name,'uploaded':True,'source_type':'Файл пользователя','captured_at':e._now(),'uploaded_at':e._now(),
                   'route_count':0,'city_count':len(preview.get('city_results') or {meta['city']:preview['result']}),'values_count':len(preview['result']['rows']),'service':'city'}
            with price_library.db() as db:db.execute('INSERT INTO files(id,company,meta,active) VALUES (?,?,?,1)',(ident,meta['company'],json.dumps(saved,ensure_ascii=False)))
        company,city=meta['company'],meta['city']
        results=preview.get('city_results') or {city:preview['result']}
        all_cities=sorted(set(saved.get('indexed_cities',[]))|set(results))
        saved.update(city_count=len(all_cities),indexed_cities=all_cities)
        with price_library.db() as db:db.execute('UPDATE files SET meta=?,active=1 WHERE id=?',(json.dumps(saved,ensure_ascii=False),ident))
        defaults={path(company,c):{} for c in results}
        current_records=data_store.read_json_many(defaults) if cloud_db.enabled() else {p:e._read_json(p,{}) for p in defaults}
        for target,item in results.items():
            current=current_records[path(company,target)]
            document={**saved,**item,'uploaded':True,'document_id':ident,'captured_at':e._now()}
            current['document']=document
            for service in ('pickup','delivery'):
                for p in e.COMMON_PROFILES:
                    if _lookup(document,p['weight_kg'],service,p.get('is_minimum_profile',False))[0] is not None:(current.get('manual',{}).get(service,{}) or {}).pop(p['id'],None)
            current.update(company=company,city=target)
            e._robust_json_write(path(company,target),current)
        receipt={'ok':True,'id':ident,'company':company,'city':city,'cities':list(results),'city_count':len(results),'weights':preview['weights'],
                 'message':f'Цены из файла применены: {e.COMPANY_LABELS[company]} · городов: {len(results)}. Для {city} — {preview["weights"]} весов.'}
        e._robust_json_write(pending(token),{**preview,'status':'applied','receipt':receipt})
    return receipt

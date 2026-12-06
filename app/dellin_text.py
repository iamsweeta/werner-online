"""One-pass index of the native DL text PDF. Never OCR a textual tariff."""
import re
from .cities import city_names,city_pattern,normalize_city,UnpublishedTariff


def pages(raw):
    from .tariff_documents import _SESSION
    key=('fast-pdf-text',raw);cache=_SESSION.get()
    if cache is not None and key in cache:return cache[key]
    import pymupdf
    with pymupdf.open(stream=raw,filetype='pdf') as doc:
        result=tuple(page.get_text() for page in doc)
    if cache is not None:cache[key]=result
    return result


def index(raw):
    from .tariff_documents import _SESSION,dated
    from .online_tariffs import number
    from .source_conditions import tax_basis
    key=('dellin-text-index-v66',raw);cache=_SESSION.get()
    if cache is not None and key in cache:return cache[key]
    texts=pages(raw);first=texts[0]
    origins=[c for c in city_names() if re.search(r'Тарифы на межтерминальную перевозку из\s+'+city_pattern(c)+r'(?![а-яё])',first,re.I)]
    if len(origins)!=1:raise ValueError('ДЛ: не удалось однозначно определить город отправления в заголовке PDF')
    compact=re.sub(r'\s+','',first[:2200]).replace('–','-').replace('—','-')
    if not all(h in compact for h in ('5000-10000','3000-4999','100-149','36-99','Стоимость,руб/кг','Стоимость,руб/м³')):
        raise ValueError('ДЛ: изменился макет весовых и объёмных колонок PDF')
    names=set(city_names());rows={};errors={}
    for pn,text in enumerate(texts,1):
        end=re.search(r'Тарифы на доставку|Тарифы на услуги|Особые требования',text,re.I)
        section=text[:end.start()] if end else text
        lines=[' '.join(x.split()) for x in section.splitlines() if x.strip()]
        for i in range(len(lines)):
            for count in (1,2,3):
                city=normalize_city(re.sub(r'-\s+','-',' '.join(lines[i:i+count])))
                if city not in names:continue
                cells=lines[i+count:i+count+34]
                try:
                    if len(cells)!=34:raise ValueError('неполная строка')
                    nums=[number(x) for x in cells]
                    if city in rows:raise ValueError('повторяется строка назначения')
                    rows[city]={'numbers':nums,'source_page':pn}
                except ValueError as exc:
                    errors[city]=f'ДЛ: {city}, страница {pn}: {exc}'
                break
        if end:break
    for city in errors:rows.pop(city,None)
    if not rows:raise ValueError('ДЛ: весовые строки в текстовом PDF не распознаны')
    result={'origin':origins[0],'rows':rows,'errors':errors,'document_date':dated(first),'tax_basis':tax_basis(first)}
    if cache is not None:cache[key]=result
    return result


def parse(raw,origin,destination):
    from .online_tariffs import values_from_tiers
    data=index(raw)
    if normalize_city(origin)!=data['origin']:
        raise ValueError(f'В PDF ДЛ указано отправление из {data["origin"]}. Выберите этот город или автоматическое определение.')
    if destination in data['errors']:raise ValueError(data['errors'][destination])
    row=data['rows'].get(normalize_city(destination))
    if row is None:raise UnpublishedTariff(f'ДЛ: в этом PDF нет строки {origin} → {destination}')
    nums=row['numbers']
    kg=[(5000,10000),(3000,4999),(2500,2999),(2000,2499),(1500,1999),(1200,1499),(1000,1199),(800,999),(500,799),(300,499),(200,299),(150,199),(100,149),(36,99)]
    fixed=[(0,1),(2,3),(4,5),(6,15),(16,35)]
    values=values_from_tiers([(*b,v) for b,v in zip(kg,nums[6:20])],fixed=[(*b,v) for b,v in zip(fixed,nums[:5])],minimum=nums[5])
    return values,{'parser':'ДЛ · текстовый PDF · однократное чтение всех направлений','route_verified':True,
        'source_page':row['source_page'],'document_date':data['document_date'],'tax_basis':data['tax_basis'],
        'calculation_basis':'ДЛ: опубликованная базовая межтерминальная перевозка. До 35 кг — фиксированная сумма при объёме до 0,1 м³; далее max(минимум, вес × ₽/кг). '
        'Таблица до 10 000 кг; выше тариф не экстраполируется. Топливный сбор, адресная доставка и допуслуги учитываются отдельно по оригиналу.'}


def city(raw,selected):
    import pymupdf
    from .online_tariffs import number
    data=index(raw)
    if normalize_city(selected)!=data['origin']:raise ValueError(f'ДЛ: городской раздел этого PDF относится к {data["origin"]}')
    with pymupdf.open(stream=raw,filetype='pdf') as doc:
        for pn,page in enumerate(doc,1):
            text=page.get_text()
            if 'Тарифы на доставку от адреса и до адреса' not in text:continue
            lines=[(l['bbox'],' '.join(''.join(s['text'] for s in l['spans']).split())) for b in page.get_text('dict')['blocks'] for l in b.get('lines',[])]
            def label(pattern):
                hits=[box for box,txt in lines if re.fullmatch(pattern,txt,re.I)]
                if len(hits)!=1:raise ValueError('ДЛ: не подтверждены строки городской таблицы')
                return hits[0]
            pickup=label(r'Забор,?\s*руб');delivery=label(r'Отвоз,?\s*руб')
            weight=label(r'Весовой груз,?\s*кг');volume=label(r'Объ[её]мный груз,?\s*м[³3]')
            def prices(box):
                items=[]
                for b,txt in lines:
                    if abs(b[1]-box[1])<.8 and b[0]>box[2]:
                        items.append((b,number(txt)))
                return sorted(items)
            a,b=prices(pickup),prices(delivery)
            if len(a)<6 or len(a)!=len(b):raise ValueError('ДЛ: количество городских колонок не совпало')
            centers=[(box[0]+box[2])/2 for box,_ in a]
            edges=[weight[2]+2]+[(x+y)/2 for x,y in zip(centers,centers[1:])]+[page.rect.width]
            rows=[]
            for i,((pa,cost),(pb,delcost)) in enumerate(zip(a,b)):
                if abs((pb[0]+pb[2])/2-centers[i])>3:raise ValueError('ДЛ: городские колонки забора и доставки смещены')
                lo,hi=edges[i:i+2]
                def cell(y,next_y):
                    return ' '.join(txt for box,txt in sorted(lines,key=lambda item:(round(item[0][1],1),item[0][0]))
                                    if lo<=(box[0]+box[2])/2<hi and y-3<=box[1]<next_y-3)
                w=cell(weight[1],volume[1]);v=cell(volume[1],pickup[1])
                if not re.fullmatch(r'(?:до\s+\d+|\d[\d\s]*[–—-]\s*\d[\d\s]*)',w):raise ValueError('ДЛ: весовые границы городского PDF не подтверждены')
                if not re.search(r'\d',v):raise ValueError('ДЛ: объём городского PDF не подтверждён')
                rows.append({'weight':w,'volume':v,'pickup':cost,'delivery':delcost,'source_page':pn,'source_column':i+1,
                             'service_scope':'separate','service_basis':'Отдельные строки «Забор» и «Отвоз» в PDF ДЛ'})
            start=text.find('Стоимость указана')
            terms=' '.join(text[start:].split()) if start>=0 else 'Ограничения габаритов и допуслуги — по оригиналу.'
            return {'rows':rows,'source_page':pn,'document_date':data['document_date'],'tax_basis':data['tax_basis'],
                    'conditions':'Базовый тариф одного забора/отвоза. '+terms[:6000]}
    raise ValueError('ДЛ: в PDF нет текстового раздела доставки от адреса и до адреса')

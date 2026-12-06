"""Carrier-specific city sections; never reuse intercity columns as local delivery."""
import io,json,math,re
from urllib.parse import urljoin,urlsplit,urlencode,quote
from bs4 import BeautifulSoup
from .cities import normalize_city,city_pattern,UnpublishedTariff
from .tariff_documents import workbook_rows,pdf_reader,dated
from .source_conditions import tax_basis
from .online_tariffs import bounds

SOURCES={
'Werner':'https://wernerus.ru/clients/prices/','ДЛ':'https://www.dellin.ru/documents/',
'ПЭК':'https://pecom.ru/services/additional-features/zabor-i-dostavka-gruza/',
'КИТ':'https://tk-kit.ru/rates-new','Возовоз':'https://vozovoz.ru/tariffs/',
'Мейджик':'https://magic-trans.ru/tarify/','Байкал Сервис':'https://www.baikalsr.ru/services/additional/cargo_pick_up/',
'Главтрасса':'https://glavtrassa.ru/clients/prices/','Пролайн':'https://proline.su/ceny/',
'Фортуна':'https://fte.ru/price/','ФастТранс':'https://fastrans.ru/page/price/',
'Рейл Континент':'https://www.railcontinent.ru/tarify/dopolnitelnye-uslugi/avtoekspedirovanie/',
'АТЭК':'https://atec-logistic.ru/tariffs/','Новая Линия':'https://tknl.ru/price/',
'БСК':'https://123789.ru/prices','ЭкспедицияПлюс':'https://nevatk.ru/tarif/','CTSgroup':'https://cts-group.ru/expedition'}

def clean(x):return ' '.join(str(x or '').replace('\xa0',' ').split())
def num(x):
    from .online_tariffs import number
    # Currency suffixes are printed in the HTML cells; never strip qualifiers
    # such as «от» or «по запросу», which would turn a lower bound into a price.
    if isinstance(x,str):x=re.sub(r'\s*(?:₽|руб\.?)\s*$','',x.strip(),flags=re.I)
    try:return number(x)
    except ValueError:return None

def row(weight,pickup=None,delivery=None,**extra):
    """Independent services: an absent cell is never copied from its neighbour."""
    return {'weight':clean(weight),'pickup':num(pickup),'delivery':num(delivery),
            'service_scope':'separate','service_basis':'Отдельные столбцы забора и доставки в источнике',**extra}


def service_row(weight,price,*,scope,basis,**extra):
    if scope not in {'pickup','delivery','joint'} or not basis:
        raise ValueError('Не подтверждено, к какой городской услуге относится тариф')
    return row(weight,price if scope in {'pickup','joint'} else None,
               price if scope in {'delivery','joint'} else None,
               service_scope=scope,service_basis=basis,**extra)


def service_scope(text):
    """Classify the service heading/conditions, not a site's navigation menu."""
    text=clean(text).lower()
    if re.search(r'(?:забор\w*|сбор\w*)\s*(?:и|/|или|\()\s*доставк',text):return 'joint'
    if re.search(r'доставк\w*\s*(?:и|/|или|\()\s*(?:забор|сбор)',text):return 'joint'
    if re.search(r'при[её]м\w*\s*/\s*выдач',text):return 'joint'
    if re.search(r'забор|сбор груза|получение груза',text):return 'pickup'
    if re.search(r'доставк|до клиента|получател',text):return 'delivery'
    raise ValueError('В городском разделе не указано, относится ли цена к забору, доставке или обеим услугам. Загрузите городской шаблон с отдельными столбцами.')

def result(rows,text='',**meta):
    rows=[r for r in rows if r.get('pickup') is not None or r.get('delivery') is not None]
    if not rows:raise ValueError('В городском разделе не найдено подтверждённых цен')
    return {'rows':rows,'document_date':dated(text),'tax_basis':tax_basis(text),
        'conditions':'Тариф одного забора или отвоза между адресом и терминалом в черте города. Действует при соблюдении объёма, габаритов и условий исходного столбца. Дополнительные услуги не включены.',**meta}

def html_rows(table):
    return [[clean(c.get_text(' ',strip=True)) for c in tr.find_all(['td','th'],recursive=False)] for tr in table.select('tr') if tr.find_parent('table') is table]

def horizontal(rows,price_label,weight_label=r'вес|количество,?\s*кг',*,scope,basis):
    wi=next((i for i,r in enumerate(rows) if any(re.search(weight_label,clean(c),re.I) for c in r[:3])),None)
    if wi is None:raise ValueError('Городской прайс: не найдена строка веса')
    weights=rows[wi];start=next((i+1 for i,c in enumerate(weights) if re.search(weight_label,clean(c),re.I)),None)
    # Only the actual header columns are eligible; no guessed weight grid.
    cols=[j for j in range(start,len(weights)) if re.search(r'\d',clean(weights[j]))]
    pr=next((r for r in rows[wi+1:] if r and re.fullmatch(price_label,clean(r[0]),re.I)),None)
    if pr is None:raise ValueError('Не найдена строка базовой городской доставки')
    # HTML row-spans can omit the leading service column in following rows.
    count=len(cols);prices=pr[-count:]
    if len(prices)!=count:raise ValueError('Городской прайс: цены не совпали с весовыми колонками')
    volumes=next((r[-count:] for r in rows[wi+1:] if any(re.search(r'объ[её]м|количество,?\s*м',clean(c),re.I) for c in r[:2])),['']*count)
    dims=next((r[-count:] for r in rows[max(0,wi-2):wi+6] if r and 'габарит' in clean(r[0]).lower() and len(r)>=count+1),['']*count)
    return [service_row(weights[j],p,scope=scope,basis=basis,volume=clean(volumes[k]) if k<len(volumes) else '',dimensions=clean(dims[k]),source_column=j+1) for k,(j,p) in enumerate(zip(cols,prices))]


def expedition_city(rows,city):
    # Numbered rows are regional trips, even if the destination is in our city
    # catalog. Unnumbered city rows have their own weight/volume header, which
    # may occur repeatedly on one sheet. Districts may be combined only when
    # their published prices and limits are identical.
    exact=[(i,r) for i,r in enumerate(rows) if len(r)>4 and r[0] in (None,'') and normalize_city(r[1])==city]
    hits=exact or [(i,r) for i,r in enumerate(rows) if len(r)>4 and r[0] in (None,'') and re.fullmatch(re.escape(city)+r'\s*\(районы?:[^)]+\)',clean(r[1]),re.I)]
    found=[]
    for i,r in hits:
        wi=next((n for n in range(i-1,-1,-1) if any(re.fullmatch(r'Вес\s*\(кг\)',clean(c),re.I) for c in rows[n][:4])),None)
        if wi is None or wi+1>=i:continue
        w,v=rows[wi],rows[wi+1]
        if not any('объем' in clean(c).lower().replace('ё','е') for c in v[:4]):continue
        values=[service_row(w[j],round(num(r[j]),6) if num(r[j]) is not None else None,scope='joint',basis='Тарифы на забор/доставку: общий столбец',volume=clean(v[j]) if j<len(v) else '',source_row=i+1,source_column=j+1)
                for j in range(4,min(len(w),len(r))) if re.fullmatch(r'\d[\d\s.,–—-]*(?:кг)?',clean(w[j]),re.I)]
        if values:found.append((values,clean(r[1])))
    if not found:return None
    signature=lambda values:[(r['weight'],r['pickup'],r['delivery'],r['volume']) for r in values]
    if any(signature(v)!=signature(found[0][0]) for v,_ in found[1:]):raise ValueError('ЭкспедицияПлюс: районы города имеют разные тарифы; нужен выбор района по оригиналу')
    for r in found[0][0]:r['area']='; '.join(name for _,name in found)
    return found[0][0]

def parse_workbook(raw,company,city):
    candidates=[]
    sheets=list(workbook_rows(raw))
    published=[title for title,_ in sheets if clean(title).lower()=='для размещения на сайте'] if company=='Мейджик' else []
    for title,rr in sheets:
        if published and title not in published:continue
        rows=list(rr);intro='\n'.join(' '.join(clean(x) for x in r) for r in rows[:24])
        if company=='Фортуна':
            if normalize_city(title)!=city or not re.search(r'Забор и доставка груза по городу\s+'+city_pattern(city),intro,re.I):continue
            values=horizontal(rows,r'Забор/доставка',scope='joint',basis='Забор/доставка: общий столбец городского прайса')
        elif company=='ЭкспедицияПлюс':
            values=expedition_city(rows,city)
            if not values:continue
        elif company=='Рейл Континент':
            if city=='Москва' and re.search('по Москве',intro,re.I):
                values=horizontal(rows,r'Стоимость перевозки по г\.Москва, руб',r'количество,?\s*кг',scope='joint',basis='Общая таблица автоэкспедирования; услуга дверь–терминал / терминал–дверь: https://www.railcontinent.ru/services/dopolnitelnye-uslugi/avtoekspedirovanie/')
            else:
                hits=[(i,r) for i,r in enumerate(rows) if len(r)>2 and normalize_city(r[1])==city]
                if not hits:
                    # Preserve the published service-area condition. Do not
                    # treat heated carriage or a special district as a base rate.
                    hits=[(i,r) for i,r in enumerate(rows) if len(r)>2 and re.fullmatch(re.escape(city)+r'\s*\((?:через\s+[^)]+|кроме удал[её]нных районов)\)',clean(r[1]),re.I)]
                if len(hits)!=1:continue
                i,r=hits[0];wr=next((r for r in rows[:8] if len(r)>2 and 'вес' in clean(r[1]).lower()),None)
                if not wr:continue
                vr=next((r for r in rows[:8] if len(r)>2 and 'объем' in clean(r[1]).lower()),['']*len(wr))
                values=[service_row(wr[j],r[j],scope='joint',basis='Общая таблица автоэкспедирования; дверь–терминал / терминал–дверь: https://www.railcontinent.ru/services/dopolnitelnye-uslugi/avtoekspedirovanie/',volume=clean(vr[j]),area=clean(r[1]),source_row=i+1,source_column=j+1) for j in range(2,min(len(wr),len(r)))]
        elif company=='Мейджик':
            if not re.search(r'по городу\s+(?:г\.\s*)?'+city_pattern(city)+r'(?![а-яё])',intro,re.I):continue
            wi=next((i for i,r in enumerate(rows) if len(r)>4 and clean(r[3])=='Вес (кг)'),None)
            matches=[(i,r) for i,r in enumerate(rows) if len(r)>4 and clean(r[1])=='Автоэкспедирование по городу *' and clean(r[3])=='руб']
            if wi is None or len(matches)!=1:continue
            i,r=matches[0];w=rows[wi];v=rows[wi+1];d=rows[wi+2]
            values=[];dimension=''
            for j in range(4,len(w)):
                if not re.fullmatch(r'до\s+[\d\s]+',clean(w[j]),re.I):raise ValueError('Мейджик: изменились весовые колонки городского файла')
                if j<len(d) and clean(d[j]):dimension=clean(d[j])
                values.append(service_row(w[j],r[j] if j<len(r) else None,scope=service_scope(' '.join(clean(v) for rr in rows for v in rr)),basis='Условия городского автоэкспедирования в исходном Excel',volume=clean(v[j]),dimensions=dimension,source_row=i+1,source_column=j+1))
        else:continue
        candidates.append(result(values,intro,sheet=title))
    if len(candidates)!=1:raise UnpublishedTariff(f'{company}: городской прайс для {city} не найден однозначно')
    return candidates[0]

def _html(raw):
    # One DOM per document while indexing its cities. The DOM is read-only.
    from .tariff_documents import _SESSION
    cache=_SESSION.get();key=('city-html',raw)
    if cache is not None and key in cache:return cache[key]
    s=BeautifulSoup(raw,'lxml');value=(s,s.get_text(' ',strip=True))
    if cache is not None:cache[key]=value
    return value

def html_cities(raw,company):
    """Only cities explicitly named in city-service headings are candidates."""
    from .cities import city_names
    s,text=_html(raw)
    if company=='CTSgroup':
        prefix='Тарифы на перевозку груза по городу '
        return list(dict.fromkeys(normalize_city(clean(h.text)[len(prefix):]) for h in s.select('h2') if clean(h.text).startswith(prefix)))
    selector='h4' if company=='БСК' else 'h2'
    headings=[clean(h.text) for h in s.select(selector)]
    if company=='БСК':
        prefix='Стоимость экспедирования в черте города '
        names={normalize_city(h[len(prefix):]) for h in headings if h.startswith(prefix)}
        return [c for c in city_names() if c in names]
    prefix={'Пролайн':'Экспедирование по ','ФастТранс':'Получение груза в '}.get(company)
    if not prefix:return []
    headings=[h[len(prefix):] for h in headings if h.startswith(prefix)]
    return [c for c in city_names() if any(re.fullmatch(city_pattern(c),h,re.I) for h in headings)]

def parse_html(raw,company,city):
    s,alltext=_html(raw)
    if company=='Пролайн':
        headings=[h for h in s.select('h2') if re.fullmatch(r'Экспедирование по '+city_pattern(city),clean(h.text),re.I)]
        if len(headings)!=1:raise UnpublishedTariff('Пролайн: нет городского раздела '+city)
        t=headings[0].find_next('table');rs=html_rows(t)
        section=' '.join(clean(x) for r in rs for x in r)
        # Common conditions below the city tables explicitly cover both legs.
        notes=' '.join(clean(x.text) for x in s.select('p,li') if re.search(r'забор\w*\s*/\s*доставк',clean(x.text),re.I))
        values=horizontal(rs,r'Цена за весь груз, руб',scope=service_scope(notes),basis=notes[:600])
    elif company=='БСК':
        h=[h for h in s.select('h4') if clean(h.text)=='Стоимость экспедирования в черте города '+city]
        if len(h)!=1:raise UnpublishedTariff('БСК: нет городского раздела '+city)
        rs=html_rows(h[0].find_next('table'))
        section=' '.join(clean(x) for r in rs for x in r)
        values=horizontal(rs,r'Стоимость \(рубль\)',scope='joint',basis='Общая таблица экспедирования по городу; адрес–терминал / терминал–адрес: https://123789.ru/uslugi/adresnaya-dostavka-i-zabor-gruza')
    elif company=='АТЭК':
        sections=[x for x in s.select('.tariff-matrix') if 'внутригородскую' in clean(x.select_one('h3').text if x.select_one('h3') else '')]
        if len(sections)!=1:raise ValueError('АТЭК: городской раздел не найден')
        rr=html_rows(sections[0].select_one('table'))
        # Weight and volume share one cell; retain each independently.
        volumes=[]
        for r in rr:
            if r and 'Вес и объём' in r[0]:
                volumes=[re.split(r'кг',v,flags=re.I)[-1].strip() for v in r[1:]]
                r[:]=[r[0]]+[re.split(r'кг',v,flags=re.I)[0]+' кг' for v in r[1:]]
        label=next((r[0] for r in rr if r and re.fullmatch(r'Стоимость экспедирования \(забор/доставка\)|Перевозка до клиента',r[0])),None)
        values=horizontal(rr,re.escape(label or ''),scope=service_scope(label),basis=label)
        for i,v in enumerate(values):
            v['volume']=volumes[i]
            v['dimensions']='; '.join(r[0]+': '+r[i+1] for r in rr if r[0] in {'Длина, м','Высота, м'} and len(r)>i+1)
            v['pallets']=next((r[i+1] for r in rr if r[0]=='Паллет (евро), шт.' and len(r)>i+1),'')
    elif company=='Новая Линия':
        selected=s.select('select[name="CITY[]"] option[selected]')
        city_matches=[o for o in selected if normalize_city(o.text)==city or (city=='Москва' and clean(o.text).startswith('Москва-'))]
        # The service endpoint prints the selected city in its result container.
        marker=s.select_one('.price__result')
        if not city_matches and not re.search(city_pattern(city),clean(marker.text if marker else alltext),re.I):raise ValueError('Новая Линия: город не подтверждён в ответе')
        tables=[t for t in s.select('table') if any(r and clean(r[0])=='Автоэкспедирование по городу' for r in html_rows(t))]
        if len(tables)!=1:raise ValueError('Новая Линия: не найдена единственная таблица автоэкспедирования')
        section=clean(tables[0].get_text(' ',strip=True))
        values=horizontal(html_rows(tables[0]),r'Автоэкспедирование по городу',scope='joint',basis='Единая строка автоэкспедирования. Услуга на терминал или с терминала: https://tknl.ru/services/avtoekspedirovanie-gruzov/')
    elif company=='ФастТранс':
        headers=[h for h in s.select('h2') if re.fullmatch(r'Получение груза в '+city_pattern(city),clean(h.text),re.I)]
        if len(headers)!=1:raise UnpublishedTariff('ФастТранс: нет городской таблицы '+city)
        t=headers[0].find_next('table');rr=html_rows(t)
        if not rr or 'Стоимость точки, руб.' not in rr[0]:raise ValueError('ФастТранс: изменились столбцы городской таблицы')
        col=rr[0].index('Стоимость точки, руб.')
        notes=' '.join(clean(x.text) for x in s.select('p,li') if re.search(r'забор\w*\s*(?:/|или)\s*доставк',clean(x.text),re.I))
        scope=service_scope(notes) if notes else 'pickup'
        values=[service_row(r[0],r[col],scope=scope,basis=notes[:600] or clean(headers[0].text),volume=r[1],dimensions=' × '.join(r[2:5]),pallets=r[5],source_row=i+2) for i,r in enumerate(rr[1:]) if len(r)>col]
    elif company=='CTSgroup':
        if html_cities(raw,company)!=[city]:raise UnpublishedTariff('CTSgroup: город в заголовке ответа не совпал с выбранным')
        candidates=[]
        # The site has a wrapping layout table and variable extra columns.
        # Expand colspans in the header to locate the base tariff by its name.
        for t in s.select('form#prices table') or s.select('table'):
            rr=html_rows(t)
            header=next((tr for tr in t.select('tr') if tr.find_parent('table') is t and tr.find('th')),None)
            if header is None:continue
            cols=[]
            for cell in header.find_all(['td','th'],recursive=False):cols.extend([clean(cell.text)]*int(cell.get('colspan',1)))
            base=[j for j,x in enumerate(cols) if re.fullmatch(r'Тариф \(в пределах (?:МКАД|города)\)',x,re.I)]
            if len(base)!=1 or not any('Вес' in x for x in cols):continue
            col=base[0]
            if not re.search(r'заявки на сбор/доставку',alltext,re.I):raise ValueError('CTSgroup: общие условия сбора/доставки не подтверждены')
            vals=[service_row(r[0],r[col],scope='joint',basis='Общий тариф экспедирования; примечание «Заявки на сбор/доставку»',volume=r[1],dimensions=' × '.join(r[2:5]),pallets=r[5],source_row=i+1,source_column=col+1,area=cols[col]) for i,r in enumerate(rr) if len(r)>col and re.match(r'от\s*\d',r[0],re.I)]
            if vals and vals not in candidates:candidates.append(vals)
        if len(candidates)!=1:raise ValueError('CTSgroup: городская таблица не распознана однозначно')
        values=candidates[0]
    else:raise ValueError(company+': формат городской страницы изменился. Можно загрузить городской прайс или заполнить шаблон.')
    return result(values,alltext)

def parse_kit(raw,city):
    for pn,page in enumerate(pdf_reader(raw).pages,1):
        text=page.extract_text(extraction_mode='layout') or ''
        match=re.search(r'Тарифы на забор/доставку груза по г\.\s*'+city_pattern(city)+r'(?![а-яё])',text,re.I)
        if not match:continue
        part=text[match.end():].split('Расчет стоимости')[0];lines=part.splitlines()
        wr=next((l for l in lines if 'Вес груза, кг' in l),None)
        if not wr:continue
        weights=re.findall(r'[≤<>]\s*\d[\d ]*(?:[,.]\d+)?\s*кг',wr)
        labels=['Объем груза','Забор груза по городу','Доставка груза по городу']
        selected=[next((l for l in lines if label in l),None) for label in labels]
        if not all(selected):continue
        a=re.split(r'\s{2,}',selected[1].strip())[1:];b=re.split(r'\s{2,}',selected[2].strip())[1:]
        v=re.split(r'\s{2,}',selected[0].strip())[1:]
        if not(len(weights)==len(a)==len(b)==len(v)):raise ValueError('КИТ: столбцы городского PDF не совпали')
        return result([row(w,p,d,volume=vv,source_page=pn) for w,p,d,vv in zip(weights,a,b,v)],text)
    raise UnpublishedTariff('КИТ: нет городского раздела для '+city)

def discover(raw,page,pattern):
    links=[]
    for a in BeautifulSoup(raw,'lxml').select('a[href]'):
        url=urljoin(page,a['href'])
        if (urlsplit(url).hostname or '').removeprefix('www.')!=(urlsplit(page).hostname or '').removeprefix('www.'):continue
        if re.search(pattern,clean(a.text),re.I) and re.search(r'\.xlsx?$',urlsplit(url).path,re.I):links.append(url)
    if len(set(links))!=1:raise ValueError('Не найдена единственная текущая ссылка на городской прайс')
    return quote(links[0],safe=':/?&=%')

def collect(company,city,*,should_stop=None):
    from .online_tariffs import fetch
    from .carrier_catalogs import kit_origin,select_city_id,fastrans_route_url,bsk_route_url
    page=SOURCES[company]
    if company=='ПЭК':
        from .pek_city import collect_city
        return collect_city(city,should_stop=should_stop)
    if company=='Байкал Сервис':
        from .baikal import collect_city
        return collect_city(city,should_stop=should_stop)
    def read(url,fmt='HTML'):
        return fetch(company,city,city,url,fmt,page)
    if company in {'Фортуна','ЭкспедицияПлюс','Рейл Континент'}:
        raw,_=read(page)
        pattern={'Фортуна':'Прайс на экспедирование','ЭкспедицияПлюс':'Тарифы на забор/доставку',
          'Рейл Континент':r'Автоэкспедирование по г\.Москва' if city=='Москва' else r'Тарифы на автоэкспедирование \(по городу\)'}[company]
        url=discover(raw,page,pattern);fmt=urlsplit(url).path.rsplit('.',1)[1].upper();raw,meta=read(url,fmt)
        return parse_workbook(raw,company,city),meta,raw,fmt.lower()
    if company=='КИТ':
        url='https://tk-kit.ru/rates-new/get-pdf-new?'+urlencode({'id':'none','name':'Дополнительные услуги в гор. '+city,'transport_out_code':kit_origin(city),'transport_in_code':'','currency':'RUB','typeF':3})
        raw,meta=read(url,'PDF');return parse_kit(raw,city),meta,raw,'pdf'
    if company=='АТЭК':
        from .atec import route_document
        raw,meta=route_document(city,city)
    elif company=='Новая Линия':
        selected='Москва-Юг' if city=='Москва' else city
        # The normal page contains FROM/TO; SERVICE=CITY renders the city form.
        ident=select_city_id(page+'?SERVICE=CITY','select[name="CITY[]"]',selected,company)
        raw,meta=read('https://tknl.ru/price/dev.php?'+urlencode({'AJAX':'N','RESULT':'Y','PDF':'N','SERVICE':'CITY','CITY[]':ident}))
        meta['origin_terminal']=selected
    elif company=='ФастТранс':
        from .fastrans import origin_document
        raw,meta=origin_document(city)
    elif company=='БСК':
        # The published selector's 0 means «Во все»: city sections accompany it.
        ident=select_city_id(page,'#ship_city',city,company)
        raw,meta=read(page+'?'+urlencode({'ship_city[]':ident,'dest_city[]':'0','action':'show'}))
    elif company=='CTSgroup':
        raw,meta=read(page)
        s,_=_html(raw);form=s.select_one('form#prices')
        if form is None or form.get('method','get').lower()!='get':raise ValueError('CTSgroup: изменилась форма выбора города')
        ids={x.get('data-value') for x in form.select('[data-value]') if normalize_city(clean(x.text))==city}
        if len(ids)!=1:raise UnpublishedTariff('CTSgroup: город отсутствует в официальном списке экспедирования')
        action=urljoin(page,form.get('action') or page)
        if urlsplit(action).hostname!=urlsplit(page).hostname:raise ValueError('CTSgroup: форма ведёт на другой сайт')
        raw,meta=read(action+'?'+urlencode({'city':ids.pop()}))
    elif company=='Мейджик':
        raw,meta=read('https://magic-trans.ru/include/mt-dispatch.php?'+urlencode({'dataCity':city}),'JSON')
        data=json.loads(raw)
        if not isinstance(data,list):raise ValueError('Мейджик: изменился ответ городского прайса')
        links={urljoin(page,r.get('urlDocument','')) for r in data if isinstance(r,dict) and r.get('urlDocument')}
        if len(links)!=1:raise ValueError('Мейджик: не найден единственный текущий городской Excel')
        url=links.pop()
        if urlsplit(url).hostname!='magic-trans.ru' or not urlsplit(url).path.lower().endswith('.xlsx'):raise ValueError('Мейджик: ссылка на прайс не подтверждена')
        raw,meta=read(url,'XLSX')
        return parse_workbook(raw,company,city),meta,raw,'xlsx'
    else:raw,meta=read(page)
    return parse_html(raw,company,city),meta,raw,'html'

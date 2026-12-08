"""Read explicit PEK city-service sections, never intercity or per-km columns.

No embedded cities, weights or prices. Unsupported/ambiguous layouts fail closed.
"""
import re
from .cities import normalize_city,city_pattern
from .tariff_documents import workbook_rows
from .city_sources import clean,num,result,service_row

_SERVICE=re.compile(r'(?:забор\w*\s*(?:и|/|или)\s*доставк|доставк\w*\s*(?:и|/|или)\s*забор)',re.I)
_WEIGHT=re.compile(r'вес(?:\s+груза)?\s*[,(/]?\s*кг',re.I)
_FOREIGN_CURRENCY=re.compile(r'\b(?:USD|EUR|CNY|KZT|BYN)\b|[$€¥]|доллар|евро|юан|тенге|белорусск',re.I)

def _weight(value):
    text=clean(value).replace('≤','до ').replace('<','< ')
    if not re.fullmatch(r'(?:до\s*|<\s*|от\s*)?\d[\d\s.,]*(?:\s*[-–—]\s*\d[\d\s.,]*)?\s*(?:кг)?',text,re.I):return None
    # Bare numbers in the weight row are upper limits, as labelled by that row.
    if re.fullmatch(r'\d[\d\s.,]*',text):text='до '+text
    return text

def parse_workbook(raw,city):
    city=normalize_city(city);matches=[]
    for title,source in workbook_rows(raw):
        rows=list(source)
        intro=title+' '+' '.join(clean(v) for row in rows[:20] for v in row)
        if not re.search(r'\bПЭК\b|pecom\.ru',intro,re.I):continue
        for wi,header in enumerate(rows):
            lead=next((j for j,v in enumerate(header[:4]) if _WEIGHT.search(clean(v))),None)
            if lead is None:continue
            cols=[(j,_weight(v)) for j,v in enumerate(header) if j>lead and _weight(v)]
            if not cols:continue
            context=title+' '+' '.join(clean(v) for row in rows[max(0,wi-10):wi+1] for v in row)
            if not _SERVICE.search(context):continue
            if _FOREIGN_CURRENCY.search(context):raise ValueError('ПЭК: валюта раздела отличается от рублей. Используйте городской прайс в рублях.')
            # A section must name the city. A route/destination elsewhere is not evidence.
            city_named=normalize_city(title)==city or bool(re.search(r'(?:городу|город|г\.|филиал(?:а|е)?)\s*[«"“]?\s*'+city_pattern(city)+r'(?![а-яё])',context,re.I))
            end=next((i for i in range(wi+1,len(rows)) if any(_WEIGHT.search(clean(v)) for v in rows[i][:4])),min(wi+18,len(rows)))
            block=rows[wi+1:end]
            prices={};volume={};dimensions={};sources={}
            for offset,row in enumerate(block,wi+2):
                label=' '.join(clean(v) for v in row[:lead+1])
                if re.search(r'объ[её]м',label,re.I):volume={j:clean(row[j]) for j,_ in cols if j<len(row)};continue
                if re.search(r'габарит',label,re.I):dimensions={j:clean(row[j]) for j,_ in cols if j<len(row)};continue
                if re.search(r'за город|километр|руб\s*/\s*к[гм]|₽\s*/\s*к[гм]|дополнител|разгруз|погруз',label,re.I):continue
                is_city_row=any(normalize_city(v)==city for v in row[:lead+1])
                if not city_named and not is_city_row:continue
                if is_city_row:scope='joint'
                elif not re.search(r'по городу|в черте города|в пределах города|забор|доставк',label,re.I):continue
                elif _SERVICE.search(label):scope='joint'
                elif re.search('забор',label,re.I):scope='pickup'
                elif re.search('доставк',label,re.I):scope='delivery'
                elif re.search(r'цен[аы]|стоимость|тариф',label,re.I):scope='joint'
                else:continue
                if scope in prices:raise ValueError('ПЭК: несколько городских цен для одной услуги. Уточните район или используйте городской шаблон.')
                if _FOREIGN_CURRENCY.search(' '.join(clean(v) for v in row)):raise ValueError('ПЭК: цена указана в другой валюте. Используйте городской прайс в рублях.')
                prices[scope]={j:num(row[j]) for j,_ in cols if j<len(row)};sources[scope]=offset
            if not prices:continue
            if 'joint' in prices and len(prices)>1:raise ValueError('ПЭК: общая и отдельные цены пересекаются; требуется проверка документа')
            values=[]
            for j,weight in cols:
                if 'joint' in prices:
                    value=prices['joint'].get(j)
                    if value is None:continue
                    if value<0:raise ValueError('ПЭК: отрицательная цена')
                    item=service_row(weight,value,scope='joint',basis='Раздел «Забор и доставка», цена по городу из файла ПЭК',source_row=f'{title}!{sources["joint"]}')
                else:
                    pickup=prices.get('pickup',{}).get(j);delivery=prices.get('delivery',{}).get(j)
                    if pickup is None and delivery is None:continue
                    if any(v is not None and v<0 for v in (pickup,delivery)):raise ValueError('ПЭК: отрицательная цена')
                    item={'weight':weight,'pickup':pickup,'delivery':delivery,'service_scope':'separate',
                          'service_basis':'Отдельные строки забора и доставки в файле ПЭК','source_row':title+': '+str(sources)}
                values.append({**item,'source_column':j+1,'volume':volume.get(j,''),'dimensions':dimensions.get(j,'')})
            if values:matches.append(result(values,intro+' '+context,sheet=title))
    if len(matches)!=1:raise ValueError('ПЭК: не найден единственный раздел забора/доставки по городу '+city+'. Межгород не используется. Выберите городской Excel или заполните шаблон.')
    return matches[0]

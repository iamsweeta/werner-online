"""Populate the customer's workbook structure exclusively from application data.

The bundled template contains headings and formatting only, never customer
prices. Small parcels and MIN are RUB; heavy columns are RUB/kg (calculated quotes carry an explicit comment),
matching the reference workbook's two types of price columns.
"""
from __future__ import annotations

import io
import math
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from copy import copy
from datetime import datetime,timezone
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.comments import Comment
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.cell.cell import MergedCell
from openpyxl.workbook.views import BookView
from openpyxl.workbook.properties import CalcProperties
from openpyxl.workbook.defined_name import DefinedName

from . import v42_engine as e
from .tariff_model import tariff_value, is_rate_profile

SHEETS = {'Werner':'WernerNEW', 'Рейл Континент':'РейлКонтинент',
          'Новая Линия':'НоваяЛиния'}
GRAPH_SHEETS = ['WernerNEW','WernerOld','ДЛ','ПЭК','КИТ','Возовоз','Мейджик',
                'Главтрасса','Пролайн','Фортуна','ФастТранс',
                'РейлКонтинент','АТЭК','НоваяЛиния','БСК','ЭкспедицияПлюс','CTSgroup',
                'Енисей','Терминал','Сибтехнотранс','ИмперияАвто','Магистраль',
                'Транзит','АРТК','Аскор','КараванКарго','СолнечныйМагадан','Анкор',
                'ЖелдорАльянс','ЖелдорЭкспресс','МТК авто','МТК жд','Байкал Сервис']
HELPER_SHEETS = {'Сравнение-старыеW-новыеW','новыеW','старыеW','Ценообразование',
                 'склейка','рабочий','Графики','Направления'}


def _text(ws, row, col, value):
    # Clearing a blank must not allocate a new Cell. The reference contains
    # 30 unused volume columns on every carrier sheet; creating them multiplied
    # the memory footprint on a 512 MB hosting plan.
    existing=ws._cells.get((row,col))
    if isinstance(existing,MergedCell):return existing
    if value is None and existing is None:return None
    cell = ws.cell(row, col)
    if value is None:
        cell.value=None
        return cell
    cell.value=str(value)
    cell.data_type = 's'  # remote errors and filenames never become formulas
    return cell


def _routes(origin, destination, all_loaded):
    current = e.route_pair(origin, destination)
    found = {current}
    if all_loaded:
        found.update(e.ROUTE_CONFIG)
        from .data_store import paths as stored_paths
        paths = stored_paths(e.RUNTIME_DIR/'routes','*.json')
        paths += stored_paths(e.RUNTIME_DIR/'imports'/'routes','*.json')
        for path in paths[:1000]:
            data = e._read_json(path, {})
            candidates = [data.get('route', {})] + list(data.get('companies', {}).values())
            for row in candidates:
                o, d = row.get('origin'), row.get('destination')
                if o and d and e.is_supported_route(o,d):found.add(e.route_pair(o,d))
    return [current] + sorted(found-{current})


def _allowed(item, live_only, include_imports):
    return not live_only or item.get('online') or (include_imports and item.get('uploaded'))


def _value(item, profile, live_only, include_imports):
    if item.get('bulk_status')=='pending' or not _allowed(item,live_only,include_imports):return None
    value=tariff_value(item, profile)
    return round(value,4) if value is not None else None



def build_workbook(origin, destination, selected, *, live_only=False, include_imports=True, all_loaded=True,
                   routes_override=None, matrix_provider=None, collection_info=None, audit_stream=None,grid_stream=None):
    if grid_stream:
        with grid_stream.outline() as outline:wb=load_workbook(outline)
    else:wb=load_workbook(e.DATA_DIR/'export_template.xlsx')
    # The reference's file creation date is not a tariff date.
    wb.properties.created=datetime.now(timezone.utc).replace(tzinfo=None)
    wb.properties.modified=wb.properties.created
    wb.properties.title='Сравнение тарифов — данные приложения'
    if 'Грузопоток' in wb:del wb['Грузопоток']
    if 'Байкал Сервис' not in wb:
        ws=wb.copy_worksheet(wb['ДЛ']);ws.title='Байкал Сервис'
    mapping={SHEETS.get(c,c):c for c in e.COMPANIES}
    routes=list(routes_override) if routes_override is not None else _routes(origin,destination,all_loaded)
    if not routes:raise ValueError('Нет маршрутов для Excel')
    origin,destination=routes[0]
    n=len(routes)+1
    selected=set(selected)
    # One snapshot protects the export from a concurrent import/refresh.
    if matrix_provider is not None:
        data=((route,matrix_provider(*route)) for route in routes)
    else:
        with e.STATE_LOCK:
            from .document_imports import pack
            snapshot={}
            for route in routes:
                documents=pack(*route) if include_imports else {}
                packs=(e._base_pack(*route),e._live_pack(*route),documents)
                rows=[{'profile':p,'items':[e._route_quote(c,*route,p['id'],packs) for c in e.COMPANIES]} for p in e.COMMON_PROFILES]
                if include_imports:
                    for row in rows:
                        for item in row['items']:item['collected_online']=bool(item.get('online'))
                snapshot[route]=rows
        data=snapshot.items()
    values={};calculated_notes={}
    counts={'online':0,'saved':0,'document':0,'manual':0,'missing':0}
    from .price_dates import PriceDates
    price_dates=PriceDates()
    audit=wb.create_sheet('Источники')
    audit.append(['Компания','Откуда','Куда','Диапазон','Стоимость отправки, ₽','Статус',
                  'Получено','Официальный URL','Расчёт','Файл пользователя','Дата документа',
                  'SHA256','Страница / строка','Причина отсутствия / ошибка','Опубликованная ставка, ₽/кг','Минимальная плата, ₽','Условия НДС'])
    if audit_stream:audit_stream.bind(audit)
    append_audit=audit_stream.append if audit_stream else audit.append
    covered={};by_route={}
    for route, rows in data:
        audit_groups={}
        covered[route]=set();by_route[route]=0
        for row in rows:
            p=row['profile']
            for item in row['items']:
                c=item['company']
                value=_value(item,p,live_only,include_imports) if c in selected else None
                if value is not None:
                    values[(route,c,p['id'])]=value
                    if not p.get('is_minimum_profile'):
                        covered[route].add(c);by_route[route]+=1
                    if not p.get('is_minimum_profile'):price_dates.add(item.get('captured_at'))
                if value is not None and item.get('rate_basis')=='calculated_intercity_total_divided_by_weight':
                    calculated_notes[(route,c,p['id'])]='Калькулятор: цена за кг. '+str(item.get('calculation_basis') or '')+'\nПолучено: '+str(item.get('captured_at') or '')+'\nИсточник: '+str(item.get('source_url') or '')
                if c not in selected:continue
                verified_now=bool(item.get('collected_online') if collection_info else item.get('online'))
                if _allowed(item,live_only,include_imports) and tariff_value(item,p) is not None:
                    counts['manual' if item.get('manual') else 'document' if item.get('uploaded') else 'online' if verified_now else 'saved']+=1
                else:counts['missing']+=1
                allowed=_allowed(item,live_only,include_imports)
                status=('Введено вручную' if item.get('manual') else 'Проверено при сборе' if collection_info and verified_now else 'Файл пользователя' if item.get('uploaded') else 'LIVE' if not collection_info and item.get('online')
                        else 'Сохранённая цена' if item.get('price') is not None else 'Нет данных')
                if collection_info and item.get('availability')=='on_request':status='По запросу'
                if item.get('rate_basis')=='calculated_intercity_total_divided_by_weight':status+=' · калькулятор'
                if item.get('bulk_status')=='pending':status='Не проверено'
                record=[c,*route,p['label'],item.get('comparison_value') if allowed else None,status,
                              item.get('captured_at'),item.get('source_url'),item.get('calculation_basis'),
                              item.get('original_filename'),item.get('document_date'),item.get('sha256'),
                              str(item.get('source_page') or item.get('source_row') or ''),
                              item.get('refresh_error') or item.get('latest_availability_message') or ('Источник даёт сумму отправки; ставка за кг не опубликована' if is_rate_profile(p) and item.get('comparison_value') is not None and tariff_value(item,p) is None else item.get('message') if item.get('price') is None else ''),
                              item.get('published_rate_per_kg') if allowed else None,item.get('minimum_charge') if allowed else None,item.get('tax_basis') or 'Не определены; см. оригинал']
                if collection_info:
                    record[6]=record[6] or item.get('checked_at')
                    key=tuple(str(v or '') for i,v in enumerate(record) if i not in (3,4))
                    if key not in audit_groups:audit_groups[key]=record
                    else:
                        audit_groups[key][3]+=', '+p['label']
                        audit_groups[key][4]=None
                else:append_audit(record)
        for record in audit_groups.values():append_audit(record)
    # The route catalogue keeps the customer's order. Open the chart on a route
    # with actual prices, rather than a blank first city when the report is partial.
    graph_route=routes[0]
    if collection_info:
        graph_route=max(routes,key=lambda route:sum(values.get((route,c,p['id'])) is not None for c in selected for p in e.COMMON_PROFILES))
    graph_row=routes.index(graph_route)+2
    body_font=Font(name='Arial',size=10)
    body_alignment=Alignment(vertical='center')
    if grid_stream:grid_stream.bind(routes,values,mapping,e.COMMON_PROFILES)
    for ws in wb:
        if ws.title in HELPER_SHEETS or ws.title=='Источники':continue
        company=mapping.get(ws.title)
        _text(ws,1,1,ws.title);_text(ws,1,3,None)
        for idx,route in enumerate(routes,start=2):
            if grid_stream:
                for col,p in enumerate(e.COMMON_PROFILES,start=4):
                    note=calculated_notes.get((route,company,p['id']))
                    if note:ws.cell(idx,col).comment=Comment(note,'Источник тарифа')
                continue
            ws.cell(idx,1,idx-1);_text(ws,idx,2,route[0]);_text(ws,idx,3,route[1])
            for col,p in enumerate(e.COMMON_PROFILES,start=4):
                val=values.get((route,company,p['id']))
                if isinstance(val,(int,float)):
                    ws.cell(idx,col,val)
                else:_text(ws,idx,col,val)
                if (route,company,p['id']) in calculated_notes:
                    ws.cell(idx,col).comment=Comment(calculated_notes[(route,company,p['id'])],'Источник тарифа')
            # The reference has volume columns. No volume tariffs are invented
            # from the weight grid or copied from the customer's workbook.
            for col in range(34,64):_text(ws,idx,col,None)
        ws.freeze_panes='D2';ws.auto_filter.ref=f'A1:AF{n}'
    glue=wb['склейка']
    for col,value in enumerate(['№','Из','В','Маршрут','Строка'],start=1):_text(glue,1,col,value)
    directions=wb['Направления']
    for col,name in enumerate(['Источник','Компаний с ценами','Тарифов по весу'],5):
        _text(directions,1,col,name)
        directions.column_dimensions[get_column_letter(col)].width=26
    directions.column_dimensions['C'].width=25;directions.column_dimensions['D'].width=29
    directions.freeze_panes='C2';directions.auto_filter.ref=f'B1:G{n}'
    for r,(o,d) in enumerate(routes,start=2):
        for col,value in enumerate([r-1,o,d,f'{o} → {d}',r],start=1):
            glue.cell(r,col,value)
        directions.cell(r,2,r-1);_text(directions,r,3,o);_text(directions,r,4,d)
        _text(directions,r,5,('Сохранённые данные' if collection_info.get('mode')=='saved' else 'Общий онлайн-сбор') if collection_info else 'Выбранный' if r==2 else 'Сохранённый')
        directions.cell(r,6,len(covered[(o,d)]));directions.cell(r,7,by_route[(o,d)])
    graph=wb['Графики'];work=wb['рабочий']
    _text(graph,16,2,graph_route[0]);_text(graph,16,6,graph_route[1])
    _text(graph,14,2,None);_text(graph,15,2,None)
    _text(graph,18,3,None);graph.column_dimensions['D'].hidden=True
    _text(graph,54,2,None)
    _text(graph,55,2,None)
    if collection_info:
        _text(graph,54,2,None)
        _text(graph,56,2,None)
        report=wb.create_sheet('Сбор')
        dates=price_dates.summary()
        for label,value in [
            ('Отчёт','Все компании и маршруты'),('Задание создано' if collection_info.get('mode')=='saved' else 'Начало проверки',collection_info['created_at']),
            ('Задание обновлено' if collection_info.get('mode')=='saved' else 'Последний ответ',collection_info['updated_at']),('Создан Excel',datetime.now().astimezone().isoformat(timespec='seconds')),
            ('Маршрутов в плане',collection_info['total_routes']),
            ('Маршрутов с ценами в этом файле',sum(bool(v) for v in covered.values())),
            ('Обработано из сохранённых данных' if collection_info.get('mode')=='saved' else 'Маршрутов с начатой проверкой',collection_info.get('started_routes',collection_info['completed_routes'])),
            ('Маршрутов обработано' if collection_info.get('mode')=='saved' else 'Проверены все компании на маршруте',collection_info['completed_routes']),
            ('Маршрутов в этом файле',len(routes)),('Позиций в плане' if collection_info.get('mode')=='saved' else 'Проверок компаний в плане',collection_info['total_checks']),
            ('Позиций обработано' if collection_info.get('mode')=='saved' else 'Проверок выполнено',collection_info['completed_checks']),('Часть',f"{collection_info.get('part',1)} из {collection_info.get('parts',1)}"),
            ('Режим','Текущие данные + прайс-листы' if collection_info.get('mode')=='saved' else 'Обновление онлайн + прайс-листы' if collection_info.get('include_imports') else 'Обновление только онлайн'),
            ('Числовых ячеек из онлайн-ответов',counts['online']),('Числовых ячеек из файлов',counts['document']),
            ('Числовых ячеек из прежних сохранённых цен',counts['saved']),
            ('Числовых ячеек, введённых вручную',counts['manual']),
            ('Ячеек без точного значения',counts['missing']),
            ('Завершение','Сохранённые данные выгружены. Сетевые запросы не выполнялись.' if collection_info.get('mode')=='saved' else 'Все запланированные проверки выполнены' if collection_info['status']=='done' else 'Часть сайтов не ответила. Доступные источники обработаны.' if collection_info['status']=='partial' else 'Неполный сбор. Выгружены все выбранные направления и полученные цены.'),
            ('Осталось проверок',collection_info.get('pending_checks',0)),
            ('Недоступные источники',', '.join(collection_info.get('blocked_sources',{})) or '—'),
            ('Обновление','Если сбор остановлен, нажмите «Продолжить обновление». Для новой проверки — «Обновить цены».'),
            ('Самые ранние данные получены',dates['oldest']),('Самые поздние данные получены',dates['newest']),
            ('Цен, полученных больше 30 дней назад (без МИН)',dates['older_30_days']),
            ('Цен без даты получения (без МИН)',dates['unknown']),
            ('Актуальность','Дата создания Excel не обновляет цены. Даты получения и документов указаны в «Источники». Сохранённые цены требуют проверки перед коммерческим предложением.'),
            ('Время цен','Цены проверялись последовательно. Дата каждого источника указана в «Источники». Это не одновременный снимок всех сайтов.'),
            ('Источники','Выбранный пользователем документ имеет приоритет для его строк. В автоматическом режиме: онлайн-цена, затем документ, затем последнее сохранённое значение. Даты и источники сохранены.' if collection_info.get('include_imports') else 'Онлайн-ответы; при неудачном обновлении — последнее сохранённое онлайн-значение с исходной датой. Файлы пользователя исключены.'),
            ('Весовые источники','До 50 кг — сумма отправки; от 100 кг — руб/кг. Для калькуляторов Байкал Сервиса и ПЭК цена за кг: сумма перевозки / вес. Такие ячейки отмечены примечанием «Калькулятор:», исходная сумма и параметры — на листе «Источники». Остальные значения — ставки прайса.'),
            ('Отсутствующие цены','Пустая ячейка: числовой тариф не получен, не опубликован или исключён фильтром. Причина — в Источниках. Это не нулевая стоимость.')]:
            report.append([label,value])
        for label,value in collection_info.get('source_notes',[]):
            report.append([str(label),str(value)])
        report.append(['Результат проверки компаний','Количество'])
        labels={'complete':'Все 28 весов','partial':'Неполная онлайн-сетка / по запросу','failed':'Ошибка онлайн-источника','unavailable':'Нет подключённого публичного тарифа','saved':'Обработано без новых сетевых запросов'}
        for status,count in collection_info['outcomes'].items():report.append([labels.get(status,status),count])
        report.column_dimensions['A'].width=38;report.column_dimensions['B'].width=105
        for row in report:
            for cell in row:cell.alignment=Alignment(wrap_text=True,vertical='top')
            report.row_dimensions[row[0].row].height=44 if len(str(row[1].value or ''))>110 else 28
            row[0].font=Font(name='Arial',size=10,bold=True)
            row[0].fill=PatternFill('solid',fgColor='EDF2FF')
        report.freeze_panes='B2'
    work['C1']="='Графики'!B16&\" → \"&'Графики'!F16"
    work['G1']=f'=IF(COUNTIF(\'склейка\'!D2:D{n},C1)=0,"",MATCH(C1,\'склейка\'!D2:D{n},0)+1)'
    cache={'рабочий':{'C1':f'{graph_route[0]} → {graph_route[1]}','G1':graph_row},'Графики':{}}
    # Excel forbids direct cross-sheet ranges in list validation. Use workbook
    # names; openpyxl can read invalid direct references without warning.
    graph.data_validations.dataValidation=[]
    # Use unique choices and a destination list belonging to the selected origin.
    # The hidden lookup columns do not change the customer's carrier grids.
    unique={}
    for o,d in routes:unique.setdefault(o,[]).append(d)
    row=2
    for pos,(o,choices) in enumerate(unique.items(),2):
        _text(glue,pos,7,o);glue.cell(pos,8,row);glue.cell(pos,9,row+len(choices)-1)
        for dest in choices:_text(glue,row,10,dest);row+=1
    last=len(unique)+1
    match=f"MATCH('Графики'!$B$16,'склейка'!$G$2:$G${last},0)"
    first=f"INDEX('склейка'!$H$2:$H${last},{match})"
    end=f"INDEX('склейка'!$I$2:$I${last},{match})"
    ranges={'TariffOrigins':f"'склейка'!$G$2:$G${last}",
            'TariffDestinations':f"INDEX('склейка'!$J$1:$J${n},{first}):INDEX('склейка'!$J$1:$J${n},{end})"}
    for cell,col,name in [('B16','C','TariffOrigins'),('F16','D','TariffDestinations')]:
        wb.defined_names.add(DefinedName(name,attr_text=ranges[name]))
        dv=DataValidation(type='list',formula1=name,allow_blank=True)
        dv.showErrorMessage=True;dv.errorTitle='Нет такого маршрута';dv.error='Выберите город из списка.'
        graph.add_data_validation(dv);dv.add(graph[cell])
    for idx,title in enumerate(GRAPH_SHEETS):
        r=19+idx;wr=4+idx;company=mapping.get(title)
        _text(graph,r,2,title);graph.cell(r,3,company in selected)
        _text(work,wr,1,title);work.cell(wr,2,f"='Графики'!C{r}")
        cache['рабочий'][f'B{wr}']=company in selected
        for col,p in enumerate(e.COMMON_PROFILES,start=4):
            letter=get_column_letter(col)
            ref=f"INDEX('{title}'!{letter}$1:{letter}${n},$G$1)"
            work.cell(wr,col,f'=IF($B{wr}=FALSE,"",IF($G$1="","",IF(ISNUMBER({ref}),{ref},"")))')
            graph.cell(r,col+1,f'=IF(ISNUMBER(\'рабочий\'!{letter}{wr}),\'рабочий\'!{letter}{wr},"")')
            cached=values.get((graph_route,company,p['id'])) if company in selected else None
            cache['рабочий'][f'{letter}{wr}']=cached
            cache['Графики'][f'{get_column_letter(col+1)}{r}']=cached
        for col in range(35,65):_text(graph,r,col,None)
    graph.freeze_panes='E19';work.freeze_panes='D4'
    # Preserve the reference's old/new tariff tabs as explicit empty history,
    # without reusing a single old price or pricing coefficient.
    for title in ['новыеW','старыеW','Сравнение-старыеW-новыеW','Ценообразование']:
        ws=wb[title]
        _text(ws,7,1,None)
    for title in ['старыеW','Сравнение-старыеW-новыеW','Ценообразование','новыеW','склейка','рабочий']:
        wb[title].sheet_state='hidden'
    for i,title in enumerate(GRAPH_SHEETS):
        if title not in mapping:
            if title in wb:wb[title].sheet_state='hidden'
            graph.row_dimensions[19+i].hidden=True
        else:
            graph.row_dimensions[19+i].hidden=False
            wb[title].sheet_state='visible'
    wb.active=wb.sheetnames.index('Графики')
    wb.views=[BookView(activeTab=wb.sheetnames.index('Графики'))]
    wb.calculation=CalcProperties(calcMode='auto',fullCalcOnLoad=True,forceFullCalc=True)
    wb._tariff_formula_cache=cache
    # Native charts follow the selected route through the working sheet.
    for start,end,title,anchor in [(5,13,'Малые отправления, ₽','B1'),(15,33,'Тарифы от 100 кг, ₽/кг','R1')]:
        chart=LineChart();chart.title=title;chart.height=6;chart.width=24
        chart.display_blanks='gap';chart.y_axis.title='₽' if start==5 else '₽/кг'
        for idx,sheet in enumerate(GRAPH_SHEETS):
            if mapping.get(sheet) not in selected:continue
            row=19+idx
            chart.add_data(Reference(graph,min_col=start,max_col=end,min_row=row,max_row=row),from_rows=True)
            chart.series[-1].tx = None
            from openpyxl.chart.series import SeriesLabel
            chart.series[-1].tx=SeriesLabel(strRef=None,v=sheet)
        chart.set_categories(Reference(graph,min_col=start,max_col=end,min_row=18,max_row=18))
        graph.add_chart(chart,anchor)
    for ws in wb:
        ws.sheet_view.showGridLines=False
        ws.sheet_properties.pageSetUpPr.fitToPage=True
        ws.page_setup.orientation='landscape';ws.page_setup.paperSize=ws.PAPERSIZE_A3
        ws.page_setup.fitToWidth=1;ws.page_setup.fitToHeight=0
        # Iterating the rectangular grid creates thousands of otherwise absent
        # blank cells in the reference's helper sheets. Style existing cells.
        for cell in list(ws._cells.values()):
            if cell.row>1 and not cell.has_style:
                cell.font=body_font
                cell.alignment=body_alignment
    audit.freeze_panes='D2';audit.auto_filter.ref=audit.dimensions
    for cell in audit[1]:
        cell.font=Font(name='Arial',size=10,bold=True);cell.fill=PatternFill('solid',fgColor='FFF2CC')
        cell.alignment=Alignment(wrap_text=True,vertical='center')
    audit.row_dimensions[1].height=32;audit.column_dimensions['E'].width=24
    for row in audit:
        for cell in row:
            if cell.data_type=='f':cell.data_type='s'
    for col in ['A','B','C','D','F','G']:audit.column_dimensions[col].width=24
    for col,width in [('J',38),('K',20),('L',26),('M',18),('N',65),('G',32),('Q',40)]:audit.column_dimensions[col].width=width
    audit.row_dimensions[1].height=44
    audit.column_dimensions['H'].width=50;audit.column_dimensions['I'].width=70
    if collection_info:
        audit.column_dimensions['D'].width=48
        for row in audit.iter_rows(min_row=2):
            for col in (3,6,8,9,10,11,12,13):row[col].alignment=Alignment(wrap_text=True,vertical='top')
            audit.row_dimensions[row[0].row].height=100 if len(str(row[3].value or ''))>180 else 56
    return wb


def export_bytes(*args,**kwargs):
    # Bulk evidence is often much larger than the carrier price grid. Spooling
    # it keeps memory bounded even when each weight has a different source row.
    with tempfile.TemporaryFile(mode='w+b') as audit_file:
        from .excel_audit import AuditStream
        from .excel_grid import GridStream
        stream=AuditStream(audit_file) if kwargs.get('collection_info') else None
        grids=GridStream(e.DATA_DIR/'export_template.xlsx',HELPER_SHEETS) if kwargs.get('collection_info') else None
        return _export_bytes(*args,audit_stream=stream,grid_stream=grids,**kwargs)


def _export_bytes(*args,audit_stream=None,grid_stream=None,**kwargs):
    wb=build_workbook(*args,audit_stream=audit_stream,grid_stream=grid_stream,**kwargs)
    out=io.BytesIO();wb.save(out)
    # Store the evaluated snapshot as Excel formula caches for viewers that do
    # not recalculate on opening. The formulas remain editable and auto-recalc.
    ns='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    cache={f'xl/worksheets/sheet{wb.sheetnames.index(name)+1}.xml':cells
           for name,cells in wb._tariff_formula_cache.items()}
    result=io.BytesIO()
    audit_name=f'xl/worksheets/sheet{wb.sheetnames.index("Источники")+1}.xml'
    grid_names={f'xl/worksheets/sheet{i+1}.xml':name for i,name in enumerate(wb.sheetnames)
                if name not in HELPER_SHEETS|{'Источники','Сбор'}}
    with zipfile.ZipFile(io.BytesIO(out.getvalue())) as source,zipfile.ZipFile(result,'w',zipfile.ZIP_DEFLATED) as target:
        for entry in source.infolist():
            raw=source.read(entry.filename)
            if audit_stream and entry.filename==audit_name:
                with target.open(entry,'w') as audit_target:audit_stream.write_sheet(raw,audit_target)
                continue
            if grid_stream and entry.filename in grid_names:
                with target.open(entry,'w') as sheet_target:grid_stream.write_sheet(grid_names[entry.filename],raw,sheet_target)
                continue
            if entry.filename in cache:
                # Keep the serializer's namespaces intact when filling caches.
                from lxml import etree as xml
                root=xml.fromstring(raw)
                for cell in root.iter(ns+'c'):
                    address=cell.get('r')
                    if address not in cache[entry.filename] or cell.find(ns+'f') is None:continue
                    value=cache[entry.filename][address]
                    v=cell.find(ns+'v')
                    if v is None:v=xml.SubElement(cell,ns+'v')
                    if isinstance(value,bool):cell.set('t','b');v.text='1' if value else '0'
                    elif isinstance(value,(int,float)):
                        cell.attrib.pop('t',None);v.text=str(value)
                    else:cell.set('t','str');v.text=str(value or '')
                raw=xml.tostring(root,encoding='utf-8',xml_declaration=True)
            target.writestr(entry,raw)
    wb.close()
    del wb
    import gc
    gc.collect()
    content=result.getvalue()
    validate_xlsx(content)
    return content


def validate_xlsx(content):
    """Validate every XML and relationship with bounded memory.

    The sources sheet can expand to hundreds of MB. Parsing it as one lxml
    tree previously exceeded a 512 MB Render instance after a long collection.
    Clearing completed nodes keeps validation proportional to a single row.
    """
    from lxml import etree
    import posixpath
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if archive.testzip():raise ValueError('Повреждён ZIP-контейнер Excel')
        names=set(archive.namelist())
        if len(names)!=len(archive.namelist()):raise ValueError('Excel содержит повторяющиеся части ZIP')
        for name in names:
            if not name.endswith(('.xml','.rels')):continue
            parent=posixpath.dirname(posixpath.dirname(name))
            with archive.open(name) as source:
                for _,node in etree.iterparse(source,events=('end',),resolve_entities=False,no_network=True):
                    if name.endswith('.rels') and node.tag.endswith('}Relationship') and node.get('TargetMode')!='External':
                        target=node.get('Target','')
                        target=target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join(parent,target))
                        if target not in names:raise ValueError('Excel ссылается на отсутствующий элемент: '+target)
                    if name.startswith('xl/worksheets/') and node.tag.endswith('}formula1'):
                        container=node.getparent()
                        if container is not None and container.tag.endswith('}dataValidation') and container.get('type')=='list' and '!' in (node.text or ''):
                            raise ValueError('Недопустимая межлистовая ссылка списка Excel')
                    node.clear()
                    while node.getprevious() is not None:
                        del node.getparent()[0]

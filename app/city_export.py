"""Separate local-service workbook. Real empty cells stay empty."""
import io
from openpyxl import Workbook,load_workbook
from openpyxl.styles import Font,PatternFill,Alignment
from .v42_engine import COMPANY_LABELS

def export_bytes(view):
    data=view['matrix'];rows=data['profiles'];companies=[i['company'] for i in rows[0]['items']]
    wb=Workbook();ws=wb.active;ws.title='Отправка по городу'
    ws.append([data['city'],'Доставка' if data['service']=='delivery' else 'Забор'])
    ws.append(['Вес','Единица']+[COMPANY_LABELS[c] for c in companies])
    sources=wb.create_sheet('Источники');sources.append(['Компания','Вес','Цена','Единица','Сумма отправки','Тип','Получено','Дата прайса','Ссылка','Файл','Условия','Последняя попытка'])
    for r in rows:
        p=r['profile'];rate=p['weight_kg']>=100 and not p.get('is_minimum_profile');unit='₽/кг' if rate else '₽'
        vals=[]
        for item in r['items']:
            val=item.get('city_rate_per_kg') if rate else item.get('comparison_value');vals.append(val)
            sources.append([COMPANY_LABELS[item['company']],p['range_weight'],val,unit,item.get('price'),item.get('source_type'),item.get('captured_at'),item.get('document_date'),item.get('source_url'),item.get('source_file'),item.get('calculation_basis'),item.get('refresh_error')])
        ws.append([p['range_weight'],unit]+vals)
    note=wb.create_sheet('Условия');note.column_dimensions['A'].width=115
    for line in ['Городская доставка: один участок адрес ↔ терминал. Два адреса могут оплачиваться отдельно.',
        '0–50 кг: рубли за отправку. От 100 кг: сумма городского тарифа, делённая на контрольный вес; это расчётный показатель, а не опубликованная ставка за кг.',
        'В прайсе одновременно действуют ограничения веса, объёма, габаритов и количества паллет. Они указаны на листе Источники.',
        'Пустая ячейка означает отсутствие подтверждённой цены. Цены другого города и межтерминальные тарифы не подставляются.']:note.append([line])
    ws.freeze_panes='C3';ws.auto_filter.ref=f'A2:{ws.cell(ws.max_row,ws.max_column).coordinate}'
    for cell in ws[2]:cell.fill=PatternFill('solid',fgColor='244E68');cell.font=Font(color='FFFFFF',bold=True)
    ws.column_dimensions['A'].width=24;ws.column_dimensions['B'].width=12
    for col in range(3,ws.max_column+1):ws.column_dimensions[ws.cell(1,col).column_letter].width=20
    for rr in ws.iter_rows(min_row=3,min_col=3):
        for c in rr:c.number_format='#,##0.00'
    sources.freeze_panes='C2';sources.auto_filter.ref=sources.dimensions
    for c in sources[1]:c.font=Font(bold=True);sources.column_dimensions[c.column_letter].width=26
    # No untrusted text can become a spreadsheet formula.
    for sheet in wb:
        for rr in sheet:
            for c in rr:
                if c.data_type=='f':c.data_type='s'
    output=io.BytesIO();wb.save(output);raw=output.getvalue()
    check=load_workbook(io.BytesIO(raw),read_only=True);check.close()
    return raw

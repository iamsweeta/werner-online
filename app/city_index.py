"""Index every explicitly identified city in one original, without network calls."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from .cities import city_names
from . import v42_engine as e, data_store


def parse_cities(raw,filename,company,*,selected=None,selected_result=None):
    from .city_tariffs import parse,_lookup
    from .tariff_documents import parsing_session
    ext=Path(filename).suffix.lower()
    # PDFs and dynamic single-city HTML forms have a selected-city context.
    # Their destination lists are not evidence of city-service prices there.
    many=ext in {'.xlsx','.xls','.zip','.csv','.docx'} or ext=='.html' and company in {'Пролайн','ФастТранс','БСК','CTSgroup'}
    candidates=city_names() if many else ([selected] if selected else [])
    found={selected:deepcopy(selected_result)} if selected and selected_result else {}
    with parsing_session():
        if many and ext=='.html':
            from .city_sources import html_cities
            candidates=html_cities(raw,company)
        for city in candidates:
            if city in found:continue
            try:
                if ext=='.html':
                    from .city_sources import parse_html
                    item=parse_html(raw,company,city)
                else:item=parse(raw,filename,company,city)
                if any(_lookup(item,p['weight_kg'],s)[0] is not None for p in e.COMMON_PROFILES if not p.get('is_minimum_profile') for s in ('pickup','delivery')):
                    found[city]=item
            except ValueError:continue
    return found


def save_online(company,results,meta):
    """Commit all cities together. File/user overrides remain independent."""
    from .city_tariffs import path
    from . import cloud_db
    with e.STATE_LOCK,(cloud_db.transaction() if cloud_db.enabled() else nullcontext()):
        defaults={path(company,c):{} for c in results}
        old=data_store.read_json_many(defaults) if cloud_db.enabled() else {p:e._read_json(p,{}) for p in defaults}
        for city,item in results.items():
            p=path(company,city);prior=old[p]
            # A slower request may not overwrite a newer confirmed document.
            if prior.get('captured_at','')>meta.get('captured_at',''):continue
            missing=bool(item.get('partial_errors'))
            if missing:
                # Calculator failures may affect only a few exact weights.
                # Keep their last successful quotes with their original date
                # and original file, never mark those rows freshly updated.
                item=deepcopy(item)
                received={(r.get('weight_exact'),service) for r in item['rows'] for service in ('pickup','delivery') if r.get(service) is not None}
                for row in prior.get('rows',[]):
                    if row.get('weight_exact') is None:continue
                    row=deepcopy(row)
                    for service in ('pickup','delivery'):
                        if (row['weight_exact'],service) in received:row.pop(service,None)
                    if all(row.get(service) is None for service in ('pickup','delivery')):continue
                    proof={k:v for k,v in prior.items() if k in {'captured_at','source_file','sha256','source_url','conditions','tax_basis'}}
                    item['rows'].append({**row,'saved_source':row.get('saved_source') or proof})
            e._robust_json_write(p,{**prior,**item,**meta,'company':company,'city':city,
                'status':'partial' if missing else 'ready','last_attempt_at':e._now(),
                'message':f'Сохранены городские тарифы. В исходном документе городов: {len(results)}.',
                'indexed_city_count':len(results)})


def index_online(company,city,result):
    if not result.get('source_file'):
        save_online(company,{city:result},{'captured_at':result.get('captured_at') or e._now()})
        return 1
    source=e.RUNTIME_DIR/'city'/'files'/Path(result['source_file']).name
    raw=data_store.read_bytes(source)
    # Retain source identity and time, never apply the selected city's rows to
    # another city. Each result has passed its own native city-section parser.
    meta={k:v for k,v in result.items() if k not in {'rows','sheet','source_page','document_date','conditions','column_selection','tax_basis','partial_errors'}}
    results=parse_cities(raw,source.name,company,selected=city,selected_result=result)
    save_online(company,results,meta)
    return len(results)


def save_document(company,results,ident,saved):
    from .city_tariffs import path,_lookup
    from . import cloud_db
    defaults={path(company,c):{} for c in results}
    records=data_store.read_json_many(defaults) if cloud_db.enabled() else {p:e._read_json(p,{}) for p in defaults}
    for city,item in results.items():
        current=records[path(company,city)]
        document={**saved,**item,'uploaded':True,'document_id':ident,'city':city}
        current['document']=document
        for service in ('pickup','delivery'):
            for p in e.COMMON_PROFILES:
                if _lookup(document,p['weight_kg'],service,p.get('is_minimum_profile',False))[0] is not None:
                    (current.get('manual',{}).get(service,{}) or {}).pop(p['id'],None)
        current.update(company=company,city=city)
        e._robust_json_write(path(company,city),current)

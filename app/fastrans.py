"""The carrier's public 'from one city / to all cities' tariff form."""
import ast,hashlib,re
from bs4 import BeautifulSoup
from . import document_cache,legacy
from .carrier_catalogs import exact_id
from .network import post_form
from .online_tariffs import fetch

PAGE='https://fastrans.ru/page/price/'

def origin_document(origin):
    return document_cache.once(('fastrans-origin',origin),lambda:_origin_document(origin))

def _origin_document(origin):
    raw,meta=fetch('ФастТранс',origin,'',PAGE)
    soup=BeautifulSoup(raw,'lxml')
    scripts='\n'.join(n.get_text() for n in soup.select('script'))
    cities=re.search(r'\bcities:\s*(\[.*?\]),\s*\w+:',scripts,re.S)
    if not cities:raise ValueError('ФастТранс: справочник городов формы изменился')
    entries=ast.literal_eval(cities[1])
    ident=exact_id([(r['id'],r['title']) for r in entries],origin,'ФастТранс')
    current=re.search(r'currentCityId:\s*(\d+)',scripts)
    if current and current[1]==ident:return raw,meta
    form=soup.select_one('form.tariffs__form')
    if not form or form.get('action')!='/logistics/tariff-shortcode-ajax/':raise ValueError('ФастТранс: изменился адрес публичной формы')
    fields={'city_from_id':ident,'city_to_id':'0'}
    url='https://fastrans.ru'+form['action']
    reply=post_form(url,fields,referer=PAGE,expected='HTML')
    raw=reply.content;digest=hashlib.sha256(raw).hexdigest();name='fastrans-'+digest[:20]+'.html'
    legacy.DOWNLOAD_DIR.mkdir(parents=True,exist_ok=True);(legacy.DOWNLOAD_DIR/name).write_bytes(raw)
    return raw,{**meta,'source_url':url,'source_file':name,'sha256':digest,'request_fields':fields}

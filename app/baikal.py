"""Baikal Service's public calculator. No prices or city IDs are bundled."""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
import uuid
from datetime import datetime
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from .business_time import tariff_today
from .cities import normalize_city, UnpublishedTariff

BASE = 'https://request.baikalsr.ru'
PAGE = BASE + '/calculator/'
ENDPOINT = BASE + '/json/calculator'
_LIMIT = threading.BoundedSemaphore(2)


def select_city(data, name):
    """Match a city, never an identically named village or the first suggestion."""
    if not isinstance(data, list):
        raise ValueError('Байкал Сервис: изменился формат справочника городов')
    matches = {row['guid']: row for row in data if isinstance(row, dict)
               and row.get('guid') and normalize_city(row.get('name')) == normalize_city(name)
               and str(row.get('type')) == '3'}
    if len(matches) != 1:
        raise UnpublishedTariff(f'Байкал Сервис: город «{name}» не найден однозначно среди городов с терминалом')
    return next(iter(matches.values()))


def select_terminal(data, city, side):
    if not isinstance(data, dict) or (data.get('city') or {}).get('guid') != city['guid']:
        raise ValueError('Байкал Сервис: терминалы относятся к другому городу')
    allowed = {1, 3} if side == 'departure' else {2, 3}
    if data.get('onRoute') not in allowed:
        raise UnpublishedTariff(f'Байкал Сервис: выбранное направление недоступно для {city["name"]}')
    flag = 'start' if side == 'departure' else 'finish'
    terminals = [t for t in (data.get('affiliate') or {}).get('terminals', [])
                 if isinstance(t, dict) and t.get('id') and t.get(flag) == 1]
    if not terminals:
        raise UnpublishedTariff(f'Байкал Сервис: нет доступного терминала для {city["name"]}')
    # This is also the official form's default-selection rule.
    defaults = [t for t in terminals if t.get('base') == 1]
    if len(defaults) > 1:
        raise ValueError('Байкал Сервис: неоднозначный основной терминал')
    return defaults[0] if defaults else terminals[0]


def control_volume(weight):
    # Public calculator limit: 20 t / 72 m³. At 20 t the old 200 kg/m³
    # assumption requested 100 m³ and the carrier correctly rejected it.
    return round(min(72.0, max(.005, weight / 200)), 4)


def make_request(origin, destination, origin_terminal, destination_terminal, weight):
    weight = float(weight)
    if not math.isfinite(weight) or not 0 < weight <= 20000:
        raise ValueError('Байкал Сервис: вес вне диапазона 0–20000 кг')
    volume = control_volume(weight)
    # Use a group of standard pieces at large weights, not a 20-tonne single item.
    units = max(1, math.ceil(weight / 1000))
    fields = {
        'id': ''.join(chr(97 + int(c, 16)) for c in uuid.uuid4().hex[:4]) + '_' + str(time.time_ns() // 1000000),
        'departure[cityguid]': origin['guid'],
        'departure[terminal]': str(origin_terminal['id']),
        'departure[date]': tariff_today().isoformat() + 'T00:00:00',
        'destination[cityguid]': destination['guid'],
        'destination[terminal]': str(destination_terminal['id']),
        'transport[]': 'auto',
    }
    cargo = dict(length=0, width=0, height=0, maxweight=0, volume=volume,
                 weight=weight, units=units, type='', typename='', oversized=0, estimatedcost=0)
    fields.update({f'cargo[summarycargo][{key}]': str(value) for key, value in cargo.items()})
    return fields


class PublicClient:
    """One regular HTTPS session for the whole weight grid, including CSRF."""
    def __init__(self, timeout=45):
        self.timeout = max(1, min(45, float(timeout)))
        self.session = requests.Session()

    def __enter__(self):
        try:
            page = self._request('GET', '/calculator/', is_json=False, page_redirects=2)
            token = BeautifulSoup(page, 'lxml').select_one('meta[name="csrf-token"]')
            if not token or not token.get('content'):
                raise ValueError('Байкал Сервис: публичная форма не вернула токен расчёта')
            bootstrap = re.search(rb'var\s+tabRequests\s*=\s*(\{[^;]+\})\s*;', page)
            state = json.loads(bootstrap.group(1)) if bootstrap else {}
            self.guid = state.get('guid')
            if not isinstance(self.guid, str) or not re.fullmatch(r'[a-f0-9-]{36}', self.guid):
                raise ValueError('Байкал Сервис: форма не вернула номер текущего расчёта')
            self.session.headers.update({'X-CSRF-Token': token['content'],
                                         'Referer': PAGE + '?guid=' + self.guid, 'Origin': BASE,
                                         'X-Requested-With': 'XMLHttpRequest',
                                         'Accept': 'application/json'})
            return self
        except BaseException:
            self.session.close()
            raise

    def __exit__(self, *args):
        self.session.close()

    def _request(self, method, path, *, is_json=True, page_redirects=0, **kwargs):
        # No redirects to logins, TLS exceptions, CAPTCHA solvers or retry storms.
        from .document_cache import bounded_timeout
        with self.session.request(method, BASE + path, timeout=bounded_timeout(self.timeout),
                                  allow_redirects=False, verify=True, stream=True, **kwargs) as response:
            if method == 'GET' and page_redirects and response.status_code in {301, 302, 303, 307, 308}:
                target = urlsplit(urljoin(BASE + path, response.headers.get('Location', '')))
                if target.scheme not in {'http', 'https'} or target.netloc != 'request.baikalsr.ru' or target.path.rstrip('/') != '/calculator':
                    raise ValueError('Байкал Сервис: калькулятор перенаправил запрос на другую страницу')
                # The site currently emits an http Location for its quote ID.
                # Reuse only its path on BASE (HTTPS), never downgrade TLS.
                response.close()
                return self._request('GET', target.path + ('?' + target.query if target.query else ''),
                                     is_json=False, page_redirects=page_redirects - 1)
            if response.status_code in {401, 403, 429}:
                raise RuntimeError(f'Байкал Сервис: официальный сайт отклонил запрос (HTTP {response.status_code}). Сохранённые цены остаются доступны; можно применить прайс из файла.')
            response.raise_for_status()
            if response.status_code != 200:
                raise RuntimeError(f'Байкал Сервис: неожиданный HTTP {response.status_code}')
            body = bytearray()
            for chunk in response.iter_content(65536):
                body.extend(chunk)
                if len(body) > 2 * 1024 * 1024:
                    raise ValueError('Байкал Сервис: слишком большой ответ калькулятора')
        if not is_json:
            return bytes(body)
        try:
            return json.loads(body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError('Байкал Сервис: вместо расчёта получена страница или повреждённый ответ') from exc

    def route(self, origin, destination):
        result = []
        for name, side in ((origin, 'departure'), (destination, 'destination')):
            def lookup():
                city = select_city(self._request('GET', '/json/fias-cities', params={'text': normalize_city(name)}), name)
                data = self._request('POST', '/json/fias-station-data', data={'guid': city['guid']})
                return city,select_terminal(data, city, side)
            # Only reuse successful resolutions. Every price still comes from a distinct calculation.
            if side=='departure':
                key=('baikal-terminal',normalize_city(name),side)
                from .document_cache import get,put
                known=get(key)
                if known:pair=known[0]
                else:pair=lookup();put(key,pair,{})
            else:pair=lookup()
            result.append(pair)
        return result

    def calculate(self, fields):
        # The calculation endpoint accepts the complete form directly. No quote
        # save, order submission or personal/contact details are needed.
        return self._request('POST', '/json/calculator', data=fields)


def validated_reply(data, fields):
    """Check identity and cargo before extracting any individual service."""
    if not isinstance(data, dict):
        raise ValueError('Байкал Сервис: изменился формат ответа калькулятора')
    errors = data.get('error') or data.get('errors')
    if errors:
        errors = errors if isinstance(errors, list) else [errors]
        detail = '; '.join(str(x.get('description', '') if isinstance(x, dict) else x) for x in errors)
        detail = BeautifulSoup(detail, 'lxml').get_text(' ', strip=True)[:400]
        if all(isinstance(x, dict) and str(x.get('section', '')).startswith('[cargo]') for x in errors) and 'превышают допустимые значения' in detail:
            raise UnpublishedTariff('Байкал Сервис: ' + detail.strip() + '. Цена для этого веса не получена.')
        raise ValueError('Байкал Сервис: калькулятор отклонил параметры. ' + detail)
    if data.get('id') != fields['id']:
        raise ValueError('Байкал Сервис: ответ относится к другой попытке расчёта')
    auto = (data.get('transport') or {}).get('auto')
    if not isinstance(auto, dict) or auto.get('error') or auto.get('errors'):
        raise UnpublishedTariff('Байкал Сервис: автомобильная перевозка не рассчитана')
    for side in ('departure', 'destination'):
        if (auto.get(side) or {}).get('guid') != fields[side + '[cityguid]']:
            raise ValueError('Байкал Сервис: ответ относится к другому направлению')
    cargo = auto.get('cargo') or {}
    description = str(cargo.get('description') or '').lower().replace('ё', 'е')
    weight = re.search(r'\bвес\s+(\d+(?:[.,]\d+)?)\s*кг\b', description)
    volume = re.search(r'\bобъем\s+(\d+(?:[.,]\d+)?)\s*м', description)
    units = re.search(r'\bмест\s+(\d+)\b', description)
    for match, key in ((weight, 'weight'), (volume, 'volume'), (units, 'units')):
        if not match or not math.isclose(float(match[1].replace(',', '.')), float(fields[f'cargo[summarycargo][{key}]']), abs_tol=.00001):
            raise ValueError('Байкал Сервис: ответ не подтвердил вес, объём или число мест')
    if cargo.get('oversized') not in (0, '0', False):
        raise ValueError('Байкал Сервис: получен тариф негабаритного груза')
    return auto, cargo


def parse_reply(data, fields):
    """Extract only the interterminal auto service; retain fuel already in cost."""
    auto, cargo = validated_reply(data, fields)
    services = cargo.get('services')
    if not isinstance(services, list):
        raise ValueError('Байкал Сервис: отсутствует детализация межтерминальной перевозки')
    rows = [s for s in services if isinstance(s, dict) and str(s.get('id')) == '1'
            and str(s.get('name') or '').casefold().startswith('межтерминальная перевозка')]
    if len(rows) != 1:
        raise ValueError('Байкал Сервис: межтерминальная стоимость не выделена однозначно')
    service = rows[0]
    if service.get('individual') in (1, '1', True):
        raise UnpublishedTariff('Байкал Сервис: этот вес рассчитывается индивидуально')
    price = service.get('cost')
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
        raise ValueError('Байкал Сервис: некорректная стоимость перевозки')
    weight = float(fields['cargo[summarycargo][weight]'])
    volume = float(fields['cargo[summarycargo][volume]'])
    return {'kind': 'exact', 'price': round(price, 2), 'volume_m3': volume,
            'tariff_kind': 'calculator_shipment',
            'calculation_basis': f'Межтерминальная автоперевозка: {weight:g} кг, {volume:g} м³, '
                f'{fields["cargo[summarycargo][units]"]} мест; контрольный объём = вес / 200, не более 72 м³. '
                'Топливный сбор уже включён. Без страхования, информирования, въезда и доставки до адреса. '
                'Калькулятор публикует сумму; опубликованная ставка за кг отсутствует.'}


def city_request(city,terminal,weight):
    fields=make_request(city,city,terminal,terminal,weight)
    for side,service in [('departure','pickup'),('destination','delivery')]:
        fields.pop(side+'[terminal]')
        for key in ('street','house','housing','building','apartment','houseguid','customaddress','comment'):
            fields[f'{side}[{service}][{key}]']=''
    fields['departure[pickup][date]']=fields.pop('departure[date]')
    return fields


def parse_city_reply(data,fields):
    if fields.get('departure[cityguid]')!=fields.get('destination[cityguid]'):
        raise ValueError('Байкал Сервис: городские тарифы нельзя взять из другого маршрута')
    auto,_=validated_reply(data,fields)
    prices={}
    for side,service,ident,label in [('departure','pickup','2785','Забор по городу'),('destination','delivery','2809','Доставка по городу')]:
        rows=[s for s in auto[side].get('services',[]) if str(s.get('id'))==ident and s.get('name')==label]
        if len(rows)!=1:raise ValueError('Байкал Сервис: городской участок не выделен однозначно')
        s=rows[0];cost=s.get('cost')
        if s.get('individual') in (1,'1',True):continue
        if isinstance(cost,bool) or not isinstance(cost,(float,int)) or not math.isfinite(cost) or cost<=0:continue
        prices[service]=round(cost,2)
    if not prices:raise UnpublishedTariff('Байкал Сервис: этот вес рассчитывается индивидуально')
    w=float(fields['cargo[summarycargo][weight]'])
    return {'weight':f'{w:g} кг','weight_exact':w,**prices,'volume':fields['cargo[summarycargo][volume]']+' м³',
            'service_scope':'separate','service_basis':'Отдельные услуги «Забор по городу» и «Доставка по городу» официального калькулятора Байкал Сервис',
            'dimensions':fields['cargo[summarycargo][units]']+' мест; стандартный груз, без негабарита'}


def calculated_weight_rate(item, weight):
    """A disclosed effective quote, never written into the published-rate field.

Also works for previously saved, validated calculator responses. The quote
must be exact and retain its standard cargo volume. No other carrier or
uploaded tariff is converted by this function's caller.
"""
    cost = item.get('price')
    if item.get('tariff_kind') != 'calculator_shipment' or item.get('kind') != 'exact' or weight < 100:
        return None
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost <= 0:
        return None
    volume = item.get('volume_m3')
    if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not math.isclose(volume, control_volume(weight), rel_tol=1e-6):
        return None
    return round(cost / weight, 6)


def collect_city(city,profile_ids=None,*,should_stop=None):
    from .v42_engine import COMMON_PROFILES
    rows=[];evidence=[];errors=[]
    with _LIMIT,PublicClient(timeout=25) as client:
        (origin,terminal),_=client.route(city,city)
        for profile in COMMON_PROFILES:
            if profile.get('is_minimum_profile') or profile_ids and profile['id'] not in profile_ids:continue
            if should_stop and should_stop():
                errors.append('Загрузка остановлена. Полученные цены сохранены.');break
            fields=city_request(origin,terminal,profile['weight_kg'])
            try:
                reply=client.calculate(fields);evidence.append({'request':fields,'response':reply})
                rows.append(parse_city_reply(reply,fields))
            except UnpublishedTariff as exc:errors.append(str(exc))
            except Exception as exc:
                if not rows:raise
                errors.append(str(exc));break
    if not rows:raise UnpublishedTariff('Байкал Сервис: нет городских расчётов для выбранного веса')
    raw=json.dumps({'company':'Байкал Сервис','city':city,'quotes':evidence},ensure_ascii=False).encode()
    result={'rows':rows,'partial_errors':errors,'tax_basis':'Условия НДС — по официальному расчёту',
        'conditions':'Публичный калькулятор: один участок адрес ↔ терминал в выбранном городе, без точного адреса. '
        'Объём = вес / 200 (не менее 0,005 и не более 72 м³); места по 1000 кг. Показаны только отдельно рассчитанные услуги забора/доставки. '
        'Складская обработка, страхование и информирование исключены. Окончательная сумма зависит от адреса и параметров груза.'}
    meta={'source_url':PAGE,'captured_at':datetime.now().astimezone().isoformat(timespec='seconds'),'source_type':'Официальный городской калькулятор Байкал Сервис'}
    return result,meta,raw,'json'


def collect(origin, destination, profile_ids=None, *, should_stop=None, timeout=45):
    from .v42_engine import COMMON_PROFILES, PROFILE_BY_ID, RUNTIME_DIR
    origin, destination = normalize_city(origin), normalize_city(destination)
    if origin == destination:
        raise ValueError('Байкал Сервис: города отправления и назначения совпадают')
    selected = list(dict.fromkeys(profile_ids or [p['id'] for p in COMMON_PROFILES if p['id'] != 'min']))
    if any(pid not in PROFILE_BY_ID for pid in selected):
        raise ValueError('Байкал Сервис: неизвестный диапазон')
    # The engine derives the minimum from the confirmed first weight, never 100 kg.
    selected = list(dict.fromkeys('w001' if pid == 'min' else pid for pid in selected))
    should_stop = should_stop or (lambda: False)
    values, missing, responses = {}, {}, []
    from . import document_cache
    deadline = time.monotonic() + (45 if document_cache.active() else 240)
    with _LIMIT, PublicClient(timeout=timeout) as client:
        start, end = client.route(origin, destination)
        origin_city, origin_terminal = start
        destination_city, destination_terminal = end
        for pid in selected:
            if should_stop() or time.monotonic() >= deadline:
                for remaining in selected:
                    if remaining not in values and remaining not in missing:
                        missing[remaining] = 'Обновление остановлено; ранее полученные цены сохранены.'
                break
            client.timeout = max(1, min(timeout, deadline - time.monotonic()))
            fields = make_request(origin_city, destination_city, origin_terminal, destination_terminal,
                                  PROFILE_BY_ID[pid]['weight_kg'])
            try:
                data = client.calculate(fields)
                # Keep failed validation responses too, for an inspectable cause.
                responses.append({'profile_id': pid, 'request': {k: v for k, v in fields.items() if k != 'guid'},
                                  'response': data})
                row = parse_reply(data, fields)
                row['captured_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
                values[pid] = row
                # No cookies, CSRF tokens, quote GUIDs or API keys in evidence.
            except Exception as exc:
                missing[pid] = str(exc)
                if not isinstance(exc, UnpublishedTariff):
                    # A network/form error applies to the whole session: do not
                    # send the same failing request another 27 times.
                    for remaining in selected:
                        if remaining not in values and remaining not in missing:
                            missing[remaining] = str(exc)
                    break
    if not values:
        raise RuntimeError(next(iter(missing.values()), 'Байкал Сервис: не получено ни одной цены'))
    captured = datetime.now().astimezone().isoformat(timespec='seconds')
    evidence = json.dumps({'origin': origin, 'destination': destination, 'captured_at': captured,
                           'source_url': PAGE, 'endpoint': ENDPOINT, 'responses': responses}, ensure_ascii=False).encode()
    digest = hashlib.sha256(evidence).hexdigest()
    directory = RUNTIME_DIR / 'downloads'
    directory.mkdir(parents=True, exist_ok=True)
    name = 'baikal-calculator-' + digest[:24] + '.json'
    (directory / name).write_bytes(evidence)
    meta = {'origin': origin, 'destination': destination, 'source_url': PAGE,
            'source_type': 'Официальный публичный калькулятор Байкал Сервис',
            'captured_at': captured, 'transport': 'HTTPS/JSON', 'source_file': name, 'sha256': digest,
            'origin_terminal': origin_terminal.get('name'), 'destination_terminal': destination_terminal.get('name'),
            'partial_errors': list(dict.fromkeys(missing.values()))[:5], 'missing_profile_errors': missing}
    return {pid: {**meta, **row} for pid, row in values.items()}, meta

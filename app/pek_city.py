"""PEK's public city calculator. Contract: pecom.ru/business/developers/api_public/.

Only `take` and `deliver` are eligible. No intercity sums, credentials or
tariff constants. Every quote retains its request and original response.
"""
from datetime import datetime
import json
import math
import re
import threading
import time
import requests
from .cities import normalize_city, UnpublishedTariff

PAGE = 'https://pecom.ru/business/developers/api_public/'
TOWNS = 'https://pecom.ru/ru/calc/towns.php'
ENDPOINT = 'https://calc.pecom.ru/bitrix/components/pecom/calc/ajax.php'
_LIMIT = threading.BoundedSemaphore(1)


def select_city(catalog, city):
    if not isinstance(catalog, dict):
        raise ValueError('ПЭК: изменился формат справочника городов')
    found = set()
    for region in catalog.values():
        if not isinstance(region, dict):
            continue
        for ident, label in region.items():
            if isinstance(label, str) and normalize_city(label) == normalize_city(city):
                if re.fullmatch(r'-?\d+', str(ident)) and str(ident) != '0':
                    found.add(str(ident))
    if len(found) != 1:
        raise UnpublishedTariff(f'ПЭК: город «{city}» не найден однозначно в официальном справочнике')
    return found.pop()


def make_request(city_id, weight):
    if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or not 0 < weight <= 20000:
        raise ValueError('ПЭК: вес должен быть больше 0 и не больше 20000 кг')
    if not re.fullmatch(r'-?\d+', str(city_id)) or str(city_id) == '0':
        raise ValueError('ПЭК: некорректный код города')
    units = math.ceil(weight / 1000)
    volume = min(72.0, max(.005, weight / 200))
    part_weight, part_volume = weight / units, volume / units
    side = math.floor(part_volume ** (1 / 3) * 1e6) / 1e6
    params = [('take[town]', str(city_id)), ('deliver[town]', str(city_id)),
              ('take[moscow]', '0'), ('deliver[moscow]', '0')]
    for n in range(units):
        params.extend((f'places[{n}][]', value) for value in
                      [f'{side:.6f}'] * 3 + [f'{part_volume:.8f}', f'{part_weight:.8f}', '0', '0'])
    return params, {'weight': weight, 'volume': volume, 'units': units,
                    'piece_dimensions_m': [round(side, 6)] * 3}


def parse_reply(data, weight, cargo):
    if not isinstance(data, dict):
        raise ValueError('ПЭК: вместо расчёта получен другой формат ответа')
    if data.get('error') or data.get('Error'):
        raise UnpublishedTariff('ПЭК: калькулятор отклонил параметры. ' + str(data.get('error') or data.get('Error'))[:500])
    if cargo.get('weight') != weight or not 0 < weight <= 20000:
        raise ValueError('ПЭК: параметры ответа не совпали с расчётом')
    echo = data.get('params_request')
    if echo is not None:
        if not isinstance(echo, dict) or echo.get('calculationCurrencyCode') not in (810, 643, '810', '643'):
            raise ValueError('ПЭК: валюта расчёта не подтверждена как рубли')
        for key, expected in [('totalWeight', weight), ('totalVolume', cargo['volume'])]:
            value = echo.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isclose(value, expected, rel_tol=1e-4, abs_tol=1e-5):
                raise ValueError('ПЭК: калькулятор вернул другие параметры груза')
    prices, details = {}, []
    for key, target, label in [('take', 'pickup', r'забор'), ('deliver', 'delivery', r'доставк')]:
        service = data.get(key)
        if service in (None, [], ''):
            continue
        if not isinstance(service, list) or len(service) != 3 or not isinstance(service[0], str) or not re.search(label, service[0], re.I):
            raise ValueError('ПЭК: изменился формат городской услуги ' + key)
        value = service[2]
        if isinstance(value, str) and re.fullmatch(r'\d+(?:[.,]\d+)?', value.strip()):
            value = float(value.strip().replace(',', '.'))
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            continue
        prices[target] = round(value, 2)
        details.append(str(service[1] or ''))
    if not prices:
        raise UnpublishedTariff('ПЭК: забор и доставка для этого веса не рассчитаны. Межгород не используется вместо городского тарифа.')
    return {'weight': f'{weight:g} кг', 'weight_exact': weight, **prices,
            'service_scope':'separate','service_basis':'Отдельные ответы take (забор) и deliver (доставка) официального API ПЭК',
            'volume': f'{cargo["volume"]:g} м³',
            'dimensions': f'{cargo["units"]} мест; до 1000 кг на место',
            'area': '; '.join(x for x in details if x)}


class PublicClient:
    def __init__(self, timeout=20):
        self.timeout = timeout
        self.session = requests.Session()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.session.close()

    def get(self, url, params=None):
        from .document_cache import bounded_timeout
        with self.session.get(url, params=params, timeout=bounded_timeout(self.timeout), verify=True,
                              allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                stage='справочник городов' if url==TOWNS else 'расчёт забора и доставки'
                raise RuntimeError(f'ПЭК: не отвечает {stage} (HTTP {response.status_code}). Сохранённые цены остаются. В «Прайсы для этого города» примените городской Excel ПЭК или заполненный шаблон.')
            raw = bytearray()
            for block in response.iter_content(65536):
                raw.extend(block)
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError('ПЭК: слишком большой ответ API')
        try:
            return json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError('ПЭК: API вернул пустой ответ, HTML или повреждённый JSON') from exc

    def towns(self):
        from . import v42_engine as e
        path = e.RUNTIME_DIR / 'catalogs' / 'pek-public-towns.json'
        saved = e._read_json(path, {})
        if saved.get('source_url') == TOWNS and e.age_seconds(saved.get('captured_at')) <= 7 * 86400:
            return saved['cities']
        cities = self.get(TOWNS)
        if not isinstance(cities, dict) or not cities or not any(isinstance(v, dict) and v for v in cities.values()):
            raise ValueError('ПЭК: официальный справочник городов пуст или изменился')
        e._robust_json_write(path, {'cities': cities, 'source_url': TOWNS,
                                  'captured_at': datetime.now().astimezone().isoformat(timespec='seconds')})
        return cities


def collect_city(city, profile_ids=None, *, should_stop=None):
    from .v42_engine import COMMON_PROFILES
    city = normalize_city(city)
    rows, evidence, errors = [], [], []
    should_stop = should_stop or (lambda: False)
    with _LIMIT, PublicClient() as client:
        ident = select_city(client.towns(), city)
        deadline = time.monotonic() + 180
        for p in COMMON_PROFILES:
            if p.get('is_minimum_profile') or profile_ids is not None and p['id'] not in profile_ids:
                continue
            if should_stop() or time.monotonic() >= deadline:
                errors.append('Загрузка остановлена. Полученные цены сохранены.')
                break
            client.timeout = max(1, min(20, deadline - time.monotonic()))
            params, cargo = make_request(ident, p['weight_kg'])
            try:
                reply = client.get(ENDPOINT, params)
                evidence.append({'profile_id': p['id'], 'request': params, 'cargo': cargo, 'response': reply})
                rows.append(parse_reply(reply, p['weight_kg'], cargo))
                if any(rows[-1].get(s) is None for s in ('pickup', 'delivery')):
                    errors.append(f'{p["label"]}: получена только одна из услуг забора/доставки.')
            except UnpublishedTariff as exc:
                errors.append(f'{p["label"]}: {exc}')
                # Invalid city/route parameters cannot be fixed by submitting
                # the same unsupported calculation 27 more times.
                if 'отклонил параметры' in str(exc):break
            except Exception as exc:
                if not rows:
                    raise
                errors.append(str(exc))
                break
    if not rows:
        raise UnpublishedTariff(errors[0] if errors else 'ПЭК: городские цены не получены')
    captured = datetime.now().astimezone().isoformat(timespec='seconds')
    raw = json.dumps({'company': 'ПЭК', 'city': city, 'city_id': ident, 'source_url': PAGE,
                      'captured_at': captured, 'quotes': evidence}, ensure_ascii=False).encode()
    result = {'rows': rows, 'partial_errors': errors,
              'tax_basis': 'Условия НДС — по официальному расчёту ПЭК',
              'conditions': 'Официальный публичный калькулятор ПЭК: отдельный забор или доставка адрес ↔ терминал в выбранном городе. '
                            'Объём = вес / 200 (не менее 0,005 и не более 72 м³); стандартные места до 1000 кг. '
                            'Без въезда в особые зоны Москвы, срочности, гидролифта и упаковки. '
                            'Межтерминальная перевозка и дополнительные услуги не включены. '
                            'Итог зависит от адреса, объёма и габаритов; расчёт для конкретного веса, не универсальная ставка диапазона.'}
    return result, {'source_url': PAGE, 'captured_at': captured,
                    'source_type': 'Официальный публичный калькулятор ПЭК'}, raw, 'json'

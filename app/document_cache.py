"""Reuse a downloaded public document within one bulk run, never across runs."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import threading
import time

_ACTIVE=ContextVar('bulk_document_cache',default=None)
# A downloaded document is immutable evidence for this run, with its own time.
# Never download the same complete workbook again for each destination.
TTL=6*60*60
MAX_BYTES=64*1024*1024


@contextmanager
def session(*,seconds=None,should_stop=None,continuous=False):
    token=_ACTIVE.set({'rows':{},'bytes':0,'lock':threading.RLock(),
                      'deadline':time.monotonic()+seconds if seconds is not None else None,
                      'should_stop':should_stop,'continuous':continuous})
    try:yield
    finally:_ACTIVE.reset(token)


def get(key):
    cache=_ACTIVE.get()
    if cache is None:return None
    with cache['lock']:
        row=cache['rows'].get(key)
        if row is None:return None
        stamp,raw,meta=row
        if time.monotonic()-stamp>=TTL:
            cache['bytes']-=len(raw);del cache['rows'][key];return None
        return raw,{**deepcopy(meta),'document_reused_in_run':True}


def put(key,raw,meta):
    cache=_ACTIVE.get()
    if cache is None or len(raw)>MAX_BYTES:return
    with cache['lock']:
        old=cache['rows'].pop(key,None)
        if old:cache['bytes']-=len(old[1])
        while cache['rows'] and cache['bytes']+len(raw)>MAX_BYTES:
            first=next(iter(cache['rows']));cache['bytes']-=len(cache['rows'].pop(first)[1])
        cache['rows'][key]=(time.monotonic(),raw,deepcopy(meta));cache['bytes']+=len(raw)


def active():return _ACTIVE.get() is not None


def bounded_timeout(seconds):
    """The collection deadline applies to every new network operation."""
    cache=_ACTIVE.get()
    if cache is None:return seconds
    stop=cache.get('should_stop')
    if stop and stop():raise TimeoutError('Сбор приостановлен. Уже полученные цены сохранены.')
    deadline=cache.get('deadline')
    if deadline is not None:
        seconds=min(seconds,deadline-time.monotonic())
        if seconds<=0:raise TimeoutError('Время сбора истекло. Уже полученные цены сохранены; остальные проверки можно продолжить.')
    return max(.1,seconds)

def once(key,fn):
    """One source operation per run, including failure. No cross-run price cache."""
    cache=_ACTIVE.get()
    if cache is None:return fn()
    with cache['lock']:
        locks=cache.setdefault('operation_locks',{});lock=locks.setdefault(key,threading.RLock())
    with lock:
        rows=cache.setdefault('operations',{})
        if key not in rows:
            try:rows[key]=(True,fn())
            except Exception as exc:rows[key]=(False,(type(exc),str(exc)))
        ok,value=rows[key]
        if ok:return value
        raise value[0](value[1])


def parsing_cache(company,origin):
    cache=_ACTIVE.get()
    if cache is None:return None
    # At most one origin's decoded workbook per carrier. A new origin evicts
    # the old parser objects, while byte downloads remain bounded separately.
    with cache['lock']:
        rows=cache.setdefault('parsers',{})
        if company not in rows or rows[company][0]!=origin:rows[company]=(origin,{})
        return rows[company][1]


def spend(company,seconds):
    cache=_ACTIVE.get()
    if cache is None:return
    with cache['lock']:
        costs=cache.setdefault('costs',{});costs[company]=costs.get(company,0)+seconds


def check_budget(company):
    import os
    bounded_timeout(1)
    # These carriers need a separate calculator call for each weight/route.
    # Reading additional rows of an already downloaded all-city workbook/PDF
    # must never consume this network budget and truncate the remaining cities.
    if company not in {'Байкал Сервис','Пролайн'}:return
    cache=_ACTIVE.get()
    if cache and cache.get('continuous'):return
    if cache is not None and cache.setdefault('costs',{}).get(company,0)>float(os.environ.get('BULK_SOURCE_SECONDS','180')):
        raise RuntimeError('Лимит времени источника в этом сборе исчерпан. Уже полученные цены сохранены. Примените прайс-лист или повторите неудачные проверки.')

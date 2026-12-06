"""Re-read pre-67 city service columns from saved originals, without fetching prices.

This changes only the view. Original files, timestamps and stored prices remain
intact, so an unavailable original cannot destroy a user's historical data.
"""
from copy import deepcopy
from functools import lru_cache
import hashlib
from pathlib import Path
from . import v42_engine as e, data_store


@lru_cache(maxsize=256)
def _read(root, company, city, filename, digest, document_id):
    try:
        if document_id:
            from .price_library import original
            meta, source = original(document_id)
            if meta['company'] != company or meta['sha256'] != digest:
                return None
            name = meta['original_filename']
        else:
            if Path(filename).name != filename:
                return None
            source = Path(root) / 'city' / 'files' / filename
            name = filename
        # Text/Excel sources can be rechecked quickly. Old PDF/OCR results keep
        # an explicit unverified label until the user applies/refreshes them.
        if Path(name).suffix.lower() not in {'.html', '.xlsx', '.xls', '.csv', '.docx'}:
            return None
        raw = data_store.read_bytes(source)
        if len(raw) > 20 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
            return None
        from .tariff_documents import parsing_session
        with parsing_session():
            if name.lower().endswith('.html'):
                from .city_sources import parse_html
                return parse_html(raw, company, city)
            from .city_tariffs import parse
            return parse(raw, name, company, city)
    except Exception:
        return None


def revalidate(company, city, data):
    data = deepcopy(data)
    for layer in (data, data.get('document') or {}):
        if not any(not r.get('service_scope') for r in layer.get('rows', [])):
            continue
        parsed = _read(str(e.RUNTIME_DIR), company, city, layer.get('source_file') or '',
                       layer.get('sha256') or '', layer.get('document_id') or '')
        if parsed:
            layer.update(parsed)
        else:
            for row in layer.get('rows', []):
                if not row.get('service_scope'):
                    row['service_scope'] = 'legacy_unverified'
                    row['service_basis'] = 'Сохранённые цены прежней версии. Обновите компанию или повторно примените оригинал, чтобы перепроверить забор и доставку.'
    return data

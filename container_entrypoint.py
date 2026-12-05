"""Optional one-time backup import on a persistent volume, then one ASGI worker."""
import hashlib
import json
import os
from pathlib import Path
import sys


def prepare_data(environ=None):
    env = os.environ if environ is None else environ
    if env.get('TARIFF_REQUIRE_PERSISTENT_VOLUME') == '1' and env.get('TARIFF_STORAGE', 'local') == 'local':
        target = Path(env.get('TARIFF_DATA_DIR', '/data/tariff-app')).resolve()
        if not any(os.path.ismount(p) for p in (target, *target.parents) if p != p.parent):
            raise ValueError('Не подключён постоянный диск для TARIFF_DATA_DIR. В Amvera проверьте persistenceMount: /data. Запуск остановлен, чтобы прайсы не попали во временную папку.')
    archive_name = env.get('TARIFF_RESTORE_ARCHIVE', '').strip()
    if not archive_name:
        return 'existing'
    if env.get('TARIFF_STORAGE', 'local') != 'local':
        raise ValueError('Восстановление на диск требует TARIFF_STORAGE=local. Облачные данные не изменены.')
    target_name = env.get('TARIFF_DATA_DIR', '').strip()
    if not target_name:
        raise ValueError('Укажите TARIFF_DATA_DIR для восстановления.')
    if Path(target_name).is_symlink():
        raise ValueError('Папка назначения не должна быть символической ссылкой.')
    target, archive = Path(target_name).resolve(), Path(archive_name).resolve()
    if archive == target or target in archive.parents:
        raise ValueError('Резервная копия должна лежать отдельно от папки назначения.')
    marker = target.parent / (target.name + '.restore.json')
    digest = hashlib.sha256()
    with archive.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    sha = digest.hexdigest()
    if marker.is_file():
        receipt = json.loads(marker.read_text())
        if receipt.get('sha256') == sha and receipt.get('target') == str(target) and target.is_dir():
            return 'already_restored'
        raise ValueError('Уже выполнен другой перенос. Уберите TARIFF_RESTORE_ARCHIVE; текущие данные не перезаписываются.')
    from restore_data import restore
    result = restore(archive, target)  # Rejects a nonempty destination and bad hashes.
    temporary = marker.with_suffix('.tmp')
    temporary.write_text(json.dumps({'sha256': sha, 'target': str(target), 'files': result['files']}))
    temporary.replace(marker)
    return 'restored'


if __name__ == '__main__':
    try:
        result = prepare_data()
        print('Хранилище готово: ' + result, flush=True)
        port = int(os.environ.get('PORT', '8000'))
        if not 1 <= port <= 65535:
            raise ValueError('Некорректный PORT')
    except Exception as exc:
        print('Запуск остановлен, данные не перезаписаны: ' + str(exc), file=sys.stderr, flush=True)
        sys.exit(1)
    os.execv(sys.executable, [sys.executable, '-m', 'uvicorn', 'app.v42_main:app',
                             '--host', '0.0.0.0', '--port', str(port), '--workers', '1'])

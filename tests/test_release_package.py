"""Regression: source module runtime_paths.py must never be treated as runtime data."""
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from scripts.build_release import REQUIRED, build, included, validate_archive


class ReleasePackage(unittest.TestCase):
    def test_runtime_directory_filter_keeps_source_modules(self):
        for path in ('app/runtime_paths.py', 'app/runtime_helpers.py', 'runtime_paths.py', '.env.example'):
            with self.subTest(path=path):self.assertTrue(included(Path(path)))
        for path in ('runtime/routes/test.json', 'runtime-test/private.pdf', 'runtime_copy/prices.json',
                     '.env', 'render.env', '.env.production', 'app/__pycache__/test.pyc', 'backup.zip'):
            with self.subTest(path=path):self.assertFalse(included(Path(path)))

    def test_archive_has_all_modules_and_rejects_missing_one_even_if_manifest_agrees(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'; root.mkdir()
            for name in (*REQUIRED, 'app/runtime_extra.py', 'runtime/user.json', '.env'):
                path = root / name; path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('66.2\n' if name == 'VERSION.txt' else 'test\n')
            output = Path(temp) / 'release.zip'
            result = build(root, output)
            self.assertEqual(result['version'], '66.2')
            with zipfile.ZipFile(output) as z:
                self.assertIn('TARIFF_APP_V66_2/app/runtime_paths.py', z.namelist())
                self.assertNotIn('TARIFF_APP_V66_2/runtime/user.json', z.namelist())
                self.assertNotIn('TARIFF_APP_V66_2/.env', z.namelist())
                contents = {name: z.read(name) for name in z.namelist()}
            omitted = 'app/runtime_extra.py'
            del contents['TARIFF_APP_V66_2/' + omitted]
            key = 'TARIFF_APP_V66_2/RELEASE_MANIFEST.json'
            manifest = json.loads(contents[key]);del manifest['sha256'][omitted]
            contents[key] = json.dumps(manifest).encode()
            with zipfile.ZipFile(output, 'w') as z:
                for name, raw in contents.items():z.writestr(name, raw)
            with self.assertRaisesRegex(ValueError, 'Missing application modules'):
                validate_archive(output, root)


if __name__ == '__main__':unittest.main()

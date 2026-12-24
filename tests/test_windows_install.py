"""Test project installation with a synthetic payload, settings and runtime."""

from __future__ import annotations

import codecs
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if sys.version_info < (3, 11):
    raise unittest.SkipTest('The Windows installer uses tomllib from its embedded Python.')

import tomllib


REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('na_windows_install', REPO / 'tools/windows/install.py')
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def settings(path):
    return tomllib.loads(path.read_text(encoding='utf-8'))


class WindowsInstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='na-install-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'Codex'
        self.project = self.root / 'Проект & отчёт ! [2026]'
        self.project.mkdir()
        self.user = self.home / 'config.toml'
        self.local = self.project / '.codex/config.toml'
        self.payload = self.root / 'x64/plugin'
        metadata = (REPO / '.codex-plugin/plugin.json').read_bytes()
        self.version = json.loads(metadata)['version']
        files = {
            '.codex-plugin/plugin.json': metadata,
            'runtime/python.exe': b'synthetic runtime',
            'scripts/na.py': b'# synthetic engine',
        }
        for name, data in files.items():
            write(self.payload / name, data)
        manifest = {
            'name': 'negotiation-analysis', 'version': self.version,
            'files': {name: {'sha256': hashlib.sha256(data).hexdigest()} for name, data in files.items()},
        }
        write(self.payload / 'BUILD-MANIFEST.json', json.dumps(manifest).encode())
        runtime = mock.patch.object(installer.subprocess, 'run')
        self.runtime = runtime.start()
        self.addCleanup(runtime.stop)
        self.runtime.return_value = mock.Mock(returncode=0, stdout=b'Python 3.14.9\n')

    def install(self, project=None):
        return installer.install(project or self.project, self.payload, self.home, lambda message: None)

    def test_first_install_is_project_only_and_repeatable(self):
        write(self.payload / 'unlisted.txt', b'extra')
        plugin_id = self.install()
        market = plugin_id.split('@')[1]
        cache = self.home / 'plugins/cache' / market
        package = cache / 'negotiation-analysis' / self.version
        self.assertEqual(settings(self.user), {'plugins': {plugin_id: {'enabled': False}}})
        self.assertEqual(settings(self.local)['plugins'], {plugin_id: {'enabled': True}})
        self.assertEqual(settings(self.local)['marketplaces'][market]['source'], str(cache))
        catalog = json.loads((cache / '.agents/plugins/marketplace.json').read_bytes())
        self.assertEqual(catalog['interface']['displayName'], 'Анализ переговоров')
        self.assertEqual(catalog['plugins'][0]['name'], 'negotiation-analysis')
        scope = json.loads((package / 'project-scope.json').read_bytes())
        self.assertEqual(scope['project'], str(self.project))
        self.assertEqual(scope['version'], self.version)
        self.assertEqual(scope['manifest'], installer.verify_payload(package))
        self.assertFalse((package / 'unlisted.txt').exists())
        self.assertTrue((self.project / '.na-workspace').is_file())
        before = (self.user.read_bytes(), self.local.read_bytes())
        self.assertEqual(self.install(), plugin_id)
        self.assertEqual((self.user.read_bytes(), self.local.read_bytes()), before)

    def test_upgrade_disables_only_our_other_copies_in_the_selected_project(self):
        suffix = hashlib.sha256(os.path.normcase(str(self.project)).encode()).hexdigest()[:12]
        prior_catalog = self.home / 'plugins/cache' / f'na3-{suffix}' / '.agents/plugins/marketplace.json'
        write(prior_catalog, b'old catalog')
        legacy_id = f'negotiation-analysis-comparison@na3-{suffix}'
        previous_id = 'negotiation-analysis@older-market'
        foreign = 'negociar@negociar-marketplace'
        disabled = 'unrelated@market'
        user = (f'[plugins."{previous_id}"]\nenabled = true\n'
                f'[plugins."{foreign}"]\nenabled = true\n'
                f'[plugins."{disabled}"]\nenabled = false\n'
                '[[skills.config]]\nname = "personal"\nenabled = false\n')
        write(self.user, user.encode())
        local = (f'# мой проект\r\n[plugins."{legacy_id}"]\r\nenabled = true # ранее\r\n'
                 f'[plugins."{foreign}"]\r\nenabled = true\r\n'
                 f'[plugins."{disabled}"]\r\nenabled = false # вручную\r\n')
        write(self.local, codecs.BOM_UTF8 + local.encode())
        marker = self.project / '.na-workspace'
        write(marker, b'keep this marker')
        plugin_id = self.install()
        self.assertNotEqual(plugin_id.split('@')[1], f'na3-{suffix}')
        self.assertEqual(prior_catalog.read_bytes(), b'old catalog')
        self.assertEqual(marker.read_bytes(), b'keep this marker')
        expected_user = tomllib.loads(user)
        expected_user['plugins'][plugin_id] = {'enabled': False}
        self.assertEqual(settings(self.user), expected_user)
        plugins = settings(self.local)['plugins']
        self.assertEqual({key: value['enabled'] for key, value in plugins.items()},
                         {plugin_id: True, legacy_id: False, previous_id: False, foreign: True, disabled: False})
        self.assertTrue(self.local.read_bytes().startswith(local.replace('true # ранее', 'false # ранее').encode()))

    def test_distinct_projects_keep_independent_settings_and_caches(self):
        write(self.local, '# Исходный комментарий\r\nmodel = "saved"\r\n'.encode('utf-16'))
        first = self.install()
        self.assertEqual(settings(self.local)['model'], 'saved')
        before = self.local.read_bytes()
        another = self.root / 'Отдельный проект'
        another.mkdir()
        second = self.install(another)
        self.assertNotEqual(first, second)
        self.assertEqual(self.local.read_bytes(), before)
        other_plugins = settings(another / '.codex/config.toml')['plugins']
        self.assertFalse(other_plugins[first]['enabled'])
        self.assertTrue(other_plugins[second]['enabled'])
        for project, plugin_id in ((self.project, first), (another, second)):
            cache = self.home / 'plugins/cache' / plugin_id.split('@')[1]
            scope = cache / 'negotiation-analysis' / self.version / 'project-scope.json'
            self.assertEqual(json.loads(scope.read_bytes())['project'], str(project))

    def test_invalid_config_is_not_overwritten(self):
        write(self.local, b'[invalid')
        with self.assertRaises(installer.InstallError):
            self.install()
        self.assertEqual(self.local.read_bytes(), b'[invalid')
        self.assertFalse(self.user.exists())
        self.runtime.assert_not_called()

    def test_damaged_runtime_rejected_before_registration(self):
        write(self.payload / 'runtime/python.exe', b'bad')
        with self.assertRaises(installer.InstallError):
            self.install()
        self.runtime.assert_not_called()
        self.assertFalse(self.home.exists())
        self.assertFalse(self.local.exists())
        self.assertFalse((self.project / '.na-workspace').exists())

    def test_mismatched_version_rejected_before_registration(self):
        path = self.payload / 'BUILD-MANIFEST.json'
        manifest = json.loads(path.read_bytes())
        manifest['version'] = '0.0.0'
        path.write_bytes(json.dumps(manifest).encode())
        with self.assertRaises(installer.InstallError):
            self.install()
        self.runtime.assert_not_called()
        self.assertFalse(self.home.exists())
        self.assertFalse(self.local.exists())


if __name__ == '__main__':
    unittest.main()

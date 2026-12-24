"""Install the Windows package into one local Codex project."""

from __future__ import annotations

import argparse
import base64
import codecs
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import traceback
from pathlib import Path

PLUGIN = 'negotiation-analysis'
RULES = 'templates/project-rules.md'
FILE_TOOLS = frozenset(f'{name}@openai-primary-runtime' for name in
                       ('documents', 'spreadsheets', 'pdf', 'presentations'))


class InstallError(Exception):
    pass


def choose_folder() -> Path | None:
    command = r'''
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Выберите локальную папку проекта Codex для плагина «Анализ переговоров».'
$dialog.ShowNewFolderButton = $true
try {
    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        [IO.File]::WriteAllText($env:NA_FOLDER_SELECTION, $dialog.SelectedPath, [Text.UTF8Encoding]::new($false))
    }
} finally {
    $dialog.Dispose()
}
'''
    encoded = base64.b64encode(command.encode('utf-16-le')).decode('ascii')
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    with tempfile.TemporaryDirectory(prefix='na-select-') as temp:
        selection = Path(temp) / 'path.txt'
        result = subprocess.run(
            [powershell, '-NoLogo', '-NoProfile', '-STA', '-EncodedCommand', encoded],
            env={**os.environ, 'NA_FOLDER_SELECTION': str(selection)},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=600, check=False,
        )
        if result.returncode:
            raise InstallError(f'Окно выбора папки завершилось с кодом {result.returncode}.')
        if selection.is_file():
            return Path(selection.read_text(encoding='utf-8'))
    return None


def toml_string(value: str | Path) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def redirected(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def parse_config(path: Path, raw: bytes | None) -> tuple[str, dict]:
    source = raw or b''
    encoding = 'utf-16' if source.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else 'utf-8-sig'
    try:
        content = source.decode(encoding)
        return content, tomllib.loads(content)
    except (UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise InstallError(f'Не удалось прочитать настройки {path}. {exc}') from exc


def project_plugin_states(plugin_id: str, user: dict, local: dict) -> dict[str, bool]:
    # Explicit enables inherited from the user take precedence over plugins._default.
    # Leave file tools as configured. Never enable a previously disabled tool.
    keys = set()
    for config in (user, local):
        plugins = config.get('plugins', {})
        if not isinstance(plugins, dict):
            raise InstallError('В config.toml ожидается таблица plugins.')
        keys.update(plugins)
    disabled = keys - FILE_TOOLS - {plugin_id, '_default'}
    return {'_default': False, plugin_id: True, **dict.fromkeys(sorted(disabled), False)}


def patch_config(original: str, parsed: dict, states: dict[str, bool],
                 marketplace: tuple[str, Path] | None = None) -> bytes:
    """Edit only selected boolean values, then verify the entire TOML structure."""
    expected = copy.deepcopy(parsed)
    sections = []
    if marketplace:
        name, path = marketplace
        markets = expected.setdefault('marketplaces', {})
        source = {'source_type': 'local', 'source': str(path)}
        if markets.get(name, source) != source:
            raise InstallError('В проекте уже есть другой источник с именем каталога плагина.')
        if name not in markets:
            sections.append(f'[marketplaces.{toml_string(name)}]\nsource_type = "local"\nsource = {toml_string(path)}')
            markets[name] = source

    lines = original.splitlines(keepends=True)
    newline = '\r\n' if '\r\n' in original else '\n'

    def set_flags(header: str, settings: dict, flags: dict[str, bool]) -> None:
        if not isinstance(settings, dict):
            raise InstallError(f'Ожидалась таблица {header}. Настройки не изменены.')
        changes = {k: str(v).lower() for k, v in flags.items() if settings.get(k) is not v}
        if not changes:
            return
        settings.update(flags)
        target = tomllib.loads(header)
        for index, line in enumerate(lines):
            if not line.lstrip().startswith('['):
                continue
            try:
                if tomllib.loads(line) != target:
                    continue
            except tomllib.TOMLDecodeError:
                continue
            for slot in range(index + 1, len(lines)):
                if lines[slot].lstrip().startswith('['):
                    break
                setting = re.match(r'''^\s*["']?(\w+)["']?\s*=\s*(true|false)(?=\s|#|$)''', lines[slot])
                if setting and setting[1] in changes:
                    start, end = setting.span(2)
                    lines[slot] = lines[slot][:start] + changes.pop(setting[1]) + lines[slot][end:]
            if changes:
                if not lines[index].endswith(('\n', '\r')):
                    lines[index] += newline
                lines[index+1:index+1] = [f'{k} = {v}{newline}' for k, v in changes.items()]
            return
        sections.append(header + '\n' + '\n'.join(f'{k} = {v}' for k, v in changes.items()))

    plugin_table = expected.setdefault('plugins', {})
    for key, state in states.items():
        set_flags(f'[plugins.{toml_string(key)}]', plugin_table.setdefault(key, {}), {'enabled': state})
    if marketplace:
        set_flags('[memories]', expected.setdefault('memories', {}),
                  {'use_memories': False, 'generate_memories': False})

    updated = ''.join(lines)
    if sections:
        separator = newline if updated.endswith(newline) else newline * 2
        text = '\n\n'.join(sections).replace('\n', newline)
        updated += (separator if updated else '') + text + newline
    try:
        matches = tomllib.loads(updated) == expected
    except tomllib.TOMLDecodeError:
        matches = False
    if not matches:
        raise InstallError('Формат config.toml не позволяет безопасно добавить параметры плагина. Файл оставлен как был.')
    return updated.encode('utf-8')


def plugin_version(payload: Path) -> str:
    metadata = json.loads((payload / '.codex-plugin/plugin.json').read_bytes())
    version = metadata.get('version', '')
    if metadata.get('name') != PLUGIN or not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise InstallError('Архив содержит другой плагин или некорректную версию.')
    return version


def verify_payload(payload: Path) -> str:
    manifest = (payload / 'BUILD-MANIFEST.json').read_bytes()
    data = json.loads(manifest)
    if data['name'] != PLUGIN or data['version'] != plugin_version(payload):
        raise InstallError('Архив содержит другую версию плагина.')
    required = {'.codex-plugin/plugin.json', 'runtime/python.exe', 'scripts/na.py', RULES}
    if not required.issubset(data['files']) or 'project-scope.json' in data['files']:
        raise InstallError('Некорректный состав сборки.')
    root = payload.resolve(strict=True)
    for name, fingerprint in data['files'].items():
        if Path(name).as_posix() != name or Path(name).anchor or '..' in Path(name).parts:
            raise InstallError(f'Недопустимый путь в паспорте сборки: {name}.')
        source = (root / name).resolve(strict=True)
        if not source.is_relative_to(root) or hashlib.sha256(source.read_bytes()).hexdigest() != fingerprint['sha256']:
            raise InstallError(f'Файл сборки повреждён: {name}.')
    return hashlib.sha256(manifest).hexdigest()


def write_if_current(path: Path, before: bytes | None, after: bytes) -> None:
    if before == after:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.na-config-') as staging:
        staged = Path(staging) / path.name
        staged.write_bytes(after)
        if read_optional(path) != before:
            raise InstallError(f'Настройки изменились во время установки: {path}. Запустите установщик ещё раз.')
        staged.replace(path)


def json_bytes(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def project_rules(project: Path, payload: Path) -> tuple[Path, bytes | None, bytes]:
    """Extend the active instruction file. Never hide or replace the user's own instructions."""
    override = project / 'AGENTS.override.md'
    path = override if (read_optional(override) or b'').strip() else project / 'AGENTS.md'
    before = read_optional(path)
    original = before or b''
    block = (payload / RULES).read_text(encoding='utf-8').strip()
    try:
        current = original.decode('utf-8-sig').replace('\r\n', '\n')
    except UnicodeError as exc:
        raise InstallError(f'Сохраните {path.name} в UTF-8. Исходные правила оставлены без изменений.') from exc
    markers = ('<!-- negotiation-analysis:begin -->', '<!-- negotiation-analysis:end -->')
    counts = tuple(current.count(marker) for marker in markers)
    if counts == (1, 1) and block in current:
        return path, before, original
    if any(counts):
        raise InstallError(f'В {path.name} изменён блок negotiation-analysis. Проверьте его перед установкой.')
    newline = b'\r\n' if b'\r\n' in original else b'\n'
    separator = (newline if original.endswith(b'\n') else newline * 2) if current else b''
    return path, before, original + separator + block.encode().replace(b'\n', newline) + newline


def stage_marketplace(target: Path, payload: Path, scope: dict, marketplace: str) -> Path:
    plugin_path = f"{PLUGIN}/{scope['version']}"
    existing = target / plugin_path
    catalog = target / '.agents/plugins/marketplace.json'
    if any(map(redirected, (catalog.parent.parent, catalog.parent, catalog, existing.parent, existing))):
        raise InstallError('В каталоге установки обнаружено перенаправление.')
    previous = read_optional(catalog)
    if previous is not None:
        metadata = json.loads(previous)
        plugins = metadata.get('plugins', [])
        if metadata.get('name') != marketplace or len(plugins) != 1 or plugins[0].get('name') != PLUGIN:
            raise InstallError(f'Это имя уже используется другим каталогом: {catalog}.')
        old_path = plugins[0].get('source', {}).get('path', '')
        if not isinstance(old_path, str) or not re.fullmatch(rf'\./{re.escape(PLUGIN)}/\d+\.\d+\.\d+', old_path):
            raise InstallError(f'Не удалось подтвердить прежнюю сборку: {catalog}.')
        old_scope = json.loads((target / old_path / 'project-scope.json').read_bytes())
        if Path(old_scope['project']) != Path(scope['project']):
            raise InstallError(f'Прежняя сборка привязана к другой папке: {catalog}.')
    if existing.exists():
        if json.loads((existing / 'project-scope.json').read_bytes()) != scope or verify_payload(existing) != scope['manifest']:
            raise InstallError(f'В папке уже есть другая копия этой версии плагина: {target}.')
    else:
        existing.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=existing.parent, prefix='.i-') as staging:
            staged = Path(staging) / 'p'
            # Only files from the verified manifest belong in the plugin cache.
            manifest = (payload / 'BUILD-MANIFEST.json').read_bytes()
            if hashlib.sha256(manifest).hexdigest() != scope['manifest']:
                raise InstallError('Паспорт сборки изменился во время установки.')
            for name in json.loads(manifest)['files']:
                destination = staged / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(payload / name, destination)
            (staged / 'BUILD-MANIFEST.json').write_bytes(manifest)
            verify_payload(staged)
            (staged / 'project-scope.json').write_bytes(json_bytes(scope))
            staged.rename(existing)
    runtime = subprocess.run([existing / 'runtime/python.exe', '--version'], cwd=existing / 'runtime',
                             capture_output=True, timeout=20, check=False)
    if runtime.returncode or not runtime.stdout.startswith(b'Python 3.14.9'):
        raise InstallError('Встроенный Python не запускается из папки Codex. Проверьте доступ и длину пути к этой папке.')
    updated = json_bytes({
        'name': marketplace,
        'interface': {'displayName': 'Анализ переговоров'},
        'plugins': [{
            'name': PLUGIN,
            'source': {'source': 'local', 'path': f'./{plugin_path}'},
            'policy': {'installation': 'AVAILABLE', 'authentication': 'ON_INSTALL'},
            'category': 'Productivity',
        }],
    })
    write_if_current(catalog, previous, updated)
    return existing


def install(project: Path, payload: Path, codex_dir: Path, report) -> str:
    project = project.resolve(strict=True)
    codex_dir = codex_dir.resolve()
    if not project.is_dir() or project in {Path(project.anchor), Path.home().resolve(), codex_dir}:
        raise InstallError('Выберите отдельную локальную папку проекта Codex.')
    if project.is_relative_to(Path(__file__).resolve().parent) or project.is_relative_to(codex_dir):
        raise InstallError('Выберите папку проекта отдельно от распакованного комплекта.')
    report('[1/4] Читаю настройки Codex и выбранного проекта.')
    user_path = codex_dir / 'config.toml'
    user_original = read_optional(user_path)
    user_text, user_config = parse_config(user_path, user_original)
    suffix = hashlib.sha256(os.path.normcase(str(project)).encode('utf-8')).hexdigest()[:12]
    # Keep the legacy catalog and its installed files intact.
    marketplace = f'na-main-{suffix}'
    local_market = codex_dir / 'plugins/cache' / marketplace
    project_config = project / '.codex/config.toml'
    marker = project / '.na-workspace'
    paths = (project / '.codex', project_config, project / 'AGENTS.md', project / 'AGENTS.override.md',
             local_market.parent.parent, local_market.parent,
             local_market, marker, user_path)
    if any(map(redirected, paths)):
        raise InstallError('Для настроек плагина нужны локальные папки без перенаправлений.')
    if marker.exists() and not marker.is_file():
        raise InstallError('В проекте уже есть каталог с именем .na-workspace.')
    original = read_optional(project_config)
    config_text, local_config = parse_config(project_config, original)
    plugin_id = f'{PLUGIN}@{marketplace}'
    project_states = project_plugin_states(plugin_id, user_config, local_config)
    updated = patch_config(config_text, local_config, project_states, (marketplace, local_market))
    # The settings card reads the user registry; the trusted project overrides this default.
    user_updated = patch_config(user_text, user_config, {plugin_id: False})
    report('[2/4] Проверяю файлы архива.')
    if (payload / 'project-scope.json').exists():
        raise InstallError('Выберите распакованный архив без привязки к другому проекту.')
    manifest = verify_payload(payload)
    rule_path, rule_before, rule_after = project_rules(project, payload)
    scope = {'project': str(project), 'manifest': manifest, 'version': plugin_version(payload),
             'plugin_id': plugin_id, 'file_tools': sorted(FILE_TOOLS)}
    report('[3/4] Устанавливаю файлы в кэш Codex и запускаю встроенный Python.')
    stage_marketplace(local_market, payload, scope, marketplace)
    report('[4/4] Включаю плагин и настраиваю изоляцию только в выбранной папке.')
    write_if_current(user_path, user_original, user_updated)
    write_if_current(rule_path, rule_before, rule_after)
    if not marker.exists():
        marker.touch(exist_ok=True)
    write_if_current(project_config, original, updated)
    return plugin_id


def main() -> int:
    parser = argparse.ArgumentParser(description='Установка плагина «Анализ переговоров»')
    parser.add_argument('--payload', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--project', type=Path)
    mode.add_argument('--paste', action='store_true')
    mode.add_argument('--folder', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='na-install-', suffix='.log', delete=False) as log:
        def report(message):
            print(message, flush=True)
            print(message, file=log, flush=True)

        try:
            version = plugin_version(args.payload)
            report(f'Установщик «Анализ переговоров» {version}.\nЖурнал: {log.name}')
            project = args.project or args.folder
            if args.paste:
                entered = input('Вставьте полный путь к папке проекта и нажмите Enter: ').strip().strip('"')
                if entered:
                    project = Path(entered)
            elif project is None:
                report('Открываю окно выбора папки.')
                project = choose_folder()
            if project is None:
                report('Выбор папки отменён.')
                return 0
            report(f'Выбрана папка: {project}')
            codex_dir = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser()
            install(project, args.payload, codex_dir, report)
        except (InstallError, OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, subprocess.TimeoutExpired) as error:
            report(f'Установка не завершена. {error}\nЖурнал: {log.name}')
            traceback.print_exc(file=log)
            return 1
        report(f'«Анализ переговоров» {version} установлен в проект.\n{project.resolve()}')
        report('Перезапустите ChatGPT, откройте в Codex эту папку, подтвердите доверие и начните новый чат. Отдельный Install в настройках не нужен.')
        report('Откройте «Настройки → Hooks» и разрешите обе проверки плагина для первого запуска, напоминаний и защиты записей.')
        return 0


if __name__ == '__main__':
    raise SystemExit(main())

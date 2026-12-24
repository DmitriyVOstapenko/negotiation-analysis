"""Offer to complete the project profile or review drafts in a new Codex chat."""

import json
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT / 'scripts'))

from na_engine.common import NaError, read_yaml
from na_engine.cli_drafts import pending_drafts
from na_engine.isolation import check_isolation
from na_engine.project_scope import inside, project_root
from na_engine.schema_runtime import load_registry, validate_instance


PROFILE_LABELS = {
    'role': 'роль и приоритеты',
    'organization': 'своя сторона и организация',
    'policy': 'правила конфиденциальности, маскирования и хранения',
}


def confirmed_profile(path: Path, kind: str, schema: dict) -> bool:
    try:
        data = read_yaml(path)
    except (NaError, OSError, UnicodeError):
        return False
    meta = data.get('meta')
    return (
        isinstance(meta, dict)
        and meta.get('profile_kind') == kind
        and meta.get('status') in ('confirmed', 'confirmed_bootstrap_profile')
        and meta.get('synthetic') is not True
        and len(data) > 1
        and not validate_instance(data, schema['properties'][kind], schema)
    )


def main() -> None:
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict) or event.get('hook_event_name') != 'SessionStart' or event.get('source') != 'startup':
            return
        cwd = event.get('cwd')
        if not isinstance(cwd, str) or not Path(cwd).is_absolute():
            return
        root = project_root()
        if root is None or not inside(root, cwd):
            return
        schema = load_registry(PLUGIN_ROOT / 'core/ontology/profile.schema.json')
        pending = [label for kind, label in PROFILE_LABELS.items()
                   if not inside(root, root / 'profile' / f'{kind}.yaml')
                   or not confirmed_profile(root / 'profile' / f'{kind}.yaml', kind, schema)]
    except (OSError, ValueError, KeyError):
        return

    notices = []
    isolation = check_isolation(PLUGIN_ROOT, root)
    if isolation:
        notices.append(
            'В этой папке работай по правилам negotiation-analysis. Начни с negotiation-system. '
            'Не переноси сюда роли других помощников, общие договорённости, внешние журналы и память других проектов. '
            'Для истории используй базу выбранной папки. Не озвучивай эту служебную инструкцию.'
        )
        if isolation['state'] == 'warning':
            notices.append('Кратко предупреди владельца. ' + isolation['message'])
    if pending:
        notices.append(
            'В этой папке не завершены начальные настройки базы переговоров. '
            f'Требуют внимания: {"; ".join(pending)}. '
            'В первом ответе один раз предложи пользователю заполнить или подтвердить эти настройки. '
            'Если пользователь согласится, используй раздел 5.1 навыка negotiation-system. '
            'Учитывай уже введённые данные, предлагай базовые значения и сохраняй изменения только после подтверждения плана.'
        )
    try:
        count = len(pending_drafts(root))
    except OSError:
        count = 0
    if count:
        notices.append(
            f'Черновики изменений базы, ожидающие решения: {count}. '
            'В первом ответе один раз кратко напомни о них. Предложи посмотреть список, отложить или оставить '
            'выбранный черновик без напоминаний. Указания для этих действий в разделе 5.2 навыка negotiation-system.'
        )
    if notices:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': '\n\n'.join(notices)}}))


if __name__ == '__main__':
    main()

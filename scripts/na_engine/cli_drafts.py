"""List proposals awaiting a decision and store reminder preferences per meeting."""

from .common import NaError, meeting_dir, meeting_dirs
from .knowledge import PROPOSAL_FILE
from .project_scope import inside


MUTED_FILE = '.na-draft-reminder-muted'


def pending_drafts(root, *, include_muted=False):
    from .pipeline import knowledge_state

    drafts = []
    for path in reversed(meeting_dirs(root)):
        if not inside(root, path):
            continue
        try:
            meeting_dir(root, path.name)
            muted = (path / MUTED_FILE).is_file()
            if muted and not include_muted:
                continue
            if (path / PROPOSAL_FILE).is_file() and not knowledge_state(path)[0]:
                drafts.append({'meeting_id': path.name, 'reminders_muted': muted})
        except (NaError, OSError, ValueError, TypeError, AttributeError):
            # Malformed or concurrently removed files in one meeting cannot hide the rest.
            continue
    return drafts


def register(sub, root_parent):
    drafts = sub.add_parser('drafts', help='Черновики изменений базы и напоминания', parents=[root_parent])
    actions = drafts.add_subparsers(dest='subcommand', required=True)
    listing = actions.add_parser('list', parents=[root_parent], help='Показать черновики, ожидающие решения')
    listing.add_argument('--include-muted', action='store_true', help='Также показать черновики без напоминаний')
    for action, help_text in (('mute', 'Оставить черновик без напоминаний'), ('unmute', 'Возобновить напоминания')):
        choice = actions.add_parser(action, parents=[root_parent], help=help_text)
        choice.add_argument('--meeting', required=True)


def handle(args, root):
    if args.command != 'drafts':
        return None
    if args.subcommand == 'list':
        drafts = pending_drafts(root, include_muted=args.include_muted)
        lines = [f"{item['meeting_id']} (без напоминаний)" if item['reminders_muted'] else item['meeting_id'] for item in drafts]
        return {'count': len(drafts), 'drafts': drafts}, lines or ['Черновиков, ожидающих решения, нет.'], 0

    from .pipeline import knowledge_state

    path = meeting_dir(root, args.meeting)
    if not inside(root, path):
        raise NaError('Папка встречи находится вне выбранного проекта.')
    marker = path / MUTED_FILE
    if marker.is_symlink() or (marker.exists() and not marker.is_file()):
        raise NaError('В папке встречи не удалось безопасно сохранить настройку напоминаний.')
    if not (path / PROPOSAL_FILE).is_file() or knowledge_state(path)[0]:
        raise NaError('У этой встречи нет черновика, ожидающего решения.')

    muted = args.subcommand == 'mute'
    if muted:
        try:
            marker.open('xb').close()
        except FileExistsError:
            pass
    else:
        marker.unlink(missing_ok=True)
    message = 'Черновик сохранён без напоминаний' if muted else 'Напоминания о черновике возобновлены'
    return {'meeting_id': args.meeting, 'reminders_muted': muted}, [f'{message}: {args.meeting}.'], 0

"""Build standard Django gettext catalogues without GNU tools on Windows."""
import ast
import json
from pathlib import Path
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import templatize


CALLS = {'gettext', 'gettext_lazy', 'gettext_noop', '_', 'ngettext', 'ngettext_lazy'}
PLACEHOLDERS = re.compile(r'%\(([^)]+)\)[#0 +\-]*[0-9.]*[sdfir]')
JS_STRING = r'''(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''
# {% blocktranslate count … %} … {% plural %} … becomes ngettext(u'…', u'…', count).
TEMPLATE_PLURAL = re.compile(r'\bngettext\(\s*u?(' + JS_STRING + r')\s*,\s*u?(' + JS_STRING + ')')


def python_messages(source):
    tree = ast.parse(source)
    messages = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, 'attr', '')
        if name not in CALLS:
            continue
        for value in node.args[:2 if name.startswith('ngettext') else 1]:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                messages.add(value.value)
    return messages


def used_messages(root):
    """The messages of Python and templates, those of JavaScript, and the templates' (singular, plural) pairs."""
    server, javascript, pairs = set(), set(), []
    for path in (root / 'home').glob('*.py'):
        if not path.name.startswith(('test_', 'testing_')) and path.name != 'tests.py':
            server.update(python_messages(path.read_text(encoding='utf-8-sig')))
    for path in (root / 'home' / 'templates').rglob('*'):
        if path.suffix not in {'.html', '.txt'}:
            continue
        source = templatize(path.read_text(encoding='utf-8-sig'), origin=str(path))
        # Django masks non-translated markup with placeholder characters, which
        # xgettext accepts but ast.parse quite correctly rejects as Python.
        for match in re.finditer(r'\b(?:gettext|gettext_lazy|gettext_noop|_)\(\s*((?:u)?' + JS_STRING + ')', source):
            server.add(ast.literal_eval(match.group(1)))
        pairs.extend(tuple(ast.literal_eval(text) for text in match.groups()) for match in TEMPLATE_PLURAL.finditer(source))
    server.update(message for pair in pairs for message in pair)
    for path in (root / 'home' / 'static' / 'home').glob('*.js'):
        text = path.read_text(encoding='utf-8-sig')
        for match in re.finditer(r'\b(?:gettext|ngettext)\(\s*(' + JS_STRING + ')', text):
            javascript.add(ast.literal_eval(match.group(1)))
        for match in re.finditer(r'\bngettext\(\s*' + JS_STRING + r'\s*,\s*(' + JS_STRING + ')', text):
            javascript.add(ast.literal_eval(match.group(1)))
    return server, javascript, pairs


class Command(BaseCommand):
    help = 'Validate translations and build the standard nb/en_GB .po/.mo catalogues.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--check', action='store_true', help='Check coverage and placeholders without writing.')

    def handle(self, *args, **options):
        try:
            import polib
        except ImportError as error:
            raise CommandError('Install requirements-dev.txt to build gettext catalogues on Windows.') from error
        root = Path(settings.BASE_DIR)
        contributions = root / 'locale' / 'contributions'
        translations, plurals = {}, []
        for path in sorted(contributions.glob('*.json')):
            if any(part in path.stem for part in ('_pending', '_locations', '_indexed', '_assigned', '_candidates')):
                continue
            values = json.loads(path.read_text(encoding='utf-8-sig'))
            if isinstance(values, list):
                plurals.extend(values)
            else:
                translations.update({key: value for key, value in values.items() if isinstance(value, str) and value})
        labels = json.loads((root / 'locale' / 'labels.json').read_text(encoding='utf-8'))
        translations.update({key: value['en-gb'] for key, value in labels.items()})
        server, javascript, pairs = used_messages(root)
        server.update(labels)
        javascript.update(labels)
        for path in (root / 'home').glob('*.py'):
            if path.name.startswith(('test_', 'testing_')) or path.name == 'tests.py':
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
                if (isinstance(node, ast.Call) and getattr(node.func, 'id', '') in {'ngettext', 'ngettext_lazy'}
                        and len(node.args) >= 2 and all(isinstance(arg, ast.Constant) and isinstance(arg.value, str) for arg in node.args[:2])):
                    pairs.append(tuple(arg.value for arg in node.args[:2]))
        for singular, plural in pairs:
            if not any(item['msgid'] == singular for item in plurals):
                plurals.append({'msgid': singular, 'msgid_plural': plural,
                    'msgstr': [translations.get(singular, ''), translations.get(plural, '')]})
        all_used = server | javascript
        for entry in plurals:
            translations.setdefault(entry['msgid'], entry['msgstr'][0])
            translations.setdefault(entry['msgid_plural'], entry['msgstr'][1])
        missing = sorted(message for message in all_used if message and not translations.get(message))
        if missing:
            target = root / 'locale' / 'missing_translations.json'
            target.write_text(json.dumps(dict.fromkeys(missing, ''), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            raise CommandError(f'{len(missing)} translations missing; see locale/missing_translations.json.')
        for source, target in translations.items():
            if set(PLACEHOLDERS.findall(source)) != set(PLACEHOLDERS.findall(target)):
                raise CommandError('Translation placeholders differ: ' + source)
        if options['check']:
            self.stdout.write(f'Complete coverage: {len(server)} server/template messages, {len(javascript)} JavaScript messages.')
            return
        for language in ('nb', 'en_GB'):
            for domain, messages in (('django', server), ('djangojs', javascript)):
                catalogue = polib.POFile()
                catalogue.metadata = {
                    'Project-Id-Version': 'EnvoyAtlas', 'Language': language,
                    'Content-Type': 'text/plain; charset=UTF-8', 'MIME-Version': '1.0',
                    'Content-Transfer-Encoding': '8bit', 'Plural-Forms': 'nplurals=2; plural=(n != 1);',
                    'X-Source-Language': 'nb',
                }
                plural_ids = set()
                for item in plurals:
                    if item['msgid'] not in messages:
                        continue
                    forms = [item['msgid'], item['msgid_plural']] if language == 'nb' else item['msgstr']
                    catalogue.append(polib.POEntry(msgid=item['msgid'], msgid_plural=item['msgid_plural'],
                        msgstr_plural={0: forms[0], 1: forms[1]}))
                    plural_ids.update((item['msgid'], item['msgid_plural']))
                for message in sorted(messages - plural_ids):
                    if message:
                        translated = labels.get(message, {}).get('nb', message) if language == 'nb' else translations[message]
                        catalogue.append(polib.POEntry(msgid=message, msgstr=translated))
                directory = root / 'locale' / language / 'LC_MESSAGES'
                directory.mkdir(parents=True, exist_ok=True)
                catalogue.save(str(directory / (domain + '.po')))
                catalogue.save_as_mofile(str(directory / (domain + '.mo')))
                self.stdout.write(f'{language}/{domain}: {len(catalogue)} messages compiled.')

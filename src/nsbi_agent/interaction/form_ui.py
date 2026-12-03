"""Terminal editor for a saved parameter review."""
import json

from nsbi_agent.physics.readers import load_json
from nsbi_agent.interaction.tasks import save_parameter_form
from nsbi_agent.workflow.parameters import FIELDS, model_inputs
from nsbi_agent.workflow.state import read_json

HELP = (
    '  /list  common parameters  /all  full parameter form\n'
    '  /ufo [name]  inspect SM inputs and Wilson coefficients of the selected model\n'
    '  /set <field or number> <value>  edit a parameter, e.g. /set nevents 2000\n'
    '  /reset <field>  clear a manual entry and restore the default or extracted value\n'
    '  /text [notes]  set or replace the request text before confirmation; bare /text clears it\n'
    '  /keep <field>  keep the manual value  /use <field>  adopt the extracted text value\n'
    '  /confirm  review all parameters and type yes to start card preparation\n'
    '  /back  save draft and return to chat'
)
MAIN_FIELDS = 18


def _display_value(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ': '))


def _show_table(review, show, *, all_fields=False):
    """Display current values and their sources, using stable field numbers in both views."""
    show('\nNo  Parameter  Value  Source')
    for index, field in enumerate(FIELDS, 1):
        if not all_fields and index > MAIN_FIELDS:
            break
        if field in review['values']:
            shown = _display_value(review['values'][field])
            source = review['sources'][field]
        else:
            shown, source = 'unset', 'required' if field in review['missing'] else 'optional'
        show(f'{index:>2}  {field}  {shown}  [{source}]')
    if review['text']:
        show('Request text  ' + review['text'])


def _show_questions(review, show):
    """Show missing fields, unresolved source conflicts, and current validation errors."""
    for field, message in review['missing'].items():
        show(f'Specify {field}. {message}')
    for field, conflict in review['conflicts'].items():
        show(f'Conflict on {field}: manual {_display_value(conflict["form"])}, '
             f'text {_display_value(conflict["text"])}. Resolve with /keep or /use.')
    for error in review['errors']:
        show('Check error: ' + error)


def _field(name):
    """Resolve a field name, displayed number, or unique dotted suffix."""
    if name in FIELDS:
        return name
    if name.isascii() and name.isdecimal() and len(name) <= 2 and 1 <= int(name) <= len(FIELDS):
        return tuple(FIELDS)[int(name) - 1]
    matches = [field for field in FIELDS if name and field.endswith('.' + name)]
    if len(matches) == 1:
        return matches[0]
    raise ValueError('Enter a valid field name or number from /all.')


def edit_review(path, review, read, show, *, display=True):
    """Return when the draft changes or receives explicit confirmation."""
    if review.get('fallback_notice'):
        show('Native card preparation could not handle this setup directly: '
             + review['fallback_notice'] + '. Review the parameters or type /confirm to continue.')
    if display:
        for correction in review.get('card_review_feedback', []):
            show('Requested change from previous card review: ' + correction)
        _show_table(review, show)
        show(HELP)
    _show_questions(review, show)
    if not (review['missing'] or review['conflicts'] or review['errors']):
        show('All required parameters are ready. Type /confirm to review the complete configuration.')
    while True:
        command, _, arguments = read('\n/params > ').strip().partition(' ')
        arguments = arguments.strip()
        if command in ('/quit', '/exit'):
            raise EOFError
        if command == '/back':
            return False
        if command in ('/list', '/all'):
            _show_table(review, show, all_fields=command == '/all')
            _show_questions(review, show)
            continue
        try:
            if command == '/ufo':
                for field, name, value, unit, source in model_inputs(review['values']):
                    if arguments.lower() in name.lower():
                        if source == 'override':
                            source = review['sources'][field]
                        show(f'{field}.{name}  {value} {unit}  [{source}]')
                continue
            if command not in ('/set', '/reset', '/text', '/keep', '/use', '/confirm'):
                show(HELP)
                continue
            form = read_json(path)['parameter_form']
            entered = form.setdefault('values', {})
            kept = form.setdefault('kept', {})
            # An edit invalidates the token for the previously reviewed configuration.
            form.pop('confirmation', None)
            if command == '/text':
                form['text_revision'] = form.get('text_revision', 0) + 1
                save_parameter_form(path, form, text=arguments)
                return True
            if command == '/confirm':
                if review['missing'] or review['conflicts'] or review['errors']:
                    show('Fill all missing parameters and resolve conflicts before confirming.')
                    _show_questions(review, show)
                    continue
                _show_table(review, show, all_fields=True)
                answer = read('Type yes to confirm and start card preparation > ').strip().lower()
                if answer in ('/quit', '/exit'):
                    raise EOFError
                if answer not in ('yes', 'y'):
                    continue
                form['confirmation'] = review['confirmation']
            else:
                name, _, raw = arguments.partition(' ')
                field = _field(name)
                if command in ('/keep', '/use') and field not in review['conflicts']:
                    raise ValueError('That field has no unresolved conflict.')
                kept.pop(field, None)
                if command == '/keep':
                    kept[field] = review['conflicts'][field]['token']
                elif command == '/use' and 'use_token' in review['conflicts'][field]:
                    kept[field] = review['conflicts'][field]['use_token']
                elif command == '/set':
                    if not raw.strip():
                        raise ValueError(FIELDS[field])
                    try:
                        entered[field] = load_json(raw.strip())
                    except json.JSONDecodeError:
                        if raw.lstrip().startswith(('[', '{', '"')):
                            raise ValueError('Use valid JSON for lists, objects, and quoted strings.') from None
                        entered[field] = raw.strip()
                else:
                    entered.pop(field, None)
            save_parameter_form(path, form)
            return True
        except (TypeError, ValueError) as error:
            show('Invalid parameter input: ' + str(error))

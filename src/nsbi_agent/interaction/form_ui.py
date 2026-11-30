"""Terminal editor for a saved parameter review."""
import json

from nsbi_agent.physics.readers import load_json
from nsbi_agent.interaction.tasks import save_parameter_form
from nsbi_agent.workflow.parameters import FIELDS, model_inputs
from nsbi_agent.workflow.state import read_json

HELP = (
    '  /list  常用参数  /all  完整表单\n'
    '  /ufo [名称]  查询所选模型的 SM 输入和 Wilson 系数\n'
    '  /set <字段或编号> <值>  修改参数，例如 /set nevents 2000\n'
    '  /reset <字段>  撤销手填，恢复默认值或文字提取值\n'
    '  /text [补充说明]  确认前输入或替换自然语言，单独输入 /text 可清空\n'
    '  /keep <字段>  保留手填值  /use <字段>  采用文字提取值\n'
    '  /confirm  复核全部参数，输入 yes 或 确认后开始制卡\n'
    '  /back  保存草稿并返回聊天'
)
MAIN_FIELDS = 18


def _display_value(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ': '))


def _show_table(review, show, *, all_fields=False):
    """Display current values and their sources, using stable field numbers in both views."""
    show('\n编号  参数  当前值  来源')
    for index, field in enumerate(FIELDS, 1):
        if not all_fields and index > MAIN_FIELDS:
            break
        if field in review['values']:
            shown = _display_value(review['values'][field])
            source = review['sources'][field]
        else:
            shown, source = '未填写', '待选择' if field in review['missing'] else '可选'
        show(f'{index:>2}  {field}  {shown}  [{source}]')
    if review['text']:
        show('补充说明  ' + review['text'])


def _show_questions(review, show):
    """Show missing fields, unresolved source conflicts, and current validation errors."""
    for field, message in review['missing'].items():
        show(f'请明确 {field}。{message}')
    for field, conflict in review['conflicts'].items():
        show(f'{field} 有冲突。手填 {_display_value(conflict["form"])}，'
             f'文字 {_display_value(conflict["text"])}。用 /keep 或 /use 选择。')
    for error in review['errors']:
        show('请检查 ' + error)


def _field(name):
    """Resolve a field name, displayed number, or unique dotted suffix."""
    if name in FIELDS:
        return name
    if name.isascii() and name.isdecimal() and len(name) <= 2 and 1 <= int(name) <= len(FIELDS):
        return tuple(FIELDS)[int(name) - 1]
    matches = [field for field in FIELDS if name and field.endswith('.' + name)]
    if len(matches) == 1:
        return matches[0]
    raise ValueError('请输入 /all 中的字段名或编号。')


def edit_review(path, review, read, show, *, display=True):
    """Return when the draft changes or receives explicit confirmation."""
    if review.get('fallback_notice'):
        show('原生制卡未能直接处理当前设置：' + review['fallback_notice'] + '。请核对参数，或输入 /confirm 继续。')
    if display:
        for correction in review.get('card_review_feedback', []):
            show('上次审卡时要求修改：' + correction)
        _show_table(review, show)
        show(HELP)
    _show_questions(review, show)
    if not (review['missing'] or review['conflicts'] or review['errors']):
        show('参数已齐。用 /confirm 查看完整配置。')
    while True:
        command, _, arguments = read('\n参数 /params > ').strip().partition(' ')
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
                        if source == '覆盖值':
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
                    show('请先补齐参数并解决冲突。')
                    _show_questions(review, show)
                    continue
                _show_table(review, show, all_fields=True)
                answer = read('输入 yes 或 确认，使用这份配置制卡 > ').strip().lower()
                if answer in ('/quit', '/exit'):
                    raise EOFError
                if answer not in ('yes', '确认'):
                    continue
                form['confirmation'] = review['confirmation']
            else:
                name, _, raw = arguments.partition(' ')
                field = _field(name)
                if command in ('/keep', '/use') and field not in review['conflicts']:
                    raise ValueError('该字段当前没有冲突。')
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
                            raise ValueError('数组、对象和带引号的字符串请使用有效 JSON。') from None
                        entered[field] = raw.strip()
                else:
                    entered.pop(field, None)
            save_parameter_form(path, form)
            return True
        except (TypeError, ValueError) as error:
            show('参数输入有误。' + str(error))

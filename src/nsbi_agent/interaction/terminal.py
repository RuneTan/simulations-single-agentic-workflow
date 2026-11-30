"""A small terminal conversation around the existing task runner."""
from pathlib import Path
import time

from nsbi_agent.interaction.form_ui import HELP as PARAMETER_HELP, edit_review
from nsbi_agent.interaction.tasks import create_task, list_tasks, save_answer, save_outputs, task_path
from nsbi_agent.workflow.model_client import ModelError
from nsbi_agent.workflow import runner

HELP = (
    '\n聊天命令\n'
    '  直接输入自然语言，参数齐全无误时默认直接制卡，审阅实际卡片后再启动。\n'
    '  /params [补充说明]  打开参数表，也可以在同一行附上自然语言\n'
    '  /tasks  查看任务  /resume taskN  继续任务\n'
    '  /help  显示命令  /quit  退出\n'
    '\n进入 /params 后可用\n'
    + PARAMETER_HELP
)
STATUS = {'created': 'created / 已创建', 'running': 'running / 运行中', 'waiting_job': 'job running / 后台作业运行中',
          'awaiting_user': 'awaiting answer / 等待回答', 'completed': 'completed / 已完成', 'failed': 'failed / 失败'}


def run_chat(*, tasks_root: Path | None = None, input_fn=None, output_fn=None,
             run_fn=None, resume_fn=None, sleep_fn=None) -> int:
    read = input_fn or input
    show = output_fn or print
    run = run_fn or runner.run_task
    resume = resume_fn or runner.run_resume
    sleep = sleep_fn or time.sleep
    active = None
    show('Simulations Single Agentic Workflow · 自然语言任务窗口')
    show(HELP)
    try:
        while True:
            text = read('\nYou / 你：').strip()
            if not text:
                continue
            if text in {'/quit', '/exit'}:
                break
            if text == '/help':
                show(HELP)
                continue
            if text == '/tasks':
                entries = list_tasks(tasks_root)
                show('\n'.join(f'{name}：{STATUS.get(status, status)}' for name, status in entries)
                     or 'No tasks yet / 还没有编号任务。')
                continue
            try:
                parameter_command = text == '/params' or text.startswith('/params ')
                if text.startswith('/resume '):
                    active = task_path(text.split(maxsplit=1)[1].strip(), tasks_root)
                    show(f'Resuming / 继续 {active.parent.name}。')
                    result = resume(str(active))
                elif text.startswith('/') and not parameter_command:
                    show(HELP)
                    continue
                else:
                    request = text.removeprefix('/params').strip() if parameter_command else text
                    active = create_task(request, tasks_root, parameter_form=True,
                                         runtime={'require_parameter_review': True} if parameter_command else None)
                    show(f'Created / 已创建 {active.parent.name}：{active}')
                    if request:
                        show('Planner 正在提取参数，请稍候。')
                    result = run(str(active))
                result = _continue_task(active, result, read, show, resume, sleep)
                index = save_outputs(active, result)
                _show_result(result, show)
                if index:
                    show(f'Outputs / 输出索引：{index}')
                if result.get('status') == 'completed' and (result.get('delivery') or {}).get('table'):
                    if not _plot_dialog(active, read, show):
                        break
                active = None
            except (OSError, ValueError) as error:
                show(f'Task input / 任务入口：{error}')
                if active:
                    show(f'Task file / 任务文件：{active}')
                active = None
    except (EOFError, KeyboardInterrupt):
        show('')
        if active:
            show(f'Task saved / 任务已保留。Resume / 继续：/resume {active.parent.name}')
    show('Exited / 已退出任务窗口。')
    return 0


def _plot_dialog(path, read, show):
    """Handle follow-up questions about delivered plots in the current terminal session."""
    history = []
    while True:
        question = read('数值表已生成。直接提问，/back 返回任务窗口，/quit 退出 > ').strip()
        if question.lower() in ('/quit', '/exit', 'quit', 'exit'):
            return False
        if question == '/back':
            return True
        if question == '/ask' or question.startswith('/ask '):
            question = question[4:].strip()
        if not question or question.startswith('/'):
            show('请输入关于当前样本的问题，或输入 /back、/quit。')
            continue
        try:
            from nsbi_agent.optional.plot_questions import answer_question
            answer = answer_question(path, question, history)
        except (ModelError, OSError, ValueError) as error:
            show(f'本次问答未完成。数值表已保存。{error}')
            continue
        show(answer)
        history = [*history[-6:], {'role': 'user', 'content': question}, {'role': 'assistant', 'content': answer}]


def _continue_task(path, result, read, show, resume, sleep):
    """Poll active jobs and collect persisted review decisions until the task can return to chat."""
    waiting_notice = False
    last_review = None
    while result.get('exit_code') in (3, 5):
        if result['exit_code'] == 3:
            if not waiting_notice:
                show('Job running; will resume automatically / 后台作业运行中，完成后自动继续。Ctrl+C: leave and resume later / 退出后可恢复。')
                waiting_notice = True
            sleep(2)
        elif review := result.get('card_review'):
            show(review['preview'])
            show('完整清单和原卡：' + review['path'])
            while True:
                action = read('/run 启动，/params 参数表修改，/revise <物理设定> 退回规划，/recard <卡片问题> 退回制卡，/back 稍后再审 > ').strip()
                if action in ('/quit', '/exit'):
                    raise EOFError
                if action == '/back':
                    return result
                if action in ('/run', '/params') or (action.partition(' ')[0] in ('/revise', '/recard')
                                                      and action.partition(' ')[2].strip()):
                    break
                show('请输入上述命令，退回时请写出要修改的内容。')
            # Bind the decision to the review topic before resuming the task.
            save_answer(path, review['topic'], action)
            last_review = None
        elif (review := result.get('parameter_review')) is not None:
            if not edit_review(path, review, read, show,
                               display=last_review is None or last_review['text'] != review['text']):
                show(f'已保存配置草稿。用 /resume {path.parent.name} 继续。')
                return result
            last_review = review
        else:
            last_review = None
            questions = result.get('user_questions') or []
            if not questions:
                show('Review the saved question, then /resume / 请查看任务记录后用 /resume 继续。')
                return result
            for question in questions:
                show('\nAgent：' + str(question.get('question') or question.get('reason') or question['topic']))
                choices = question.get('choices') or []
                for index, choice in enumerate(choices, 1):
                    show(f'  {index}. {choice}')
                while True:
                    answer = read('Your answer / 你的回答：').strip()
                    if answer in {'/quit', '/exit'}:
                        raise EOFError
                    if answer:
                        break
                    show('Enter an answer or /quit / 请填写回答，或输入 /quit 稍后继续。')
                if answer.isdecimal() and 1 <= int(answer) <= len(choices):
                    answer = choices[int(answer) - 1]
                save_answer(path, question['topic'], answer)
            show('Answer saved; resuming / 回答已保存，继续当前任务。')
            waiting_notice = False
        result = resume(str(path))
    return result


def _show_result(result, show):
    status = result.get('status', 'unknown')
    show(f'\n{result.get("task_id") or "任务"}：{STATUS.get(status, status)}')
    if result.get('message'):
        show(str(result['message']))
    delivery = result.get('delivery') or {}
    for key, label in [('summary', 'Summary / 结果说明'), ('plot', 'Plot / 图'), ('table', 'Table / 数值表'),
                       ('events', 'LHE / 硬过程事件'), ('hepmc', 'HepMC2 / 粒子级事件')]:
        if delivery.get(key):
            show(f'{label}：{delivery[key]}')
    if result.get('workspace'):
        show('Workspace / 工作区：' + result['workspace'])

"""Render the human launch checklist from the native files in the process directory."""
import hashlib
import json
from pathlib import Path
import re

from nsbi_agent.physics.readers import read_run_card, significant_lines
from nsbi_agent.checkers.gate3_card_rules import CUT_FIELDS
from nsbi_agent.workflow.state import json_fingerprint


def checklist(store, state, hook):
    """Write the review checklist and bind approval to the request and launch files."""
    job = state['proposed_job']
    cwd = Path(job['cwd'])
    names = {'process_card': 'proc_card_mg5.dat', 'run_card': 'run_card.dat', 'param_card': 'param_card.dat'}
    files = {key: cwd / 'Cards' / name for key, name in names.items()}
    for key, path in files.items():
        if path.resolve() != Path(state['cards'][key]).resolve():
            raise ValueError('The submitted card is not the native launch card: ' + key)
    files['launch_script'] = Path(job['script'])
    for candidate in ('madspin_card.dat', 'reweight_card.dat', 'shower_card.dat', 'pythia8_card.dat',
                      'pythia_card.dat', 'delphes_card.dat', 'delphes_trigger.dat', 'pgs_card.dat', 'plot_card.dat',
                      'madanalysis5_parton_card.dat', 'madanalysis5_hadron_card.dat'):
        path = cwd / 'Cards' / candidate
        if path.exists():
            files[candidate] = path
    if hook.is_file():
        files['dummy_fct.f'] = hook
    source, binding = {}, {}
    for key, path in files.items():
        raw = path.read_bytes()
        source[key] = raw.decode('utf-8', errors='replace')
        binding[key] = [str(path), hashlib.sha256(raw).hexdigest()]
    version = state.get('card_version', 0)
    # A changed request, clarification, or launch file requires fresh approval.
    token = json_fingerprint([version, binding, state.get('request'), state.get('user_request'),
                              state.get('clarifications')])
    target = store.workspace / 'checks' / f'card_review_v{version:02d}_{token[:12]}.md'
    lines = significant_lines(re.sub(r'\\\r?\n', '', source['process_card']))
    processes = [line for line in lines if line.startswith(('generate ', 'add process '))]
    incoming = [line.split('>', 1)[0].removeprefix('generate ').removeprefix('add process ').strip()
                for line in processes]
    aliases = [line for line in lines if line.startswith('define ') and len(line.split()) >= 4
               and any(line.split()[1] in channel.split() for channel in incoming)]
    request = state.get('request') or {}
    sim = request.get('simulation') or {}
    settings = ['# 运行前核对', '原始要求：' + (state.get('user_request') or '见参数表')]
    settings += ['用户补充：' + item['answer'] for item in state.get('clarifications') or []]
    settings += ['规划的过程：' + json.dumps(sim.get('process'), ensure_ascii=False),
                 '实际硬散射初态：' + (' / '.join(incoming) or '请查阅原始过程卡'),
                 *aliases]
    if aliases:
        settings.append('这些入射别名代表所列 parton。满足矩阵元要求的味道组合都可参与。')
    settings += [*processes, *[line for line in lines if line.startswith('import model ')]]
    try:
        run = read_run_card(source['run_card'])
    except ValueError as error:
        settings.append('运行卡部分字段无法解析，请查阅下方完整卡：' + str(error))
    else:
        def group(label, fields):
            """Append a summary of the native run-card values in this field group."""
            parts = [f'{key}={run[key]}' for key in dict.fromkeys(fields) if key in run]
            settings.append(label + '：' + (', '.join(parts) or '卡中未显式指定'))
        group('束流类型和单束能量 (GeV)，lpp=1 表示质子', ['lpp1','lpp2','ebeam1','ebeam2'])
        group('PDF 和尺度 (GeV)', ['pdlabel','lhaid','fixed_ren_scale','fixed_fac_scale','fixed_fac_scale1',
                                  'fixed_fac_scale2','scale','dsqrt_q2fact1','dsqrt_q2fact2','dynamical_scale_choice'])
        group('事例数、种子和参考系', ['nevents','iseed','me_frame','bwcutoff'])
        group('生成切选（运行卡显式值）',
              ['maxjetflavor','cut_decays','ptb','ptheavy', *(k for pair in CUT_FIELDS.values() for k in pair)])
    cuts = (sim.get('generation') or {}).get('cuts') or []
    settings.append('规划的生成切选：' + json.dumps(cuts, ensure_ascii=False))
    requested = {**(sim.get('sm_inputs') or {}), **((sim.get('eft') or {}).get('coefficients') or {})}
    values = []
    block = ''
    for line in source['param_card'].splitlines():
        data, _, comment = line.partition('#')
        fields = data.split()
        if not fields:
            continue
        if fields[0].upper() == 'BLOCK':
            block = fields[1].upper()
        elif fields[0].upper() == 'DECAY':
            block = ''
        elif comment.strip() and len(fields) >= 2:
            name = comment.strip().split()[0]
            try:
                value = float(fields[-1].lower().replace('d','e'))
            except ValueError:
                continue
            if (name in requested or (block in ('MASS', 'YUKAWA') and fields[0] in ('5','6','23','24','25'))
                    or block == 'SMEFTCUTOFF' or (block.startswith('SMEFT') and value != 0)):
                values.append(f'{name}={fields[-1]}')
    settings.append('模型参数摘录（完整参数卡见清单）：' + (', '.join(values) or '见完整卡'))
    if hook.is_file():
        settings.append('本次生成使用的切选钩子文件：' + str(hook))
    preview = '\n'.join(settings)
    sections = ['\n\n'.join(settings), '## 完整的已规划参数\n\n```json\n' + json.dumps(request, indent=2, ensure_ascii=False) + '\n```']
    sections.extend(f'## {name}\n{files[name]}\nSHA-256 {digest}\n```text\n{source[name]}\n```'
                    for name, (_, digest) in binding.items())
    target.parent.mkdir(exist_ok=True)
    target.write_text('\n\n'.join(sections) + '\n', encoding='utf-8')
    return {'token': token, 'topic': 'card_review_' + token, 'preview': preview, 'path': str(target)}

"""Tool 4: stream LHE events and summarize event counts and stored weights."""
import gzip
import hashlib
import math
import xml.etree.ElementTree as ET
import zlib
from collections import deque
from contextlib import nullcontext

from nsbi_agent.checkers.contracts import Report, SampleRequest
from nsbi_agent.physics.readers import UnsupportedSyntax, regular_path


def file_record(name, role):
    """Validate an evidence path and return its SHA-256 record with the supplied artifact role."""
    path = regular_path(name)
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return path, {'role': role, 'path': str(path), 'sha256': digest}


def numeric(text):
    """Read a finite LHE number, accepting Fortran exponent markers."""
    value = float(text.replace('D', 'e').replace('d', 'e'))
    if not math.isfinite(value):
        raise ValueError('Finite event/weight values required: ' + text)
    return value


class HashingReader:
    """Hash exactly the raw bytes supplied to the parser/decompressor."""
    def __init__(self, raw):
        self.raw, self.digest = raw, hashlib.sha256()

    def read(self, size=-1):
        data = self.raw.read(size)
        self.digest.update(data)
        return data


class Weights:
    """Accumulate signed weights, squared weights, and extrema without retaining individual events."""
    def __init__(self):
        self.count = self.negative = self.zero = 0
        self.total = self.correction = self.sumw2 = 0.0
        self.minimum = self.maximum = None

    def add(self, value):
        """Accumulate one event weight with a compensated signed sum."""
        # Recover low-order bits lost when accumulating weights with large cancellations.
        total = self.total + value
        self.correction += ((self.total - total) + value if abs(self.total) >= abs(value)
                            else (value - total) + self.total)
        self.total = total
        self.sumw2 += value * value
        self.count += 1
        self.negative += value < 0
        self.zero += value == 0
        self.minimum = value if self.minimum is None else min(self.minimum, value)
        self.maximum = value if self.maximum is None else max(self.maximum, value)

    def result(self):
        """Return the weight summary, rejecting nonfinite totals."""
        sumw = self.total + self.correction
        if not all(math.isfinite(v) for v in (sumw, self.sumw2)):
            raise ValueError('Weight totals exceed floating-point range')
        return {'count': self.count, 'sumw': sumw, 'sumw2': self.sumw2,
                'negative': self.negative, 'zero': self.zero, 'min': self.minimum, 'max': self.maximum}


def tag(element):
    return element.tag.rsplit('}', 1)[-1]


def lines(text):
    return [line.split('#', 1)[0].split() for line in (text or '').splitlines()
            if line.split('#', 1)[0].strip()]


def scan_lhe(stream, *, eft_cutoff_GeV=None):
    """Stream LHE initialization and event records, checking structure, weights, sqrt(s_hat), and sqrt(-t)."""
    # Stream with ElementTree.iterparse and clear each <event> element immediately after
    # parsing so large samples stay bounded in memory while preserving exact weight sums.
    count, groups, init, declared, nominal, weights = 0, 0, None, [], Weights(), {}
    shat_min = shat_max = None
    shat_count = above_cutoff = 0
    total_abs_weight = above_cutoff_abs_weight = 0.0
    t_max = None
    t_count = above_cutoff_t = 0
    total_t_abs_weight = above_cutoff_t_abs_weight = 0.0
    has_heavy_or_ew_final = False
    stack = []
    for action, element in ET.iterparse(stream, events=('start', 'end')):
        if action == 'start':
            if not stack and tag(element) != 'LesHouchesEvents':
                raise ValueError('Expected LesHouchesEvents root')
            stack.append(element)
            continue
        name = tag(element)
        parents = [tag(node) for node in stack[:-1]]
        direct = len(parents) == 1
        metadata = 'header' in parents
        if name == 'initrwgt' and (direct or parents == ['LesHouchesEvents', 'header']):
            declared = [e.attrib['id'] for e in element.iter() if tag(e) == 'weight']
            if len(declared) != len(set(declared)):
                raise ValueError('Weight IDs in initrwgt must be unique')
        elif name == 'init' and direct:
            if init is not None: raise ValueError('Exactly one init block required')
            rows = lines(element.text)
            if not rows or len(rows[0]) != 10:
                raise ValueError('Expected ten fields in the LHE init record')
            head = rows[0]; nprocess = int(head[9])
            if nprocess < 0 or len(rows) != nprocess + 1:
                raise ValueError('Process count differs from the init rows')
            init = {'beam_ids': [int(head[0]), int(head[1])],
                    'beam_energies_GeV': [numeric(head[2]), numeric(head[3])],
                    'pdf_group_ids': [int(head[4]), int(head[5])],
                    'pdf_set_ids': [int(head[6]), int(head[7])],
                    'idwtup': int(head[8]), 'processes': []}
            for row in rows[1:]:
                if len(row) != 4: raise ValueError('Expected four process fields')
                init['processes'].append({'process_id': int(row[3]), 'reported_cross_section_pb': numeric(row[0]),
                                          'reported_error_pb': numeric(row[1]), 'max_weight': numeric(row[2])})
        elif name == 'event' and not metadata:
            if not direct and parents != ['LesHouchesEvents', 'eventgroup']:
                raise UnsupportedSyntax('Review event layout: ' + '/'.join(parents))
            if init is None: raise ValueError('Init must precede event records')
            rows = lines(element.text)
            if not rows or len(rows[0]) < 6: raise ValueError(f'Event {count+1}: six header fields required')
            nup = int(rows[0][0]); int(rows[0][1])
            header = [numeric(v) for v in rows[0][2:6]]
            if nup <= 0 or len(rows) != nup + 1:
                raise ValueError(f'Event {count+1}: particle count differs from NUP')
            incoming = []
            primary_out_partons = []
            for row in rows[1:]:
                if len(row) != 13: raise ValueError(f'Event {count+1}: 13 particle fields required')
                pid = int(row[0])
                status = int(row[1])
                m1, m2 = int(row[2]), int(row[3])
                for value in row[:6]: int(value)
                nums = [numeric(value) for value in row[6:]]
                if status == -1:
                    incoming.append(nums[:4])  # px, py, pz, E
                elif status in (1, 2) and (m1 in (1, 2) or m2 in (1, 2)):
                    if abs(pid) <= 5 or pid == 21:
                        if status == 1:
                            primary_out_partons.append(nums[:4])
                    else:
                        has_heavy_or_ew_final = True
            event_weights = {}
            for node in element.iter():
                if tag(node) == 'wgt':
                    key = node.attrib['id']
                    if key in event_weights: raise ValueError(f'Event {count+1}: duplicate weight {key}')
                    event_weights[key] = numeric((node.text or '').strip())
                elif tag(node) == 'weights':
                    values = (node.text or '').split()
                    if len(values) != len(declared) or not declared:
                        raise ValueError('Compact weights must match the initrwgt ID table')
                    for key, value in zip(declared, values):
                        if key in event_weights: raise ValueError('Duplicate compact/explicit weight: ' + key)
                        event_weights[key] = numeric(value)
            nominal.add(header[0])
            if len(incoming) == 2:
                px = incoming[0][0] + incoming[1][0]
                py = incoming[0][1] + incoming[1][1]
                pz = incoming[0][2] + incoming[1][2]
                energy = incoming[0][3] + incoming[1][3]
                s_hat = max(0.0, energy * energy - (px * px + py * py + pz * pz))
                sqrt_shat = math.sqrt(s_hat)
                shat_count += 1
                shat_min = sqrt_shat if shat_min is None else min(shat_min, sqrt_shat)
                shat_max = sqrt_shat if shat_max is None else max(shat_max, sqrt_shat)
                if eft_cutoff_GeV is not None:
                    abs_w = abs(header[0])
                    total_abs_weight += abs_w
                    if sqrt_shat > eft_cutoff_GeV:
                        above_cutoff += 1
                        above_cutoff_abs_weight += abs_w
                if primary_out_partons:
                    event_q_max = 0.0
                    for pout in primary_out_partons:
                        # Spacelike momentum transfer from the matched incoming beam leg.
                        q_legs = []
                        for pin in incoming:
                            de = pin[3] - pout[3]
                            dpx = pin[0] - pout[0]
                            dpy = pin[1] - pout[1]
                            dpz = pin[2] - pout[2]
                            t_val = de * de - (dpx * dpx + dpy * dpy + dpz * dpz)
                            q_legs.append(math.sqrt(max(0.0, -t_val)))
                        event_q_max = max(event_q_max, min(q_legs))
                    t_count += 1
                    t_max = event_q_max if t_max is None else max(t_max, event_q_max)
                    if eft_cutoff_GeV is not None:
                        abs_w = abs(header[0])
                        total_t_abs_weight += abs_w
                        if event_q_max > eft_cutoff_GeV:
                            above_cutoff_t += 1
                            above_cutoff_t_abs_weight += abs_w
            for key, value in event_weights.items(): weights.setdefault(key, Weights()).add(value)
            count += 1
            stack[-2].remove(element)
            element.clear()
        elif name == 'eventgroup' and direct:
            if init is None: raise ValueError('Init must precede event groups')
            groups += 1
            stack[-2].remove(element)
            element.clear()
        stack.pop()
    if init is None: raise ValueError('LHE init block required')
    result = {'events': count, 'event_groups': groups, 'nominal': nominal.result(),
              'weights': {k: v.result() for k, v in weights.items()},
              'declared_weight_ids': declared, 'init': init}
    if shat_count:
        result['partonic_shat_GeV'] = {'count': shat_count, 'min': shat_min, 'max': shat_max}
        if eft_cutoff_GeV is not None:
            is_t_channel = bool(t_count and has_heavy_or_ew_final)
            eft_report = {
                'cutoff_GeV': float(eft_cutoff_GeV),
                'above_cutoff_events': above_cutoff,
                'above_cutoff_fraction': above_cutoff / shat_count,
                'above_cutoff_abs_weight_fraction': (
                    above_cutoff_abs_weight / total_abs_weight if total_abs_weight > 0 else 0.0
                ),
                'max_sqrt_shat_GeV': shat_max,
                'effective_scale': 'sqrt_neg_t' if is_t_channel else 'sqrt_shat',
            }
            if t_count:
                eft_report.update({
                    'max_sqrt_neg_t_GeV': t_max,
                    'above_cutoff_t_events': above_cutoff_t,
                    'above_cutoff_t_fraction': above_cutoff_t / t_count,
                    'above_cutoff_t_abs_weight_fraction': (
                        above_cutoff_t_abs_weight / total_t_abs_weight if total_t_abs_weight > 0 else 0.0
                    ),
                })
            eft_report['note'] = (
                'Partonic sqrt(s_hat) and t-channel momentum transfer sqrt(-t) vs Lambda monitor; '
                't-channel VBF/VBS topologies are gated on sqrt(-t) while s-channel/heavy topologies '
                'are gated on sqrt(s_hat).'
            )
            result['eft_validity'] = eft_report
    return result


def check_sample(request: SampleRequest):
    """Validate the LHE sample and report its event statistics with artifact fingerprints."""
    report, evidence = Report('check_sample'), []
    data = {'tool_number': 4, 'scope': 'LHE structure, event count, stored weights and supplied exit code.'}
    if request.run_exit_code is not None:
        data['run_exit_code'] = request.run_exit_code
        report.check('run.exit_code', request.run_exit_code == 0, 0, request.run_exit_code)
    try:
        path = regular_path(request.event_file)
        record = {'role': 'events', 'path': str(path)}; evidence.append(record)
        with path.open('rb') as raw:
            reader = HashingReader(raw)
            try:
                source = gzip.GzipFile(fileobj=reader, mode='rb') if path.suffix.lower() == '.gz' else nullcontext(reader)
                with source as stream:
                    stats = scan_lhe(stream, eft_cutoff_GeV=request.eft_cutoff_GeV)
            finally:
                while reader.read(1024 * 1024): pass
                record['sha256'] = reader.digest.hexdigest()
        data.update(stats)
        report.check('sample.events', stats['events'] > 0, 'at least one event', stats['events'])
        if request.expected_events is not None:
            report.check('sample.event_count', stats['events'] == request.expected_events, request.expected_events, stats['events'])
        for key in set(request.required_weight_ids) | set(stats['weights']) | set(stats['declared_weight_ids']):
            actual = stats['weights'].get(key, {}).get('count', 0)
            report.check('sample.weight.' + key, actual == stats['events'], stats['events'], actual)
        ev_info = stats.get('eft_validity')
        max_frac = request.eft_validity_max_abs_weight_fraction
        if ev_info and max_frac is not None:
            scale = ev_info.get('effective_scale', 'sqrt_shat')
            frac = (ev_info['above_cutoff_t_abs_weight_fraction']
                    if scale == 'sqrt_neg_t' and 'above_cutoff_t_abs_weight_fraction' in ev_info
                    else ev_info['above_cutoff_abs_weight_fraction'])
            ev_info['alert_threshold_abs_weight_fraction'] = max_frac
            ev_info['alert_triggered'] = frac > max_frac
            if frac > max_frac:
                report.unknown(
                    'sample.eft_validity',
                    {'scale': scale, 'above_cutoff_abs_weight_fraction': round(frac, 6),
                     'threshold': max_frac, 'cutoff_GeV': ev_info['cutoff_GeV']},
                    f'EFT validity warning: {100.0 * frac:.2f}% of |weight| exceeds Lambda={ev_info["cutoff_GeV"]:g} GeV '
                    f'in {scale} (threshold {100.0 * max_frac:.2f}%). Consider lowering Wilson coefficients, '
                    f'raising Lambda, or applying an explicit high-scale validity cut before NSBI training.',
                )
    except UnsupportedSyntax as error:
        report.unknown('sample.layout', error, 'Review this event layout')
    except (OSError, ValueError, KeyError, IndexError, TypeError, EOFError, OverflowError, ET.ParseError, zlib.error) as error:
        report.check('sample.read', False, 'complete LHE records', error, 'SAMPLE_READ_FAILED')
    if request.log_file:
        try:
            log, record = file_record(request.log_file, 'log'); evidence.append(record)
            with log.open(encoding='utf-8', errors='replace') as stream:
                data['log_tail'] = [line.rstrip()[:1000] for line in deque(stream, maxlen=12)]
        except (OSError, ValueError) as error:
            report.check('log.read', False, 'readable log', error, 'LOG_READ_FAILED')
    return report.result(data, evidence)

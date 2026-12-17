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


def scan_lhe(stream, *, eft_cutoff_GeV=None, standalone_decay: bool = False):
    """Stream LHE initialization and event records, checking structure, weights, and partonic sqrt(s_hat)."""
    # Stream with ElementTree.iterparse and clear each <event> element immediately after
    # parsing so large samples stay bounded in memory while preserving exact weight sums.
    count, groups, init, declared, nominal, weights = 0, 0, None, [], Weights(), {}
    shat_min = shat_max = scalup_max = None
    shat_count = above_cutoff = 0
    total_abs_weight = above_cutoff_abs_weight = 0.0
    rwgt_total_abs: dict[str, float] = {}
    rwgt_above_abs: dict[str, float] = {}
    rwgt_above_events: dict[str, int] = {}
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
            val_key = 'reported_partial_width_GeV' if standalone_decay else 'reported_cross_section_pb'
            err_key = 'reported_error_GeV' if standalone_decay else 'reported_error_pb'
            for row in rows[1:]:
                if len(row) != 4: raise ValueError('Expected four process fields')
                init['processes'].append({'process_id': int(row[3]), val_key: numeric(row[0]),
                                          err_key: numeric(row[1]), 'max_weight': numeric(row[2])})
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
            for row in rows[1:]:
                if len(row) != 13: raise ValueError(f'Event {count+1}: 13 particle fields required')
                status = int(row[1])
                for value in row[:6]: int(value)
                nums = [numeric(value) for value in row[6:]]
                if status == -1:
                    incoming.append(nums[:4])  # px, py, pz, E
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
            scalup = header[1]
            if scalup >= 0:
                scalup_max = scalup if scalup_max is None else max(scalup_max, scalup)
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
                abs_w = abs(header[0])
                if eft_cutoff_GeV is not None:
                    total_abs_weight += abs_w
                    above = sqrt_shat > eft_cutoff_GeV
                    if above:
                        above_cutoff += 1
                        above_cutoff_abs_weight += abs_w
                    for key, value in event_weights.items():
                        rwgt_total_abs[key] = rwgt_total_abs.get(key, 0.0) + abs(value)
                        if above:
                            rwgt_above_abs[key] = rwgt_above_abs.get(key, 0.0) + abs(value)
                            rwgt_above_events[key] = rwgt_above_events.get(key, 0) + 1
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
            eft_report = {
                'cutoff_GeV': float(eft_cutoff_GeV),
                'effective_scale': 'sqrt_shat',
                'above_cutoff_events': above_cutoff,
                'above_cutoff_fraction': above_cutoff / shat_count,
                'above_cutoff_abs_weight_fraction': (
                    above_cutoff_abs_weight / total_abs_weight if total_abs_weight > 0 else 0.0
                ),
                'max_sqrt_shat_GeV': shat_max,
            }
            if rwgt_total_abs:
                eft_report['reweight_points'] = {
                    key: {
                        'above_cutoff_events': rwgt_above_events.get(key, 0),
                        'above_cutoff_abs_weight_fraction': (
                            rwgt_above_abs.get(key, 0.0) / total_w if total_w > 0 else 0.0
                        ),
                    }
                    for key, total_w in rwgt_total_abs.items()
                }
            if scalup_max is not None:
                eft_report['max_scalup_GeV'] = scalup_max
            eft_report['note'] = (
                'Model-agnostic partonic center-of-mass diagnostic (sqrt(s_hat) vs Lambda). '
                'For t-channel or spectator-jet topologies (e.g. VBF/VBS), sqrt(s_hat) can exceed '
                'the momentum transfer at the EFT vertex; review the tail before applying a clipping cut.'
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
                    stats = scan_lhe(stream, eft_cutoff_GeV=request.eft_cutoff_GeV,
                                     standalone_decay=request.standalone_decay)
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
            scale = 'sqrt_shat'
            frac = ev_info['above_cutoff_abs_weight_fraction']
            rwgt_points = ev_info.get('reweight_points') or {}
            # Only monitor nominal + explicitly bound EFT reweight IDs (never scale/PDF variation weights).
            # An explicit empty list means "nominal only"; None falls back to required_weight_ids for legacy callers.
            monitored_ids = set(request.required_weight_ids) if request.eft_weight_ids is None else set(request.eft_weight_ids)
            monitored_rwgt = {k: v for k, v in rwgt_points.items() if k in monitored_ids}
            exceeding_rwgt = {
                key: round(info['above_cutoff_abs_weight_fraction'], 6)
                for key, info in monitored_rwgt.items()
                if info['above_cutoff_abs_weight_fraction'] > max_frac
            }
            max_observed = max([frac, *(info['above_cutoff_abs_weight_fraction'] for info in monitored_rwgt.values())])
            ev_info['monitored_reweight_ids'] = sorted(monitored_rwgt)
            ev_info['alert_threshold_abs_weight_fraction'] = max_frac
            ev_info['max_abs_weight_fraction'] = max_observed
            ev_info['alert_triggered'] = bool(frac > max_frac or exceeding_rwgt)
            if ev_info['alert_triggered']:
                detail = {
                    'scale': scale,
                    'above_cutoff_abs_weight_fraction': round(frac, 6),
                    'max_abs_weight_fraction': round(max_observed, 6),
                    'threshold': max_frac,
                    'cutoff_GeV': ev_info['cutoff_GeV'],
                }
                if exceeding_rwgt:
                    detail['exceeding_reweight_points'] = exceeding_rwgt
                rwgt_note = (
                    f'; reweight points exceeding threshold: '
                    + ', '.join(f'{k}={100.0 * v:.2f}%' for k, v in sorted(exceeding_rwgt.items()))
                    if exceeding_rwgt else ''
                )
                report.unknown(
                    'sample.eft_validity',
                    detail,
                    f'EFT validity diagnostic: nominal {100.0 * frac:.2f}%{rwgt_note} of |weight| exceeds '
                    f'Lambda={ev_info["cutoff_GeV"]:g} GeV in partonic {scale} (threshold {100.0 * max_frac:.2f}%). '
                    f'Verify whether the EFT vertex momentum transfer exceeds Lambda (note: spectator jets in '
                    f't-channel/VBF processes can inflate sqrt(s_hat)) or consider raising Lambda / applying a '
                    f'high-scale validity cut.',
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

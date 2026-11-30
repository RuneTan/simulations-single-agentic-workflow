"""MadGraph process polarization notation and matrix-element frame selectors."""
import re


_HELICITY = r'(?:[TLRA]|[+-]?[0-3]|[+-])'
_TAGGED_PARTICLE = re.compile(r'([^{}\s,()<>]+)\{\s*(' + _HELICITY + r'(?:\s*,?\s*' + _HELICITY + r')*)\s*\}',
                              re.IGNORECASE | re.ASCII)
_PROCESS_TOKENS = re.compile(r'(?:[^\s,(){}]+|\{[^{}]*\})+|[{}]')
_PRODUCTION_CLAUSE = re.compile(r'\s*((?:[^,(){}]|\{[^{}]*\})+)(?=[,(]|$)')
# MadGraph encodes the frame as sum(2**leg) in a signed Fortran integer.
MAX_ME_FRAME_LEG = 30
_ORDER_SELECTOR = re.compile(r'\b[A-Za-z][A-Za-z0-9_]*(?:\^2)?\s*(?:<=|==|=|>)\s*-?\d+\b')


def split_polarization(token):
    """Return the normalized particle name and its optional native helicity selector."""
    if '{' not in token and '}' not in token:
        return token.lower(), None
    match = _TAGGED_PARTICLE.fullmatch(token)
    if match is None:
        raise ValueError(f'invalid MadGraph polarization in {token!r}; examples: z{{0}}, w+{{T}}')
    return match[1].lower(), re.sub(r'\s+', '', match[2]).upper()


def normalize_particle(token):
    """Normalize particle names and helicity tags while retaining native brace notation."""
    name, tag = split_polarization(token)
    return f'{name}{{{tag}}}' if tag is not None else name


def tagged_particles(process):
    """Read tagged tokens without splitting commas inside a helicity selector."""
    if isinstance(process, str):
        tokens = _PROCESS_TOKENS.findall(process)
    else:
        tokens = process['initial_state'] + process['final_state']
    return [token for token in tokens if '{' in token or '}' in token]


def production_head(process):
    """Read the external production legs when the first clause uses simple LO syntax."""
    if isinstance(process, dict):
        incoming, outgoing = process.get('initial_state'), process.get('final_state')
        if not (isinstance(incoming, list) and isinstance(outgoing, list)
                and incoming and outgoing and all(isinstance(p, str) for p in incoming + outgoing)):
            return None
    elif isinstance(process, str):
        match = _PRODUCTION_CLAUSE.match(process)
        if match is None:
            return None
        clause = _ORDER_SELECTOR.sub('', match[1])
        if clause.count('>') != 1 or any(c in clause for c in '/[]=$@'):
            return None
        incoming, outgoing = (part.split() for part in clause.split('>'))
        if not incoming or not outgoing:
            return None
    else:
        return None
    try:
        return {'initial_state': [normalize_particle(p) for p in incoming],
                'final_state': [normalize_particle(p) for p in outgoing]}
    except ValueError:
        return None


def valid_me_frame(frame):
    """The native frame sums distinct positive, one-based external leg indices."""
    return (isinstance(frame, list) and bool(frame) and all(type(n) is int and 1 <= n <= MAX_ME_FRAME_LEG for n in frame)
            and len(set(frame)) == len(frame))

"""Conservative parsing of a single MadGraph process with direct decay clauses."""
import re
from collections import defaultdict, deque
from typing import NamedTuple

from nsbi_agent.physics.polarization import normalize_particle


ORDER_SELECTOR = re.compile(r'\b([A-Za-z][A-Za-z0-9_]*(?:\^2)?)\s*(<=|==|=)\s*(\d+)\b')
DECAY_ORDER_ERROR = 'MG5 2.9.27 cannot apply squared orders or nonzero exact orders in a decay chain'
_LEG = r'[A-Za-z0-9_+~\-]+(?:\{[^{}]*\})?'
_LEGS = re.compile(rf'\s*{_LEG}(?:\s+{_LEG})*\s*')
_CLAUSE = r'(?:[^,(){}]|\{[^{}]*\})+'
_WRAPPED_CLAUSE = re.compile(
    rf'\s*(?:\((?P<inside>{_CLAUSE})\)(?P<orders>(?:\s*{ORDER_SELECTOR.pattern})*)'
    rf'|(?P<bare>{_CLAUSE}))\s*(?=,|$)')
_INNER_DECAY = re.compile(rf',\s*\((?P<body>[^()]*)\)(?P<orders>(?:\s*{ORDER_SELECTOR.pattern})*)\s*(?=[,)]|$)')


def process_aliases(process):
    """Extract normalized multiparticle definitions from structured input or MadGraph commands."""
    if isinstance(process, dict):
        return {k.strip().lower(): [m.lower() for m in v]
                for k, v in (process.get('multiparticles') or {}).items()
                if isinstance(k, str) and isinstance(v, list) and all(isinstance(m, str) for m in v)}
    lines = (process if isinstance(process, list)
             else process.splitlines() if isinstance(process, str) else [])
    aliases = {}
    for item in lines:
        if not isinstance(item, str):
            continue
        stripped = item.strip()
        if stripped.lower().startswith('define '):
            name, sep, rhs = stripped[7:].partition('=')
            name, members = name.strip().lower(), rhs.strip().lower().split()
            if not sep or not name or not members or name in members:
                raise ValueError(f'Invalid multiparticle definition: {stripped}')
            aliases[name] = members
    return aliases


def process_channels(process):
    """Extract channels in input order, skipping empty lines and alias definitions."""
    if isinstance(process, list):
        raw = [item.strip() if isinstance(item, str) else item for item in process]
    elif isinstance(process, str):
        raw = [line.strip() for line in process.splitlines() if line.strip()]
    else:
        return [process]
    channels = []
    for item in raw:
        if isinstance(item, str):
            if not item or item.lower().startswith('define '):
                continue
        channels.append(item)
    return channels


class ProcessClause(NamedTuple):
    """Represent one production or decay clause with ordered legs, local selectors, and child decays."""
    initial_state: tuple[str, ...]
    final_state: tuple[str, ...]
    selectors: dict[str, tuple[int, str]]
    qualifiers: str = ''
    children: tuple = ()


def clause_key(clause):
    """Build a recursive comparison key that treats outgoing leg order as immaterial."""
    return (clause.initial_state, tuple(sorted(clause.final_state)), clause.qualifiers,
            tuple(sorted(clause.selectors.items())), tuple(clause_key(c) for c in clause.children))


def channel_key(process, *, reverse_initial=False):
    """Normalize a channel for comparison, optionally reversing the incoming leg order."""
    text = (' '.join(process['initial_state']) + ' > ' + ' '.join(process['final_state'])
            if isinstance(process, dict) else process)
    parsed = parse_decay_chain(text, nested=True) if isinstance(text, str) else None
    if parsed is None:
        return None
    head, decays = parsed
    initial = head.initial_state[::-1] if reverse_initial else head.initial_state
    return (initial, tuple(sorted(head.final_state)), head.qualifiers,
            tuple(sorted(head.selectors.items())), tuple(clause_key(d) for d in decays))


def has_squared_decay_order(selectors):
    """Flag squared or nonzero exact selectors unsupported on native decay clauses."""
    return any(name.endswith('^2') or mode == 'exact' and value != 0
               for name, (value, mode) in selectors.items())


def parse_clause(text):
    """Read explicit LO legs and local bounded order selectors."""
    # Only a trailing process number can be discarded. Orders following it
    # belong to the complete chain, outside the supported local grammar.
    text = re.sub(r'\s+@\s*\d+\s*$', '', text)
    selectors = {}
    for name, operator, order in ORDER_SELECTOR.findall(text):
        if name in selectors:
            return None
        # For these MG5 selectors, '=' and '<=' cap the order and '==' fixes it.
        selectors[name] = int(order), 'exact' if operator == '==' else 'cap'
    expression = ORDER_SELECTOR.sub(' ', text)
    if expression.count('>') != 1:
        return None
    left, right = expression.split('>')
    right, *suffix = re.split(r'(?=[/$])', right, maxsplit=1)
    qualifiers = ' '.join(suffix[0].lower().split()) if suffix else ''
    if qualifiers and not re.fullmatch(r'(?:(?:\$\$?|/)\s+[a-z0-9_+~-]+(?:\s+[a-z0-9_+~-]+)*\s*)+', qualifiers):
        return None
    if not (_LEGS.fullmatch(left) and _LEGS.fullmatch(right)):
        return None
    try:
        initial, final = (tuple(map(normalize_particle, re.findall(_LEG, side))) for side in (left, right))
    except ValueError:
        return None
    return ProcessClause(initial, final, selectors, qualifiers)


def parse_decay_chain(value, *, nested=False):
    """Read local order selectors and optionally one level of parenthesized decay trees."""
    if not isinstance(value, str):
        return None
    pending = value.strip()
    clauses = []
    while pending:
        match = _WRAPPED_CLAUSE.match(pending)
        # Treat the parenthesized subtree as one decay rooted at its first clause.
        if match is None and nested and clauses:
            match = re.match(r'\s*\(([^()]*)\)\s*(?=,|$)', pending)
            subtree = parse_decay_chain(match[1]) if match else None
            if subtree is None or not subtree[1]:
                return None
            clause = subtree[0]._replace(children=subtree[1])
        elif match:
            text = match['bare'] if match['bare'] is not None else match['inside'] + ' ' + match['orders']
            clause = parse_clause(text)
        else:
            return None
        if clause is None:
            return None
        clauses.append(clause)
        pending = pending[match.end():]
        if pending:
            pending = pending[1:].strip()
            if not pending:
                return None
    if not clauses or any(len(clause.initial_state) != 1 for clause in clauses[1:]):
        return None
    return clauses[0], tuple(clauses[1:])


def all_decays(decays):
    """Return direct decay clauses followed by their immediate children in branch order."""
    return tuple(node for decay in decays for node in (decay, *decay.children))


def external_legs(process):
    """Substitute each decay at its parent's position, as in get_legs_with_decays."""
    if isinstance(process, dict):
        incoming, outgoing = process.get('initial_state'), process.get('final_state')
        if (isinstance(incoming, list) and isinstance(outgoing, list) and incoming and outgoing
                and all(isinstance(leg, str) for leg in [*incoming, *outgoing])):
            return tuple(incoming), tuple(outgoing)
        return None
    if not isinstance(process, str):
        return None
    # Reduce nested, parenthesized decay trees from the leaves inwards. Keep
    # parse_decay_chain's independent direct-clause/order checks conservative.
    chain = parse_decay_chain(process)
    while chain is None:
        group = _INNER_DECAY.search(process)
        if group is None:
            return None
        subtree = external_legs(group['body'] + group['orders'])
        if subtree is None or len(subtree[0]) != 1:
            return None
        expanded = ', ' + subtree[0][0] + ' > ' + ' '.join(subtree[1])
        process = process[:group.start()] + expanded + process[group.end():]
        chain = parse_decay_chain(process)
    production, decays = chain
    daughters = defaultdict(deque)
    for decay in decays:
        daughters[decay.initial_state[0]].append(decay.final_state)
    parents = [leg.partition('{')[0] for leg in production.final_state]
    for parent, branches in daughters.items():
        count = parents.count(parent)
        if len(branches) == 1 and count > 1:
            branches *= count  # MG applies a single decay mode to every matching leg.
        elif len(branches) != count:
            return None  # Multiple possible decay assignments.
    outgoing = tuple(child for leg, parent in zip(production.final_state, parents)
                     for child in (daughters[parent].popleft() if parent in daughters else (leg,)))
    return production.initial_state, outgoing


def sample_label(process):
    """Format simple process clauses for display, preserving extended syntax when needed."""
    if isinstance(process, dict):
        process = ' '.join(process['initial_state']) + ' > ' + ' '.join(process['final_state'])
    if not process:
        return 'Unspecified hard process'
    text = ' '.join(process.strip().removeprefix('generate ').split())
    chain = parse_decay_chain(text)
    if chain is None:
        return text  # Keep extended MadGraph syntax intact, including nested decays.
    production, decays = chain
    return ', '.join(' '.join(c.initial_state) + ' → ' + ' '.join(c.final_state)
                     for c in (production, *decays))


def is_standalone_decay(process):
    """Recognize a process with a single incoming leg for decay-specific bookkeeping."""
    channels = process_channels(process)
    if not channels:
        return False
    for channel in channels:
        if isinstance(channel, dict):
            incoming = channel.get('initial_state') or []
        elif isinstance(channel, str) and '>' in channel:
            head = channel.strip()
            for prefix in ('generate ', 'add process '):
                if head.lower().startswith(prefix):
                    head = head[len(prefix):]
                    break
            incoming = head.split('>', 1)[0].split()
        else:
            return False
        if len(incoming) != 1:
            return False
    return True

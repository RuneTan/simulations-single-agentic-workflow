"""Conservative parsing of a single MadGraph process with direct decay clauses."""
import re
from collections import defaultdict, deque
from typing import NamedTuple

from nsbi_agent.polarization import normalize_particle


ORDER_SELECTOR = re.compile(r'\b([A-Za-z][A-Za-z0-9_]*(?:\^2)?)\s*(<=|==|=)\s*(\d+)\b')
DECAY_ORDER_ERROR = 'MG5 2.9.27 cannot apply squared orders or nonzero exact orders in a decay chain'
_LEG = r'[A-Za-z0-9_+~\-]+(?:\{[^{}]*\})?'
_LEGS = re.compile(rf'\s*{_LEG}(?:\s+{_LEG})*\s*')
_CLAUSE = r'(?:[^,(){}]|\{[^{}]*\})+'
_WRAPPED_CLAUSE = re.compile(
    rf'\s*(?:\((?P<inside>{_CLAUSE})\)(?P<orders>(?:\s*{ORDER_SELECTOR.pattern})*)'
    rf'|(?P<bare>{_CLAUSE}))\s*(?=,|$)')
_INNER_DECAY = re.compile(rf',\s*\((?P<body>[^()]*)\)(?P<orders>(?:\s*{ORDER_SELECTOR.pattern})*)\s*(?=[,)]|$)')


class ProcessClause(NamedTuple):
    initial_state: tuple[str, ...]
    final_state: tuple[str, ...]
    selectors: dict[str, tuple[int, str]]


def has_squared_decay_order(selectors):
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
        selectors[name] = int(order), 'exact' if operator == '==' else 'cap'
    expression = ORDER_SELECTOR.sub(' ', text)
    if expression.count('>') != 1:
        return None
    left, right = expression.split('>')
    if not (_LEGS.fullmatch(left) and _LEGS.fullmatch(right)):
        return None
    try:
        initial, final = (tuple(map(normalize_particle, re.findall(_LEG, side))) for side in (left, right))
    except ValueError:
        return None
    return ProcessClause(initial, final, selectors)


def parse_decay_chain(value):
    """Read production and direct decays, deferring nested or unsupported syntax."""
    if not isinstance(value, str):
        return None
    pending = value.strip()
    clauses = []
    while pending:
        match = _WRAPPED_CLAUSE.match(pending)
        if match is None:
            return None
        text = match['bare'] if match['bare'] is not None else match['inside'] + ' ' + match['orders']
        clause = parse_clause(text)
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

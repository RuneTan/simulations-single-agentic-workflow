"""Bounded, nonnegative tree-level EFT order semantics for MG5 2.9.27.

Compare allowed ordered pairs of amplitude orders, not selector spelling.
This does not establish that diagrams of those orders exist in a process.
"""
from itertools import product

# NP counts EFT interactions while NPprop tracks propagator insertions separately.
REFERENCE_SELECTORS = {
    'sm': {'NP': (0, 'cap'), 'NPprop': (0, 'cap')},
    'interference': {'NP': (1, 'cap'), 'NP^2': (1, 'exact'), 'NPprop': (0, 'cap')},
    'dim6_squared': {'NP': (1, 'exact'), 'NP^2': (2, 'exact'), 'NPprop': (0, 'cap')},
    'propagator_interference': {'NP': (0, 'cap'), 'NPprop': (2, 'cap'), 'NPprop^2': (2, 'exact')},
}

COMBINED_NP_CAPS = {
    'sm_plus_linear': 1,
    'sm_plus_linear_and_dim6_squared': 2,
}


def normalize_production_order(value):
    """Normalize integer caps and explicit exact selectors, preserving an unset value."""
    if value is None:
        return None
    if type(value) is int:
        value = {'mode': 'max', 'value': value}
    if (not isinstance(value, dict) or value.keys() != {'mode', 'value'}
            or value['mode'] not in ('max', 'exact')
            or type(value['value']) is not int or value['value'] < 0):
        raise ValueError('Expected a nonnegative order or {mode: max|exact, value: nonnegative integer}')
    return value


def accepts_order(value, rule):
    """Test an order against a cap or exact match, treating an absent rule as unrestricted."""
    return rule is None or (value == rule[0] if rule[1] == 'exact' else value <= rule[0])


def allowed_pairs(selectors, order):
    """Enumerate amplitude-order pairs, or return None when the bounds are uncertain or too large."""
    amplitude, squared = selectors.get(order), selectors.get(order + '^2')
    # Missing amplitude limits can invoke implicit model defaults. Do not guess.
    if amplitude is None and (squared is None or squared[0] != 0):
        return None
    limits = [rule[0] for rule in (amplitude, squared) if rule is not None]
    limit = min(limits)
    if limit > 16:
        return None  # Bounded coverage, rather than an unbounded enumeration.

    # NP^2 constrains the sum of the orders of the amplitude and its conjugate.
    return {(a, b) for a, b in product(range(limit + 1), repeat=2)
            if accepts_order(a, amplitude) and accepts_order(b, amplitude) and accepts_order(a + b, squared)}


def check_combined_np_orders(report, selectors, prediction):
    """Check the NP pairs for a recognized combined prediction and return whether it was handled."""
    squared_cap = COMBINED_NP_CAPS.get(prediction) if isinstance(prediction, str) else None
    if squared_cap is None:
        return False
    expected = allowed_pairs({'NP': (1, 'cap'), 'NP^2': (squared_cap, 'cap')}, 'NP')
    actual = allowed_pairs(selectors, 'NP')
    amplitude, squared = selectors.get('NP'), selectors.get('NP^2')
    # An implicit or unbounded order can still explicitly exclude a required pair.
    missing = sorted(pair for pair in expected
                     if not (accepts_order(pair[0], amplitude) and accepts_order(pair[1], amplitude)
                             and accepts_order(sum(pair), squared)))
    name = 'process_card.order_pairs.NP'
    if missing:
        selected = ' '.join(f"{order}{'==' if mode == 'exact' else '<='}{value}"
                            for order, (value, mode) in selectors.items() if order in {'NP', 'NP^2'})
        report.check(name, False, f'NP<=1 NP^2<={squared_cap} or equivalent order pairs',
                     f'{selected} excludes required NP amplitude pairs {missing}', 'CONTRIBUTION_ORDER_CONFLICT')
    elif actual is None:
        report.unknown(name, 'implicit or unbounded order limits', 'explicit bounded amplitude/squared-order semantics')
    elif extra := sorted(actual - expected):
        report.check(name, False, f'NP<=1 NP^2<={squared_cap} or equivalent order pairs',
                     f'permits unrequested NP amplitude pairs {extra}', 'CONTRIBUTION_ORDER_CONFLICT')
    else:
        report.check(name, True, sorted(expected), sorted(actual))
    return True


def check_excluded_propagator_orders(report, selectors):
    """Require zero propagator order on both sides of the squared matrix element."""
    name = 'process_card.order_pairs.NPprop'
    actual = allowed_pairs(selectors, 'NPprop')
    if actual is None:
        report.unknown(name, 'implicit or unbounded order limits', 'explicitly exclude propagator corrections')
    else:
        report.check(name, actual == {(0, 0)}, [(0, 0)], sorted(actual), 'CONTRIBUTION_ORDER_CONFLICT')


def check_eft_orders(report, selectors, term):
    """Compare native order pairs with the requested EFT term and flag overlaps that need review."""
    for order in ('NP', 'NPprop'):
        actual = allowed_pairs(selectors, order)
        expected = allowed_pairs(REFERENCE_SELECTORS[term], order)
        name = 'process_card.order_pairs.' + order
        if actual is None:
            report.unknown(name, 'implicit or unbounded order limits', 'explicit bounded amplitude/squared-order semantics')
        elif actual == expected:
            report.check(name, True, sorted(expected), sorted(actual))
        elif not actual.intersection(expected):
            report.check(name, False, sorted(expected), sorted(actual), 'CONTRIBUTION_ORDER_CONFLICT')
        else:
            # Partial/broader overlap may depend on model expansion limits or
            # absent diagrams. It is not a verified match or a proven zero.
            report.unknown(name, sorted(actual), 'requested pairs ' + str(sorted(expected)))

"""Tree-level decay-chain width consistency checks for MG5 narrow-width chains."""
from __future__ import annotations

import math

from nsbi_agent.physics.decay_chain import all_decays, parse_decay_chain, process_channels
from nsbi_agent.physics.polarization import split_polarization

_DECAY_PARAM_MAP = {
    't': ('WT', 6),
    't~': ('WT', 6),
    'w+': ('WW', 24),
    'w-': ('WW', 24),
    'z': ('WZ', 23),
    'h': ('WH', 25),
}

# Relative tolerance between card width and tree-level LO / SM reference width.
# W/Z use 3% so both LO tree widths (2.048 / 2.441 GeV) and PDG/NLO widths (2.085 / 2.4952 GeV) pass,
# while gross mismatches (e.g. SMEFTsim WT=1.33 vs 1.487 GeV = 10.6%, or MG5 sm WH=6.38 vs 4.07 MeV = 57%) are flagged.
_TOLERANCES = {
    6: 0.02,
    23: 0.03,
    24: 0.03,
    25: 0.10,
}


def decayed_resonance_parameters(process_value) -> list[tuple[str, int]]:
    """Return sorted unique (width_param_name, pdg) pairs for resonances explicitly decayed in MG5."""
    found: set[tuple[str, int]] = set()
    for channel in process_channels(process_value):
        if not isinstance(channel, str):
            continue
        chain = parse_decay_chain(channel, nested=True)
        if not chain:
            continue
        _, decays = chain
        for decay in all_decays(decays):
            parent = split_polarization(decay.initial_state[0])[0].lower()
            entry = _DECAY_PARAM_MAP.get(parent)
            if entry is not None:
                found.add(entry)
    return sorted(found, key=lambda item: item[1])


def _effective_mw(params: dict[str, float]) -> float | None:
    if isinstance(params.get('MW'), (int, float)) and params['MW'] > 0:
        return float(params['MW'])
    mz, gf, aewm1 = params.get('MZ'), params.get('Gf'), params.get('aEWM1')
    aew = params.get('aEW')
    inv_alpha = aewm1 if isinstance(aewm1, (int, float)) and aewm1 > 0 else (
        1.0 / aew if isinstance(aew, (int, float)) and aew > 0 else None
    )
    if all(isinstance(v, (int, float)) and v > 0 for v in (mz, gf, inv_alpha)):
        disc = mz**4 / 4.0 - math.pi * mz**2 / (inv_alpha * gf * math.sqrt(2.0))
        if disc >= 0:
            return math.sqrt(mz**2 / 2.0 + math.sqrt(disc))
    return None


def lo_reference_width_GeV(pdg: int, params: dict[str, float]) -> float | None:
    """Compute tree-level SM LO (or LHCHWG for 125 GeV Higgs) reference total width in GeV."""
    gf = params.get('Gf')
    if not isinstance(gf, (int, float)) or gf <= 0:
        return None
    mw = _effective_mw(params)
    mz = params.get('MZ')
    if pdg == 6:
        mt = params.get('MT')
        if not (isinstance(mt, (int, float)) and mw is not None and mt > mw > 0):
            return None
        rw = (mw / mt) ** 2
        return (gf * mt**3 / (8.0 * math.pi * math.sqrt(2.0))) * ((1.0 - rw) ** 2) * (1.0 + 2.0 * rw)
    if pdg == 24:
        if mw is None or mw <= 0:
            return None
        # 3 lepton + 2*3 light-quark massless channels at tree level.
        return 9.0 * gf * mw**3 / (6.0 * math.pi * math.sqrt(2.0))
    if pdg == 23:
        if not (isinstance(mz, (int, float)) and mw is not None and 0 < mw < mz):
            return None
        sw2 = 1.0 - (mw / mz) ** 2
        # Sum over nu (3), charged leptons (3), u/c (2*3), d/s/b (3*3).
        fermions = (
            (3, 0.5, 0.0),
            (3, -0.5, -1.0),
            (6, 0.5, 2.0 / 3.0),
            (9, -0.5, -1.0 / 3.0),
        )
        total = 0.0
        for mult, t3, q in fermions:
            gv = t3 - 2.0 * q * sw2
            ga = t3
            total += mult * (gv * gv + ga * ga)
        return (gf * mz**3 / (6.0 * math.pi * math.sqrt(2.0))) * total
    if pdg == 25:
        mh = params.get('MH')
        if isinstance(mh, (int, float)) and 120.0 <= mh <= 130.0:
            return 0.00407
    return None


def check_decay_chain_widths(report, process_value, actual: dict, *,
                             user_sm_inputs: dict, width_policy: str | None) -> None:
    """Flag unoverridden resonance widths in MG5 decay chains that mismatch tree-level LO widths."""
    decayed = decayed_resonance_parameters(process_value)
    if not decayed:
        return
    numeric_params = {k: float(v) for k, v in actual.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    for name, pdg in decayed:
        card_val = actual.get(name)
        if card_val == 'Auto' or not isinstance(card_val, (int, float)) or isinstance(card_val, bool):
            continue
        if width_policy == 'explicit_overrides' and name in user_sm_inputs:
            continue
        ref = lo_reference_width_GeV(pdg, numeric_params)
        if ref is None or ref <= 0:
            continue
        rel_diff = abs(float(card_val) - ref) / ref
        tol = _TOLERANCES.get(pdg, 0.03)
        if rel_diff > tol:
            report.unknown(
                f'param_card.decay_chain_width.{name}',
                {
                    'parameter': name,
                    'pdg': pdg,
                    'card_width_GeV': float(card_val),
                    'lo_reference_width_GeV': round(ref, 6),
                    'relative_discrepancy': round(rel_diff, 4),
                },
                f'Explicit MG5 decay chain uses {name}={card_val:g} GeV, which differs by '
                f'{100.0 * rel_diff:.1f}% from the LO/SM reference width {ref:.5g} GeV and biases '
                f'the narrow-width cross section (sigma_prod * Gamma_partial / Gamma_card). '
                f'Override {name} via simulation.sm_inputs with width_policy="explicit_overrides", '
                f'or use width_policy="auto" (DECAY {pdg} Auto) so MG5 computes self-consistent widths.',
            )


_VALID_DECAY_SETTINGS = frozenset({
    'onmode', 'maydecay',
    'onifmatch', 'onifall', 'onifany',
    'onposifmatch', 'onposifall', 'onposifany',
    'onnegifmatch', 'onnegifall', 'onnegifany',
    'offifmatch', 'offifall', 'offifany',
    'onechannel', 'addchannel', 'delchannel', 'rescalebr',
})


def analyze_forced_shower_decays(shower_commands) -> dict | None:
    """Summarize Pythia per-particle decay commands and flag conditional or ambiguous decay tables."""
    states: dict[int, dict] = {}
    order: list[int] = []
    for cmd in shower_commands or ():
        if not isinstance(cmd, str) or '=' not in cmd or ':' not in cmd:
            continue
        key, arg = (part.strip() for part in cmd.split('=', 1))
        ns, setting = (part.strip() for part in key.split(':', 1))
        if not ns.isdigit() or int(ns) <= 0:
            continue
        set_low, arg_low = setting.lower(), arg.lower()
        if set_low not in _VALID_DECAY_SETTINGS:
            continue
        pdg = int(ns)
        if pdg not in states:
            order.append(pdg)
            states[pdg] = {
                'pos': 'default_open', 'neg': 'default_open', 'may_decay': True,
                'table_modified': False, 'ambiguous': False, 'toggled_off': False,
                'selectors': [], 'commands': [],
            }
        st = states[pdg]
        st['commands'].append(cmd.strip())
        if set_low == 'maydecay':
            if arg_low in ('off', '0'):
                st['may_decay'] = False
            elif arg_low in ('on', '1'):
                st['may_decay'] = True
            else:
                st['ambiguous'] = True
                st['selectors'].append(f'mayDecay {arg}')
        elif set_low == 'onmode':
            if arg_low in ('off', '0', 'on', '1'):
                mode = 'all_off' if arg_low in ('off', '0') else 'default_open'
                st['pos'] = st['neg'] = mode
                st['toggled_off'] = False
                st['ambiguous'] = st['table_modified']
                st['selectors'].clear()
            else:
                st['pos'] = 'default_open' if arg_low == '2' else ('all_off' if arg_low == '3' else 'restricted')
                st['neg'] = 'all_off' if arg_low == '2' else ('default_open' if arg_low == '3' else 'restricted')
                st['ambiguous'] = True
                st['selectors'].append(f'onMode {arg}')
        elif set_low.startswith(('onif', 'onposif', 'onnegif', 'offif')):
            if set_low.startswith('offif'):
                st['toggled_off'] = st['ambiguous'] = True
                for side in ('pos', 'neg'):
                    if st[side] != 'all_off':
                        st[side] = 'restricted'
                st['selectors'].append(f'{setting} {arg}')
            elif set_low.startswith('onposif'):
                if st['pos'] in ('all_off', 'restricted'):
                    st['pos'] = 'restricted'
                if st['neg'] == 'default_open':
                    st['neg'] = 'restricted'
                st['selectors'].append(f'{setting} {arg}')
            elif set_low.startswith('onnegif'):
                if st['neg'] in ('all_off', 'restricted'):
                    st['neg'] = 'restricted'
                if st['pos'] == 'default_open':
                    st['pos'] = 'restricted'
                st['selectors'].append(f'{setting} {arg}')
            else:
                # Standalone onIf* on a default-open table is an inclusive no-op; after offIf* flag as ambiguous.
                if st['toggled_off']:
                    st['ambiguous'] = True
                changed = False
                for side in ('pos', 'neg'):
                    if st[side] in ('all_off', 'restricted'):
                        st[side] = 'restricted'
                        changed = True
                if changed:
                    st['selectors'].append(f'{setting} {arg}')
        else:
            st['pos'] = st['neg'] = 'restricted'
            st['table_modified'] = st['ambiguous'] = True
            st['selectors'].append(f'{setting} {arg}')

    forced_parents, ambiguous_parents, modes = [], [], {}
    for pdg in order:
        st = states[pdg]
        all_off = (not st['may_decay']) or (st['pos'] == 'all_off' and st['neg'] == 'all_off')
        if not (st['table_modified'] or all_off or st['pos'] != 'default_open'
                or st['neg'] != 'default_open' or st['ambiguous']):
            continue
        forced_parents.append(pdg)
        if st['ambiguous'] or all_off:
            ambiguous_parents.append(pdg)
        status = ('modified_table' if st['table_modified'] else
                  'all_channels_off' if all_off else
                  'ambiguous' if st['ambiguous'] else 'forced_or_restricted')
        modes[str(pdg)] = {'status': status, 'selectors': list(st['selectors']), 'commands': list(st['commands'])}
    if not forced_parents:
        return None
    if set(forced_parents) <= set(ambiguous_parents):
        notice = (
            f'Ambiguous or modified Pythia shower decay settings detected for parent PDGs {forced_parents}; '
            'verify the effective open decay channels and branching-ratio normalization before rescaling rates.'
        )
    else:
        notice = (
            f'Forced or restricted Pythia shower decays (parent PDGs {forced_parents}) yield a conditional '
            'production cross section; shower-level decay branching ratios and parent-multiplicity factors '
            'are not applied. Multiply by the appropriate SM or EFT decay branching-ratio factors downstream '
            'when computing absolute rates or global EFT fits.'
        )
    return {
        'cross_section_kind': 'conditional_on_forced_shower_decay',
        'forced_parent_pdgs': forced_parents,
        'forced_decay_modes': modes,
        'ambiguous_parents': ambiguous_parents,
        'conditional_decay_notice': notice,
    }

import pytest

from nsbi_agent.physics import boson_cuts
from nsbi_agent.physics.boson_cuts import boson_pt_targets, install_boson_pt_hook, match_card_targets
from nsbi_agent.workflow.parameters import _index_cuts, _merge_cuts


PARTICLES = {'z': (23, 3), 'h': (25, 1), 'a': (22, 3), 'e-': (11, 2), 'e+': (-11, 2),
             'mu-': (13, 2), 'mu+': (-13, 2)}


def cut(particle='z', minimum=150, maximum=None):
    return {'observable': 'boson_pt', 'particle': particle, 'minimum': minimum,
            'maximum': maximum, 'unit': 'GeV'}


def test_selects_actual_unique_decay_and_stable_boson_targets():
    process = 'p p > h z{1,-1} QED=2, z > mu- mu+ QED = 1'
    cuts = [cut('z', 75), cut('h', 20, 250)]
    targets = boson_pt_targets(cuts, process, PARTICLES)
    assert targets == {'z': ((-13, 13), 75, None), 'h': ((25,), 20, 250)}
    match_card_targets(targets, ['p p > z{1,-1} h QED<=2, z > mu+ mu- QED=1'], cuts, PARTICLES)
    match_card_targets(targets, ['p p > z{1,-1} h QED<=2, (z > mu+ mu-) QED=1'], cuts, PARTICLES)
    match_card_targets(targets, ['u g > z h, z > mu+ mu-', 'g u > z h, z > mu+ mu-'], cuts, PARTICLES)
    with pytest.raises(ValueError, match='native card differ'):
        match_card_targets(targets, [process.replace('mu- mu+', 'e- e+')], cuts, PARTICLES)
    with pytest.raises(ValueError, match='single executed'):
        match_card_targets(targets, [process, process], cuts, PARTICLES)


@pytest.mark.parametrize(('process', 'particle', 'reason'), [
    ('p p > z z', 'z', 'exactly once'),
    ('p p > z e+ e-, z > e+ e-', 'z', 'unique external'),
    ('p p > h, h > z a, z > e+ e-', 'h', 'direct production-boson'),
    ('p p > z, z > l+ l-', 'z', 'without multiparticle aliases'),
    ('p p > e+ e-', 'e+', 'must be a boson'),
])
def test_unbound_or_ambiguous_targets_fail_before_generation(process, particle, reason):
    with pytest.raises(ValueError, match=reason):
        boson_pt_targets([cut(particle)], process, PARTICLES)


def test_cut_form_merges_by_observable_and_selected_particle():
    form = _index_cuts([cut('Z', minimum=150)])
    prose = _index_cuts([cut('z', minimum=None, maximum=400), cut('h', minimum=70)])
    merged, second, conflicts, _ = _merge_cuts(form, prose)
    assert merged == second == [cut('z', minimum=150, maximum=400), cut('h', minimum=70)]
    assert not conflicts
    _, _, conflicts, _ = _merge_cuts(form, _index_cuts([cut('z', minimum=145)]))
    assert conflicts == [cut('z', minimum=150)]
    with pytest.raises(ValueError, match='duplicates'):
        _index_cuts([cut('z'), cut('Z')])


def test_native_hook_install_matches_confirmed_target_and_rejects_modified_hook(tmp_path, monkeypatch):
    stock = tmp_path / 'Template/LO/SubProcesses/dummy_fct.f'
    stock.parent.mkdir(parents=True)
    stock.write_text('      logical FUNCTION dummy_cuts(P)\n      dummy_cuts=.true.\n      end\n')
    native = tmp_path / 'native'
    cards, subprocesses = native / 'Cards', native / 'SubProcesses'
    cards.mkdir(parents=True)
    subprocesses.mkdir()
    proc = 'p p > h z{0} QED=2, z > e- e+ QED=1'
    (cards / 'proc_card_mg5.dat').write_text('generate ' + proc + '\n')
    hook = subprocesses / 'dummy_fct.f'
    hook.write_bytes(stock.read_bytes())
    monkeypatch.setattr(boson_cuts, 'selected_particles', lambda _: PARTICLES)
    monkeypatch.setattr(boson_cuts, 'backend_info', lambda: {'path': str(tmp_path)})
    request = {'simulation': {'process': proc, 'generation': {'cuts': [cut()]}}}
    installed, digest = install_boson_pt_hook(request, native, {})
    source = installed.read_text()
    assert 'idup(i,1,1).eq.-11' in source and 'idup(i,1,1).eq.11' in source
    assert '1.5000000000000000d+02' in source
    assert 'px**2 + py**2 .ge. threshold**2' in source
    assert install_boson_pt_hook(request, native, {}) == (installed, digest)
    hook.write_text(source.replace('.ge.', '.le.'))
    with pytest.raises(ValueError, match='unmodified native'):
        install_boson_pt_hook(request, native, {})

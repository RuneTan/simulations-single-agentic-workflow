import pyhepmc
import pytest

from nsbi_agent.workflow import shower
from nsbi_agent.workflow.particle_analysis import histogram
from nsbi_agent.catalog import load_catalog, reference_sm_inputs
from nsbi_agent.ufo_catalog import electric_charges


def test_ordered_tune_and_general_event_count():
    lines = shower.settings(['15:mayDecay = on'], 111, 7)
    assert lines[:2] == ['Tune:ee = 7','Tune:pp = 14']
    assert lines.index('TimeShower:alphaSvalue = 0.127') < lines.index('15:mayDecay = on')
    assert 'Main:numberOfEvents = 7' in lines
    with pytest.raises(ValueError):
        shower.validate_options(['15:mayDecay = on\nRandom:seed = 2'],111)


def test_weighted_flows_and_upper_edge(tmp_path):
    path = tmp_path/'events.hepmc'
    record = pyhepmc.GenRunInfo()
    record.weight_names = ['nominal']
    with pyhepmc.open(str(path),'w') as stream:
        for i,weight in enumerate([1.,-2.,3.,4.]):
            ev = pyhepmc.GenEvent(record)
            ev.event_number = i
            ev.weights = [weight]
            vertex = pyhepmc.GenVertex()
            vertex.add_particle_in(pyhepmc.GenParticle((0,0,10,10),22,4))
            vertex.add_particle_out(pyhepmc.GenParticle((0,0,10,10),22,1))
            ev.add_vertex(vertex)
            stream.write(ev)
    table = histogram(path,'test',[0.,1.],lambda ev:([-1.,0.,1.,None][ev.event_number],
                                                       {'seen':True}),counters=['seen'])
    assert table['counts']==[1] and table['sumw']==[-2.] and table['sumw2']==[4.]
    assert (table['underflow'],table['overflow'])==(1.,3.)
    assert (table['total_events'],table['selected_events'],table['cutflow'])==(4,3,{'seen':4})


def test_imported_model_defaults_and_exact_charge():
    model,_ = load_catalog('sm','2.9.27','builtin')
    assert reference_sm_inputs(model,'default')['MC']==0
    assert reference_sm_inputs(model,'full')['MC']>0
    charges=electric_charges("u=Particle(name='u',antiname='u~',charge=2/3)")
    assert charges['u']*3==2 and charges['u~']==-charges['u']


def test_heavy_flavour_excludes_spin_digit_and_quarkonia():
    from nsbi_agent.workflow.particle_analysis import has_open_heavy_flavour
    assert has_open_heavy_flavour(515, 5)
    assert has_open_heavy_flavour(-541, 4)
    assert not has_open_heavy_flavour(225, 5)
    assert not has_open_heavy_flavour(100553, 5)


def test_hard_copy_chain_must_preserve_particle_identity():
    from types import SimpleNamespace
    from nsbi_agent.workflow.particle_analysis import ParticleEvent
    def particle(i, pid, status, parents=()):
        p = SimpleNamespace(id=i, pid=pid, status=status, parents=parents, children=[])
        for parent in parents:
            parent.children.append(p)
        return p
    hard = particle(1, 23, 22)
    last = particle(2, 23, 2, [hard])
    other = particle(3, 25, 22)
    secondary = particle(4, 23, 2, [other])
    event = object.__new__(ParticleEvent)
    event.particles = [hard, last, other, secondary]
    assert event.last_copies(23) == [last, secondary]
    assert event.last_copies(23, hard=True) == [last]
    assert list(event.ancestors(last)) == [hard]


def test_dressed_pair_ranking_uses_shared_ancestor_identity_and_signed_species():
    from types import SimpleNamespace
    from nsbi_agent.workflow.particle_analysis import ParticleEvent, pdg_id
    assert tuple(map(pdg_id, ('H', 'Higgs0', 'H0'))) == (25,25,25)
    assert (pdg_id('mu+'), pdg_id('t~')) == (-13, -6)
    def particle(barcode, species, *parents):
        return SimpleNamespace(id=barcode, pid=species, parents=parents, status=2)
    first_parent = particle(1, 23)
    second_parent = particle(2, 23)
    emitted = particle(3, 22, first_parent)
    objects = [(particle(6, -11, emitted), 23), (particle(5, 11, first_parent), 14),
               (particle(4, 11, second_parent), 50)]
    ev = object.__new__(ParticleEvent)
    ev.dressed = lambda: [(p,SimpleNamespace(pt=lambda pt=pt: pt)) for p,pt in objects]
    assert [(a.id,b.id) for (a,_),(b,_) in ev.dressed_pairs(-11,11,common_from=23)] == [(6,5)]
    assert [(a.id,b.id) for (a,_),(b,_) in ev.dressed_pairs(-11,11,first_from=23)] == [(6,4),(6,5)]


def test_decay_tree_radiation_copies_and_secondary_branches():
    from types import SimpleNamespace
    from nsbi_agent.workflow.decay_objects import direct_parents, decay_products, stable_descendants, visible_decay_vector
    def particle(n, pid, status, *parents):
        p = SimpleNamespace(id=n, pid=pid, status=status, parents=parents, children=[])
        for parent in parents:
            parent.children.append(p)
        return p
    parent = particle(1, 15, 2)
    intermediate = particle(2, -24, 2, parent)
    lepton = particle(3, 11, 2, intermediate)
    observed = particle(4, 11, 1, lepton)
    photon = particle(5, 22, 1, lepton)
    neutrino = particle(6, -12, 1, intermediate)
    assert list(direct_parents(observed)) == [intermediate]
    assert {p.id for p in decay_products(parent, intermediate_abs_ids=[24])} == {lepton.id, neutrino.id}
    assert {p.id for p in stable_descendants(parent)} == {observed.id, photon.id, neutrino.id}
    assert visible_decay_vector(SimpleNamespace(vector=lambda p: p.id),parent) == observed.id + photon.id

def test_structured_process_cannot_silently_drop_extra_physics():
    from nsbi_agent.tools.spec import flat_process_field_error
    from nsbi_agent.workflow.parameters import _input_errors
    flat = {'initial_state': ['e+', 'e-'], 'final_state': ['z'], 'kind': 'scattering'}
    assert flat_process_field_error(flat) is None
    value = {**flat, 'decays': ['z > mu+ mu-']}
    assert 'decays' in flat_process_field_error(value)
    values = {'simulation.stage': 'particle', 'simulation.process': value,
              'production.maxjetflavor': 4, 'production.bwcutoff': 15}
    assert any('full native MadGraph string' in e for e in _input_errors(values))

def test_particle_renderer_preserves_long_labels_and_writes_json(tmp_path, monkeypatch):
    import json
    from matplotlib.figure import Figure
    from nsbi_agent.workflow import particle_analysis
    from nsbi_agent.workflow.templates import analysis

    observable = 'Dressed invariant mass [GeV] ' + 'with the specified final-state particle selection ' * 5
    selector = tmp_path / 'selector.py'
    selector.write_text(f'OBSERVABLE = {observable!r}\nSELECTION = "visible products"\n')
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(dict(case_id='sample', event_file='event', hard_event_file='hard',
                                      spectrum=dict(edges=[0,1], units='GeV', counters=[]), sample_label='A sample')))
    table = dict(edges=[0,1], sumw=[2.], sumw2=[4.], total_sumw=2., total_events=1, selected_events=1)
    monkeypatch.setattr(particle_analysis, 'histogram', lambda *args, **kwargs: table.copy())
    monkeypatch.setattr(analysis, 'read_init', lambda path: [{'cross_section_pb': 1.}])
    save = Figure.savefig

    def inspect(figure, *args, **kwargs):
        figure.canvas.draw()
        label = figure.axes[0].xaxis.label
        assert label.get_text().count('[GeV]') == 1
        assert ' '.join(label.get_text().split()) == ' '.join(observable.split())
        bounds = label.get_window_extent(figure.canvas.get_renderer())
        assert bounds.x0 >= 0 and bounds.x1 <= figure.bbox.x1
        assert bounds.y0 >= 0
        return save(figure, *args, **kwargs)

    monkeypatch.setattr(Figure, 'savefig', inspect)
    particle_analysis.render_selector(config, selector)
    assert json.loads((tmp_path/'analysis.json').read_text())['observable'] == observable
    assert (tmp_path/'plot.png').stat().st_size > 0

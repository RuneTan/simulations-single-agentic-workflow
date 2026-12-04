"""Unit tests for general remediation fixes across checkers, model store, and parameter resolution."""
from pathlib import Path
import shutil

import pytest

from nsbi_agent.checkers.contracts import Report
from nsbi_agent.checkers.gate2_spec import restriction_rows
from nsbi_agent.checkers.gate3_cards import check_native_slha_inventory
from nsbi_agent.models import store
from nsbi_agent.models.catalog import CatalogError, load_catalog
from nsbi_agent.physics.readers import parse_lha
from nsbi_agent.workflow.parameters import build_review


def test_unknown_official_restriction_lists_installed_choices():
    catalog, _ = load_catalog('SMEFTsim_U35_MwScheme_UFO', '3.0.2', 'official')
    with pytest.raises(CatalogError) as exc_info:
        restriction_rows(catalog, 'default')
    assert exc_info.value.code == 'UNSUPPORTED_RESTRICTION'
    message = str(exc_info.value)
    assert "'default'" in message
    assert 'massless' in message
    assert 'full' in message


def test_unknown_builtin_restriction_lists_installed_choices():
    catalog, _ = load_catalog('sm', '2.9.27', 'builtin')
    with pytest.raises(CatalogError) as exc_info:
        restriction_rows(catalog, 'nonexistent_card')
    assert exc_info.value.code == 'UNSUPPORTED_RESTRICTION'
    message = str(exc_info.value)
    assert 'no_b_mass' in message
    assert 'default' in message


def test_gate3_native_slha_inventory_catches_added_blocks_and_qnumbers_drift(tmp_path):
    default_text = (
        'Block mass\n'
        '    6 1.730000e+02 # MT\n'
        '   23 9.118800e+01 # MZ\n'
        'Block sminputs\n'
        '    1 1.325070e+02 # aEWM1\n'
        '    2 1.166390e-05 # Gf\n'
        '    3 1.180000e-01 # aS\n'
        'Block QNUMBERS 9000005\n'
        '    1 0 # 3 times electric charge\n'
        '    2 1 # number of spin states\n'
        'DECAY 6 1.491500e+00 # WT\n'
    )
    default_card = tmp_path / 'param_card_default.dat'
    live_card = tmp_path / 'param_card.dat'
    default_card.write_text(default_text, encoding='utf-8')

    # In-place numeric edit preserves exact inventory -> passes both checks.
    edited_ok = default_text.replace('1.730000e+02', '172.5')
    live_card.write_text(edited_ok, encoding='utf-8')
    report_ok = Report('validate_cards')
    check_native_slha_inventory(report_ok, str(live_card), edited_ok, parse_lha(edited_ok))
    assert not report_ok.errors

    # Adding an extra Wolfenstein block -> caught with SLHA_INVENTORY_MISMATCH.
    added_block = edited_ok + '\nBlock Wolfenstein\n    1 0.0 # lamWS\n'
    live_card.write_text(added_block, encoding='utf-8')
    report_added = Report('validate_cards')
    check_native_slha_inventory(report_added, str(live_card), added_block, parse_lha(added_block))
    assert any(item.name == 'param_card.native_slha_inventory' and item.status == 'fail' for item in report_added.checks)
    assert any(err.code == 'SLHA_INVENTORY_MISMATCH' for err in report_added.errors)

    # Modifying QNUMBERS -> caught with QNUMBERS_MISMATCH.
    bad_qn = edited_ok.replace('2 1 # number of spin states', '2 3 # number of spin states')
    live_card.write_text(bad_qn, encoding='utf-8')
    report_qn = Report('validate_cards')
    check_native_slha_inventory(report_qn, str(live_card), bad_qn, parse_lha(bad_qn))
    assert any(item.name == 'param_card.qnumbers' and item.status == 'fail' for item in report_qn.checks)
    assert any(err.code == 'QNUMBERS_MISMATCH' for err in report_qn.errors)


def test_model_store_ignores_pycache_but_rejects_extra_source_files(tmp_path, monkeypatch):
    # Copy the installed official store metadata and one UFO into tmp_path so we never mutate live models/.
    src_root = store.STORE_ROOT
    dst_root = tmp_path / 'models'
    shutil.copytree(src_root / 'smeftsim/official/3.0.2/metadata', dst_root / 'smeftsim/official/3.0.2/metadata')
    shutil.copytree(
        src_root / 'smeftsim/official/3.0.2/SMEFTsim_U35_MwScheme_UFO',
        dst_root / 'smeftsim/official/3.0.2/SMEFTsim_U35_MwScheme_UFO',
    )
    shutil.copy2(src_root / 'official_registry.json', dst_root / 'official_registry.json')
    monkeypatch.setattr(store, 'STORE_ROOT', dst_root)

    ufo_dir = dst_root / 'smeftsim/official/3.0.2/SMEFTsim_U35_MwScheme_UFO'
    pycache = ufo_dir / '__pycache__'
    pycache.mkdir(exist_ok=True)
    (pycache / 'particles.cpython-312.pyc').write_bytes(b'fake-bytecode')

    # Bytecode cache must not trigger MODEL_FILE_SET_MISMATCH.
    info = store.inspect_local_model('SMEFTsim_U35_MwScheme_UFO', '3.0.2', registry_name='official_registry.json')
    assert info['verified_files'] == 17

    # Any non-bytecode extra file must still be rejected.
    (ufo_dir / 'stray_module.py').write_text('x = 1\n', encoding='utf-8')
    with pytest.raises(store.ModelStoreError) as exc_info:
        store.inspect_local_model('SMEFTsim_U35_MwScheme_UFO', '3.0.2', registry_name='official_registry.json')
    assert exc_info.value.code == 'MODEL_FILE_SET_MISMATCH'


def test_me_frame_all_final_state_resolves_with_define_prefix():
    extracted = {
        'simulation.process': 'define q4 = u d s c u~ d~ s~ c~\nq4 q4 > w+{T} w-{T} QCD=0, w+ > e+ ve, w- > mu- vm~',
        'simulation.model.model_id': 'sm',
        'simulation.model.collection': 'builtin',
        'simulation.model.restriction': 'no_b_mass',
        'production.qcd_order': 0,
        'production.qed_order': None,
        'production.me_frame': 'all_final_state',
        'simulation.generation.beam_types': [1, 1],
        'simulation.generation.beam_energies_GeV': [6500, 6500],
        'simulation.generation.pdf': {'label': 'nn23lo1', 'set_id': 230000},
        'simulation.generation.nevents': 5000,
        'simulation.generation.seed': 477788,
        'simulation.generation.cuts': [],
        'simulation.stage': 'particle',
    }
    review = build_review({}, extracted, {}, 477788, check_physics=True)
    assert review['values']['production.me_frame'] == [3, 4, 5, 6]
    assert not review['errors']

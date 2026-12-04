"""Load verified model catalogs and extract UFO declarations without executing model code."""
import ast
import hashlib
import json
import math
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from nsbi_agent.models.store import ModelStoreError, inspect_local_model

CATALOG_PATH = Path(__file__).parents[1] / "data/model_catalog.json"
DEFAULT_MODEL_ID = "SMEFTsim_U35_MwScheme_UFO"
DEFAULT_RESTRICTION = "massless_Hvlvl"


class CatalogError(ValueError):
    """Carry a stable error code for catalog identity, provenance, or availability failures."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def load_catalog(model_id: str = DEFAULT_MODEL_ID, version: str | None = None,
                 collection: str = 'tutorial') -> tuple[dict, str]:
    """Return the selected model catalog and its digest after verifying local source identity."""
    if collection == 'builtin':
        local = inspect_local_model(model_id, version)
        root = Path(local['ufo_path'])
        content, digest = extract_catalog(
            (root/'parameters.py').read_text(), (root/'particles.py').read_text(),
            (root/'coupling_orders.py').read_text(), json.dumps(local['model']),
            json.dumps(local['provenance']))
        return json.loads(content), digest
    if collection == 'official':
        from nsbi_agent.models.selection import OFFICIAL_COMMIT, RELEASE
        try:
            local = inspect_local_model(model_id, version or RELEASE, registry_name='official_registry.json')
            if (local['provenance'].get('commit') != OFFICIAL_COMMIT
                    or local['provenance'].get('repository') != 'https://github.com/SMEFTsim/SMEFTsim'):
                raise CatalogError('MODEL_SOURCE_MISMATCH', 'Expected pinned official SMEFTsim sources')
            root = Path(local['ufo_path'])
            provenance = {**local['provenance'], 'manifest_sha256': local['manifest_sha256'],
                          'collection': collection}
            content, digest = extract_catalog(
                (root/'parameters.py').read_text(), (root/'particles.py').read_text(),
                (root/'coupling_orders.py').read_text(), json.dumps(local['model'], sort_keys=True),
                json.dumps(provenance, sort_keys=True))
            return json.loads(content), digest
        except (ModelStoreError, OSError, ValueError, SyntaxError, KeyError) as error:
            raise CatalogError(getattr(error, 'code', 'CATALOG_UNAVAILABLE'), str(error)) from error
    if collection != 'tutorial':
        raise CatalogError('UNSUPPORTED_COLLECTION', collection)
    try:
        raw = CATALOG_PATH.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        expected = CATALOG_PATH.with_suffix(".sha256").read_text().strip()
        if digest != expected:
            raise CatalogError("CATALOG_HASH_MISMATCH", "Model catalog checksum does not match.")
        catalog = json.loads(raw)
    except (OSError, json.JSONDecodeError) as error:
        raise CatalogError("CATALOG_UNAVAILABLE", str(error)) from error
    model = catalog["model"]
    if model_id != model["model_id"]:
        raise CatalogError("UNSUPPORTED_MODEL", "Supported model: " + model["model_id"])
    if version is not None and version != model["version"]:
        raise CatalogError("UNSUPPORTED_MODEL_VERSION", "Supported version: " + model["version"])
    try:
        inspect_local_model(model_id, model["version"], catalog["provenance"]["files"])
    except ModelStoreError as error:
        raise CatalogError(error.code, str(error)) from error
    return catalog, digest


def builtin_restriction_rows(catalog, restriction):
    """Load the selected native SM SLHA restriction, using the default for an omitted name."""
    if catalog['provenance'].get('collection') != 'builtin' or restriction == 'full':
        return {}
    from nsbi_agent.physics.readers import parse_lha
    from nsbi_agent.models.store import owned_path
    local = inspect_local_model(catalog['model']['model_id'], catalog['model']['version'])
    # The verified manifest must cover the card before its values enter the reference inputs.
    filename = 'restrict_' + ('default' if restriction is None else restriction) + '.dat'
    if filename not in local['files']:
        installed = sorted(
            f.removeprefix('restrict_').removesuffix('.dat')
            for f in local['files'] if f.startswith('restrict_') and f.endswith('.dat')
        )
        raise CatalogError(
            'UNSUPPORTED_RESTRICTION',
            f"Unknown restriction {restriction!r} for {catalog['model']['model_id']}; "
            f"choose one of: {', '.join(installed)}",
        )
    return parse_lha(owned_path(Path(local['ufo_path']), filename).read_text())


def reference_sm_inputs(catalog: dict, restriction: str | None = None) -> dict[str, float]:
    """Keep the existing massless-light-fermion/CKM assumptions, independently of WC restrictions."""
    values = {}
    native = builtin_restriction_rows(catalog, restriction)
    for name, row in catalog["parameters"].items():
        if row["block"] in SM_BLOCKS:
            value = row["restriction_value"] if row["block"] in {"MASS", "YUKAWA", "CKMBLOCK"} else row["ufo_default"]
            value = native.get((row["block"], tuple(row["code"])), value)
            values[name] = float(row["ufo_default"] if value is None else value)
    return values


def restriction_status(parameter: dict) -> str:
    """Classify the catalog value by its effect at model import."""
    value = parameter["restriction_value"]
    if value in (0, 1):
        return "fixed_at_import"
    if value is None:
        return "not_listed_in_restriction"
    return "nonzero_import_value_not_a_run_point"


def coefficient_names(catalog: dict) -> list[str]:
    """List external parameters in the supported SMEFT coefficient blocks."""
    return [name for name, row in catalog["parameters"].items()
            if row["block"] in EFT_BLOCKS]


SM_BLOCKS = frozenset({'SMINPUTS', 'MASS', 'YUKAWA', 'CKMBLOCK', 'WOLFENSTEIN', 'DECAY'})
EFT_BLOCKS = frozenset({'SMEFT', 'SMEFTCPV', 'SMEFTFV'})


def parameter_unit(name: str, row: dict) -> str:
    """Return the display unit for a parameter using its name and SLHA block."""
    if name == 'Gf':
        return 'GeV^-2'
    if row['block'] in {'MASS', 'YUKAWA', 'DECAY', 'SMEFTCUTOFF'} or name == 'MW':
        return 'GeV'
    return 'dimensionless'


def _constructor_assignments(document, constructor):
    return (node for node in document.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name) and node.value.func.id == constructor)


def declarations(text: str, constructor: str, fields=None, *, particle_references=()) -> list[dict]:
    """Extract literal UFO constructor fields and selected Param references with source line numbers."""
    rows = []
    for node in _constructor_assignments(ast.parse(text), constructor):
        row = {}
        for item in node.value.keywords:
            if fields is not None and item.arg not in fields:
                continue
            value = item.value
            if item.arg in particle_references:
                row[item.arg] = (value.attr if isinstance(value, ast.Attribute)
                                 and isinstance(value.value, ast.Name) and value.value.id == 'Param' else None)
            else:
                row[item.arg] = ast.literal_eval(value)
        row['source_line'] = node.lineno
        rows.append(row)
    return rows


@lru_cache(maxsize=12)
def tree_vertices(particles_text: str, vertices_text: str):
    """Resolve every all-outgoing tree vertex against the actual UFO particle symbols."""
    particles = ast.parse(particles_text)
    symbols, antiparticles = {}, {}
    for node in _constructor_assignments(particles, 'Particle'):
        fields = {item.arg: ast.literal_eval(item.value).lower() for item in node.value.keywords
                  if item.arg in {'name', 'antiname'}}
        name, anti = fields['name'], fields['antiname']
        symbols[node.targets[0].id] = name
        antiparticles.update({name: anti, anti: name})
    # Resolve UFO's explicit antiparticle bindings without executing .anti().
    for node in particles.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            method = node.value.func
            if (isinstance(method, ast.Attribute) and method.attr == 'anti'
                    and isinstance(method.value, ast.Name)):
                symbols[node.targets[0].id] = antiparticles[symbols[method.value.id]]

    vertices = []
    for node in _constructor_assignments(ast.parse(vertices_text), 'Vertex'):
        legs = next(item.value for item in node.value.keywords if item.arg == 'particles')
        if not isinstance(legs, (ast.List, ast.Tuple)) or len(legs.elts) < 3:
            # Two-point interactions invalidate the single-vertex argument.
            raise ValueError('Cannot infer direct decays from this UFO vertex structure')
        if any(not isinstance(leg, ast.Attribute) or not isinstance(leg.value, ast.Name)
               or leg.value.id != 'P' for leg in legs.elts):
            raise ValueError('Unresolved particle reference in UFO vertex')
        vertices.append(tuple(symbols[leg.attr] for leg in legs.elts))
    if not vertices:
        raise ValueError('UFO has no readable vertices')
    return antiparticles, vertices


@lru_cache(maxsize=12)
def direct_decay_channels(particles_text: str, vertices_text: str) -> dict:
    """Read allowed direct tree decays from all-outgoing three-point UFO vertices."""
    antiparticles, vertices = tree_vertices(particles_text, vertices_text)
    channels = defaultdict(set)
    for names in vertices:
        if len(names) != 3:
            continue
        # Cross each candidate parent from the all-outgoing UFO convention.
        for index, name in enumerate(names):
            daughters = tuple(sorted(p for i, p in enumerate(names) if i != index))
            channels[antiparticles[name]].add(daughters)
    if not channels:
        raise ValueError('UFO has no readable three-point vertices')
    return {parent: frozenset(daughters) for parent, daughters in channels.items()}


@lru_cache(maxsize=12)
def electric_charges(particles_text):
    """Read exact integer or rational UFO charges without executing the model."""
    from fractions import Fraction
    result = {}
    for node in _constructor_assignments(ast.parse(particles_text), 'Particle'):
        args = {item.arg:item.value for item in node.value.keywords}
        q = args.get('charge')
        try:
            if isinstance(q, ast.BinOp) and isinstance(q.op, ast.Div):
                value = Fraction(str(ast.literal_eval(q.left))) / Fraction(str(ast.literal_eval(q.right)))
            else:
                value = Fraction(str(ast.literal_eval(q)))
            name, anti = [ast.literal_eval(args[k]).lower() for k in ('name','antiname')]
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            return {}
        result[name],result[anti] = value,-value
    return result


@lru_cache(maxsize=12)
def lepton_numbers(particles_text):
    charges = {}
    for particle in declarations(particles_text, 'Particle', {'name', 'antiname', 'LeptonNumber'}):
        value = particle.get('LeptonNumber')
        name, anti = particle['name'].lower(), particle['antiname'].lower()
        if type(value) is not int or (name == anti and value):
            return {}
        charges[name], charges[anti] = value, -value
    return charges


def _literal_or_alias(value):
    if isinstance(value, str):
        if value.isidentifier():
            return value
        try:
            value = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return None
    return value if type(value) in (int, float) and math.isfinite(value) else None


@lru_cache(maxsize=12)
def particle_parameter_sources(parameters_text: str, particles_text: str) -> dict:
    """Derive MASS/DECAY source names or constants without evaluating UFO expressions."""
    internal = {row['name']: _literal_or_alias(row['value'])
                for row in declarations(parameters_text, 'Parameter')
                if row['nature'] == 'internal' and row['type'] == 'real'}
    particles = declarations(particles_text, 'Particle', {'pdg_code', 'mass', 'width'},
                             particle_references=('mass', 'width'))
    sources = {}
    for particle in particles:
        for block, prop in (('MASS', 'mass'), ('DECAY', 'width')):
            key = block, (particle['pdg_code'],)
            source = particle[prop]
            seen = set()
            while source in internal and source not in seen:
                seen.add(source)
                source = internal[source]
            # Keep ambiguous coordinates and unresolved cycles out of the proof.
            sources[key] = None if key in sources or source in seen else source
    return sources


@lru_cache(maxsize=12)
def extract_catalog(parameters_text: str, particles_text: str, orders_text: str, identity_json: str,
                    provenance_json: str) -> tuple[str, str]:
    """Cache immutable JSON by verified source bytes, not by mutable model paths."""
    parameters, coordinates = {}, set()
    for row in declarations(parameters_text, 'Parameter'):
        if row['nature'] != 'external':
            continue
        block, code = row['lhablock'].upper(), row['lhacode']
        value = row['value']
        if (row['type'] != 'real' or type(value) not in (int, float) or not math.isfinite(value)
                or block not in SM_BLOCKS | EFT_BLOCKS | {'SMEFTCUTOFF', 'SWITCHES'}):
            raise ValueError('Unsupported external declaration: ' + row['name'])
        key = block, tuple(code)
        if row['name'] in parameters or key in coordinates:
            raise ValueError('Duplicate parameter name or LHA coordinate: ' + row['name'])
        coordinates.add(key)
        parameters[row['name']] = {'block': block, 'code': code, 'ufo_default': value,
                                  'restriction_value': None, 'source_line': row['source_line']}
    particles = declarations(particles_text, 'Particle', {'name', 'antiname'})
    identity = json.loads(identity_json)
    catalog = {'catalog_version': 2, 'model': {**identity, 'variant': 'MadGraph built-in' if json.loads(provenance_json).get('collection') == 'builtin' else 'official SMEFTsim release'},
               'provenance': json.loads(provenance_json), 'parameters': parameters,
               'coupling_orders': {p['name']: p['expansion_order'] for p in declarations(orders_text, 'CouplingOrder')},
               'particle_names': sorted({p[k] for p in particles for k in ('name', 'antiname')}),
               'sm_input_defaults': 'selected-ufo-defaults@1',
               'scope': 'Static external declarations; no evaluated UFO expressions or generator import.'}
    content = json.dumps(catalog, sort_keys=True, indent=2) + '\n'
    return content, hashlib.sha256(content.encode()).hexdigest()

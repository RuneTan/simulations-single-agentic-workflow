"""Extract verified UFO declarations with AST literals; never import model code."""
import ast
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import math

SM_BLOCKS = frozenset({'SMINPUTS', 'MASS', 'YUKAWA', 'CKMBLOCK', 'WOLFENSTEIN', 'DECAY'})
EFT_BLOCKS = frozenset({'SMEFT', 'SMEFTCPV', 'SMEFTFV'})


def parameter_unit(name: str, row: dict) -> str:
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

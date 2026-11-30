"""HepMC decay-tree operations with explicit copy, ancestry and visibility semantics."""


def _walk(particle, direction, through):
    """Follow HepMC links through allowed intermediates and yield unique boundary particles."""
    seen = {particle.id}
    pending = list(getattr(particle, direction))
    while pending:
        node = pending.pop()
        # Shared vertices can revisit a particle. Beam records are outside the decay tree.
        if node.id in seen or node.status == 4:
            continue
        seen.add(node.id)
        if through(node):
            pending.extend(getattr(node, direction))
        else:
            yield node


def direct_parents(particle):
    """Return a list of physical production parents, tracing same-PDG copies of the particle."""
    return list(_walk(particle, 'parents', lambda node: node.pid == particle.pid))


def decay_products(particle, *, intermediate_abs_ids=()):
    """Return a list of immediate products after copies and explicitly allowed intermediate species."""
    intermediate = set(intermediate_abs_ids)
    return list(_walk(particle, 'children', lambda node: node.pid == particle.pid or abs(node.pid) in intermediate))


def stable_descendants(particle):
    """Return a list of unique status-1 descendants of the chosen branch, including decay radiation."""
    return list(_walk(particle, 'children', lambda node: node.status != 1))


def visible_decay_vector(event, particle, *, invisible_abs_ids=(12, 14, 16)):
    """Visible stable-descendant four-momentum (GeV), or None for an invisible branch."""
    invisible = set(invisible_abs_ids)
    momenta = [event.vector(node) for node in stable_descendants(particle) if abs(node.pid) not in invisible]
    return sum(momenta[1:], momenta[0]) if momenta else None


def last_copy_pairs(event, first_pid, second_pid, common_from):
    """Pairs of terminal copies from a shared signed resonance ancestor."""
    return [(a,b) for a in event.last_copies(first_pid) for b in event.last_copies(second_pid)
            if a.id != b.id and (first_pid != second_pid or a.id < b.id)
            and event.ancestor_ids(a, common_from) & event.ancestor_ids(b, common_from)]


def weak_decay_products(particle):
    """Return a list of primary daughter Particle objects of a charged-current decay, following virtual W intermediates."""
    return decay_products(particle, intermediate_abs_ids=(24,))


def has_ancestor(particle, signed_pid):
    """Whether this signed particle species occurs anywhere upstream of the particle."""
    from nsbi_agent.optional.particle_analysis import ancestors
    return any(parent.pid == signed_pid for parent in ancestors(particle))

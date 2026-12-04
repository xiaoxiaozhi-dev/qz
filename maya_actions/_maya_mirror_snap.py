"""Selection connectivity for Maya's local mirror action."""
from collections import defaultdict


def reflect(point, axis):
    return point[:axis] + (-point[axis],) + point[axis + 1:]


def selection_shells(rings, selected_edges):
    """Return selected face indices and vertices joined by actual selected edges."""
    links = defaultdict(list)

    def connect(a, b):
        links[a].append(b)
        links[b].append(a)

    for a, b in selected_edges:
        connect(a, b)
    linked_vertices = set(links)
    first_face = {}
    for i, ring in enumerate(rings):
        links[i]
        for j, v in enumerate(ring):
            edge = tuple(sorted((v, ring[j - 1])))
            owner = first_face.setdefault(edge, i)
            if owner != i:
                connect(owner, i)
            if v in linked_vertices:
                connect(v, i)

    unseen = set(links)
    for first in links:
        if first not in unseen:
            continue
        unseen.remove(first)
        faces, vertices, pending = [], set(), [first]
        while pending:
            item = pending.pop()
            if isinstance(item, int):
                faces.append(item)
                vertices.update(rings[item])
            else:
                vertices.add(item)
            for other in links[item]:
                if other in unseen:
                    unseen.remove(other)
                    pending.append(other)
        yield sorted(faces), vertices

"""Closest selected surface or isolated point, compatible with Python 2.7."""
from __future__ import division


def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _distance(a, b):
    delta = _sub(a, b)
    return _dot(delta, delta)


def _weighted(values, factors):
    return tuple(sum(value[i] * f for value, f in zip(values, factors)) for i in range(3))


def _triangle(point, vertices):
    a, b, c = vertices
    u, v, w = _sub(b, a), _sub(c, a), _sub(point, a)
    uu, uv, vv = _dot(u, u), _dot(u, v), _dot(v, v)
    determinant = uu * vv - uv * uv
    if determinant > 0:
        uw, vw = _dot(u, w), _dot(v, w)
        s, t = (uw * vv - vw * uv) / determinant, (vw * uu - uw * uv) / determinant
        if s >= 0 and t >= 0 and s + t <= 1:
            return (1 - s - t, s, t)
    # Outside the triangle (or degenerate): test its three closed segments.
    edges = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        edge = _sub(vertices[j], vertices[i])
        length = _dot(edge, edge)
        t = max(0., min(1., _dot(_sub(point, vertices[i]), edge) / length)) if length else 0.
        weights = [0., 0., 0.]
        weights[i], weights[j] = 1 - t, t
        edges.append((_distance(point, _weighted(vertices, weights)), weights))
    return min(edges, key=lambda item: item[0])[1]


def _bounds(vertices):
    return tuple((min(axis), max(axis)) for axis in zip(*vertices))


def _tree(items):
    bounds = tuple((min(item[0][i][0] for item in items), max(item[0][i][1] for item in items))
                   for i in range(3))
    if len(items) <= 8:
        return bounds, items, ()
    axis = max(range(3), key=lambda i: bounds[i][1] - bounds[i][0])
    items.sort(key=lambda item: sum(item[0][axis]))
    middle = len(items) // 2
    return bounds, (), (_tree(items[:middle]), _tree(items[middle:]))


def _lower(point, bounds):
    return sum(max(lo - p, p - hi, 0.) ** 2 for p, (lo, hi) in zip(point, bounds))


def _row(rows, ids, factors):
    result = {}
    for vertex, factor in zip(ids, factors):
        if factor <= 0.:
            continue
        for bone, weight in rows[vertex].items():
            result[bone] = result.get(bone, 0.) + weight * factor
    return result


def rows_equal(a, b, tolerance=1e-6):
    return all(abs(a.get(bone, 0.) - b.get(bone, 0.)) <= tolerance for bone in set(a) | set(b))


class Sampler(object):
    def __init__(self, points, triangles, rows):
        covered = set(v for face in triangles for v in face)
        primitives = list(triangles) + [(v,) for v in sorted(set(points) - covered)]
        self.rows = rows
        items = []
        for ids in primitives:
            vertices = tuple(points[v] for v in ids)
            items.append((_bounds(vertices), ids, vertices))
        self.root = _tree(items)

    def candidates(self, point):
        pending = [self.root]
        best = float('inf')
        nearest = []
        while pending:
            bounds, items, children = pending.pop()
            if _lower(point, bounds) > best + 1e-12:
                continue
            pending.extend(sorted(children, key=lambda child: _lower(point, child[0]), reverse=True))
            for _, ids, vertices in items:
                factors = _triangle(point, vertices) if len(ids) == 3 else (1.,)
                distance = _distance(point, _weighted(vertices, factors))
                if distance < best - 1e-12:
                    nearest = []
                if distance < best:
                    best = distance
                if distance <= best + 1e-12:
                    nearest.append((distance, ids, factors))
        nearest = [(ids, factors) for distance, ids, factors in nearest if distance <= best + 1e-12]
        rank = max(len(ids) for ids, _ in nearest)
        candidates = sorted(((tuple(sorted(ids)), _row(self.rows, ids, factors))
                             for ids, factors in nearest if len(ids) == rank),
                            key=lambda item: item[0])
        first = candidates[0]
        if all(rows_equal(first[1], row) for _, row in candidates[1:]):
            return [first]
        return candidates


def resolve(candidates, faces):
    """Use only unambiguous selected rows, then choose a stable source key."""
    from math import fsum

    certain = {vertex: rows[0][1] for vertex, rows in candidates.items() if len(rows) == 1}
    ambiguous = {vertex: rows for vertex, rows in candidates.items() if len(rows) > 1}
    result = dict(certain)
    neighbor_count = fallback_count = 0
    if not ambiguous:
        return result, neighbor_count, fallback_count
    neighbors = {vertex: set() for vertex in ambiguous}
    for offset in range(0, len(faces), 3):
        face = tuple(i + 1 for i in faces[offset:offset + 3])
        for vertex in face:
            if vertex in neighbors:
                neighbors[vertex].update(i for i in face if i in certain)
    for vertex, options in ambiguous.items():
        references = [certain[i] for i in sorted(neighbors[vertex])]
        if references:
            scored = []
            for key, row in options:
                error = fsum((row.get(bone, 0.) - ref.get(bone, 0.)) ** 2
                             for ref in references for bone in sorted(set(row) | set(ref)))
                scored.append((error / len(references), key, row))
            minimum = min(option[0] for option in scored)
            finalists = [(key, row) for error, key, row in scored if error <= minimum + 1e-12]
        else:
            finalists = options
        result[vertex] = min(finalists, key=lambda item: item[0])[1]
        if references and len(finalists) == 1:
            neighbor_count += 1
        else:
            fallback_count += 1
    return result, neighbor_count, fallback_count

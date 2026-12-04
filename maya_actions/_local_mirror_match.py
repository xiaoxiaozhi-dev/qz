"""Correspondence for the Maya local-mirror action, independent of Maya."""
from collections import Counter, defaultdict
from math import floor, fsum, inf


_UV_OVERLAP = 1e-6


def _distance2(a, b):
    x, y, z = a
    u, v, w = b
    return (x - u) ** 2 + (y - v) ** 2 + (z - w) ** 2


class _Nearest:
    """Balanced 3D k-d tree. Identical positions share one node."""

    def __init__(self, source):
        points = {}
        for vertex, point in sorted(source.items()):
            first, count = points.get(point, (vertex, 0))
            points[point] = first, count + 1
        self.root = self._build([(p, v, n) for p, (v, n) in points.items()])

    @classmethod
    def _build(cls, points):
        if not points:
            return None
        low = tuple(min(item[0][i] for item in points) for i in range(3))
        high = tuple(max(item[0][i] for item in points) for i in range(3))
        axis = max(range(3), key=lambda i: high[i] - low[i])
        points.sort(key=lambda item: item[0][axis])
        half = len(points) // 2
        return (low, high, axis, points[half],
                cls._build(points[:half]), cls._build(points[half + 1:]))

    def query(self, point):
        best, chosen, matches = inf, None, 0

        def visit(node):
            nonlocal best, chosen, matches
            if node is None:
                return
            low, high, axis, (candidate, vertex, count), left, right = node
            dx, dy, dz = (max(a - p, p - b, 0.) for a, b, p in zip(low, high, point))
            if dx ** 2 + dy ** 2 + dz ** 2 > best:
                return
            near, far = (left, right) if point[axis] <= candidate[axis] else (right, left)
            distance = _distance2(candidate, point)
            if distance < best:
                best, chosen, matches = distance, vertex, count
            elif distance == best:
                chosen, matches = min(chosen, vertex), matches + count
            visit(near)
            visit(far)

        visit(self.root)
        return chosen, best, matches > 1


def nearest(source, target):
    index = _Nearest(source)
    mapping, farthest, ties = {}, 0., 0
    for vertex, point in target.items():
        match, distance, tied = index.query(point)
        mapping[vertex] = match
        farthest = max(farthest, distance)
        ties += tied
    return mapping, dict(reused=len(mapping) - len(set(mapping.values())),
                         ties=ties, max_distance_cm=farthest ** .5)


def _edge(a, b):
    return (a, b) if a < b else (b, a)


def _cycle(face):
    start = face.index(min(face))
    ring = face[start:] + face[:start]
    return min(ring, ring[:1] + ring[:0:-1])


def _rotations(face):
    for ring in (face, face[::-1]):
        for i in range(len(ring)):
            yield ring[i:] + ring[:i]


class Region:
    def __init__(self, points, active, faces, edges, uv=None):
        self.points, self.active, self.faces, self.edges, self.uv = points, active, faces, edges, uv
        self.by_face = {}
        self.incident = defaultdict(list)
        arities, edge_counts = defaultdict(list), defaultdict(list)
        self.components = []
        for index, face in enumerate(faces):
            if len(face) < 3 or len(set(face)) != len(face) or _cycle(face) in self.by_face:
                raise ValueError("选区含重复或退化面，无法验证对应")
            self.by_face[_cycle(face)] = index
            for i, vertex in enumerate(face):
                self.incident[_edge(vertex, face[i - 1])].append(index)
                arities[vertex].append(len(face))
        if set(arities) != set(points) or any(len(row) > 2 for row in self.incident.values()):
            raise ValueError("选区存在未被完整侧面覆盖的顶点或非流形边，请缩小选区")
        for (a, b), count in edges.items():
            edge_counts[a].append(count)
            edge_counts[b].append(count)
        self.labels = {v: (v in active, tuple(sorted(arities[v])), tuple(sorted(edge_counts[v])))
                       for v in points}
        owner = {}
        unseen = set(range(len(faces)))
        while unseen:
            first = min(unseen)
            unseen.remove(first)
            component, todo = [], [first]
            ci = len(self.components)
            while todo:
                i = todo.pop()
                component.append(i)
                for j, vertex in enumerate(faces[i]):
                    if owner.setdefault(vertex, ci) != ci:
                        raise ValueError("选区面片只通过单个顶点相连，请缩小选区")
                    for other in self.incident[_edge(vertex, faces[i][j - 1])]:
                        if other in unseen:
                            unseen.remove(other)
                            todo.append(other)
            self.components.append(component)
        self.vertex_components = owner
        self.component_edges = [dict() for _ in self.components]
        for pair, count in edges.items():
            if owner[pair[0]] != owner[pair[1]]:
                raise ValueError("选区有跨越独立面片的边，无法验证局部对应")
            self.component_edges[owner[pair[0]]][pair] = count


def _refine(a, b):
    """Use local connectivity to narrow seed faces before the exact walk."""
    # A real plane vertex shared by both sides stays attached to itself.
    shared = a.points.keys() & b.points.keys()
    initial = {}
    labels = [{v: initial.setdefault((v if v in shared else None, label), len(initial))
               for v, label in r.labels.items()} for r in (a, b)]
    adjacency = []
    for region in (a, b):
        graph = defaultdict(list)
        for (u, v), count in region.edges.items():
            graph[u].append((v, count))
            graph[v].append((u, count))
        adjacency.append(graph)
    for _ in range(24):
        palette = {}
        updated = []
        for graph, old in zip(adjacency, labels):
            row = {}
            for v, label in old.items():
                key = label, tuple(sorted((old[w], n) for w, n in graph[v]))
                row[v] = palette.setdefault(key, len(palette))
            updated.append(row)
        if Counter(updated[0].values()) != Counter(updated[1].values()):
            raise ValueError("镜像两侧的选区边或面连接不相容")
        stable = len(palette) == len(set(labels[0].values()))
        labels = updated
        if stable:
            break
    return labels


def _walk(a, b, labels, seed, ring):
    mapped, inverse, faces, used = {}, {}, {}, set()
    pending = [(seed, ring)]
    while pending:
        i, ordered = pending.pop()
        j = b.by_face.get(_cycle(ordered))
        if j is None:
            return None
        face = a.faces[i]
        for v, w in zip(face, ordered):
            if labels[0][v] != labels[1][w] or mapped.get(v, w) != w or inverse.get(w, v) != v:
                return None
            mapped[v], inverse[w] = w, v
        if i in faces:
            if faces[i] != j:
                return None
            continue
        if j in used:
            return None
        used.add(j)
        faces[i] = j
        for k, v in enumerate(face):
            u = face[k - 1]
            edge = _edge(u, v)
            mirror = _edge(mapped[u], mapped[v])
            left, right = a.incident[edge], b.incident[mirror]
            if len(left) != len(right) or a.edges[edge] != b.edges[mirror]:
                return None
            if len(left) == 1:
                continue
            x = left[0] if left[1] == i else left[1]
            y = right[0] if right[1] == j else right[1]
            g, h = a.faces[x], b.faces[y]
            if len(g) != len(h):
                return None
            gu, gv = g.index(u), g.index(v)
            hu, hv = h.index(mapped[u]), h.index(mapped[v])
            step = 1 if (gv - gu) % len(g) == (hv - hu) % len(h) else -1
            pending.append((x, tuple(h[(hu + step * (r - gu)) % len(h)] for r in range(len(h)))))
    return mapped, faces


def _uv_boundary(region, vertex_map, corner_map):
    corners = [dict(zip(face, (uv_id for uv_id, _ in row))) for face, row in zip(region.faces, region.uv)]
    boundary = {}
    for (u, v), incident in region.incident.items():
        x, y = vertex_map[u], vertex_map[v]
        sides = [(corner_map[u][corners[i][u]], corner_map[v][corners[i][v]]) for i in incident]
        if len(sides) == 1 or sides[0] != sides[1]:
            boundary[_edge(x, y)] = sorted(sides if x < y else [(q, p) for p, q in sides])
    return boundary


def _direct_uv(a, b):
    """Match stacked UV positions and seams without requiring equal interior triangulation."""
    def by_vertex(region):
        out = defaultdict(dict)
        for face, row in zip(region.faces, region.uv):
            for vertex, (uv_id, point) in zip(face, row):
                out[vertex][uv_id] = point
        return out

    def cell(point):
        return floor(point.real / _UV_OVERLAP), floor(point.imag / _UV_OVERLAP)

    if len(a.points) != len(b.points):
        return None
    source, target = by_vertex(a), by_vertex(b)
    index = defaultdict(set)
    for vertex, coords in target.items():
        for point in coords.values():
            index[cell(point)].add(vertex)
    shared = source.keys() & target.keys()
    mapping, corner_map, used = {}, {}, set()
    for v, coords in source.items():
        x, y = cell(next(iter(coords.values())))
        candidates = set().union(*(index.get((x+dx, y+dy), ())
                                   for dx in (-1, 0, 1) for dy in (-1, 0, 1)))
        matches = []
        for w in candidates:
            if ((v in a.active) != (w in b.active) or
                    ((v in shared or w in shared) and v != w) or len(coords) != len(target[w])):
                continue
            paired = {}
            for uv_id, point in coords.items():
                hits = [other for other, q in target[w].items() if abs(point - q) <= _UV_OVERLAP]
                if len(hits) != 1:
                    break
                paired[uv_id] = hits[0]
            if len(paired) == len(coords) and len(set(paired.values())) == len(coords):
                matches.append((w, paired))
                if len(matches) > 1:
                    return None
        if not matches or matches[0][0] in used:
            return None
        w, corner_map[v] = matches[0]
        mapping[v] = w
        used.add(w)
    identity = {v: v for v in target}
    target_corners = {v: {uv_id: uv_id for uv_id in coords} for v, coords in target.items()}
    if _uv_boundary(a, mapping, corner_map) == _uv_boundary(b, identity, target_corners):
        return mapping
    return None


def _uv_score(a, b, faces, mapping, aligned):
    """Prove per-island UV similarities for the proposed vertex/corner mapping."""
    pairs, reverse = {}, {}
    coords, face_ids, uv_edges = {}, {}, defaultdict(list)
    right_coords = {}
    for i, j in faces.items():
        target = dict(zip(b.faces[j], b.uv[j]))
        ids = []
        for v, (src_uv, p) in zip(a.faces[i], a.uv[i]):
            w = mapping[v]
            dst_uv, q = target[w]
            src_uv, dst_uv = (v, src_uv), (w, dst_uv)
            if pairs.setdefault(src_uv, dst_uv) != dst_uv or reverse.setdefault(dst_uv, src_uv) != src_uv:
                return None
            coords[src_uv], right_coords[src_uv] = p, q
            ids.append(src_uv)
        face_ids[i] = ids
        for k, uv_id in enumerate(ids):
            uv_edges[_edge(uv_id, ids[k - 1])].append(i)
    # Coordinates close in every corresponding corner are an exact overlap.
    if all(abs(coords[k] - right_coords[k]) <= _UV_OVERLAP for k in coords):
        return 0
    if not aligned:
        return None

    adjacency = defaultdict(list)
    for neighbors in uv_edges.values():
        if len(neighbors) == 2:
            i, j = neighbors
            adjacency[i].append(j)
            adjacency[j].append(i)
    unseen = set(faces)
    realigned = 0
    while unseen:
        first = unseen.pop()
        island, todo = set(), [first]
        while todo:
            face = todo.pop()
            island.update(face_ids[face])
            for other in adjacency[face]:
                if other in unseen:
                    unseen.remove(other)
                    todo.append(other)
        seed = min(island)
        p, q = coords[seed], right_coords[seed]
        if all(abs(coords[k] - right_coords[k]) <= _UV_OVERLAP for k in island):
            continue
        realigned += 1
        anchor = max(island, key=lambda k: (abs(coords[k] - p), k))
        baseline, target = coords[anchor] - p, right_coords[anchor] - q
        if abs(baseline) <= 1e-10 or abs(target) <= 1e-10:
            return None
        # Two positions or a collapsed UV line cannot prove a 2D island alignment.
        if max(abs(((coords[k] - p) / baseline).imag) for k in island) <= 1e-8:
            return None
        tolerance = max(1e-7, max(abs(right_coords[k] - q) for k in island) * 1e-5)
        direct, flipped = target / baseline, target / baseline.conjugate()
        if not (all(abs(q + (coords[k] - p) * direct - right_coords[k]) <= tolerance for k in island) or
                all(abs(q + (coords[k] - p).conjugate() * flipped - right_coords[k]) <= tolerance
                    for k in island)):
            return None
    return realigned


def _options(a, b, labels, mode, aligned=False):
    index = defaultdict(list)
    for ci, component in enumerate(b.components):
        for j in component:
            for ring in _rotations(b.faces[j]):
                index[len(component), tuple(labels[1][v] for v in ring)].append((ci, ring))
    options = []
    budget = max(100_000, len(a.faces) * 64)
    for si, component in enumerate(a.components):
        signatures = {i: (len(component), tuple(labels[0][v] for v in a.faces[i])) for i in component}
        seed = min(component, key=lambda i: len(index.get(signatures[i], ())))
        choices = []
        for ci, ring in index.get(signatures[seed], ()):
            if mode == "uv" and not aligned:
                j = b.by_face[_cycle(ring)]
                target_uv = dict(zip(b.faces[j], b.uv[j]))
                if any(abs(p - target_uv[w][1]) > _UV_OVERLAP for (_, p), w in zip(a.uv[seed], ring)):
                    continue
            budget -= len(component)
            if budget < 0:
                raise ValueError("重复面片候选过多，请缩小选区或补充可区分的参考区域")
            result = _walk(a, b, labels, seed, ring)
            if result is None:
                continue
            mapping, faces = result
            if {_edge(mapping[u], mapping[v]): count for (u, v), count in a.component_edges[si].items()
                    if u in mapping and v in mapping} != b.component_edges[ci]:
                continue
            if mode == "uv":
                score = _uv_score(a, b, faces, mapping, aligned)
                if score is None:
                    continue
            else:
                score = fsum(_distance2(a.points[v], b.points[w]) for v, w in mapping.items()
                             if v in a.active)
            choices.append((ci, score, mapping))
        if not choices:
            return None
        options.append(choices)
    return options


def _assign(options, epsilon):
    # First commit the independent components, then search only interacting choices.
    pending = []
    fixed, used = {}, set()
    for row in options:
        if len(row) == 1:
            ci, _, mapping = row[0]
            if ci in used:
                return None
            used.add(ci)
            fixed.update(mapping)
        else:
            pending.append(sorted(row, key=lambda entry: entry[1]))
    pending = [list(filter(lambda entry: entry[0] not in used, row)) for row in pending]
    if any(not row for row in pending):
        return None
    if len(pending) > 128:
        raise ValueError("重复面片过多，无法可靠区分，请缩小选区")
    pending.sort(key=len)
    minimum = [0.] * (len(pending) + 1)
    for i in range(len(pending) - 1, -1, -1):
        minimum[i] = minimum[i + 1] + pending[i][0][1]
    best, second, winner = inf, inf, None
    trials = 0

    def margin(score):
        return max(epsilon, score * 1e-8) if epsilon else 0.

    def walk(i, score, mappings):
        nonlocal best, second, winner, trials
        trials += 1
        if trials > 100_000:
            raise ValueError("配对候选过多，请缩小选区或补充可区分的参考区域")
        if best == second == minimum[0] or score + minimum[i] > min(second, best + margin(best)):
            return
        if i == len(pending):
            if score < best:
                best, second, winner = score, best, list(mappings)
            elif score < second:
                second = score
            return
        for ci, cost, mapping in pending[i]:
            if ci not in used:
                used.add(ci)
                mappings.append(mapping)
                walk(i + 1, score + cost, mappings)
                mappings.pop()
                used.remove(ci)

    walk(0, 0., [])
    if winner is None:
        return None
    if second <= best + margin(best):
        raise ValueError("存在多套同样合理的对应，请缩小选区或补充可区分的参考区域")
    for mapping in winner:
        fixed.update(mapping)
    return fixed


def connected_match(a, b, mode):
    if mode == "uv":
        direct = _direct_uv(a, b)
        if direct is not None:
            return direct
    if (len(a.points) != len(b.points) or len(a.components) != len(b.components) or
            Counter(map(len, a.faces)) != Counter(map(len, b.faces))):
        if mode == "uv":
            raise ValueError("重叠 UV 的顶点或接缝无法唯一对应，面连接也不足以验证对齐")
        raise ValueError("镜像两侧选区的顶点、面或连通片数量不相容")
    labels = _refine(a, b)
    options = _options(a, b, labels, mode)
    mapping = _assign(options, len(a.active) * 1e-10 if mode == "topology" else 0.) if options else None
    if mapping is None and mode == "uv":
        options = _options(a, b, labels, mode, aligned=True)
        mapping = _assign(options, 0.) if options else None
    if mapping is None:
        raise ValueError("UV 岛形状、接缝或位置无法验证对应" if mode == "uv" else "选区拓扑无法一一对应")
    if (len(mapping) != len(a.points) or len(set(mapping.values())) != len(b.points) or
            {_cycle(tuple(mapping[v] for v in face)) for face in a.faces} != b.by_face.keys() or
            {_edge(mapping[u], mapping[v]): n for (u, v), n in a.edges.items()} != b.edges):
        raise ValueError("无法核对全部选区面和边的对应")
    return mapping

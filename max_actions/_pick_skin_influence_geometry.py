"""Read the posed surface and select a Skin influence in Max 2020 / Python 2.7."""
from __future__ import division

import math

from max_actions.vertex_color import _ids


def active_skin(rt):
    """Return the live envelope-edit target, without requiring vertex selection."""
    if rt.getCommandPanelTaskMode() != rt.Name('modify') or rt.subObjectLevel != 1:
        return None
    selected = list(rt.selection)
    if len(selected) != 1:
        return None
    node = selected[0]
    skin = rt.modPanel.getCurrentObject()
    if skin is None or not rt.isKindOf(skin, rt.Skin) or skin not in node.modifiers:
        return None
    return node, skin


def _finite(value):
    return not (math.isnan(value) or math.isinf(value))


def _posed_surface(rt, node, skin):
    base = node.baseObject
    # Skin preserves the incoming index. Face equality and counts alone do
    # not establish this in the presence of arbitrary other modifiers.
    # Comparing different class wrappers in pymxs 2.7 can log a native '>' error.
    if (not (rt.isKindOf(base, rt.Editable_mesh) or rt.isKindOf(base, rt.Editable_Poly))
            or list(node.modifiers) != [skin] or list(rt.refs.dependentNodes(skin)) != [node]
            or not skin.enabled or not skin.enabledInViews):
        return None
    count = int(rt.skinOps.GetNumberVertices(skin, node=node))
    base_mesh = base.mesh
    posed = rt.snapshotAsMesh(node)
    try:
        if int(rt.getNumVerts(base_mesh)) != count or int(rt.getNumVerts(posed)) != count:
            return None
        face_count = int(rt.getNumFaces(base_mesh))
        if not face_count or face_count != int(rt.getNumFaces(posed)):
            return None
        get_faces, all_faces = rt.meshop.getFaces, rt.Name('all')
        base_faces = get_faces(base_mesh, all_faces)
        triangles = [tuple(int(v) for v in face) for face in get_faces(posed, all_faces)]
        if len(base_faces) != len(triangles) or any(
                tuple(base_face) != face or any(v < 1 or v > count for v in face)
                for base_face, face in zip(base_faces, triangles)):
            return None
        hidden = set(_ids(rt, rt.meshop.getHiddenFaces(posed)))
        points = [tuple(float(v) for v in point) for point in rt.meshop.getVerts(posed, all_faces)]
        if len(points) != count or not all(_finite(v) for point in points for v in point):
            return None
        return points, triangles, hidden
    finally:
        # Unlike snapshotAsMesh, base.mesh can wrap the live Editable Mesh.
        rt.delete(posed)


def _subtract(a, b):
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _hit(ray, backface_cull, points, triangles, hidden):
    # intersectRayEx can miss Editable Poly in Max 2020. Moller-Trumbore
    # intersects the same verified snapshot that supplies the Skin IDs.
    origin, direction = (tuple(float(value) for value in p) for p in (ray.pos, ray.dir))
    length = math.sqrt(_dot(direction, direction))
    if not length or not _finite(length) or not all(_finite(value) for value in origin):
        return None
    direction = tuple(value / length for value in direction)
    nearest_distance = float('inf')
    nearest = None
    for index, (a, b, c) in enumerate(triangles, 1):
        if index in hidden:
            continue
        first = points[a - 1]
        edge1, edge2 = _subtract(points[b - 1], first), _subtract(points[c - 1], first)
        cross = _cross(direction, edge2)
        determinant = _dot(edge1, cross)
        if determinant < 0. and backface_cull:
            continue
        if determinant ** 2 <= 1e-24 * _dot(edge1, edge1) * _dot(edge2, edge2):
            continue
        offset = _subtract(origin, first)
        u = _dot(offset, cross) / determinant
        if not -1e-8 <= u <= 1.00000001:
            continue
        cross = _cross(offset, edge1)
        v = _dot(direction, cross) / determinant
        if v < -1e-8 or u + v > 1.00000001:
            continue
        distance = _dot(edge2, cross) / determinant
        if 0. <= distance < nearest_distance:
            nearest_distance = distance
            nearest = (a, b, c), (1. - u - v, u, v)
    if nearest is None:
        return None
    vertices, bary = nearest
    bary = [max(0., min(1., value)) for value in bary]
    total = sum(bary)
    return vertices, [value / total for value in bary], nearest_distance


def _occluded(rt, node, ray, distance):
    # Skip the target itself and hidden geometry before intersection. Max
    # 2020's intersectRayScene also queries hidden nodes and can throw.
    for other in rt.geometry:
        if other == node or other.isHiddenInVpt:
            continue
        hit = rt.intersectRay(other, ray)
        if hit is None:
            continue
        other_distance = float(rt.distance(ray.pos, hit.pos))
        if _finite(other_distance) and other_distance < distance:
            return True
    return False


def _influence(rt, node, skin, vertices, bary):
    scores = {}
    ops = rt.skinOps
    count, bone, weight = ops.GetVertexWeightCount, ops.GetVertexWeightBoneID, ops.GetVertexWeight
    for vertex, factor in zip(vertices, bary):
        for slot in range(1, int(count(skin, vertex, node=node)) + 1):
            bone_id = int(bone(skin, vertex, slot, node=node))
            value = float(weight(skin, vertex, slot, node=node))
            if not _finite(value) or value < 0. or bone_id < 1:
                return None
            if value and factor:
                scores[bone_id] = scores.get(bone_id, 0.) + factor * value
    if not scores:
        return None
    maximum = max(scores.values())
    # Equal interpolated influences use the lower Skin system ID, with
    # room for float32 error in both the clicked barycentrics and weights.
    return min(bone for bone, value in scores.items() if maximum - value <= maximum * 1e-7)


def _surface_influence(rt, node, skin, ray):
    geometry = _posed_surface(rt, node, skin)
    if geometry is None:
        return None
    result = _hit(ray, node.backFaceCull, *geometry)
    if result is None:
        return None
    vertices, bary, distance = result
    if _occluded(rt, node, ray, distance):
        return None
    return _influence(rt, node, skin, vertices, bary)


def _ray_coordinates(ray, normal):
    origin, direction = tuple(ray.pos), tuple(ray.dir)
    depth = _dot(direction, normal)
    if abs(depth) < 1e-8:
        raise ValueError('Degenerate viewport ray')
    return origin, tuple(component / depth for component in direction)


def viewport_projector(ray, ray_x, ray_y, normal, step_x, step_y):
    """Measure a point's pixel offset using the viewport's own ray mapping."""
    if _dot(tuple(ray.dir), normal) < 0.:
        normal = tuple(-component for component in normal)
    origin, direction = _ray_coordinates(ray, normal)

    def axis(neighbor):
        other, slope = _ray_coordinates(neighbor, normal)
        offset = _subtract(other, origin)
        depth = _dot(offset, normal)
        intercept = _subtract(offset, tuple(depth * value for value in slope))
        return intercept, _subtract(slope, direction)

    def at_depth(intercept, slope, depth):
        return tuple(start + depth * change for start, change in zip(intercept, slope))

    horizontal, vertical = axis(ray_x), axis(ray_y)

    def project(point):
        offset = _subtract(tuple(point), origin)
        depth = _dot(offset, normal)
        if depth <= 0. or not _finite(depth):
            return None
        delta = _subtract(offset, tuple(depth * component for component in direction))
        u = at_depth(horizontal[0], horizontal[1], depth)
        v = at_depth(vertical[0], vertical[1], depth)
        uu, vv, uv = _dot(u, u), _dot(v, v), _dot(u, v)
        determinant = uu * vv - uv * uv
        if determinant <= 1e-12 * uu * vv:
            return None
        du, dv = _dot(delta, u), _dot(delta, v)
        return (step_x * (du * vv - dv * uv) / determinant,
                step_y * (dv * uu - du * uv) / determinant)

    return project


def _joint_influence(rt, skin, project):
    nearest = None
    for bone_id, bone in enumerate(rt.skinOps.GetBoneNodes(skin), 1):
        if bone is None or not rt.isValidNode(bone):
            continue
        offset = project(bone.pos)
        if offset is None:
            continue
        distance = offset[0] ** 2 + offset[1] ** 2
        candidate = distance, bone_id
        if distance <= 100. and (nearest is None or candidate < nearest):
            nearest = candidate
    return nearest[1] if nearest is not None else None


def pick(rt, node, skin, ray, project=None, feedback=None):
    """Pick an influence, giving projected pivots priority over the surface."""
    if active_skin(rt) != (node, skin) or node.isHiddenInVpt or not skin.enabled or not skin.enabledInViews:
        return None
    try:
        influence = _joint_influence(rt, skin, project) if project is not None else None
    except (AttributeError, RuntimeError, TypeError, ValueError):
        influence = None
    if influence is None:
        influence = _surface_influence(rt, node, skin, ray)
    if influence is None:
        return None
    changed = not rt.skinOps.isBoneSelected(skin, influence)
    if changed:
        rt.skinOps.SelectBone(skin, influence, node=node)
    if feedback is not None:
        feedback(influence, changed)
    return influence

"""Posed-ray Skin picker checks for a disposable Max 2020 process."""
from __future__ import division


def run(rt):
    from max_actions._pick_skin_influence_geometry import active_skin, pick

    assert rt.maxOps.isInNonInteractiveMode(), 'Use a disposable Max batch instance'
    rt.resetMaxFile(rt.Name('noPrompt'))
    ops = rt.skinOps
    point = rt.Point3
    direction = point(0, 0, -1)
    checks = []
    samples = {}

    def make_triangle(name, vertices):
        return rt.mesh(name=name, vertices=rt.Array(*(point(*row) for row in vertices)),
                       faces=rt.Array(point(1, 2, 3)))

    def activate(node, skin, level=1):
        rt.select(node)
        rt.setCommandPanelTaskMode(rt.Name('modify'))
        rt.modPanel.setCurrentObject(skin)
        rt.subObjectLevel = level

    def rows(node, skin):
        return [[(int(ops.GetVertexWeightBoneID(skin, v, i, node=node)),
                  float(ops.GetVertexWeight(skin, v, i, node=node)))
                 for i in range(1, int(ops.GetVertexWeightCount(skin, v, node=node)) + 1)]
                for v in (1, 2, 3)]

    def pose_ray(node, bary, offset=30.):
        pose = rt.snapshotAsMesh(node)
        try:
            location = sum((rt.getVert(pose, i) * factor for i, factor in enumerate(bary, 1)),
                           point(0, 0, 0))
        finally:
            rt.delete(pose)
        return rt.Ray(location + point(0, 0, offset), direction)

    for poly in (False, True):
        kind = 'poly' if poly else 'mesh'
        mesh = make_triangle('QzSkinPick_' + kind, ((0, 0, 0), (12, 0, 0), (0, 12, 0)))
        if poly:
            rt.convertToPoly(mesh)
        mesh.pos = point(5, 14, 3)
        skin = rt.Skin()
        rt.addModifier(mesh, skin)
        activate(mesh, skin, level=0)
        assert active_skin(rt) is None
        rt.subObjectLevel = 1
        assert active_skin(rt) == (mesh, skin)

        for index, name in enumerate(('Z_First_', 'A_Second_')):
            start = point(-6 + index * 19, -6, 0)
            bone = rt.boneSys.createBone(start, start + point(0, 0, 10), point(0, 1, 0))
            bone.name = name + kind
            ops.addBone(skin, bone, 1, node=mesh)
            bone.isHidden = True
        assert int(ops.GetListIDByBoneID(skin, 1)) == 2
        for vertex, first_weight in ((1, .875), (2, .125), (3, .625)):
            ops.ReplaceVertexWeights(skin, vertex, rt.Array(1, 2),
                                     rt.Array(first_weight, 1. - first_weight), node=mesh)
        ops.selectVertices(skin, rt.Array())
        assert not list(ops.getSelectedVertices(skin))
        original_weights = rows(mesh, skin)
        first_ray = pose_ray(mesh, (.8, .1, .1))
        second_ray = pose_ray(mesh, (.1, .85, .05))
        # Deform well past the original face edge, with a z displacement too.
        bone.pos = bone.pos + point(10., 0., 1.5)
        first_ray_posed = pose_ray(mesh, (.8, .1, .1))
        second_ray_posed = pose_ray(mesh, (.1, .85, .05))
        assert second_ray_posed.pos.x > second_ray.pos.x + 6.
        assert first_ray_posed.pos.x > first_ray.pos.x + 1.
        assert rows(mesh, skin) == original_weights
        found = [pick(rt, mesh, skin, ray) for ray in (first_ray_posed, second_ray_posed)]
        assert found == [1, 2], (kind, found, original_weights)
        assert int(ops.GetSelectedBone(skin)) == 2
        checks.append(kind + '_one_triangle_two_posed_hit_locations')

        interpolated = pose_ray(mesh, (.15, .40, .45))
        pose = rt.snapshotAsMesh(mesh)
        try:
            surface_point = interpolated.pos + direction * 30.
            nearest = min((1, 2, 3), key=lambda v: rt.distance(surface_point, rt.getVert(pose, v)))
        finally:
            rt.delete(pose)
        assert nearest == 3 and max(original_weights[nearest - 1], key=lambda row: row[1])[0] == 1
        assert pick(rt, mesh, skin, interpolated) == 2
        checks.append(kind + '_barycentric_winner_differs_from_nearest_vertex')

        # Choose a representable exact influence tie independently of native
        # world float32 tolerances, by using intrinsically equal vertex rows.
        for vertex in (1, 2, 3):
            ops.ReplaceVertexWeights(skin, vertex, rt.Array(1, 2), rt.Array(.5, .5), node=mesh)
        tie_ray = pose_ray(mesh, (.4, .45, .15))
        assert pick(rt, mesh, skin, tie_ray) == 1
        assert int(ops.GetSelectedBone(skin)) == 1
        checks.append(kind + '_equal_influences_choose_lowest_bone_id')
        for vertex, row in enumerate(original_weights, 1):
            ops.ReplaceVertexWeights(skin, vertex, rt.Array(*(b for b, _ in row)),
                                     rt.Array(*(w for _, w in row)), node=mesh)
        ops.selectVertices(skin, rt.Array(1))
        ops.SelectBone(skin, 2, node=mesh)
        selection = list(ops.getSelectedVertices(skin))
        assert pick(rt, mesh, skin, rt.Ray(point(-100, -100, 30), direction)) is None
        assert int(ops.GetSelectedBone(skin)) == 2
        blocker = make_triangle('QzSkinPick_Blocker', ((-10, 8, 12), (40, 8, 12), (-10, 50, 12)))
        assert pick(rt, mesh, skin, first_ray_posed) is None
        assert int(ops.GetSelectedBone(skin)) == 2
        blocker.isHidden = True
        assert pick(rt, mesh, skin, first_ray_posed) == 1
        assert int(ops.GetSelectedBone(skin)) == 1
        rt.delete(blocker)
        checks.append(kind + '_background_miss_and_visible_occlusion')

        if poly:
            rt.polyop.setHiddenFaces(mesh.baseObject, rt.Array(1))
        else:
            rt.meshop.setHiddenFaces(mesh.baseObject, rt.Array(1))
        rt.update(mesh)
        current_bone = int(ops.GetSelectedBone(skin))
        assert pick(rt, mesh, skin, second_ray_posed) is None
        assert int(ops.GetSelectedBone(skin)) == current_bone
        if poly:
            rt.polyop.setHiddenFaces(mesh.baseObject, rt.Array())
        else:
            rt.meshop.setHiddenFaces(mesh.baseObject, rt.Array())
        rt.update(mesh)
        checks.append(kind + '_hidden_face_is_a_miss')

        modifier = rt.Bend()
        rt.addModifier(mesh, modifier)
        activate(mesh, skin)
        assert active_skin(rt) == (mesh, skin)
        selected_bone = int(ops.GetSelectedBone(skin))
        assert pick(rt, mesh, skin, second_ray_posed) is None
        assert int(ops.GetSelectedBone(skin)) == selected_bone
        rt.deleteModifier(mesh, modifier)
        activate(mesh, skin)
        assert rows(mesh, skin) == original_weights
        assert list(ops.getSelectedVertices(skin)) == selection
        assert list(rt.selection) == [mesh]
        checks.append(kind + '_unverified_stack_is_a_miss_and_weight_data_preserved')
        samples[kind] = dict(without_pose=list(second_ray.pos), posed=list(second_ray_posed.pos),
                             before=original_weights, after=rows(mesh, skin), vertex_selection=selection)
        rt.resetMaxFile(rt.Name('noPrompt'))
    return dict(ok=True, checks=checks, posed_samples=samples)

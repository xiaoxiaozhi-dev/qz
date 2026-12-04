"""Run with tests/run_maya_native.py in an isolated Maya 2024 session."""


def run():
    from array import array
    from statistics import median
    from maya import cmds
    from maya.api import OpenMaya as om
    from maya_actions import skin_weight_clipboard as action

    values = array("d", [-6.43e-9, .25, .75000000643, .1, .2, .7])
    action._validate_native(values, 3, [10, 20])
    assert values[0] == 0 and abs(sum(values[:3]) - 1) < 1e-15
    assert list(values[3:]) == [.1, .2, .7]
    for value in (-1e-3, float("nan"), float("inf")):
        try:
            action._validate_native(array("d", [value, 1.]), 2, [37])
        except ValueError as exc:
            assert "37" in str(exc)
        else:
            raise AssertionError("invalid native weight was accepted")

    cmds.file(new=True, force=True)

    def mesh(name, prefix):
        node = cmds.polyPlane(name=name, sx=2, sy=1)[0]
        bones = []
        for i in range(2):
            cmds.select(clear=True)
            bones.append(cmds.joint(name=prefix + str(i), position=(i, 0, 0)))
        skin = cmds.skinCluster(bones, node, tsb=True)[0]
        return node, bones, skin

    def set_rows(obj, bones, skin, component, value):
        cmds.skinPercent(skin, obj + ".vtx[" + component + "]",
                         transformValue=[(bones[0], value), (bones[1], 1 - value)])

    def rows(obj, bones, skin):
        return [round(cmds.skinPercent(skin, f"{obj}.vtx[{i}]", q=True, transform=bones[0]), 6)
                for i in range(6)]

    source, source_bones, source_skin = mesh("source", "a")
    target, target_bones, target_skin = mesh("destination", "b")
    set_rows(source, source_bones, source_skin, "*", 0)
    for i in ("0", "5"):
        set_rows(source, source_bones, source_skin, i, 1)
    cmds.select([source + ".vtx[0]", source + ".vtx[5]"], replace=True)
    assert action.skin_weight_clipboard("copy")["vertices"] == 2
    set_rows(source, source_bones, source_skin, "0", 0)
    for obj, bones, skin in ((source, source_bones, source_skin), (target, target_bones, target_skin)):
        set_rows(obj, bones, skin, "1", .25)
        cmds.select(obj + ".vtx[1]", replace=True)
        selection = cmds.ls(selection=True, long=True)
        nodes = set(cmds.ls(long=True))
        before = rows(obj, bones, skin)
        assert action.skin_weight_clipboard("paste")["vertices"] == 1
        before[1] = 1.
        assert rows(obj, bones, skin) == before
        assert cmds.ls(selection=True, long=True) == selection
        assert set(cmds.ls(long=True)) == nodes, (set(cmds.ls(long=True)) - nodes, nodes - set(cmds.ls(long=True)))

    previous_write = action._write
    set_rows(target, target_bones, target_skin, "1", .25)
    selection = cmds.ls(selection=True, long=True)
    nodes = set(cmds.ls(long=True))
    before = rows(target, target_bones, target_skin)
    calls = []

    def fail_once(target_mesh, ids, values):
        previous_write(target_mesh, ids, values)
        if target_mesh.skin == target_skin and not calls:
            calls.append(True)
            raise RuntimeError("simulated final write failure")

    action._write = fail_once
    try:
        try:
            action.skin_weight_clipboard("paste")
        except RuntimeError as exc:
            assert "simulated final write" in str(exc)
        else:
            raise AssertionError("write failure was not propagated")
    finally:
        action._write = previous_write
    assert rows(target, target_bones, target_skin) == before
    assert cmds.ls(selection=True, long=True) == selection
    assert set(cmds.ls(long=True)) == nodes

    # A dense target midpoint should interpolate the sparse source surface.
    coarse = cmds.polyPlane(name="coarse", sx=1, sy=1)[0]
    coarse_skin = cmds.skinCluster(source_bones, coarse, tsb=True)[0]
    for i in range(4):
        x = cmds.pointPosition(f"{coarse}.vtx[{i}]", world=True)[0]
        set_rows(coarse, source_bones, coarse_skin, str(i), float(x < 0))
    cmds.select(coarse + ".vtx[*]", replace=True)
    action.skin_weight_clipboard("copy")
    set_rows(target, target_bones, target_skin, "*", .25)
    cmds.select(target + ".vtx[1]", replace=True)
    selection = cmds.ls(selection=True, long=True)
    nodes = set(cmds.ls(long=True))
    action.skin_weight_clipboard("paste")
    assert rows(target, target_bones, target_skin) == [.25, .5, .25, .25, .25, .25]

    # If Maya leaves the temporary rows empty, the real target remains intact.
    native = cmds.copySkinWeights
    cmds.copySkinWeights = lambda **params: None
    try:
        try:
            action.skin_weight_clipboard("paste")
        except ValueError as exc:
            assert "未为全部目标顶点生成有效权重" in str(exc)
        else:
            raise AssertionError("empty native result was not rejected")
    finally:
        cmds.copySkinWeights = native
    assert rows(target, target_bones, target_skin) == [.25, .5, .25, .25, .25, .25]
    assert cmds.ls(selection=True, long=True) == selection
    assert set(cmds.ls(long=True)) == nodes

    # Compare face, edge and mixed regions against their exact vertex sets.
    for region in (["f[0]"], ["e[0]"], ["f[0]", "e[0]", "vtx[0]"]):
        def components(obj):
            return [f"{obj}.{part}" for part in region]

        def converted(obj):
            return set(cmds.ls(cmds.polyListComponentConversion(components(obj), toVertex=True), flatten=True))

        expected = converted(target)
        set_rows(source, source_bones, source_skin, "*", .8)
        set_rows(target, target_bones, target_skin, "*", .25)
        cmds.select(components(source), replace=True)
        selection = cmds.ls(selection=True, long=True)
        assert action.skin_weight_clipboard("copy")["vertices"] == len(converted(source))
        assert cmds.ls(selection=True, long=True) == selection
        cmds.select(components(target), replace=True)
        selection = cmds.ls(selection=True, long=True)
        assert action.skin_weight_clipboard("paste")["vertices"] == len(expected)
        assert cmds.ls(selection=True, long=True) == selection
        assert rows(target, target_bones, target_skin) == [
            .8 if f"{target}.vtx[{i}]" in expected else .25 for i in range(6)]

    cmds.select([source + ".f[0]", target + ".e[0]"], replace=True)
    selection = cmds.ls(selection=True, long=True)
    before = rows(target, target_bones, target_skin)
    for op in ("copy", "paste"):
        try:
            action.skin_weight_clipboard(op)
        except ValueError as exc:
            assert "一次只选择一个" in str(exc)
        else:
            raise AssertionError("cross-mesh component selection was accepted")
        assert cmds.ls(selection=True, long=True) == selection
        assert rows(target, target_bones, target_skin) == before

    perf_source = cmds.polyPlane(name="perfSource", sx=99, sy=99)[0]
    perf_target = cmds.polyPlane(name="perfTarget", sx=99, sy=99)[0]
    for obj, bones in ((perf_source, source_bones), (perf_target, target_bones)):
        skin = cmds.skinCluster(bones, obj, tsb=True)[0]
        set_rows(obj, bones, skin, "*", .8 if obj == perf_source else .25)
    perf_shape = cmds.listRelatives(perf_target, shapes=True, noIntermediate=True, fullPath=True)[0]
    perf_mesh = action._Mesh(perf_shape)
    vertex_ids = list(range(10000))
    before = perf_mesh.read(vertex_ids)

    def modes(obj):
        return dict(vertex=[obj + ".vtx[*]"], edge=[obj + ".e[*]"], face=[obj + ".f[*]"],
                    mixed=[obj + ".f[*]", obj + ".e[0]", obj + ".vtx[0]"])

    timings = {key: {"copy": [], "paste": []} for key in modes(perf_source)}
    for _ in range(3):
        for mode, log in timings.items():
            for op, obj in (("copy", perf_source), ("paste", perf_target)):
                if op == "paste":
                    perf_mesh.write(vertex_ids, before)
                cmds.select(modes(obj)[mode], replace=True)
                assert action._selected(om)[1] == vertex_ids
                selection = cmds.ls(selection=True, long=True)
                result = action.skin_weight_clipboard(op)
                assert result["vertices"] == 10000
                assert cmds.ls(selection=True, long=True) == selection
                if op == "paste":
                    assert all(abs(value - (.8 if i % 2 == 0 else .2)) < 1e-9
                               for i, value in enumerate(perf_mesh.read(vertex_ids)))
                log[op].append(result["elapsed_seconds"])
    stats = {key: {op: round(median(values), 5) for op, values in log.items()}
             for key, log in timings.items()}

    posed_source = cmds.polyPlane(name="posedSource", sx=1, sy=1)[0]
    posed_target = cmds.polyPlane(name="posedTarget", sx=2, sy=1)[0]
    for bones in (source_bones, target_bones):
        cmds.xform(bones[1], ws=True, translation=(10, 0, 0))
    for obj in (posed_source, posed_target):
        cmds.move(3, 0, 0, obj)
    s_skin = cmds.skinCluster(source_bones, posed_source, tsb=True)[0]
    t_skin = cmds.skinCluster(target_bones, posed_target, tsb=True)[0]
    for i in range(4):
        x = cmds.pointPosition(f"{posed_source}.vtx[{i}]", world=True)[0]
        set_rows(posed_source, source_bones, s_skin, str(i), float(x < 3))
    for bone in source_bones:
        cmds.move(1, 0, 0, bone, relative=True, worldSpace=True)
    for bone in target_bones:
        cmds.move(.1, 0, 0, bone, relative=True, worldSpace=True)
    transforms = [cmds.xform(bone, q=True, ws=True, matrix=True) for bone in source_bones + target_bones]

    for mode, wanted in (("current", 1.), ("bind", .5)):
        set_rows(posed_target, target_bones, t_skin, "*", .25)
        cmds.select(posed_source + ".vtx[*]", replace=True)
        action.skin_weight_clipboard("copy", mode)
        x = action._clipboard["points"][0][0]
        assert abs(x - (3.5 if mode == "current" else 2.5)) < 1e-6, x
        cmds.select(posed_target + ".vtx[1]", replace=True)
        target_mesh, selected = action._selected(om)
        x = action._points(target_mesh, selected, mode=mode)[0][0]
        assert abs(x - (3.1 if mode == "current" else 3.)) < 1e-6, x
        selection = cmds.ls(sl=True, long=True)
        other_mode = "bind" if mode == "current" else "current"
        try:
            action.skin_weight_clipboard("paste", other_mode)
        except ValueError as exc:
            assert "重新复制" in str(exc)
        else:
            raise AssertionError("mismatching clipboard pose was accepted")
        assert rows(posed_target, target_bones, t_skin) == [.25] * 6
        action.skin_weight_clipboard("paste", mode)
        actual = rows(posed_target, target_bones, t_skin)
        assert actual == [.25, wanted, .25, .25, .25, .25], (mode, actual)
        assert cmds.ls(sl=True, long=True) == selection
        assert [cmds.xform(bone, q=True, ws=True, matrix=True)
                for bone in source_bones + target_bones] == transforms

    pose_times = {mode: {"copy": [], "paste": []} for mode in ("current", "bind")}
    for iteration in range(5):
        order = ("current", "bind") if iteration % 2 == 0 else ("bind", "current")
        for mode in order:
            perf_mesh.write(vertex_ids, before)
            for op, obj in (("copy", perf_source), ("paste", perf_target)):
                cmds.select(obj + ".vtx[*]", replace=True)
                result = action.skin_weight_clipboard(op, mode)
                assert result["vertices"] == 10000
                pose_times[mode][op].append(result["elapsed_seconds"])
            assert all(abs(value - (.8 if i % 2 == 0 else .2)) < 1e-9
                       for i, value in enumerate(perf_mesh.read(vertex_ids)))
    pose_stats = {key: {op: round(median(values), 5) for op, values in log.items()}
                  for key, log in pose_times.items()}
    return dict(ok=True, same_mesh=True, cross_mesh=True, stored_source=True, rollback=True,
                surface_interpolation=True, empty_native_result_rejected=True, component_modes=stats,
                posed_matching=True, pose_times=pose_stats)

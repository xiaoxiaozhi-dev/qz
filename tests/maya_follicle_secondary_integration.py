"""Isolated Maya checks for ordinary appends and post-skin follicle controls."""
import math
import os


def run():
    from maya import cmds as c
    from maya.api import OpenMaya as om, OpenMayaAnim as oma
    from maya_bridge import server

    assert c.about(batch=True) and os.environ.get("QZ_NATIVE_TOKEN")
    assert "follicle_patch" in server.reload_actions()
    c.file(new=True, force=True)
    c.currentUnit(linear="cm", angle="deg")
    c.undoInfo(state=True)
    checks = []

    def create(selection, operation="secondary", **kwargs):
        c.select(selection, replace=True)
        response = server.dispatch("follicle_patch", operation=operation, **kwargs)
        assert response["ok"] and response["data"]["count"], response
        return response["data"]

    def reject(selection, operation="secondary", **kwargs):
        c.select(selection, replace=True)
        c.flushUndo()
        before = (c.ls(sl=True, long=True), set(c.ls(long=True)))
        response = server.dispatch("follicle_patch", operation=operation, **kwargs)
        assert response["ok"] and response["data"].get("warning"), response
        assert c.undoInfo(q=True, undoQueueEmpty=True)
        assert (c.ls(sl=True, long=True), set(c.ls(long=True))) == before
        return response["data"]["warning"]

    def close(x, y):
        assert math.dist(x, y) < 1e-5, (x, y)

    def pos(n):
        return c.xform(n, q=True, ws=True, t=True)

    def snapshot(skin):
        fn = oma.MFnSkinCluster(om.MSelectionList().add(skin).getDependNode(0))
        path = fn.getPathAtIndex(0)
        selection = om.MFnSingleIndexedComponent()
        comp = selection.create(om.MFn.kMeshVertComponent)
        selection.addElements(range(om.MFnMesh(path).numVertices))
        weights, n = fn.getWeights(path, comp)
        rows = {p.partialPathName(): list(weights)[i::n] for i, p in enumerate(fn.influenceObjects())}
        return rows, list(fn.getBlendWeights(path, comp))

    def history(mesh):
        return [n for n in c.listHistory(mesh, pruneDagObjects=True) if c.nodeType(n) == "skinCluster"]

    def fail_after_write(selection, operation, name, plug):
        c.select(selection)
        previous = (set(c.ls(long=True)), c.ls(sl=True, long=True))
        original = c.connectAttr

        def fail(src, dst, **kw):
            if plug in dst:
                raise RuntimeError("test failure")
            return original(src, dst, **kw)

        c.connectAttr = fail
        try:
            result = server.dispatch("follicle_patch", operation=operation, name=name)
        finally:
            c.connectAttr = original
        assert not result["ok"] and "test failure" in result["error"], result
        assert previous == (set(c.ls(long=True)), c.ls(sl=True, long=True))

    ball = c.polySphere(name="ball", sx=12, sy=6, ch=False)[0]
    v = ball + ".vtx[35]"
    reject(v)
    c.createNode("transform", name="brow_grp")
    first = create(v, "create", name="brow")
    assert first["group"] == "brow01_grp" and not first["appended"]
    assert c.getAttr(first["group"] + ".inheritsTransform")
    added = create(v, "create", name="brow")
    assert added["appended"]
    assert added["group"] == "|brow01_grp" and added["patch"].endswith("|brow02_patch")
    c.undo()
    assert c.objExists(first["patch"]) and not c.objExists(added["patch"])
    c.redo()
    assert c.objExists(added["patch"])
    fail_after_write(v, "create", "brow", ".inputMesh")
    # Simulate two matching groups from an older scene.
    second = c.duplicate(first["group"], name="brow02_grp", parentOnly=True)[0]
    text = reject(v, "create", name="brow")
    assert first["group"] in text and second in text
    assert create(v, "create", name=second)["group"] == "|" + second
    checks.append("ordinary_append_resolve_ambiguity_rollback")
    old = create(v, "create", name="old")
    create([v, ball + ".vtx[0]"], "create", name="old", mode="each")
    numbered = c.createNode("transform", name="old01_grp")
    c.parent("old01_patch", "old01_follicle", "old02_patch", "old02_follicle", numbered, relative=True)
    c.deleteAttr(old["group"] + ".qzPatchName")
    reject(v, "create", name="old")
    legacy = create(v, "create", name="old01_grp")
    assert legacy["patch"] == "|old01_grp|old03_patch"
    checks.append("legacy_group_by_live_connection")

    a, b = [c.createNode("joint", name=n) for n in ("driverA", "driverB")]
    c.move(10, 2, 3, ball)
    c.rotate(0, 30, 0, ball)
    c.setAttr(ball + ".scale", 1.2, 1.2, 1.2)
    main = c.skinCluster(a, b, ball, toSelectedBones=True, skinMethod=2)[0]
    c.skinPercent(main, ball + ".vtx[*]", transformValue=[(a, .5), (b, .5)])
    for i in range(16):
        c.skinPercent(main, f"{ball}.vtx[{i}]", transformValue=[(a, i/16), (b, 1-i/16)])
        c.setAttr(f"{main}.blendWeights[{i}]", i/20)
    c.setAttr(main + ".blendWeights[35]", .4)
    c.skinPercent(main, ball + ".vtx[59]", transformValue=[(a, 1.), (b, 0.)])
    c.setAttr(a + ".liw", 1)
    before = snapshot(main)
    original = pos(ball + ".vtx[*]")
    reject(ball)
    other = c.polyPlane(ch=False)[0]
    reject([v, other + ".vtx[0]"])
    checks.append("missing_skin_objects_mixed_meshes_rejected")
    result = create([v, ball + ".vtx[59]"], mode="each")
    layer = result["secondary_skin"]
    assert not result["appended"] and history(ball) == [layer, main]
    assert not c.getAttr("sec_grp.inheritsTransform")
    assert not c.getAttr("sec_patch_grp.inheritsTransform")
    assert not c.listConnections("sec_grp.scale", source=True, destination=False)
    for i in (1, 2):
        assert c.isConnected("sec_grp.scale", f"sec0{i}_ctrl_grp.scale")
        assert c.getAttr(f"sec0{i}_jnt.radius") == 1.0
        assert not c.getAttr(f"sec0{i}_follicleShape.visibility")
        assert c.getAttr(f"sec0{i}_follicleShape.isHistoricallyInteresting") == 0
        assert c.ls(f"sec0{i}_follicleShape", f"sec0{i}_ctrlShape", visible=True) == [f"sec0{i}_ctrlShape"]
    assert c.ls(sl=True) == result["controllers"]
    assert snapshot(main) == before and c.getAttr(a + ".liw")
    close(pos(ball + ".vtx[*]"), original)
    weights = snapshot(layer)[0]
    assert set(weights["sec_base_jnt"]) == {1.}
    assert all(set(weights["sec0%d_jnt" % i]) == {0.} for i in (1, 2))
    assert c.getAttr("sec01_ctrlShape.isHistoricallyInteresting") == 0
    assert c.listRelatives("sec01_jnt", parent=True) == ["sec01_ctrl"]
    close(c.getAttr("sec01_jnt.jointOrient")[0], [0, 0, 0])
    close(pos("sec01_ctrl"), pos(v))
    c.undo()
    assert history(ball) == [main] and not c.objExists(result["group"])
    assert snapshot(main) == before and c.getAttr(a + ".liw")
    c.redo()
    assert history(ball) == [layer, main] and snapshot(layer)[0] == weights
    assert c.isConnected("sec_grp.scale", "sec01_ctrl_grp.scale")
    checks.append("one_layer_neutral_zero_weight_initial_undo_redo")

    def check_sample(prefix, ids):
        patch = prefix + "_patch"
        skin, = history(patch)
        assert c.getAttr(skin + ".skinningMethod") == 2
        rows, dq = snapshot(skin)
        for joint, row in before[0].items():
            average = sum(row[i] for i in ids) / len(ids)
            close(rows.get(joint, [0]*4), [average]*4)
        close(dq, [sum(before[1][i] for i in ids)/len(ids)]*4)
        assert not set(rows) - {a, b}

    check_sample("sec01", [35])
    check_sample("sec02", [59])
    checks.append("four_equal_corners_blended_skin_and_single_influence")
    c.setAttr(b + ".rz", 90)
    pose = pos(ball + ".vtx[*]")
    center = pos(v)
    close(pos("sec01_ctrl"), center)
    c.skinPercent(layer, v, transformValue=[("sec_base_jnt", .7), ("sec01_jnt", .3)])
    c.skinPercent(layer, ball + ".vtx[47]", transformValue=[("sec_base_jnt", 0), ("sec01_jnt", 1)])
    close(pos(ball + ".vtx[*]"), pose)
    c.setAttr("sec01_ctrl.tz", 1.)
    assert abs(math.dist(center, pos(v)) - .3) < 1e-5
    pushed = pos(ball + ".vtx[*]")
    painted = snapshot(layer)[0]
    c.rename("sec_grp", "rigRenamed")
    layer = c.rename(layer, "layerRenamed")
    fail_after_write(v, "secondary", "sec", ".bindPreMatrix[")
    assert snapshot(layer)[0] == painted and c.getAttr(a + ".liw")
    check = create(v)
    assert check["secondary_skin"] == layer and check["appended"]
    assert check["group"] == "rigRenamed"
    assert c.isConnected("rigRenamed.scale", "sec03_ctrl_grp.scale")
    assert history(ball) == [layer, main] and c.getAttr(a + ".liw")
    assert snapshot(layer)[0] == dict(painted, sec03_jnt=[0.]*len(painted["sec_base_jnt"]))
    close(pos(ball + ".vtx[*]"), pushed)
    close(pos("sec03_ctrl"), center)
    check_sample("sec03", [35])
    c.undo()
    assert not c.objExists("sec03_jnt") and snapshot(layer)[0] == painted
    close(pos(ball + ".vtx[*]"), pushed)
    c.redo()
    assert c.objExists("sec03_jnt")
    close(pos(ball + ".vtx[*]"), pushed)
    checks.append("posed_append_after_paint_rename_restore_undo_redo")
    c.setAttr("sec01_ctrl.tz", 0.)
    close(pos(ball + ".vtx[*]"), pose)
    for attr, value, reset in [("rx", 35., 0.), ("scale", (1.4, 1.4, 1.4), (1., 1., 1.))]:
        c.setAttr("sec01_ctrl." + attr, *(value if isinstance(value, tuple) else (value,)))
        assert math.dist(pos(ball + ".vtx[*]"), pose) > .01
        c.setAttr("sec01_ctrl." + attr, *(reset if isinstance(reset, tuple) else (reset,)))
        close(pos(ball + ".vtx[*]"), pose)
    c.setAttr(b + ".rz", 0)
    close(pos("sec03_ctrl"), pos(v))
    close(pos(ball + ".vtx[*]"), original)
    checks.append("post_skin_translate_rotate_scale_and_reset")

    fn = om.MFnMesh(om.MSelectionList().add(ball + "Shape").getDagPath(0))
    edge, face = fn.getEdgeVertices(0), fn.getPolygonVertices(0)
    create([ball + ".e[0]", ball + ".f[0]"], mode="each", name="lip")
    check_sample("lip01", edge)
    check_sample("lip02", face)
    create([ball + ".f[0]", ball + ".f[1]"], name="cheek")
    check_sample("cheek01", set(face) | set(fn.getPolygonVertices(1)))
    assert snapshot(main) == before and c.getAttr(a + ".liw")
    assert not c.cycleCheck(all=True, list=True)
    checks.append("edge_face_unique_whole_no_feedback")
    c.skinCluster(a, other, toSelectedBones=True)
    another = create(other + ".vtx[0]")
    assert not another["appended"] and another["secondary_skin"] != layer
    assert history(ball) == [layer, main]
    base = "sec_base_jnt.worldInverseMatrix[0]"
    c.disconnectAttr(base, layer + ".bindPreMatrix[0]")
    reject(v)
    c.connectAttr(base, layer + ".bindPreMatrix[0]")
    c.disconnectAttr(layer + ".message", "rigRenamed.qzSecLayer")
    reject(v)
    checks.append("independent_models_damaged_link_no_write")

    for method in (0, 1):
        c.file(new=True, force=True)
        c.namespace(add="char")
        c.namespace(set="char")
        a, b = [c.createNode("joint", name=n) for n in ("A", "B")]
        mesh = c.polyPlane(sx=1, sy=1, ch=False)[0]
        main = c.skinCluster(a, b, mesh, toSelectedBones=True, skinMethod=method)[0]
        c.skinPercent(main, mesh + ".vtx[*]", transformValue=[(a, .25), (b, .75)])
        c.setAttr(b + ".rz", 45)
        v = mesh + ".vtx[3]"
        at_pose = pos(v)
        result = create(v)
        close(pos(result["controllers"][0]), at_pose)
        patch_skin, = history(result["patch"])
        assert c.getAttr(patch_skin + ".skinningMethod") == method
        close(snapshot(patch_skin)[0][a], [.25]*4)
        assert create(v)["appended"]
        c.setAttr(b + ".rz", 0)
        close(pos("char:sec02_ctrl"), pos(v))
        assert not c.cycleCheck(all=True, list=True)
        checks.append("namespaced_linear" if not method else "namespaced_dq")

    # A user can organize the root under the global control and constrain its
    # scale once. Compare with a copy that has only the primary skin.
    c.file(new=True, force=True)
    top = c.createNode("transform", name="top_grp")
    ring = c.circle(name="global_ctrl", ch=False)[0]
    c.parent(ring, top, relative=True)
    joints = [c.createNode("joint", name=n, parent=ring) for n in ("A", "B")]
    ball = c.polySphere(sx=12, sy=6, ch=False)[0]
    primary = c.duplicate(ball, name="onlyPrimary")[0]
    for mesh in (ball, primary):
        skin = c.skinCluster(joints, mesh, toSelectedBones=True)[0]
        c.skinPercent(skin, mesh + ".vtx[*]", transformValue=list(zip(joints, (.6, .4))))
    result = create(ball + ".vtx[35]", size=.25)
    root, ctrl = result["group"], result["controllers"][0]
    for index, weight in ((35, 1.), (47, .3)):
        c.skinPercent(result["secondary_skin"], f"{ball}.vtx[{index}]",
                      transformValue=[("sec_base_jnt", 1-weight), ("sec01_jnt", weight)])
    c.parent(root, ring, relative=True)
    c.scaleConstraint(ring, root, maintainOffset=False)

    def radius(node):
        return math.dist(pos(node + ".cv[0]"), pos(node))

    initial = radius(ctrl)
    c.setAttr(ring + ".translate", 4., .28, -1.2)
    c.setAttr(ring + ".rz", 40.)
    c.setAttr(joints[1] + ".rz", 65.)
    for scale, parent_scale in ((.5, 1.), (.8, 2.), (2., 1.)):
        c.setAttr(top + ".scale", *([parent_scale] * 3))
        c.setAttr(ring + ".scale", *([scale] * 3))
        expected = scale * parent_scale
        close(pos(ctrl), pos(primary + ".vtx[35]"))
        close(pos(ball + ".vtx[*]"), pos(primary + ".vtx[*]"))
        close(c.getAttr(ctrl + ".scale")[0], [1.] * 3)
        assert all(c.getAttr(ctrl + ".s" + axis, settable=True) for axis in "xyz")
        assert abs(radius(ctrl) / initial - expected) < 1e-5
        c.setAttr(ctrl + ".tz", 1.)
        for index, weight in ((35, 1.), (47, .3)):
            vertex = f".vtx[{index}]"
            delta = math.dist(pos(ball + vertex), pos(primary + vertex))
            assert abs(delta - weight * expected) < 1e-5, (delta, weight, expected)
        c.setAttr(ctrl + ".tz", 0.)
    checks.append("global_scale_once_control_size_and_weighted_displacement")

    added = create(ball + ".vtx[47]", size=.25)
    assert added["appended"] and added["secondary_skin"] == result["secondary_skin"]
    extra = added["controllers"][0]

    def check_append():
        assert c.isConnected(root + ".scale", "sec02_ctrl_grp.scale")
        assert c.getAttr("sec02_jnt.radius") == 1.0
        assert not c.getAttr("sec02_follicleShape.visibility")
        assert c.getAttr("sec02_follicleShape.isHistoricallyInteresting") == 0
        close(pos(extra), pos(primary + ".vtx[47]"))
        assert abs(radius(extra) - radius(ctrl)) < 1e-5
        close(pos(ball + ".vtx[*]"), pos(primary + ".vtx[*]"))

    check_append()
    c.undo()
    assert not c.objExists(extra) and c.isConnected(root + ".scale", "sec01_ctrl_grp.scale")
    c.redo()
    check_append()
    c.setAttr(ring + ".scale", 1., 1., 1.)
    check_append()
    assert not c.cycleCheck(all=True, list=True)
    checks.append("append_under_scaled_root_undo_redo_and_reset")
    return {"ok": True, "checks": checks}

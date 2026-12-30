"""Maya-native acceptance of indexed weight preflight and rollback."""
from pathlib import Path
import struct
import tempfile
from unittest.mock import patch


def run():
    from maya import cmds
    from maya.api import OpenMaya as om
    from maya_actions import skin_weights_receive_transfer as action
    from maya_actions.skin_weights import _Mesh
    from maya_bridge import ACTIONS

    assert ACTIONS["skin_weights_target_transfer"] is action.target_transfer
    assert ACTIONS["skin_weights_receive_transfer"] is action.receive_transfer
    cmds.file(new=True, force=True)
    cmds.currentUnit(linear="m")
    cmds.upAxis(axis="y", rotateView=False)

    names = ["left elbow", "leg.01", "骨骼"]
    bones = [cmds.createNode("joint", name=name) for name in
             ("leftFBXASC032elbow", "legFBXASC04601",
              "FBXASC233FBXASC170FBXASC168FBXASC233FBXASC170FBXASC188", "extra")]
    cmds.xform(bones[1], ws=True, translation=(1, 0, 0))
    cmds.xform(bones[2], ws=True, translation=(0, 1, 0))
    node = cmds.createNode("transform", name="transferTarget")
    selection = om.MSelectionList()
    selection.add(node)
    raw = [(0., 0., 0.), (43., 9., 2.), (36., 39., 17.), (-5., 29., -12.), (-10., -5., 51.)]
    shape = om.MFnMesh().create([om.MPoint(*p) for p in raw], [4, 3], [0, 1, 2, 3, 0, 3, 4],
                               parent=selection.getDependNode(0))
    path = om.MFnDagNode(shape).fullPathName()
    cmds.xform(node, ws=True, translation=(1.2, .25, -.37))
    skin = cmds.skinCluster(bones, path, tsb=True, normalizeWeights=1)[0]
    mesh = _Mesh(path)
    ids = list(range(5))
    original = [.15, .1, .25, .5] * 5
    mesh.write(ids, original)
    mesh.fn.setBlendWeights(mesh.path, mesh.component(ids), om.MDoubleArray([.2, .3, .4, .5, .6]))
    row_weights = [.25, .5, .25, .125, .0, .875, .2, .4, .4, .1, .2, .3, .0, .7, .3]
    meta = dict(mesh="asymmetric source", name=node, vertices=5, bone_names=names, skinning_method=0)

    def pack(path, values):
        path.write_bytes(struct.pack(f"<{len(values)}d", *values))

    def read():
        return list(_Mesh(path).read(ids))

    def blend_values():
        target_mesh = _Mesh(path)
        return list(target_mesh.fn.getBlendWeights(target_mesh.path, target_mesh.component(ids)))

    def identify(source=meta):
        return action.target_transfer(source, follow_source_skinning=True)

    def reject(directory, target, source=meta, *, expected):
        before = read(), blend_values(), cmds.getAttr(skin + ".skinningMethod")
        try:
            action.receive_transfer(str(directory), source, target)
        except (ValueError, RuntimeError) as exc:
            assert expected in str(exc), str(exc)
        else:
            raise AssertionError("invalid transfer was accepted")
        assert (read(), blend_values(), cmds.getAttr(skin + ".skinningMethod")) == before

    cmds.select(bones[-1], replace=True)
    before_selection = cmds.ls(selection=True, long=True)
    with tempfile.TemporaryDirectory(prefix="qz-skin-transfer-") as folder:
        directory = Path(folder)
        weight_file = directory / "mesh-0.weights"
        pack(weight_file, row_weights)
        cmds.setAttr(skin + ".skinningMethod", 2, lock=True)
        identity = identify()
        assert identity["name"] == node and len(identity["bones"]) == 4 and identity["skinning_method"] == 2
        old_settings = mesh.settings()
        old_dq = list(mesh.fn.getBlendWeights(mesh.path, mesh.component(ids)))
        cmds.upAxis(axis="z", rotateView=False)
        cmds.xform(node, ws=True, translation=(19, -1, 7))
        result = action.receive_transfer(folder, meta, identity)
        assert result["name"] == node and result["vertices"] == 5 and not result["created_skin"], result
        assert result["target_shape"] == path and result["skinning_method"] == 0 and result["method_changed"], result
        assert result["changed_weight_vertices"] == 5 and result["changed_dq_vertices"] == 0, result
        assert cmds.getAttr(skin + ".skinningMethod") == 0 and cmds.getAttr(skin + ".skinningMethod", lock=True)
        cmds.setAttr(skin + ".skinningMethod", lock=False)
        expected = [value for i in range(0, len(row_weights), 3) for value in row_weights[i:i + 3] + [0]]
        assert read() == expected
        assert mesh.settings() == old_settings
        assert list(mesh.fn.getBlendWeights(mesh.path, mesh.component(ids))) == old_dq
        assert cmds.ls(selection=True, long=True) == before_selection
        reject(directory, identity, expected="已失效")
        identity = identify()
        reject(directory, dict(identity, name="wrong target"), expected="身份不一致")

        reject(directory, identify(), dict(meta, bone_names=["missing", *names[1:]]), expected="缺少")
        reject(directory, identify(), dict(meta, bone_names=[names[0], bones[0], names[2]]), expected="同一")

        for invalid in (-.01, float("nan"), float("inf")):
            pack(weight_file, row_weights[:-1] + [invalid])
            reject(directory, identify(), expected="源顶点 4")
        pack(weight_file, row_weights[:-3] + [0., 0., 0.])
        reject(directory, identify(), expected="源顶点 4")
        pack(weight_file, row_weights[:-1])
        reject(directory, identify(), expected="文件尺寸不匹配")
        pack(weight_file, row_weights)

        identity = identify()
        extra = cmds.rename(bones[-1], "renamedExtra")
        reject(directory, identity, expected="身份已变化")
        cmds.setAttr(skin + ".skinningMethod", 1)

        dq_file, dq_source = directory / "mesh-0.dq", dict(meta, skinning_method=2)
        reject(directory, identify(), dq_source, expected="DQ 权重文件缺失")
        for invalid in (-.1, 1.1, float("nan")):
            pack(dq_file, [0., 0., 0., 0., invalid])
            reject(directory, identify(), dq_source, expected="源 DQ 权重含非有限值")
        pack(dq_file, [0.] * 5)
        mixed = action.receive_transfer(folder, dq_source, identify())
        assert (mixed["skinning_method"], mixed["method_changed"], mixed["changed_weight_vertices"],
                mixed["changed_dq_vertices"]) == (2, True, 0, 5), mixed
        assert blend_values() == [0.] * 5
        same = action.receive_transfer(folder, dq_source, identify())
        assert not same["method_changed"] and same["changed_weight_vertices"] == same["changed_dq_vertices"] == 0, same

        cmds.setAttr(bones[0] + ".rotateZ", -30.)
        cmds.setAttr(bones[1] + ".rotateZ", 60.)

        def deformed_points():
            return [tuple(p) for p in om.MFnMesh(_Mesh(path).path).getPoints(om.MSpace.kWorld)]

        linear_blend = deformed_points()
        dq = [0., .25, .5, .75, 1.]
        pack(dq_file, dq)
        changed_dq = action.receive_transfer(folder, dq_source, identify())
        assert changed_dq["changed_weight_vertices"] == 0 and changed_dq["changed_dq_vertices"] == 4, changed_dq
        assert blend_values() == dq and deformed_points() != linear_blend

        cmds.setAttr(skin + ".skinningMethod", 0)
        old_set = action._set_locked_value

        def fail_after_method_change(commands, plug, value):
            old_set(commands, plug, value)
            if plug.endswith(".skinningMethod") and value == 2:
                raise RuntimeError("injected failure after updating method and DQ")

        pack(dq_file, [1.] * 5)
        with patch.object(action, "_set_locked_value", fail_after_method_change):
            reject(directory, identify(), dq_source, expected="已恢复原绑定和权重")

        mesh.write(ids, original)
        cmds.skinCluster(skin, edit=True, removeInfluence=bones[1])
        before = read()
        old_limit = cmds.getAttr(skin + ".maxInfluences")
        old_settings = _Mesh(path).settings()
        implementation = action._write_verified
        attempts = []

        def failed_after_write(target_mesh, vertex_ids, values):
            implementation(target_mesh, vertex_ids, values)
            attempts.append(vertex_ids)
            if len(attempts) == 1:
                raise RuntimeError("injected failure after adding influence and writing previous rows")

        with patch.object(action, "_write_verified", failed_after_write):
            reject(directory, identify(), expected="已恢复原绑定和权重")
        assert attempts == [ids, ids]
        assert read() == before and _Mesh(path).settings() == old_settings
        assert cmds.getAttr(skin + ".maxInfluences") == old_limit
        assert bones[1] not in cmds.skinCluster(skin, q=True, influence=True)

        cmds.rename(extra, bones[0] + "_literal")
        group = cmds.createNode("transform", name="duplicateRig")
        cmds.createNode("joint", name=bones[0], parent=group)
        reject(directory, identify(), expected="无法唯一匹配")

    return dict(ok=True, meters=True, moved_and_changed_axis=True, exact_weights=True,
                fbx_names=True, invalid_and_stale_rejected=True, rollback_after_bone_add=True,
                linear_from_blend=True, all_zero_blend_from_dual_quaternion=True, no_op_counts=True,
                dq_only_changes_deformation=True, rollback_after_method_and_dq=True)

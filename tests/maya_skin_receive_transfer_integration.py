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
    meta = dict(mesh="asymmetric source", name=node, vertices=5, bone_names=names)

    def pack(path, values):
        path.write_bytes(struct.pack(f"<{len(values)}d", *values))

    def read():
        return list(_Mesh(path).read(ids))

    def identify(source=meta):
        return action.target_transfer(source)

    def reject(directory, target, source=meta, *, expected):
        before = read()
        try:
            action.receive_transfer(str(directory), source, target)
        except (ValueError, RuntimeError) as exc:
            assert expected in str(exc), str(exc)
        else:
            raise AssertionError("invalid transfer was accepted")
        assert read() == before

    cmds.select(bones[-1], replace=True)
    before_selection = cmds.ls(selection=True, long=True)
    with tempfile.TemporaryDirectory(prefix="qz-skin-transfer-") as folder:
        directory = Path(folder)
        weight_file = directory / "mesh-0.weights"
        pack(weight_file, row_weights)
        identity = identify()
        assert identity["name"] == node and len(identity["bones"]) == 4
        old_settings = mesh.settings()
        old_dq = list(mesh.fn.getBlendWeights(mesh.path, mesh.component(ids)))
        cmds.upAxis(axis="z", rotateView=False)
        cmds.xform(node, ws=True, translation=(19, -1, 7))
        result = action.receive_transfer(folder, meta, identity)
        assert result["name"] == node and result["vertices"] == 5 and not result["created_skin"], result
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
        try:
            identify()
        except ValueError as exc:
            assert "线性" in str(exc)
        else:
            raise AssertionError("DQ target was accepted")
        cmds.setAttr(skin + ".skinningMethod", 0)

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
                fbx_names=True, invalid_and_stale_rejected=True, rollback_after_bone_add=True)

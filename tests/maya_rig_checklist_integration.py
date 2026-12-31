"""Run with tests/run_maya_native.py. Only edits disposable Maya test scenes."""
import json
import os
from pathlib import Path


def run():
    from maya import cmds as c
    from maya_bridge import server

    assert c.about(batch=True) and os.environ.get("QZ_NATIVE_TOKEN")
    assert "rig_checklist" in server.reload_actions()
    from maya_actions._rig_checklist import BY_KEY

    checks = []

    def call(operation, keys, **params):
        response = server.dispatch("rig_checklist", operation=operation, keys=keys, **params)
        assert response["ok"], response
        return json.loads(json.dumps(response["data"], allow_nan=False))

    def scan(*keys):
        return call("check", list(keys or BY_KEY))["results"]

    def preview(key):
        data = call("preview", [key])["results"][key]
        assert data["warning"] and data["issues"] and not data["errors"], data
        return data

    def apply(key, data, indices=None):
        if indices is None:
            indices = list(range(len(data["issues"])))
        return call("fix", [key], ticket=data["ticket"], indices=indices)["errors"]

    def reject(key, data, indices):
        result = server.dispatch("rig_checklist", operation="fix", keys=[key],
                                 ticket=data["ticket"], indices=indices)
        assert not result["ok"], result

    def state():
        return (set(c.ls(long=True)), c.ls(sl=True, long=True), c.file(q=True, modified=True),
                c.undoInfo(q=True, undoName=True), c.undoInfo(q=True, redoName=True))

    def material(name):
        shader = c.createNode("lambert", name=name)
        c.connectAttr(shader + ".message", "defaultShaderList1.shaders", nextAvailable=True)
        sg = c.sets(renderable=True, noSurfaceShader=True, empty=True, name=name + "SG")
        c.connectAttr(shader + ".outColor", sg + ".surfaceShader")
        return sg

    c.file(new=True, force=True)
    c.undoInfo(state=True)
    c.flushUndo()
    before = state()
    empty = scan()
    assert len(empty) == 18 and all(r["status"] in ("通过", "跳过") for r in empty.values()), empty
    assert state() == before
    checks.append("empty_scene_read_only")

    root = c.createNode("joint", name="ROOT")
    bones = [root] + [c.createNode("joint", parent=root, name=f"bone{i}") for i in range(4)]
    c.setAttr(root + ".tx", 3.)
    mesh = c.polyPlane(sx=2, sy=1, ch=True)[0]
    c.setAttr(mesh + ".tx", 1.)
    skin = c.skinCluster(bones, mesh, tsb=True, omi=False, mi=5)[0]
    c.skinPercent(skin, mesh + ".vtx[*]", tv=[(j, float(j == root)) for j in bones])
    c.skinPercent(skin, mesh + ".vtx[1:2]", tv=[(j, .25) for j in bones[:4]])
    shape = c.listRelatives(mesh, shapes=True, noIntermediate=True)[0]
    c.setAttr(shape + ".displayNormal", True)
    c.sets(mesh, e=True, forceElement=material("activeShader"))
    material("spareShader")
    for name in ("left", "right"):
        c.createNode("transform", name="copy", parent=c.createNode("transform", name=name))
    ctrl = c.circle(ch=False, name="arm_ctrl")[0]
    c.setAttr(ctrl + ".tx", 2)
    c.setAttr(ctrl + ".sy", 1.5)
    c.setKeyframe(ctrl, at="rz", value=12)
    c.animLayer("overlay")
    c.createDisplayLayer(name="cloth", empty=True)
    c.createDisplayLayer(name="hair", empty=True)
    c.namespace(add="extra")
    c.select(mesh)
    c.setAttr(ctrl + ".ty", 1)
    c.undo()
    before = state()
    results = scan()
    assert state() == before
    assert not any(r["errors"] for r in results.values()), results
    expected = set(BY_KEY) - {"material", "reference", "ngskin"}
    assert {k for k, r in results.items() if r["issues"]} == expected, results
    assert len(results["unused"]["issues"]) == 2
    assert all("spareShader" in row for row in results["unused"]["issues"])
    assert "2 个顶点" in results["weights"]["issues"][0]
    checks.append("all_rules_populated_scene_preserves_undo_redo_selection")

    call("locate", ["weights"], ticket=results["weights"]["ticket"], indices=[0])
    assert [v.split(".")[-1] for v in c.ls(sl=True, flatten=True)] == ["vtx[1]", "vtx[2]"]
    call("locate", ["duplicate"], ticket=results["duplicate"]["ticket"], indices=[0])
    assert set(c.ls(sl=True, long=True)) == {"|left|copy", "|right|copy"}
    checks.append("locate_exact_components_and_duplicate_dag_paths")

    before = state()
    reject("display", results["display"], [0])
    plan = preview("display")
    reject("display", plan, [-1])
    reject("display", plan, [True])
    assert state() == before
    assert not apply("display", plan, [0])
    assert not c.objExists("cloth") and c.objExists("hair")
    c.undo()
    assert c.objExists("cloth")
    reject("display", plan, [1])
    c.redo()
    assert not c.objExists("cloth")
    checks.append("confirmation_subset_single_use_undo_redo")

    plan = preview("display")
    c.delete("hair")
    c.createDisplayLayer(name="hair", empty=True)
    before = state()
    reject("display", plan, [0])
    assert state() == before and c.objExists("hair")
    checks.append("same_name_replacement_rejected")

    for key in ("control_scale", "normals", "unused", "unused_influence", "compensate", "history"):
        errors = apply(key, preview(key))
        assert not errors, (key, errors)
        assert not scan(key)[key]["issues"], key
        c.undo()
        assert scan(key)[key]["issues"], key
        checks.append("repair_undo_" + key)
    errors = apply("control_tr", preview("control_tr"))
    assert errors and c.getAttr(ctrl + ".tx") == 0 and abs(c.getAttr(ctrl + ".rz") - 12) < 1e-6, errors
    c.undo()
    assert c.getAttr(ctrl + ".tx") == 2
    checks.append("preserve_animated_channels")

    c.file(new=True, force=True)
    parent = c.animLayer("layerA")
    child = c.animLayer("layerAchild", parent=parent)
    plan = preview("animation")
    assert plan["issues"] == [child, parent], plan
    assert apply("animation", plan, [1]) and c.objExists(child)
    assert not apply("animation", preview("animation"))
    assert not c.objExists(child) and not c.objExists(parent)
    assert c.objExists("BaseAnimation")
    c.undo()
    assert c.objExists(child) and c.objExists(parent)
    checks.append("preserve_nested_unselected_layer")

    c.file(new=True, force=True)
    ctrl = c.circle(ch=False, name="control")[0]
    c.setKeyframe(ctrl, at="tx", time=1, value=2)
    c.setKeyframe(ctrl, at="tx", time=5, value=4)
    c.createNode("animCurveUU", name="driven")
    keys = preview("keyframes")
    assert len(keys["issues"]) == 1, keys
    assert not apply("keyframes", keys) and c.objExists("driven")
    assert c.keyframe(ctrl + ".tx", q=True, keyframeCount=True) == 0
    c.undo()
    assert c.keyframe(ctrl + ".tx", q=True, keyframeCount=True) == 2
    checks.append("preserve_non_time_driven_curves")

    c.file(new=True, force=True)
    c.namespace(add="a")
    c.namespace(add="a:b")
    c.createNode("transform", name="a:b:member")
    assert apply("namespace", preview("namespace"), [1])
    assert c.objExists("a:b:member")
    errors = apply("namespace", preview("namespace"))
    assert not errors and c.objExists("member"), errors
    checks.append("nested_namespace_child_protection")

    c.file(new=True, force=True)
    path = str(Path(os.environ["QZ_NATIVE_RESULT"]).with_name("referenced.ma")).replace("\\", "/")
    c.createNode("transform", name="prop")
    c.file(rename=path)
    c.file(save=True, type="mayaAscii", force=True)
    c.file(new=True, force=True)
    c.file(path, reference=True, namespace="ref")
    plan = preview("reference")
    assert c.objExists("ref:prop") and "无法撤销" in plan["warning"]
    assert not apply("reference", plan) and not c.objExists("ref:prop")
    checks.append("file_reference_explicit_removal")

    c.file(new=True, force=True)
    joints = [c.createNode("joint", name=f"j{i}") for i in range(68)]
    for n in (67, 68):
        model = c.polyPlane(sx=1, sy=1, ch=False)[0]
        c.sets(model, e=True, forceElement=material("mat" + str(n)))
        skin = c.skinCluster(joints[:n], model, tsb=True, omi=False, mi=n)[0]
        c.skinPercent(skin, model + ".vtx[*]", tv=[(j, 1. / n) for j in joints[:n]])
    result = scan("weights", "material")
    assert len(result["weights"]["issues"]) == 2, result
    assert result["material"]["issues"] == ["mat68  ·  68 个影响对象"], result
    checks.append("material_67_passes_68_fails")

    c.file(new=True, force=True)
    c.namespace(add="hero")
    root = c.createNode("joint", name="hero:PeLvIs")
    bones = [root] + [c.createNode("joint", parent=root, name=f"bone{i}") for i in range(3)]
    mesh = c.polyPlane(sx=1, sy=1, ch=False)[0]
    c.sets(mesh, e=True, forceElement=material("detailMat"))
    skin = c.skinCluster(bones, mesh, tsb=True, omi=False, mi=4)[0]
    c.skinPercent(skin, mesh + ".vtx[*]", tv=list(zip(bones, [.5, .25, .25, 0.])))
    c.setAttr(skin + ".weightList[0].weights[3]", 1e-12)
    options = dict(max_weights=3, max_material_bones=3, root_names=["Main", "PELVIS"],
                   control_suffixes=["_handle"])
    keys = ["weights", "material", "root", "compensate"]
    before = state()
    result = call("check", keys, settings=options)["results"]
    assert state() == before and c.getAttr(skin + ".weightList[0].weights[3]") > 0
    assert "1 个顶点，最多 4 项影响" in result["weights"]["issues"][0], result
    assert result["material"]["issues"] == ["detailMat  ·  4 个影响对象"], result
    assert result["root"]["status"] == "通过" and len(result["compensate"]["issues"]) == 4
    assert scan("root")["root"]["errors"]
    call("locate", ["weights"], settings=options, ticket=result["weights"]["ticket"], indices=[0])
    assert [v.split(".")[-1] for v in c.ls(sl=True, flatten=True)] == ["vtx[0]"]
    relaxed = dict(options, max_weights=4, max_material_bones=4)
    result = call("check", keys[:2], settings=relaxed)["results"]
    assert all(r["status"] == "通过" for r in result.values()), result
    checks.append("tiny_positive_weight_counts_for_both_limits_and_custom_root")

    assert not scan("unused_influence")["unused_influence"]["issues"]
    extra = c.createNode("joint", name="zeroWeight")
    c.skinCluster(skin, edit=True, addInfluence=extra, weight=0.)
    plan = preview("unused_influence")
    assert plan["issues"] == [skin + "  ·  1 个零权重影响项 · zeroWeight"], plan
    assert not apply("unused_influence", plan)
    assert set(c.skinCluster(skin, q=True, influence=True)) == set(bones)
    assert c.getAttr(skin + ".weightList[0].weights[3]") > 0
    c.undo()
    assert extra in c.skinCluster(skin, q=True, influence=True)
    checks.append("remove_only_true_zero_preserve_tiny_positive")

    controls = ["hero:arm_CTRL", "leg_CtL", "con_hand", "head_con", "arm_ctrl_grp",
                "ctrl_hand", "armctrl", "face_HaNdLe"]
    for name in controls:
        curve = c.circle(n=name, ch=False)[0]
        c.setAttr(curve + ".tx", 2)
        c.setAttr(curve + ".sx", 3)
    result = scan("control_tr", "control_scale")
    for record in result.values():
        assert {text.split("  ·")[0] for text in record["issues"]} == {"|" + n for n in controls[:2]}, record
    key = "control_tr"
    plan = call("preview", [key], settings=options)["results"][key]
    assert plan["issues"] == ["|face_HaNdLe  ·  tx"]
    before = state()
    result = server.dispatch("rig_checklist", operation="fix", keys=[key], ticket=plan["ticket"],
                             settings=relaxed, indices=[0])
    assert not result["ok"] and state() == before and c.getAttr("face_HaNdLe.tx") == 2
    result = call("fix", [key], settings=options, ticket=plan["ticket"], indices=[0])
    assert not result["errors"] and c.getAttr("face_HaNdLe.tx") == 0, result
    assert all(c.getAttr(n + ".tx") == 2 for n in controls[:-1])
    c.undo()
    assert c.getAttr("face_HaNdLe.tx") == 2
    checks.append("exact_case_insensitive_suffixes_settings_bound_preview_and_undo")
    return dict(ok=True, checks=checks, statuses={k: r["status"] for k, r in results.items()})

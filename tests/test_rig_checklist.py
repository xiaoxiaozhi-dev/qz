"""Offline Maya rule tests and real Qz card events, with no live DCC connection."""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from collections import defaultdict
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtTest, QtWidgets as W
from ui.app_style import apply_application_style
from ui.plugin_loader import scan
from ui.plugin_node import PluginNode

with patch.dict(sys.modules, {"maya": types.SimpleNamespace(cmds=None)}):
    from maya_actions import _rig_checklist as q


class EmptyCommands:
    """仅实现允许的读操作。任何额外调用都会令空场景测试失败。"""

    def ls(self, *args, **kwargs):
        return []

    def allNodeTypes(self):
        return ["nurbsCurve", "mesh"]

    def namespaceInfo(self, *args, **kwargs):
        return [":shared", ":UI"]

    def objExists(self, name):
        return False


class LogicTests(unittest.TestCase):
    def setUp(self):
        self.cmd = Mock()
        cmds = patch.object(q, "cmds", self.cmd)
        cmds.start()
        self.addCleanup(cmds.stop)

    def test_read_only_empty_scene(self):
        with patch.object(q, "cmds", EmptyCommands()), patch.dict(
                sys.modules, {"maya.api": types.SimpleNamespace(OpenMaya=None)}):
            output = q.run_checks(q.BY_KEY)
        self.assertEqual(len(output), 18)
        self.assertEqual({k: v.errors for k, v in output.items() if v.errors}, {})
        self.assertEqual(output["root"].status, "跳过")
        self.assertEqual(output["ngskin"].status, "跳过")
        self.assertFalse(any(r.issues for r in output.values()))

    def test_weight_thresholds_and_vertex_ranges(self):
        names = ("a", "b", "c", "d", "e")
        batches = [(0, names, [0, .4, .3, .3, 0, .1, .2, .3, .4, 0]),
                   (2, names, [.1, .2, .3, .39999, .00001])]
        totals = defaultdict(set)
        bad, maximum = q._consume_weights(batches, [{"A"}, {"A", "B"}, {"B"}], totals, q.Settings())
        self.assertEqual(bad, [1, 2])
        self.assertEqual(maximum, 5)
        self.assertEqual(totals["A"], set("abcd"))
        self.assertEqual(totals["B"], set("abcde"))
        tiny = [(0, names, [1.0, 0., 1e-30, 0., 0.])]
        totals.clear()
        self.assertEqual(q._consume_weights(tiny, [{"A"}], totals, q.Settings(max_weights=1)), ([0], 2))
        self.assertEqual(totals["A"], {"a", "c"})
        self.assertEqual(list(q._vertex_ranges("M", [1, 2, 3, 5, 8, 9])),
                         ["M.vtx[1:3]", "M.vtx[5]", "M.vtx[8:9]"])
        self.assertEqual(list(q._vertex_ranges("M", [])), [])

    def test_material_boundaries_order_and_shared_weights(self):
        path = Mock()
        path.instanceNumber.return_value = 0
        mesh = Mock(numVertices=3)
        mesh.getConnectedShaders.return_value = (["none", "at", "over"], [0, 1, 2])
        mesh.getVertices.return_value = ([1, 1, 1], [0, 1, 2])
        om = Mock()
        om.MFnMesh.return_value = mesh
        om.MSelectionList.return_value.getDagPath.return_value = path
        om.MFnDependencyNode.side_effect = lambda n: Mock(**{"name.return_value": n})
        self.cmd.ls.side_effect = lambda *args, **kw: ["sc"] if args else ["|m|s"]
        self.cmd.deformableShape.return_value = ["sc"]
        self.cmd.listConnections.side_effect = lambda p, **kw: [p.split(".")[0]]
        names = tuple("j{}".format(i) for i in range(68))
        batches = [(0, names, [0] * 68 + [1/67] * 67 + [0] + [1/68] * 68)]
        with patch.dict(sys.modules, {"maya.api": types.SimpleNamespace(OpenMaya=om)}), \
                patch.object(q, "_batches", return_value=batches) as read:
            results = q.run_checks(["weights", "material"])
        read.assert_called_once()
        self.assertEqual([i.node for i in results["material"].issues], ["over"])
        self.assertEqual(results["weights"].issues[0].targets, ("|m|s.vtx[1:2]",))
        self.cmd.select.assert_not_called()

    def test_face_boundaries_no_bleed(self):
        mesh = Mock(numVertices=5)
        mesh.getConnectedShaders.return_value = (["sgA", "sgB"], [0, 1, -1])
        mesh.getVertices.return_value = ([3, 3, 3], [0, 1, 2, 1, 2, 3, 2, 3, 4])
        om = Mock()
        om.MFnDependencyNode.side_effect = lambda n: Mock(**{"name.return_value": n})
        self.cmd.listConnections.side_effect = lambda plug, **kw: [plug[2]]
        with patch.dict(sys.modules, {"maya.api": types.SimpleNamespace(OpenMaya=om)}):
            self.assertEqual(q._vertex_materials(mesh, Mock()),
                             [{"A"}, {"A", "B"}, {"A", "B"}, {"B"}, None])

    def test_roots_include_multiple_rigs_missing_connections_and_tolerance(self):
        self.cmd.ls.side_effect = lambda *args, **kwargs: args[0] if args else ["a", "b", "c"]
        self.cmd.skinCluster.side_effect = lambda n, **kw: {
            "a": ["|grp|a:ROOT|elbow"], "b": ["|b:Root_jnt|hand"], "c": []}[n]
        self.cmd.nodeType.side_effect = lambda n: "transform" if n == "|grp" else "joint"
        self.cmd.xform.side_effect = lambda n, **kw: list(q.IDENTITY)[:-1] + [
            1.0000001 if "grp" in n else 2]
        output = q.run_checks(["root"])["root"]
        self.assertEqual(output.status, "失败")
        self.assertEqual([i.node for i in output.issues], ["|b:Root_jnt"])
        self.assertIn("c ", output.errors[0])

    def test_unused_graph_preserves_live_consumers_and_cycles(self):
        edges = {"material": {"emptySG"}, "emptySG": set(), "texture": {"material"},
                 "used": {"assignedSG"}, "shared": {"used", "texture"},
                 "x": {"y"}, "y": {"x"}}
        self.assertEqual(q._orphan_nodes(edges), ["emptySG", "material", "texture"])

    def test_unused_material_detection_has_no_edits(self):
        self.cmd.ls.side_effect = lambda **k: (
            ["lambert1", "spare", "used"] if k.get("materials") else [])
        self.cmd.objExists.return_value = False
        self.cmd.referenceQuery.return_value = False
        self.cmd.lockNode.return_value = [False]
        self.cmd.objectType.return_value = False
        self.cmd.listConnections.side_effect = lambda n, **k: (
            [n + ".message", "defaultShaderList1.shaders[3]"] if n == "spare"
            else ["used.outColor", "liveSG.surfaceShader"])
        result = q.run_checks(["unused"])["unused"]
        self.assertEqual([i.node for i in result.issues], ["spare"])
        self.cmd.delete.assert_not_called()
        self.cmd.undo.assert_not_called()
        self.cmd.select.assert_not_called()

    def test_partial_repair_skips_driven_and_referenced_and_closes_chunk(self):
        self.cmd.undoInfo.return_value = True
        self.cmd.objExists.return_value = True
        self.cmd.referenceQuery.side_effect = lambda n, **kw: n == "ref"
        self.cmd.lockNode.return_value = [False]
        self.cmd.connectionInfo.side_effect = lambda p, **kw: p.endswith("ty")
        self.cmd.getAttr.return_value = True
        errors = q.apply_fixes(q.BY_KEY["control_tr"], [
            q.Issue("ref", attrs=("tx",)), q.Issue("local", attrs=("tx", "ty"))])
        self.assertEqual(len(errors), 2)
        self.cmd.setAttr.assert_called_once_with("local.tx", 0)
        self.cmd.undoInfo.assert_called_with(closeChunk=True)
        self.cmd.undoInfo.return_value = False
        errors = q.apply_fixes(q.BY_KEY["keyframes"], [q.Issue("curve")])
        self.assertTrue(errors)
        self.cmd.delete.assert_not_called()

    def test_unused_influences_verifies_tiny_weights_even_with_empty_maya_query(self):
        self.cmd.ls.return_value = ["skinA"]
        self.cmd.skinCluster.side_effect = lambda n, **kw: ["j1", "j2"] if kw.get("influence") else None
        om, oma = Mock(), Mock()
        fn = oma.MFnSkinCluster.return_value
        fn.influenceObjects.return_value = [Mock(**{"partialPathName.return_value": n}) for n in ("j1", "j2")]
        fn.getWeights.side_effect = [[0., 0.], [0., 1e-30]]
        api = types.SimpleNamespace(OpenMaya=om, OpenMayaAnim=oma)
        with patch.dict(sys.modules, {"maya.api": api}):
            output = q.run_checks(["unused_influence"])["unused_influence"]
        self.assertEqual(output.issues[0].targets, ("j1",))
        self.assertEqual([call.args[-1] for call in fn.getWeights.call_args_list], [0, 1])
        with self.assertRaises(RuntimeError):
            q._remove_influences(q.Issue("skinA", attrs=("j1", "j2")))

    def test_nested_namespaces(self):
        self.cmd.namespaceInfo.return_value = [":UI", ":shared", ":a", ":a:b", ":x"]
        result = q.run_checks(["namespace"])["namespace"]
        self.assertEqual([i.node for i in result.issues], [":a:b", ":a", ":x"])

    def test_error_does_not_stop_later_rules(self):
        self.cmd.ls.side_effect = [RuntimeError("bad scene"), ["layerA", "defaultLayer"]]
        output = q.run_checks(["duplicate", "display"])
        self.assertEqual(output["duplicate"].status, "失败")
        self.assertEqual(output["display"].issues[0].node, "layerA")

    def test_actual_batch_partition_and_tail(self):
        om = Mock()
        oma = Mock()
        fn = oma.MFnSkinCluster.return_value
        fn.influenceObjects.return_value = [Mock(**{"fullPathName.return_value": "|root"})]
        fn.getWeights.side_effect = [([1.0] * 8192, 1), ([1.0], 1)]
        api = types.SimpleNamespace(OpenMaya=om, OpenMayaAnim=oma)
        with patch.dict(sys.modules, {"maya.api": api}):
            batches = list(q._batches("shape", "skin", 8193))
        self.assertEqual([(start, len(w)) for start, _, w in batches], [(0, 8192), (8192, 1)])
        om.MFnSingleIndexedComponent.return_value.addElements.assert_called_with([8192])

    def test_mesh_cache_and_non_deformer_history_query(self):
        self.cmd.ls.return_value = ["|a|s", "|a|s2"]
        self.cmd.xform.side_effect = [[0, 0, 0], [0, 0, 1e-8], [1, 1, 1]]
        self.cmd.bakePartialHistory.side_effect = [["polyCube1"], None]
        self.cmd.getAttr.side_effect = [False, True]
        self.cmd.nodeType.return_value = "polyCube"
        result = q.run_checks(["model", "history", "normals"])
        self.assertEqual(self.cmd.ls.call_count, 1)
        self.assertEqual(self.cmd.xform.call_count, 3)
        self.assertTrue(all(call.kwargs["query"] for call in self.cmd.bakePartialHistory.call_args_list))
        self.assertEqual(result["model"].status, "通过")
        self.assertEqual(result["history"].issues[0].node, "|a|s")
        self.assertEqual(result["normals"].issues[0].node, "|a|s2")

    def test_protect_unchecked_children(self):
        self.cmd.namespaceInfo.return_value = [":a:b"]
        self.cmd.animLayer.return_value = ["child"]
        with self.assertRaises(RuntimeError):
            q._merge_namespace(q.Issue(":a"))
        with self.assertRaises(RuntimeError):
            q._delete_anim_layer(q.Issue("parent"))
        self.cmd.namespace.assert_not_called()
        self.cmd.delete.assert_not_called()

    def test_reference_targets_are_top_level_only(self):
        self.cmd.ls.return_value = ["rigRN", "nestedRN"]
        self.cmd.referenceQuery.side_effect = lambda n, **kw: "rigRN" if kw.get("topReference") else "rig.ma"
        self.assertEqual(q.run_checks(["reference"])["reference"].issues,
                         [q.Issue("rigRN", "rig.ma")])
        self.cmd.file.assert_not_called()

    def test_control_significant_names_skip_locks_and_deduplicate(self):
        self.cmd.allNodeTypes.return_value = ["nurbsCurve"]
        self.cmd.ls.return_value = ["|name_ctrl:hand|shape", "|con_Wrist|s1", "|arm_con|s2", "|ctrl_root|s",
                                    "|arm_ctrl_grp|s", "|armctrl|s", "|a:wrist_CtL|s1", "|a:wrist_CtL|s2",
                                    "|b:arm_CTRL|s", "|hand_ctrl1|s", "|Hand_Extra|s"]
        def attr(plug, **kwargs):
            if kwargs.get("lock"):
                return plug.endswith("ty")
            return {"tx": 0.5, "ty": 9, "tz": 1e-8, "sx": 1, "sy": 1, "sz": 2}.get(plug[-2:], 0)
        self.cmd.getAttr.side_effect = attr
        result = q.run_checks(["control_tr", "control_scale"])
        self.assertEqual(result["control_tr"].issues, [q.Issue(n, "tx", attrs=("tx",))
                                                      for n in ("|a:wrist_CtL", "|b:arm_CTRL")])
        self.assertEqual(result["control_scale"].issues[0].attrs, ("sz",))
        self.cmd.ls.assert_called_once()
        custom = q.Settings.parse({"control_suffixes": " _EXTRA，_extra "})
        self.assertEqual(custom.control_suffixes, ("_extra",))
        self.assertEqual(q.run_checks(["control_tr"], custom)["control_tr"].issues[0].node, "|Hand_Extra")
        self.cmd.setAttr.assert_not_called()

    def test_settings_validation(self):
        self.assertEqual(q.Settings.parse(q.Settings().payload()), q.Settings())
        for data in ({"max_weights": 0}, {"max_material_bones": False}, {"max_weights": 1.5},
                     {"control_suffixes": ["*"]}, {"root_names": ["rig:root"]},
                     {"control_suffixes": "，  ,"}, {"root_names": []}, {"other": True}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                q.Settings.parse(data)


def row(issues=(), *, warning="", errors=(), ticket="report"):
    return dict(issues=list(issues), errors=list(errors), skipped="", seconds=.002,
                status="失败" if errors else "异常" if issues else "通过",
                warning=warning, locatable=bool(issues), ticket=ticket)


def response(**results):
    return {"ok": True, "data": {"results": results}}


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])
        apply_application_style(cls.app)
        cls.info = next(i for i in scan(str(ROOT / "plugins")) if i.key == ("maya", "rig_checklist"))

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="qz-checklist-test-")
        self.addCleanup(directory.cleanup)
        environment = patch.dict(os.environ, QZ_DATA_DIR=directory.name)
        environment.start()
        self.addCleanup(environment.stop)
        self.client, self.log = Mock(), Mock()
        self.card = self.info.load_factory()(self.client, self.log)
        self.node = PluginNode(self.info.name, self.card, dcc="maya")
        self.node.show()
        self.app.processEvents()
        self.addCleanup(self.node.deleteLater)
        self.addCleanup(self.node.close)

    def click(self, button):
        self.assertTrue(button.isEnabled() and button.isVisible(), button.text())
        QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton)
        for _ in range(4):
            self.assertTrue(QtCore.QThreadPool.globalInstance().waitForDone(3000))
            self.app.processEvents()
            if not self.card._task:
                break
        self.assertIsNone(self.card._task)

    def pick(self, key, toggle=False):
        tree = self.card.tree
        rect = tree.visualItemRect(self.card.rows[key])
        point = QtCore.QPoint(9 if toggle else 65, rect.center().y())
        QtTest.QTest.mouseClick(tree.viewport(), QtCore.Qt.LeftButton, pos=point)

    def edit_settings(self, edit):
        errors = []

        def interact():
            dialog = self.app.activeModalWidget()
            try:
                self.assertEqual(len(dialog.findChildren(W.QLineEdit)), 4)
                edit(dialog)
                self.assertFalse(dialog.isVisible())
            except Exception as exc:
                errors.append(exc)
                if dialog:
                    dialog.reject()

        QtCore.QTimer.singleShot(0, interact)
        self.click(self.card.settings_btn)
        if errors:
            raise errors[0]

    def test_save_reopen_and_reset_preserve_checks_clear_old_reports(self):
        w = self.card
        self.pick("weights", toggle=True)
        self.client.call.return_value = response(weights=row(["sample"]))
        self.click(w.check_btn)

        def customize(d):
            self.assertEqual(d.control_suffixes.text(), "_ctrl, _ctl")
            d.max_weights.setText("4")
            d.max_material_bones.setText("72")
            d.control_suffixes.setText("_CTRL，_ctl, _Handle")
            d.root_names.setText("Root, Pelvis")
            self.click(d.ok_btn)

        self.edit_settings(customize)
        custom = dict(max_weights=4, max_material_bones=72, control_suffixes=["_ctrl", "_ctl", "_handle"],
                      root_names=["root", "pelvis"])
        self.assertEqual(w.options.payload(), custom)
        self.assertEqual(w.rows["weights"].text(0), "单顶点影响数 > 4")
        self.assertEqual(w.rows["material"].text(0), "材质骨骼数 > 72")
        self.assertFalse(w.results)
        self.assertFalse(w.locate_btn.isEnabled())
        self.assertEqual(w._checked(), ["weights"])
        self.assertEqual(self.client.call.call_count, 1)
        self.click(w.check_btn)
        self.assertEqual(self.client.call.call_args.kwargs["settings"], custom)
        self.client.call.return_value = {"ok": True, "data": {"count": 1}}
        self.click(w.locate_btn)
        self.assertEqual(self.client.call.call_args.kwargs["settings"], custom)

        def cancel_reset(d):
            self.click(d.reset_btn)
            self.assertEqual(d.max_weights.text(), "3")
            self.click(d.cancel_btn)

        self.edit_settings(cancel_reset)
        self.assertIn("weights", w.results)
        reopened = self.info.load_factory()(self.client, self.log)
        self.addCleanup(reopened.deleteLater)
        self.assertEqual(reopened.options.payload(), custom)
        self.assertEqual(reopened.rows["material"].text(0), "材质骨骼数 > 72")
        self.assertFalse(reopened._checked())
        w.set_bridge_state("maya", "offline")
        self.edit_settings(lambda d: (self.click(d.reset_btn), self.click(d.ok_btn)))
        self.assertEqual(w.options.payload(), q.Settings().payload())
        self.assertEqual(w._checked(), ["weights"])
        self.assertFalse(w.check_btn.isEnabled())
        self.assertEqual(self.client.call.call_count, 3)

    def test_invalid_settings_cannot_write_or_broaden_match(self):
        def invalid(d):
            d.control_suffixes.clear()
            self.click(d.ok_btn)
            self.assertTrue(d.isVisible())
            self.assertEqual(d.note.property("qzRole"), "error")
            d.control_suffixes.setText("_ctl")
            d.max_material_bones.setText("0")
            self.click(d.ok_btn)
            self.assertTrue(d.isVisible())
            self.click(d.cancel_btn)

        self.edit_settings(invalid)
        self.assertEqual(self.card.options.payload(), q.Settings().payload())
        self.assertFalse((Path(os.environ["QZ_DATA_DIR"]) / "rig_checklist.json").exists())
        self.client.call.assert_not_called()

    def test_manifest_and_start_all_unchecked(self):
        w = self.card
        self.assertEqual(self.info.name, "绑定场景检查")
        self.assertEqual(self.info.widget_factory_path, "widget.create_widget")
        self.assertEqual(list(w.rows), list(q.BY_KEY))
        self.assertEqual({key: row.text(0) for key, row in w.rows.items()}, q.Settings().titles())
        self.assertFalse(w._checked())
        self.assertFalse(w.check_btn.isEnabled())
        self.assertFalse(w.recheck_btn.isEnabled())
        self.assertFalse(w.fix_btn.isEnabled())
        self.click(w.all_btn)
        self.assertEqual(len(w._checked()), 18)
        self.click(w.none_btn)
        self.assertFalse(w.check_btn.isEnabled())
        self.client.call.assert_not_called()

    def test_check_repeat_locate_and_recheck_failed(self):
        w = self.card
        for key in ("duplicate", "weights", "material"):
            self.pick(key, toggle=True)
        keys = ["duplicate", "weights", "material"]
        self.assertEqual(w._checked(), keys)
        self.client.call.return_value = response(duplicate=row(), weights=row(["arm", "leg"]),
                                                  material=row(errors=["failed query"]))
        for _ in range(2):
            self.click(w.check_btn)
            self.client.call.assert_called_with("rig_checklist", operation="check", keys=keys,
                                                settings=q.Settings().payload(), timeout=300, connect_timeout=1)
            self.assertEqual(w._checked(), keys)
            self.assertEqual(w._current(), "weights")
            self.assertEqual(w.rows["weights"].text(2), "2")
        self.log.error.assert_called()
        rect = w.details.visualItemRect(w.details.item(1))
        QtTest.QTest.mouseClick(w.details.viewport(), QtCore.Qt.LeftButton, pos=rect.center())
        self.client.call.return_value = {"ok": True, "data": {"count": 1}}
        self.click(w.locate_btn)
        self.client.call.assert_called_with("rig_checklist", operation="locate", keys=["weights"],
                                            indices=[1], ticket="report", settings=q.Settings().payload(),
                                            timeout=300, connect_timeout=1)
        self.click(w.none_btn)
        self.client.call.return_value = response(weights=row(), material=row())
        self.click(w.recheck_btn)
        self.assertEqual(self.client.call.call_args.kwargs["keys"], ["weights", "material"])
        self.assertFalse(w.recheck_btn.isEnabled())
        self.assertFalse(w._checked())

    def test_single_preview_cancel_subset_confirm_and_rescan(self):
        w = self.card
        self.pick("display")
        self.client.call.side_effect = [
            response(display=row(["old"], warning="删除显示层")),
            response(display=row(["a", "b"], warning="删除显示层", ticket="cancelled")),
            response(display=row(["a", "b"], warning="删除显示层", ticket="fresh")),
            {"ok": True, "data": {"requested": 1, "errors": []}},
            response(display=row(["a"], warning="删除显示层"))]
        self.click(w.single_btn)
        self.assertFalse(w._checked())
        self.click(w.fix_btn)
        self.assertEqual(w.candidates.count(), 2)
        self.assertTrue(w.warning.isVisible())
        self.click(w.cancel_btn)
        self.assertEqual(self.client.call.call_count, 2)
        self.click(w.fix_btn)
        point = QtCore.QPoint(9, w.candidates.visualItemRect(w.candidates.item(0)).center().y())
        QtTest.QTest.mouseClick(w.candidates.viewport(), QtCore.Qt.LeftButton, pos=point)
        self.assertEqual(w._chosen(), [1])
        self.click(w.apply_btn)
        calls = self.client.call.call_args_list
        self.assertEqual([c.kwargs["operation"] for c in calls], ["check", "preview", "preview", "fix", "check"])
        self.assertTrue(all(c.kwargs["settings"] == w.options.payload() for c in calls))
        self.assertEqual(calls[3].kwargs["ticket"], "fresh")
        self.assertEqual(calls[3].kwargs["indices"], [1])
        self.assertEqual(w.details.item(0).text(), "a")

    def test_disconnect_discards_preview_without_repair_or_automatic_check(self):
        w = self.card
        self.pick("display", toggle=True)
        self.client.call.return_value = response(display=row(["a"], warning="删除显示层"))
        self.click(w.check_btn)
        self.click(w.fix_btn)
        w.set_bridge_state("maya", "offline")
        self.assertFalse(w.apply_btn.isVisible())
        self.assertFalse(w.results)
        self.assertFalse(w.single_btn.isEnabled())
        w.set_bridge_state("maya", "ready")
        self.assertTrue(w.check_btn.isEnabled())
        self.assertEqual(self.client.call.call_count, 2)
        self.client.call.side_effect = RuntimeError("connection lost")
        self.click(w.check_btn)
        self.assertIn("connection lost", self.log.error.call_args.args[0])
        self.assertTrue(w.check_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()

"""Exercise the shared Blender/Max card and its file exchange without either host."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Event, get_ident
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6 import QtCore, QtTest, QtWidgets

from dcc_bridge import BridgeUnavailable
from ui.local_mirror import create_widget, run_mirror
from ui.plugin_node import NODE_WIDTH, PluginNode


def mesh(points, faces=(), uv=(), edges=()):
    return dict(points=points, faces=list(faces), uv=list(uv), edges=list(edges))


def document(meshes):
    return {"partition_version": 4, "meshes": meshes}


def nearest_snapshot(axis="X", direction="positive_to_negative"):
    order = "XYZ".index(axis)
    sign = 1 if direction == "positive_to_negative" else -1

    def point(vertex, side, other):
        coordinates = [0., 0., 0.]
        coordinates[order], coordinates[(order + 1) % 3] = side * sign, other
        return [vertex, *coordinates]

    src = [point(3, 2, 0), point(7, 2, 0)]
    dst = [point(3, -3, .5), point(5, -2, 0), point(2, 0., 0)]
    want = [1, *point(3, -2, 0)], [1, *point(5, -2, 0)]
    return document([mesh(src), mesh(dst)]), list(want)


def connected_snapshot(align=None):
    points = [(1, 0, 0), (1, 3, 0), (1.2, 4, 2), (2, 1, 4), (1.5, -2, 1)]
    faces = [[0, 1, 2, 3], [0, 3, 4]]
    permutation = [3, 1, 4, 0, 2]
    target_faces = [[permutation.index(vertex) for vertex in reversed(face)] for face in reversed(faces)]
    coordinates = [0j, 2 + .2j, 3 + 1.9j, .5 + 2.2j, -1 + .9j]

    def corners(rings, coords):
        return [[[vertex + 10, coords[vertex].real, coords[vertex].imag] for vertex in face] for face in rings]

    source_uv = corners(faces, coordinates) if align is not None else []
    target_uv = corners(target_faces, [align(coordinates[vertex]) for vertex in permutation]) if align else []
    reflected = [(-points[vertex][0], *points[vertex][1:]) for vertex in permutation]
    source = mesh([[vertex, *point] for vertex, point in enumerate(points)], faces, source_uv)
    target = mesh([[vertex, x - .3, y + .2, z] for vertex, (x, y, z) in enumerate(reflected)],
                  target_faces, target_uv)
    return document([source, target]), [[1, vertex, *p] for vertex, p in enumerate(reflected)]


def grid(xs):
    ys = (0., 2., 5., 9.)
    width = len(xs)
    points = [[row * width + col, x, y, .025 * y * y]
              for row, y in enumerate(ys) for col, x in enumerate(xs)]
    faces = []
    for row in range(len(ys) - 1):
        for col in range(width - 1):
            current = row * width + col
            next_row = current + width
            faces.append([current, current + 1, next_row + 1, next_row])
    uv = [[[i, .7 * (i % width), .17 * ys[i // width]] for i in ring] for ring in faces]
    return document([mesh(points, faces, uv)])


class FakeBridge:
    connected = True

    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.calls = []
        self.directory = self.patch = self.apply_error = None
        self.disconnect = False
        self.release = Event()
        self.release.set()

    def call(self, action, **kwargs):
        self.calls.append((action, kwargs, get_ident()))
        self.directory = Path(kwargs["directory"])
        if kwargs["op"] == "snapshot":
            if not self.release.wait(5):
                raise RuntimeError("Test did not release the worker")
            (self.directory / "snapshot.json").write_text(
                json.dumps(self.snapshot, ensure_ascii=False), encoding="utf-8")
            if self.disconnect:
                self.connected = False
            return dict(ok=True, data={"token": "opaque-标识"})
        if kwargs["op"] != "apply" or kwargs["token"] != "opaque-标识":
            raise AssertionError(kwargs)
        self.patch = json.loads((self.directory / "patch.json").read_text(encoding="utf-8"))
        if isinstance(self.apply_error, Exception):
            raise self.apply_error
        if self.apply_error:
            return dict(ok=False, error=self.apply_error)
        return dict(ok=True, data={"changed_vertices": len(self.patch["points"])})


class CoordinatorTests(unittest.TestCase):
    def test_overlap_and_aligned_uv_and_topology(self):
        cases = [("topology", None), ("uv", lambda v: v),
                 ("uv", lambda v: 3 - 5j + (1.2 + .6j) * v),
                 ("uv", lambda v: -2 + 1j + (.2 + 2j) * v.conjugate())]
        for mode, alignment in cases:
            with self.subTest(mode=mode, alignment=alignment):
                snapshot, expected = connected_snapshot(alignment)
                client = FakeBridge(snapshot)
                result = run_mirror(client, "blender", mode=mode)
                self.assertTrue(result["ok"], result)
                self.assertCountEqual(client.patch["points"], expected)
                self.assertEqual(result["data"]["changed_vertices"], 5)

    def test_welded_center_matches_itself_in_all_modes(self):
        snapshot = grid((-3.1, -.0056876, 3.))
        points = snapshot["meshes"][0]["points"]
        for host, direction, source, target in (
                ("max", "positive_to_negative", 2, 0),
                ("blender", "negative_to_positive", 0, 2)):
            for mode in ("nearest", "topology", "uv"):
                for center in (False, True):
                    with self.subTest(host=host, direction=direction, mode=mode, center=center):
                        client = FakeBridge(snapshot)
                        result = run_mirror(client, host, direction=direction, mode=mode, center=center)
                        self.assertTrue(result["ok"], result)
                        expected = [[0, index - source + target, -x, y, z]
                                    for index, x, y, z in points if index % 3 == source]
                        if center:
                            expected.extend([0, index, 0., y, z] for index, _, y, z in points if index % 3 == 1)
                        self.assertEqual(client.patch["points"], sorted(expected))
                        self.assertEqual(result["data"]["source_vertices"], 4)
                        self.assertEqual(result["data"]["target_vertices"], 4)
                        self.assertEqual(result["data"]["continuous_shells"], 1)
                        self.assertEqual(result["data"]["center_vertices"], 4)
                        self.assertEqual(result["data"]["centered_vertices"], 4 if center else 0)
                        self.assertEqual(result["data"]["changed_vertices"], len(expected))

    def test_true_crossing_requires_nearest(self):
        snapshot = grid((-3.1, -1.05, 1., 3.))
        points = snapshot["meshes"][0]["points"]
        for host, direction, source_positive in (
                ("blender", "positive_to_negative", True),
                ("max", "negative_to_positive", False)):
            client = FakeBridge(snapshot)
            result = run_mirror(client, host, direction=direction)
            self.assertTrue(result["ok"], result)
            expected = sorted([0, index // 4 * 4 + 3 - index % 4, -x, y, z]
                              for index, x, y, z in points if (x > 0) == source_positive)
            self.assertEqual(client.patch["points"], expected)
            self.assertEqual(result["data"]["center_vertices"], 0)
            for mode in ("topology", "uv"):
                with self.subTest(host=host, mode=mode):
                    client = FakeBridge(snapshot)
                    result = run_mirror(client, host, direction=direction, mode=mode)
                    self.assertFalse(result["ok"], result)
                    self.assertIn("选区仍有面横跨中线", result["error"])
                    self.assertEqual([call[1]["op"] for call in client.calls], ["snapshot"])

    def test_strict_correspondence_error_never_applies_center(self):
        snapshot = grid((-3.1, -2e-6, 3.))
        bad_uv = deepcopy(snapshot)
        for face in bad_uv["meshes"][0]["uv"]:
            for corner in face:
                if corner[0] == 0:
                    corner[2] += .03
        bad_topology = deepcopy(snapshot)
        a, b, c, d = bad_topology["meshes"][0]["faces"][0]
        bad_topology["meshes"][0]["faces"][:1] = [[a, b, c], [a, c, d]]
        unsupported_point = deepcopy(snapshot)
        unsupported_point["meshes"][0]["points"].append([99, -2., -2., -.2])
        for evidence, mode, expected_error in (
                (bad_uv, "uv", "UV"),
                (bad_topology, "topology", "不相容"),
                (unsupported_point, "uv", "分离选区")):
            with self.subTest(mode=mode, expected_error=expected_error):
                client = FakeBridge(evidence)
                result = run_mirror(client, "max", mode=mode)
                self.assertFalse(result["ok"], result)
                self.assertIn(expected_error, result["error"])
                self.assertEqual([call[1]["op"] for call in client.calls], ["snapshot"])

    def test_selected_edges_keep_continuous_nearest_matches_in_each_shell(self):
        points = [[0, 1., 0., 0.], [1, -9., 0., 0.], [2, -8., .1, 0.],
                  [3, 9., .01, 0.], [4, -1., .01, 0.]]
        snapshot = document([mesh(points, edges=[[0, 1], [1, 2], [3, 4]])])
        for host in ("max", "blender"):
            with self.subTest(host=host):
                client = FakeBridge(snapshot)
                result = run_mirror(client, host)
                self.assertTrue(result["ok"], result)
                self.assertEqual(client.patch["points"], [[0, 1, -1., 0., 0.], [0, 2, -1., 0., 0.],
                                                          [0, 4, -9., .01, 0.]])
                self.assertEqual(result["data"]["continuous_shells"], 2)
                self.assertEqual(result["data"]["reused"], 1)
                self.assertEqual(result["data"]["max_distance_cm"], 8.)

    def test_all_self_matches_can_project_without_an_ordinary_pair(self):
        points = [[0, -1e-10, 0., 0.], [1, 0., 1., 0.], [2, 1e-10, 0., 1.]]
        snapshot = document([mesh(points, [[0, 1, 2]], [[[0, 0., 0.], [1, 0., 1.], [2, 1., 0.]]])])
        for mode in ("nearest", "topology", "uv"):
            for center in (True, False):
                with self.subTest(mode=mode, center=center):
                    client = FakeBridge(snapshot)
                    result = run_mirror(client, "blender", mode=mode, center=center)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result["data"]["center_vertices"], 3)
                    self.assertEqual(result["data"]["source_vertices"], 0)
                    self.assertEqual(result["data"]["target_vertices"], 0)
                    self.assertEqual(client.patch["points"], [[0, 0, 0., 0., 0.], [0, 2, 0., 0., 1.]]
                                     if center else [])

    def test_side_vertex_self_match_uses_original_selection_and_ties_use_lowest_id(self):
        # A side point can be closest to itself even with the plane between the selected points.
        points = [[0, .1, 0., 0.], [1, -1., 0., 0.], [2, 2., 10., 0.], [3, -2., 10., 0.]]
        client = FakeBridge(document([mesh(points)]))
        result = run_mirror(client, "max")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["center_vertices"], 1)
        self.assertEqual(client.patch["points"], [[0, 0, 0., 0., 0.], [0, 1, -2., 10., 0.], [0, 3, -2., 10., 0.]])

        # Maya's left-to-right distance sum rounds the two distances to an exact tie.
        client = FakeBridge(document([mesh([[0, -3., 2e-8, 2e-8], [1, 1., 0., 0.]])]))
        result = run_mirror(client, "max")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["center_vertices"], 0)
        self.assertEqual(client.patch["points"], [[0, 0, -1., 0., 0.]])

    def test_old_or_missing_partition_version_never_applies(self):
        for host in ("blender", "max"):
            for version in (None, 1, 2, 3, 4., 5):
                with self.subTest(host=host, version=version):
                    snapshot, _ = nearest_snapshot()
                    if version is None:
                        snapshot.pop("partition_version")
                    else:
                        snapshot["partition_version"] = version
                    client = FakeBridge(snapshot)
                    result = run_mirror(client, host)
                    self.assertFalse(result["ok"], result)
                    self.assertIn("重载宿主镜像动作", result["error"])
                    self.assertEqual([call[1]["op"] for call in client.calls], ["snapshot"])
                    self.assertFalse(client.directory.exists())

    def test_invalid_snapshots_and_one_sided_selection_never_apply(self):
        basic, _ = nearest_snapshot()
        duplicate = deepcopy(basic)
        duplicate["meshes"][0]["points"].append(duplicate["meshes"][0]["points"][0])
        uneven, _ = connected_snapshot(lambda v: v)
        uneven["meshes"][0]["uv"][0].pop()
        foreign, _ = connected_snapshot()
        foreign["meshes"][0]["faces"][0][0] = 999
        foreign_edge = deepcopy(basic)
        foreign_edge["meshes"][0]["edges"].append([3, 999])
        nonfinite = deepcopy(basic)
        nonfinite["meshes"][0]["points"][0][1] = float("nan")
        for snapshot, mode, message in (
                (duplicate, "nearest", "重复顶点"),
                (nonfinite, "nearest", "非有限"),
                (document(basic["meshes"][:1]), "nearest", "平面两侧"),
                (foreign, "topology", "选区外"),
                (foreign_edge, "nearest", "选区外的边顶点"),
                (uneven, "uv", "UV 面角")):
            with self.subTest(mode=mode, message=message):
                client = FakeBridge(snapshot)
                result = run_mirror(client, "blender", mode=mode)
                self.assertFalse(result["ok"], result)
                self.assertIn(message, result["error"])
                self.assertEqual([call[1]["op"] for call in client.calls], ["snapshot"])
                self.assertFalse(client.directory.exists())

    def test_pending_write_keeps_exchange_without_replay(self):
        snapshot, expected = nearest_snapshot()
        cases = (("max", "timeout: 主线程未完成该任务；已开始的操作不会自动取消"),
                 ("blender", BridgeUnavailable("等待响应超时", "timeout")))
        for dcc, error in cases:
            with self.subTest(dcc=dcc):
                client = FakeBridge(snapshot)
                client.apply_error = error
                result = run_mirror(client, dcc)
                self.addCleanup(shutil.rmtree, client.directory, ignore_errors=True)
                self.assertFalse(result["ok"], result)
                self.assertEqual([call[1]["op"] for call in client.calls], ["snapshot", "apply"])
                self.assertEqual(client.directory, Path(result["retained_path"]))
                self.assertTrue((client.directory / "snapshot.json").is_file())
                self.assertTrue((client.directory / "patch.json").is_file())
                self.assertEqual(client.patch["points"], expected)
                self.assertIn("可能仍在执行，请核对场景后再操作", result["error"])

    def test_definite_rejection_and_pre_apply_disconnect_clean_exchange(self):
        for disconnected in (False, True):
            client = FakeBridge(nearest_snapshot()[0])
            client.disconnect = disconnected
            client.apply_error = "Traceback (most recent call last):\nValueError: 选区已经变化"
            result = run_mirror(client, "max")
            self.assertFalse(result["ok"], result)
            self.assertFalse(client.directory.exists())
            self.assertNotIn("retained_path", result)
            if disconnected:
                self.assertIn("尚未写入", result["error"])
                self.assertEqual([call[1]["op"] for call in client.calls], ["snapshot"])
            else:
                self.assertIn("选区已经变化", result["error"])
                self.assertNotIn("Traceback", result["error"])
                self.assertEqual([call[1]["op"] for call in client.calls], ["snapshot", "apply"])

    def test_loads_only_pure_solver_from_project_path(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            for package in ("maya_actions", "max_actions"):
                (project / package).mkdir()
                (project / package / "__init__.py").write_text(
                    "raise AssertionError('Host packages must not load in the desktop')", encoding="utf-8")
            for name in ("_local_mirror_match.py", "_local_mirror_plan.py", "_maya_mirror_snap.py"):
                shutil.copyfile(ROOT / "maya_actions" / name, project / "maya_actions" / name)
            index = Path("max_actions", "_vertex_color_nearest.py")
            shutil.copyfile(ROOT / index, project / index)
            with patch("paths.project_dir", return_value=str(project)):
                result = run_mirror(FakeBridge(nearest_snapshot()[0]), "blender")
                self.assertTrue(result["ok"], result)
            self.assertNotIn("maya_actions", sys.modules)
            self.assertNotIn("max_actions", sys.modules)


class Log:
    def __init__(self):
        self.entries = []

    def info(self, message):
        self.entries.append(("info", message, get_ident()))

    def warn(self, message):
        self.entries.append(("warn", message, get_ident()))

    def error(self, message):
        self.entries.append(("error", message, get_ident()))


class SharedCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def open_card(self, client, dcc):
        log = Log()
        card = create_widget(client, log, dcc=dcc)
        node = PluginNode("模型顶点镜像", card, dcc=dcc)
        node.resize(node.sizeHint())
        node.show()
        self.app.processEvents()

        def close():
            client.release.set()
            QtCore.QThreadPool.globalInstance().waitForDone(5000)
            self.app.processEvents()
            node.close()

        self.addCleanup(close)
        return node, card, log

    def click_choice(self, group, text):
        button = next(button for button in group.buttons() if button.text() == text)
        QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton, pos=QtCore.QPoint(8, button.height() // 2))
        self.assertIs(group.checkedButton(), button)

    def wait_for_action(self, card):
        for _ in range(200):
            if card.button.isEnabled():
                return
            QtTest.QTest.qWait(10)
        self.fail("Mirror card did not finish")

    def test_both_host_cards_layout_and_single_dispatch(self):
        for dcc, axis, sign, direction in (("blender", "X", "+到-", "positive_to_negative"),
                                           ("max", "Z", "-到＋", "negative_to_positive")):
            with self.subTest(dcc=dcc):
                snapshot, expected = nearest_snapshot(axis, direction)
                client = FakeBridge(snapshot)
                node, card, log = self.open_card(client, dcc)
                self.assertTrue(card.property("qzPluginContent"))
                self.assertEqual(node.width(), NODE_WIDTH)
                self.assertEqual(node.title_text, "模型顶点镜像")
                self.assertFalse(card.findChildren(QtWidgets.QComboBox))
                (box,) = card.findChildren(QtWidgets.QGroupBox)
                self.assertEqual(box.title(), "")
                self.assertEqual(card.button.text(), "镜像顶点")
                labels = card.findChildren(QtWidgets.QLabel)
                self.assertEqual({label.text() for label in labels}, {"轴向", "方向", "匹配", " "})
                groups = card.axis, card.direction, card.mode
                self.assertEqual([group.checkedButton().text() for group in groups], ["X", "+到-", "最近点"])
                self.assertEqual([[b.text() for b in g.buttons()] for g in groups],
                                 [["X", "Y", "Z"], ["+到-", "-到＋"], ["最近点", "拓扑", "UV"]])
                for group in groups:
                    self.assertTrue(group.exclusive())
                    for left, right in zip(group.buttons(), group.buttons()[1:]):
                        self.assertGreaterEqual(right.x() - left.geometry().right() - 1, 12)
                self.assertEqual(card.center.text(), "中线归零")
                self.assertTrue(card.center.isChecked())
                form = box.layout().itemAt(0).layout()
                row, role = form.getWidgetPosition(card.center)
                self.assertEqual(role, QtWidgets.QFormLayout.ItemRole.FieldRole)
                self.assertEqual(form.itemAt(row, QtWidgets.QFormLayout.ItemRole.LabelRole).widget().text(), " ")
                self.assertEqual([group.buttons()[0].x() for group in groups], [card.center.x()] * 3)
                widgets = [*labels, *card.findChildren(QtWidgets.QRadioButton), card.center, card.button]
                for widget in widgets:
                    self.assertIs(widget.parentWidget(), box)
                    self.assertTrue(widget.isVisible())
                    self.assertTrue(box.rect().contains(widget.geometry()))

                self.click_choice(card.axis, axis)
                self.click_choice(card.direction, sign)
                if dcc == "max":
                    QtTest.QTest.mouseClick(card.center, QtCore.Qt.LeftButton, pos=QtCore.QPoint(8, 8))
                    self.assertFalse(card.center.isChecked())
                client.release.clear()
                QtTest.QTest.mouseClick(card.button, QtCore.Qt.LeftButton)
                self.assertFalse(card.button.isEnabled())
                QtTest.QTest.mouseClick(card.button, QtCore.Qt.LeftButton)
                client.release.set()
                self.wait_for_action(card)
                self.assertEqual(len(client.calls), 2)
                options = dict(directory=str(client.directory), timeout=605, connect_timeout=2)
                if dcc == "max":
                    options["execution_timeout"] = 600
                self.assertEqual([item[:2] for item in client.calls], [
                    (f"local_mirror_{dcc}", dict(options, op="snapshot", axis=axis, direction=direction,
                                                mode="nearest", center=dcc == "blender")),
                    (f"local_mirror_{dcc}", dict(options, op="apply", token="opaque-标识")),
                ])
                self.assertTrue(all(worker != get_ident() for _, _, worker in client.calls))
                self.assertEqual(client.patch["points"], expected)
                self.assertFalse(client.directory.exists())
                (level, message, caller), = log.entries
                self.assertEqual((level, caller), ("info", get_ident()))
                self.assertTrue(message.startswith(f"[模型顶点镜像] 世界 {axis}=0 镜像完成"))
                self.assertIn("移动 2 点", message)
                self.assertIn("复用源点的额外目标 1 点，等距查询 2 次", message)
                self.assertIn("连续片 0，识别中线 1 点，中线归零 0 点", message)
                self.assertRegex(message, r"耗时 \d+\.\d{3} 秒$")

    def test_write_timeout_shows_confirm_then_act_and_elapsed(self):
        client = FakeBridge(nearest_snapshot()[0])
        client.apply_error = BridgeUnavailable("等待响应超时", "timeout")
        _, card, log = self.open_card(client, "blender")
        QtTest.QTest.mouseClick(card.button, QtCore.Qt.LeftButton)
        self.wait_for_action(card)
        self.addCleanup(shutil.rmtree, client.directory, ignore_errors=True)
        self.assertEqual([level for level, _, _ in log.entries], ["warn", "error"])
        self.assertTrue(all(caller == get_ident() for _, _, caller in log.entries))
        self.assertIn(str(client.directory), log.entries[0][1])
        self.assertIn("Blender 可能仍在执行，请核对场景后再操作", log.entries[1][1])
        self.assertRegex(log.entries[1][1], r"耗时 \d+\.\d{3} 秒$")


if __name__ == "__main__":
    unittest.main()

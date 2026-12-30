"""Isolated Maya GUI acceptance for the local paint influence shortcut."""

import os
from pathlib import Path
import runpy
import sys
import time
from unittest.mock import patch

from maya import OpenMayaUI, cmds, mel
from maya.api import OpenMaya as om, OpenMayaUI as omui


def _fixture():
    cmds.file(new=True, force=True)
    points = [om.MPoint(-3, -3, 0), om.MPoint(3, -3, 0), om.MPoint(0, 3, 0)]
    shape = om.MFnMesh().create(points, [3], [0, 1, 2])
    mesh = cmds.rename(om.MFnDagNode(shape).fullPathName(), "qzPickTriangle")
    joints = []
    for name, position in (("qzPickA", (0, 0, 0)), ("qzPickB", (1, 0, 0))):
        cmds.select(clear=True)
        joints.append(cmds.joint(name=name, position=position))
    skin = cmds.skinCluster(*joints, mesh, toSelectedBones=True)[0]
    for vertex, pair in enumerate(((1., 0.), (1., 0.), (0., 1.))):
        cmds.skinPercent(skin, f"{mesh}.vtx[{vertex}]", transformValue=list(zip(joints, pair)))
    cmds.setAttr(joints[0] + ".translateY", .7)
    cmds.setAttr(joints[1] + ".translateX", 1.4)
    cmds.select(mesh)
    mel.eval("ArtPaintSkinWeightsTool; ToolSettingsWindow; artAttrSkinProperties;")
    assert cmds.artAttrSkinPaintCtx(cmds.currentCtx(), q=True, skinPaintMode=True) == 1
    return mesh, joints, skin


def _panel(qt):
    panel = "modelPanel4"
    selection = cmds.ls(sl=True, long=True)
    camera = cmds.camera(name="qzPickCamera", orthographic=True, orthographicWidth=20)[0]
    cmds.setAttr(camera + ".translateZ", 20.)
    cmds.lookThru(panel, camera)
    cmds.select(selection, replace=True)
    cmds.refresh(force=True)
    return panel, *_model_view(qt, panel)


def _model_view(qt, panel):
    _, _, widgets, wrap = qt
    view = omui.M3dView.getM3dViewFromModelPanel(panel)
    return view, wrap(int(view.widget()), widgets.QWidget)


def _world_pointer(qt, view, widget, position):
    qtcore = qt[0]
    x, y, visible = view.worldToView(om.MPoint(*position))
    assert visible, (position, x, y)
    return widget.mapToGlobal(qtcore.QPoint(
        round(x * widget.width() / view.portWidth()),
        round((view.portHeight() - 1 - y) * widget.height() / view.portHeight()),
    ))


def _key(qt, key, hover, pos, receiver=None, modifiers=None, *, events=None, autorepeat=False):
    core, gui, widgets, _ = qt
    if modifiers is None:
        modifiers = core.Qt.NoModifier
    app = widgets.QApplication.instance()
    if receiver is None:
        receiver = app.focusWidget
    owner = getattr(app, "_qzPickSkinInfluenceFilter", None)

    def send_events():
        for kind in events or (core.QEvent.ShortcutOverride, core.QEvent.KeyPress, core.QEvent.KeyRelease):
            args = kind, getattr(core.Qt, "Key_" + key), modifiers, key.lower()
            event = gui.QKeyEvent(*args, True) if autorepeat else gui.QKeyEvent(*args)
            recipient = receiver() if callable(receiver) else receiver
            app.sendEvent(recipient, event)

    # Supply virtual mouse coordinates without moving the real desktop cursor.
    if owner is None:
        send_events()
    else:
        with patch.dict(owner.eventFilter.__func__.__globals__, {"_cursor_at": lambda *_: (pos, hover)}):
            send_events()


def _panel_receiver(qt, panel):
    return qt[3](int(OpenMayaUI.MQtUtil.findControl(panel)), qt[2].QWidget)


def _current(skin):
    return cmds.listConnections(skin + ".paintTrans", s=True, d=False) or []


def _influence(skin, joint):
    mel.eval(f'artSkinSelectInfluenceForCluster("artAttrSkinPaintCtx", "{joint}", "{skin}");')
    assert _current(skin) == [joint]


def _held_sampling(qt, panel, skin, joints, positive, negative, miss):
    core, _, widgets, _ = qt
    view, widget = _model_view(qt, panel)
    app = widgets.QApplication.instance()
    owner = getattr(app, "_qzPickSkinInfluenceFilter")
    runtime = owner.eventFilter.__func__.__globals__
    pick = runtime["_pick"]
    pick_times = []
    pos = _world_pointer(qt, view, widget, negative)
    hover = widget

    def sampled(*args, **kwargs):
        pick_times.append(time.perf_counter())
        return pick(*args, **kwargs)

    def move(position):
        nonlocal pos
        pos = _world_pointer(qt, view, widget, position)

    def wait(milliseconds):
        loop = core.QEventLoop()
        core.QTimer.singleShot(milliseconds, loop.quit)
        loop.exec_()

    def wait_for_picks(total):
        deadline = time.monotonic() + 1.5
        while len(pick_times) < total and time.monotonic() < deadline:
            wait(30)
        if len(pick_times) != total:
            from shiboken2 import isValid
            focus = app.focusWidget()
            raise AssertionError((total, pick_times, _current(skin), owner.held, owner.timer.isActive(),
                                  owner.last_position, pos, isValid(hover) if hover else None,
                                  focus.objectName() if focus else None, bool(owner._target((pos, hover)))))

    _influence(skin, joints[0])
    press = (core.QEvent.ShortcutOverride, core.QEvent.KeyPress)
    release = (core.QEvent.KeyRelease,)
    message_style = dict(position="topCenter", fontSize=20, frameOffset=24, fade=True,
                         fadeInTime=0, fadeStayTime=1000, fadeOutTime=150)
    with (patch.dict(runtime, {"_cursor_at": lambda *_: (pos, hover), "_pick": sampled}),
          patch.object(cmds, "inViewMessage", wraps=cmds.inViewMessage) as hud,
          patch.object(mel, "eval", wraps=mel.eval) as native):
        _key(qt, "S", widget, pos, events=press)
        assert len(pick_times) == 1 and _current(skin) == [joints[0]]
        hud.assert_called_once_with(statusMessage=joints[0], **message_style)

        # Intermediate pointer positions and synthetic keyboard repeats do not queue work.
        move(miss)
        move(positive)
        try:
            _key(qt, "S", widget, pos, events=release + press, autorepeat=True)
            assert len(pick_times) == 1, pick_times
            assert owner.held is not None and owner.timer.isActive(), owner.held
            wait_for_picks(2)
            assert _current(skin) == [joints[1]], _current(skin)
            hud.assert_called_with(statusMessage=joints[1], **message_style)
            wait(450)
            assert len(pick_times) == 2, pick_times

            move((positive[0], positive[1] - .25, positive[2]))
            wait_for_picks(3)
            assert _current(skin) == [joints[1]] and hud.call_count == 2
            move(miss)
            wait_for_picks(4)
            assert _current(skin) == [joints[1]] and hud.call_count == 2
        finally:
            _key(qt, "S", widget, pos, events=release)

        move(negative)
        wait(450)
        assert len(pick_times) == 4 and _current(skin) == [joints[1]]
        reveals = [call for call in native.call_args_list if "artSkinRevealSelected" in call.args[0]]
        assert len(reveals) == 2, reveals

        gaps = [round(1000 * (late - early), 3) for early, late in zip(pick_times, pick_times[1:])]
        assert min(gaps) >= 199., gaps
        _key(qt, "S", widget, pos, events=press)
        assert len(pick_times) == 5 and _current(skin) == [joints[0]]
        try:
            hover = None
            move(positive)
            wait(450)
            assert len(pick_times) == 5 and _current(skin) == [joints[0]]
        finally:
            _key(qt, "S", widget, pos, events=release)

    return dict(picks=4, intervals_ms=gaps, reveal_calls=len(reveals), hud_style=message_style,
                outside_viewport_during_hold=True)


def _occluded_joint(qt, panel, mesh, skin, joints):
    view, widget = _model_view(qt, panel)
    app = qt[2].QApplication.instance()
    owner = getattr(app, "_qzPickSkinInfluenceFilter")
    runtime = owner.eventFilter.__func__.__globals__
    target = joints[1]
    cmds.setAttr(target + ".translateZ", -3.)
    try:
        coords = cmds.xform(target, q=True, ws=True, rotatePivot=True)
        x, y, visible = view.worldToView(om.MPoint(*coords))
        assert visible, coords
        path, target_mesh, hit = runtime["_hit_mesh"](cmds, om, panel, view, (x, y))
        assert path.fullPathName() in cmds.ls(mesh, dag=True, type="mesh", long=True), path.fullPathName()
        assert hit[0].z > coords[2], (hit[0], coords)
        _, _, face, triangle, u, v = hit
        corners = target_mesh.getPolygonTriangleVertices(face, triangle)
        # Only fixture vertex 2 carries B. A dominates on the surface at the same pixel.
        surface_weight = (u, v, 1. - u - v)[corners.index(2)]
        assert surface_weight < .5, surface_weight
        _influence(skin, joints[0])
        point = _world_pointer(qt, view, widget, coords)
        # The active mesh really occludes the joint. Priority resolves before any ray cast.
        with patch.dict(runtime, {"_hit_mesh": lambda *_: None}):
            _key(qt, "S", widget, point)
        assert _current(skin) == [target], _current(skin)
        return dict(joint=target, joint_z=coords[2], surface_z=hit[0].z,
                    joint_weight_at_surface=surface_weight)
    finally:
        cmds.setAttr(target + ".translateZ", 0.)


def _four_views(qt, mesh, skin, joints):
    mel.eval('setNamedPanelLayout (localizedPanelLabel("Four View"));')
    panels = [panel for panel in cmds.getPanel(type="modelPanel") if _model_view(qt, panel)[1].isVisible()]
    assert len(panels) == 4, panels
    focus, hover = panels[:2]
    camera = cmds.camera(name="qzPickOtherCamera", orthographic=True, orthographicWidth=12.)[0]
    cmds.setAttr(camera + ".translate", 1.5, 0., 20.)
    cmds.lookThru(hover, camera)
    cmds.select(mesh)
    cmds.refresh(force=True)
    _influence(skin, joints[0])
    view, viewport = _model_view(qt, hover)
    point = _world_pointer(qt, view, viewport, (.3, 2.3, 0.))
    _key(qt, "K", viewport, point, receiver=lambda: _panel_receiver(qt, focus),
         modifiers=qt[0].Qt.ControlModifier | qt[0].Qt.AltModifier)
    assert _current(skin) == [joints[1]], (focus, hover, _current(skin))
    return [focus, hover]


def _test_startup(local):
    # The launcher reuses a copy of the first isolated profile and permits userSetup.
    assert "maya_bridge" not in sys.modules and "maya_actions" not in sys.modules
    assert local["active_key"](cmds) == "Ctrl+Alt+K"
    qt = local["_qt"]()
    mesh, joints, skin = _fixture()
    _, view, widget = _panel(qt)
    _influence(skin, joints[0])
    point = _world_pointer(qt, view, widget, (.3, 2.3, 0.))
    _key(qt, "K", widget, point, modifiers=qt[0].Qt.ControlModifier | qt[0].Qt.AltModifier)
    assert _current(skin) == [joints[1]]
    assert "maya_bridge" not in sys.modules
    return dict(ok=True, restarted=True, picked_without_bridge=True)


def run():
    assert os.environ.get("QZ_NATIVE_TOKEN") and os.environ.get("QZ_NATIVE_GUI") == "1"
    if os.environ.get("QZ_PICKER_RESTART_PROFILE"):
        runtime = Path(os.environ["QZ_NATIVE_PROJECT"]) / "maya_actions" / "_qz_pick_skin_influence.py"
        return _test_startup(runpy.run_path(str(runtime)))

    # Only create a startup file in the disposable runner's fresh profile.
    output = Path(os.environ["QZ_NATIVE_RESULT"]).resolve().parent
    startup = Path(cmds.internalVar(userScriptDir=True)).resolve() / "userSetup.py"
    assert (output / "profile") in startup.parents and not startup.exists()
    from maya_actions import _qz_pick_skin_influence as local
    from maya_bridge import server

    dispatch = server.dispatch
    registered = server.run(port=0)
    assert "pick_skin_influence_status" in registered and server._server_sock is not None

    qt = local._qt()
    core, _, widgets, _ = qt
    count_name = "qzPickerNativeShortcutTestCount"
    cmds.optionVar(intValue=(count_name, 0))
    callback = f'optionVar -intValue "{count_name}" (`optionVar -q "{count_name}"` + 1);'
    cmds.hotkeySet("qzPickerTest", source="Maya_Default", current=True)
    cmds.nameCommand("qzPickerOutsideCommand", annotation="Fixture global shortcut", command=callback)
    cmds.hotkey(keyShortcut="s", name="qzPickerOutsideCommand")
    mesh, joints, skin = _fixture()
    panel, _, _ = _panel(qt)
    ctx = cmds.currentCtx()
    positive, negative, miss = (.3, 2.3, 0.), (-2., -1.7, 0.), (0., -4., 0.)

    def status():
        response = dispatch("pick_skin_influence_status")
        assert response["ok"], response
        return response["data"]

    def configure(enabled, key="S", keyset="qzPickerTest"):
        return dispatch("pick_skin_influence_configure", enabled=enabled, key=key, expected_keyset=keyset)

    def press(point, key="S", other_panel=False, receiver=None, modifiers=None):
        view, widget = _model_view(qt, panel)
        pointer = _world_pointer(qt, view, widget, point)
        _key(qt, key, _panel_receiver(qt, panel).window() if other_panel else widget, pointer,
             (lambda: _panel_receiver(qt, panel)) if receiver is None else receiver, modifiers)

    user_content = b"# fixture startup content\r\n"
    startup.write_bytes(user_content)
    assert not status()["enabled"]
    assert not configure(True, keyset="Maya_Default")["ok"]
    assert startup.read_bytes() == user_content
    cmds.hotkeyCtx(type="Tool", addClient="artAttrSkin")
    cmds.runTimeCommand("qzPickerPaintRuntime", annotation="Fixture scoped shortcut",
                        hotkeyCtx="artAttrSkin", commandLanguage="mel", command=callback)
    cmds.nameCommand("qzPickerPaintCommand", annotation="Fixture scoped shortcut", command="qzPickerPaintRuntime")
    cmds.hotkey(keyShortcut="j", name="qzPickerPaintCommand")
    failure = configure(True, "J")
    assert not failure["ok"] and "qzPickerPaintCommand" in failure["error"], failure
    assert startup.read_bytes() == user_content and not status()["configured"]
    assert configure(True)["data"]["enabled"]
    server.stop()
    assert server._server_sock is None and local.active_key(cmds) == "S"
    before = [cmds.skinPercent(skin, f"{mesh}.vtx[{i}]", q=True, value=True) for i in range(3)]
    selection = cmds.ls(sl=True, long=True)
    _influence(skin, joints[0])
    press(positive)
    assert _current(skin) == [joints[1]], _current(skin)
    highlighted = cmds.treeView("theSkinClusterInflList", q=True, selectItem=True) or []
    assert joints[1] in highlighted, highlighted
    press(negative)
    assert _current(skin) == [joints[0]]
    press(miss)
    assert _current(skin) == [joints[0]]
    occluded_joint = _occluded_joint(qt, panel, mesh, skin, joints)
    held_sampling = _held_sampling(qt, panel, skin, joints, positive, negative, miss)
    _influence(skin, joints[0])
    assert not cmds.optionVar(q=count_name)
    assert cmds.ls(sl=True, long=True) == selection
    assert [cmds.skinPercent(skin, f"{mesh}.vtx[{i}]", q=True, value=True) for i in range(3)] == before

    edit = widgets.QLineEdit(_model_view(qt, panel)[1].window())
    press(positive, receiver=edit)
    assert edit.text() == "s" and _current(skin) == [joints[0]] and not cmds.optionVar(q=count_name)
    edit.deleteLater()
    press(positive, other_panel=True)
    assert cmds.optionVar(q=count_name) == 1 and _current(skin) == [joints[0]]
    cmds.setToolTo("selectSuperContext")
    press(positive)
    assert cmds.optionVar(q=count_name) == 2

    cmds.setToolTo(ctx)
    cmds.setAttr(skin + ".skinningMethod", 2)
    cmds.optionMenuGrp("artAttrSkinWeightType", e=True, select=2)
    mel.eval('artAttrSkinWeightTypeCallback("artAttrSkinPaintCtx");')
    press(positive)
    assert _current(skin) == [skin] and cmds.optionVar(q=count_name) == 3
    cmds.optionMenuGrp("artAttrSkinWeightType", e=True, select=1)
    mel.eval('artAttrSkinWeightTypeCallback("artAttrSkinPaintCtx");')
    _influence(skin, joints[0])

    # A different visible mesh in front of the triangle must not pick through it.
    occluder = cmds.polyPlane(name="qzPickOccluder", width=6, height=6, sx=1, sy=1,
                              axis=(0, 0, 1))[0]
    cmds.setAttr(occluder + ".translateZ", 1.)
    cmds.select(mesh)
    press(positive)
    assert _current(skin) == [joints[0]] and cmds.optionVar(q=count_name) == 3
    cmds.setAttr(occluder + ".visibility", False)

    assert configure(False, "F2")["ok"]
    assert not status()["enabled"] and status()["key"] == "S" and not local.active_key(cmds)
    assert startup.read_bytes() == user_content
    press(positive)
    assert cmds.optionVar(q=count_name) == 4 and _current(skin) == [joints[0]]
    assert cmds.hotkey("s", q=True, name=True) == "qzPickerOutsideCommand"
    assert configure(True, "Ctrl+Alt+K")["data"]["enabled"]
    press(positive, key="K", modifiers=core.Qt.ControlModifier | core.Qt.AltModifier)
    assert _current(skin) == [joints[1]]
    viewport_pair = _four_views(qt, mesh, skin, joints)
    cmds.setToolTo("selectSuperContext")
    geometry = cmds.polyTriangulate(mesh, constructionHistory=True)[0]
    assert cmds.nodeType(geometry) == "polyTriangulate"
    cmds.select(mesh)
    cmds.setToolTo(ctx)
    _influence(skin, joints[0])
    hovered_view, hovered_widget = _model_view(qt, viewport_pair[1])
    _key(qt, "K", hovered_widget, _world_pointer(qt, hovered_view, hovered_widget, positive),
         modifiers=core.Qt.ControlModifier | core.Qt.AltModifier)
    assert _current(skin) == [joints[0]]
    assert cmds.hotkeySet(q=True, current=True) == "qzPickerTest"
    assert startup.read_bytes().startswith(user_content)
    assert local._viewport_pixel(10, 20, 100, 100, 200, 200) == (20, 159)
    return dict(ok=True, panel=panel, same_triangle=["qzPickA", "qzPickB"], posed=True,
                original_weight_rows=before, global_fallthroughs=4, text_input=True, dq=True,
                miss=True, occluded=True, disabled=True, saved_key="Ctrl+Alt+K",
                held_sampling=held_sampling, occluded_joint_priority=occluded_joint,
                four_view_focus_and_hover=viewport_pair, unverified_history_skipped=True,
                scoped_conflict_rejected=True, passed_after_bridge_stopped=True,
                settings=local.settings_path(cmds).as_posix())

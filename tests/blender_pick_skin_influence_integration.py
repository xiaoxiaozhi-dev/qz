"""Verify the picker using actual events in a disposable Blender 5.2.5 window."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
ENV = "QZ_BLENDER_NATIVE_PICKER"
STATUS = "pick_skin_influence_status"
CONFIGURE = "pick_skin_influence_configure"
FIXTURE = "test_pick_skin_influence_fixture"
OPERATOR = "mesh.qz_pick_skin_influence"
MESH = "Picker Mesh"
RIG = "Picker Armature"
A = "Influence A"
B = "Influence B"
OTHER = "Non-deform"
UNBOUND = "Unbound"
STARTUP_FILE = "qz_pick_skin_influence.py"
CONFIG_FILE = "qz_pick_skin_influence.json"


def _write_json(path, data):
    pending = path.with_suffix(".write")
    pending.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)


def host(folder, phase):
    import importlib.util
    import traceback

    import bpy
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    from mathutils import Quaternion

    assert bpy.app.version[:3] == (5, 2, 5), bpy.app.version_string
    profile = folder / "profile"
    for kind in ("CONFIG", "SCRIPTS", "DATAFILES", "EXTENSIONS"):
        assert Path(bpy.utils.user_resource(kind)).resolve() == (profile / kind.lower()).resolve(), kind
    bpy.context.preferences.use_preferences_save = False
    bpy.context.preferences.view.show_splash = False
    online = phase in {"install", "disable"}
    bpy_path_absent = importlib.util.find_spec("blender_bridge") is None
    if online:
        sys.path.insert(0, str(ROOT))
        from blender_bridge import server

    text_input = None
    observation = None

    class WM_OT_native_picker_text_dialog(bpy.types.Operator):
        bl_idname = "wm.native_picker_text_dialog"
        bl_label = "Picker Native Text Fixture"

        typed: bpy.props.StringProperty(name="Input")

        def invoke(self, context, event):
            return context.window_manager.invoke_props_dialog(self, width=300)

        def draw(self, context):
            row = self.layout.row()
            row.activate_init = True
            row.prop(self, "typed")

        def execute(self, context):
            nonlocal text_input
            text_input = self.typed
            return {"FINISHED"}

    def context():
        window = bpy.context.window_manager.windows[0]
        area = next(area for area in window.screen.areas if area.type == "VIEW_3D")
        region = next(region for region in area.regions if region.type == "WINDOW")
        return window, area, region

    def select(window, *objects):
        layer = window.view_layer
        layer.update()
        for obj in layer.objects:
            if obj is not None:
                obj.select_set(obj in objects, view_layer=layer)
        layer.objects.active = objects[0] if objects else None

    def point(window, area, region, kind):
        if kind == "miss":
            return region.x + 24, region.y + 24
        scene = window.scene
        obj = scene.objects[MESH]
        depsgraph = bpy.context.evaluated_depsgraph_get()
        if kind == "joint":
            rig = scene.objects[RIG].evaluated_get(depsgraph)
            world = rig.matrix_world @ rig.pose.bones[B].head
        else:
            mesh = obj if kind == "base" else obj.evaluated_get(depsgraph)
            faces = {"a": (.80, .12, .08), "b": (.12, .80, .08), "base": (.75, .15, .10)}
            xyz = sum((vertex.co * weight for vertex, weight in zip(mesh.data.vertices, faces[kind], strict=True)),
                      obj.location * 0)
            world = mesh.matrix_world @ xyz
        screen = location_3d_to_region_2d(region, area.spaces.active.region_3d, world)
        assert screen is not None and 0 < screen.x < region.width and 0 < screen.y < region.height, screen
        return round(region.x + screen.x), round(region.y + screen.y)

    def fill_mesh(window):
        scene = window.scene
        data = bpy.data.meshes.new("Picker Data")
        data.from_pydata([(-1.6, -.9, 0), (-.1, -.8, 0), (-.9, .85, 0)], [], [(0, 1, 2)])
        data.update()
        obj = bpy.data.objects.new(MESH, data)
        scene.collection.objects.link(obj)
        return obj

    def fill_rig(window, kind):
        scene = window.scene
        data = bpy.data.armatures.new("Picker Bones")
        rig = bpy.data.objects.new(RIG, data)
        scene.collection.objects.link(rig)
        select(window, rig)
        bpy.ops.object.mode_set(mode="EDIT")
        for index, name in enumerate((A, B, OTHER)):
            bone = data.edit_bones.new(name)
            offset = -.1 + .15 * index
            bone.head, bone.tail = (offset, -.3, 0), (offset, .3, 0)
            if kind == "joint" and name == B:
                bone.head, bone.tail = (-1.364, -.748, -.7), (-1.364, -.148, -.7)
            bone.use_deform = name != OTHER
        bpy.ops.object.mode_set(mode="OBJECT")
        return rig

    def setup(kind="paint"):
        window, area, region = context()
        with bpy.context.temp_override(window=window, area=area, region=region):
            active = bpy.context.active_object
            if active is not None and active.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            for obj in list(window.scene.objects):
                bpy.data.objects.remove(obj, do_unlink=True)
            rig, obj = fill_rig(window, kind), fill_mesh(window)
            modifier = obj.modifiers.new("Picker Skin", "ARMATURE")
            modifier.object = rig
            for name, weights in ((A, (1., .10, .35)), (B, (0., .9, .65)),
                                  (OTHER, (1., 1., 1.)), (UNBOUND, (1., 1., 1.))):
                group = obj.vertex_groups.new(name=name)
                for index, weight in enumerate(weights):
                    group.add([index], weight, "REPLACE")
            obj.vertex_groups.active_index = obj.vertex_groups[UNBOUND].index
            if kind == "pose":
                select(window, rig)
                bpy.ops.object.mode_set(mode="POSE")
                bpy.ops.pose.select_all(action="SELECT")
            elif kind in ("paint", "combined", "joint"):
                for name in (A, B):
                    rig.pose.bones[name].location.x = 2.45
                if kind == "combined":
                    select(window, rig)
                    bpy.ops.object.mode_set(mode="POSE")
                    bpy.ops.pose.select_all(action="SELECT")
                    obj.select_set(True, view_layer=window.view_layer)
                    window.view_layer.objects.active = obj
                else:
                    select(window, obj)
                bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
            else:
                select(window, obj)
            viewport = area.spaces.active.region_3d
            viewport.view_rotation = Quaternion((1, 0, 0, 0))
            viewport.view_perspective = "ORTHO"
            viewport.view_location = (.25, 0, 0)
            viewport.view_distance = 5.5
            window.view_layer.update()
            area.tag_redraw()
        return state()

    def state():
        window, area, region = context()
        with bpy.context.temp_override(window=window, area=area, region=region):
            scene = window.scene
            rig, mesh = scene.objects.get(RIG), scene.objects.get(MESH)
            result = dict(version=bpy.app.version_string, context_mode=bpy.context.mode,
                          keyset=bpy.context.window_manager.keyconfigs.active.name,
                          blender_bridge_absent=bpy_path_absent,
                          config_dir=bpy.utils.user_resource("CONFIG"),
                          scripts_dir=bpy.utils.user_resource("SCRIPTS"),
                          popup_text=text_input)
            paint = scene.tool_settings.weight_paint
            if paint and paint.brush:
                unified = paint.unified_paint_settings
                result["brush_size"] = unified.size if unified.use_unified_size else paint.brush.size
            if rig and mesh:
                result.update(
                    active_group=mesh.vertex_groups.active.name, rig_mode=rig.mode,
                    mesh_mode=mesh.mode, bone_scale=list(rig.pose.bones[A].scale),
                    group_rows=[sorted((mesh.vertex_groups[item.group].name, item.weight)
                                       for item in vertex.groups) for vertex in mesh.data.vertices],
                    faces=[list(face.vertices) for face in mesh.data.polygons],
                    base=[list(v.co) for v in mesh.data.vertices],
                    selection=sorted(obj.name for obj in bpy.context.selected_objects),
                    lock_object_mode=scene.tool_settings.lock_object_mode,
                )
            text = bpy.data.texts.get("Picker Text")
            if text:
                result["text"] = text.as_string()
            return result

    def text_editor():
        window, _, _ = context()
        area = next((area for area in window.screen.areas if area.type == "TEXT_EDITOR"), None)
        if area is None:
            area = next(area for area in window.screen.areas if area.type == "OUTLINER")
            area.type = "TEXT_EDITOR"
        text = bpy.data.texts.get("Picker Text") or bpy.data.texts.new("Picker Text")
        area.spaces.active.text = text
        return area

    def send(kind="a", key="S", modifiers=(), text=False, value="PRESS", unicode="", move=(0, 0), at=None,
             release=True, move_event=True):
        window, area, region = context()
        with bpy.context.temp_override(window=window, area=area, region=region):
            if text:
                area = text_editor()
                region = next(region for region in area.regions if region.type == "WINDOW")
                x, y = region.x + region.width // 2, region.y + region.height // 2
            elif at is None:
                x, y = point(window, area, region, kind)
            else:
                x, y = at
            x, y = x + move[0], y + move[1]
            if move_event:
                assert window.event_simulate(type="MOUSEMOVE", value="NOTHING", x=x, y=y) is not None
            if key is None:
                return dict(point=[x, y])
            kwargs = dict(type=key, x=x, y=y, ctrl="CTRL" in modifiers, shift="SHIFT" in modifiers,
                          alt="ALT" in modifiers)
            event = {"unicode": unicode} if unicode else {}
            window.event_simulate(value=value, **event, **kwargs)
            if value == "PRESS" and release:
                window.event_simulate(value="RELEASE", **kwargs)
        return dict(sent=key, point=[x, y], text=text)

    def keymap(name):
        assert name in ("Blender", "Industry_Compatible")
        candidates = [Path(path) / f"{name}.py" for path in bpy.utils.preset_paths("keyconfig")]
        filepath = next(path for path in candidates if path.is_file())
        result = bpy.ops.preferences.keyconfig_activate(filepath=str(filepath))
        assert result == {"FINISHED"}, result
        return state()

    def conflict():
        keyconfig = bpy.context.window_manager.keyconfigs.addon
        keymap = keyconfig.keymaps.get("Weight Paint") or keyconfig.keymaps.new(name="Weight Paint", space_type="EMPTY")
        item = keymap.keymap_items.new("wm.context_toggle", "J", "PRESS", ctrl=True, alt=True)
        item.properties.data_path = "scene.tool_settings.use_auto_normalize"
        item.active = True
        return dict(id=item.id, type=item.type, idname=item.idname)

    def bindings():
        rows = []
        for keyconfig in (bpy.context.window_manager.keyconfigs.addon, bpy.context.window_manager.keyconfigs.user):
            for keymap in keyconfig.keymaps:
                for item in keymap.keymap_items:
                    if item.idname == OPERATOR or (item.type == "J" and item.ctrl and item.alt):
                        rows.append([keyconfig.name, keymap.name, item.idname, item.type,
                                     item.ctrl, item.alt, item.shift, item.active])
        return dict(bindings=sorted(rows))

    def radial_binding():
        keymap = bpy.context.window_manager.keyconfigs.user.keymaps["Weight Paint"]
        return dict(binding=any(item.idname == "wm.radial_control" and item.type == "S" and item.active
                                and item.value == "PRESS" for item in keymap.keymap_items))

    def popup():
        window, area, region = context()
        with bpy.context.temp_override(window=window, area=area, region=region):
            return dict(result=sorted(bpy.ops.wm.native_picker_text_dialog("INVOKE_DEFAULT")))

    def brush():
        window, area, region = context()
        asset = "brushes/essentials_brushes-mesh_weight.blend"
        version = ".".join(map(str, bpy.app.version[:2]))
        path = Path(bpy.app.binary_path).parent / version / "datafiles" / "assets" / asset
        assert path.is_file(), path
        with bpy.data.libraries.load(str(path), assets_only=True) as (available, _):
            name = available.brushes[0]
        with bpy.context.temp_override(window=window, area=area, region=region):
            result = bpy.ops.brush.asset_activate(
                asset_library_type="ESSENTIALS",
                relative_asset_identifier=f"{asset}/Brush/{name}",
            )
            assert result == {"FINISHED"}, result
        return state()

    def modifier_change():
        window, _, _ = context()
        obj = window.scene.objects[MESH]
        obj.modifiers.new("Picker Topology Change", "SUBSURF")
        window.view_layer.update()
        return state()

    def occlude(hide=False):
        from mathutils import Vector

        window, _, _ = context()
        obj = window.scene.objects[MESH]
        blocker = window.scene.objects.get("Picker Blocker")
        if blocker is None:
            evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
            data = bpy.data.meshes.new("Picker Blocker Data")
            coords = [evaluated.matrix_world @ vertex.co + Vector((0., 0., .3))
                      for vertex in evaluated.data.vertices]
            data.from_pydata(coords, [], [(0, 1, 2)])
            blocker = bpy.data.objects.new("Picker Blocker", data)
            window.scene.collection.objects.link(blocker)
            window.view_layer.update()
        blocker.hide_set(hide, view_layer=window.view_layer)
        window.view_layer.update()
        return state()

    def joint_reference():
        runtime = sys.modules["qz_pick_skin_influence"]
        window, area, region = context()
        with bpy.context.temp_override(window=window, area=area, region=region):
            x, y = point(window, area, region, "joint")
            xy = x - region.x, y - region.y
            depsgraph = bpy.context.evaluated_depsgraph_get()
            mesh = window.scene.objects[MESH]
            rig = window.scene.objects[RIG].evaluated_get(depsgraph)
            joint = rig.matrix_world @ rig.pose.bones[B].head
            origin, vector, distance = runtime._view_ray(region, bpy.context.region_data, xy)
            hit, surface, _, _, obj, _ = window.scene.ray_cast(depsgraph, origin, vector, distance=distance)
            assert hit and obj.original == mesh and surface.z > joint.z, (hit, surface, joint, obj)
            groups = {mesh.vertex_groups[A].index, mesh.vertex_groups[B].index}
            index = runtime._surface_group(bpy.context, mesh, depsgraph, groups, xy)
            return dict(joint=B, joint_z=joint.z, surface_z=surface.z,
                        surface_group=mesh.vertex_groups[index].name)

    def capture(enabled):
        nonlocal observation
        import blf

        runtime = sys.modules["qz_pick_skin_influence"]
        runtime._clear_labels()
        if not enabled:
            runtime._pick, runtime._draw_label = observation["originals"]
            observation = None
            return {}
        samples, labels = [], []
        pick, draw = runtime._pick, runtime._draw_label
        observation = dict(samples=samples, labels=labels, originals=(pick, draw))

        def record_pick(context, xy, initial=False):
            now = time.monotonic()
            pick(context, xy, initial=initial)
            samples.append(dict(t=now, xy=list(xy), initial=initial,
                                target=context.weight_paint_object.vertex_groups.active.name))

        def record_draw():
            geometry = {}
            draw_text, place, resize = blf.draw, blf.position, blf.size

            def record_position(font, x, y, z):
                geometry["position"] = [x, y]
                place(font, x, y, z)

            def record_size(font, size):
                geometry["size"] = size
                resize(font, size)

            def record_text(font, name):
                region = bpy.context.region
                entry = dict(geometry, name=name, region=[region.width, region.height])
                if not labels or labels[-1] != entry:
                    labels.append(entry)
                draw_text(font, name)

            blf.draw, blf.position, blf.size = record_text, record_position, record_size
            try:
                draw()
            finally:
                blf.draw, blf.position, blf.size = draw_text, place, resize

        runtime._pick, runtime._draw_label = record_pick, record_draw
        return {}

    def captured():
        runtime = sys.modules["qz_pick_skin_influence"]
        return dict(samples=list(observation["samples"]), drawn=list(observation["labels"]),
                    current=[(row[1], row[2]) for row in runtime._labels.values()],
                    hold_active=bool(runtime._holds))

    def hold_status():
        runtime = sys.modules["qz_pick_skin_influence"]
        return dict(active=bool(runtime._holds), visible=bool(runtime._labels))

    def deactivate():
        window, area, region = context()
        with bpy.context.temp_override(window=window, area=area, region=region):
            x, y = point(window, area, region, "a")
        assert window.event_simulate(type="WINDOW_DEACTIVATE", value="NOTHING", x=x, y=y) is not None
        return {}

    def jitter():
        window, area, region = context()
        with bpy.context.temp_override(window=window, area=area, region=region):
            locations = [point(window, area, region, kind) for kind in ("a", "b")]
        moves = iter((x + i % 7, y) for i in range(32) for x, y in (locations[i % 2],))

        def push():
            position = next(moves, None)
            if position is None:
                return None
            window.event_simulate(type="MOUSEMOVE", value="NOTHING", x=position[0], y=position[1])
            return .035

        bpy.app.timers.register(push, first_interval=.01)
        return {}

    def close():
        bpy.ops.wm.quit_blender()
        return None

    def fixture(op="state", **params):
        if op == "quit":
            bpy.app.timers.register(close, first_interval=.65)
            return dict(scheduled=True)
        if op == "enable_file_loop":
            bpy.app.timers.register(file_loop, first_interval=.05)
            return dict(scheduled=True)
        commands = dict(setup=setup, state=state, send=send, keymap=keymap,
                        conflict=conflict, bindings=bindings, popup=popup, brush=brush,
                        radial_binding=radial_binding, topology_change=modifier_change, occlude=occlude,
                        joint_reference=joint_reference, capture=capture, captured=captured, jitter=jitter,
                        hold_status=hold_status, deactivate=deactivate)
        return commands[op](**params)

    def file_loop():
        request = folder / "request.json"
        if request.is_file():
            kwargs = json.loads(request.read_text(encoding="utf-8"))
            request.unlink()
            try:
                report = dict(ok=True, data=fixture(**kwargs))
            except Exception:
                report = dict(ok=False, error=traceback.format_exc())
            _write_json(folder / "reply.json", report)
        return .025

    def begin():
        bpy.utils.register_class(WM_OT_native_picker_text_dialog)
        if online:
            port = int((folder / "port.txt").read_text(encoding="ascii"))
            server.run(port=port, user_root=folder / "user-plugins")
            server.ACTIONS[FIXTURE] = fixture
        else:
            assert bpy_path_absent, sys.path
            bpy.app.timers.register(file_loop, first_interval=.05)
        return None

    bpy.app.timers.register(begin, first_interval=.1)


def _wait_response(get, process, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = get()
        if result:
            return result
        assert process.poll() is None, f"Isolated Blender exited with code {process.returncode}"
        time.sleep(.035)
    raise AssertionError("Isolated Blender did not respond")


def _successful(reply):
    assert reply.get("ok"), reply
    return reply["data"]


def _file_control(folder, process, op, **params):
    request, reply = folder / "request.json", folder / "reply.json"
    _write_json(request, dict(op=op, **params))
    path = _wait_response(lambda: reply if reply.is_file() else None, process, seconds=20)
    result = _successful(json.loads(path.read_text(encoding="utf-8")))
    path.unlink()
    return result


def _blender(executable, folder, phase, env):
    command = [str(executable), "--offline-mode", "--no-window-focus", "--enable-event-simulate",
               "--python-exit-code", "1", "--python", str(HERE)]
    if phase == "install":
        command.insert(1, "--factory-startup")
    log = (folder / f"{phase}.log").open("wb")
    try:
        return subprocess.Popen(command, cwd=folder, env=dict(env, QZ_PICKER_NATIVE_PHASE=phase),
                                stdout=log, stderr=subprocess.STDOUT)
    finally:
        log.close()


def _exercise(client, folder):
    def call(action, **params):
        return _successful(client.call(action, timeout=8, connect_timeout=2, **params))

    def control(op="state", **params):
        return call(FIXTURE, op=op, **params)

    def configure(key, enabled, keyset):
        return client.call(CONFIGURE, timeout=8, enabled=enabled, key=key, expected_keyset=keyset)

    def stable(before, after):
        keys = ("context_mode", "rig_mode", "mesh_mode", "group_rows", "faces", "base", "selection", "lock_object_mode")
        assert all(before[key] == after[key] for key in keys), (before, after)

    def send(**params):
        controls = control("send", **params)
        time.sleep(.17)
        return control(), controls["point"]

    baseline = control("setup", kind="combined")
    keyset = baseline["keyset"]
    assert keyset == "Blender", baseline
    initial = call(STATUS)
    assert initial["enabled"] is False and initial["keyset"] == keyset, initial
    send(kind="miss")
    send(kind="miss", key="TWO", unicode="2")
    native_fallback, _ = send(kind="miss", key="RET")
    assert native_fallback["bone_scale"] == [2., 2., 2.], (baseline, native_fallback)

    started = control("setup")
    assert started["faces"] == [[0, 1, 2]], started
    enabled = _successful(configure("S", True, keyset))
    assert enabled["enabled"] is True and enabled["key"] == "S", enabled
    assert (Path(started["scripts_dir"]) / "startup" / STARTUP_FILE).is_file(), started
    assert (Path(started["config_dir"]) / CONFIG_FILE).is_file(), started

    first, at_a = send(kind="a")
    second, at_b = send(kind="b")
    assert first["active_group"] == A and second["active_group"] == B, (first, second)
    assert at_a != at_b
    for outcome in (first, second):
        stable(started, outcome)
    evaluated_only, base_point = send(kind="base")
    assert evaluated_only["active_group"] == B and base_point != at_a, evaluated_only
    stable(started, evaluated_only)

    control("capture", enabled=True)
    held, _ = send(kind="a", release=False)
    first_hold = control("captured")
    assert held["active_group"] == A and first_hold["hold_active"] and len(first_hold["samples"]) == 1, first_hold
    assert first_hold["samples"][0]["initial"] and first_hold["current"][0][0] == A, first_hold
    control("jitter")
    time.sleep(1.5)
    continuous = control("captured")
    timestamps = [row["t"] for row in continuous["samples"]]
    intervals = [b - a for a, b in zip(timestamps, timestamps[1:])]
    assert len(timestamps) >= 4 and min(intervals) >= .199, continuous
    assert all(not row["initial"] for row in continuous["samples"][1:]), continuous
    assert {row["target"] for row in continuous["samples"]} >= {A, B}, continuous
    time.sleep(.25)
    assert control("captured")["samples"] == continuous["samples"]
    send(kind="b", value="RELEASE", move_event=False)
    send(kind="b", key=None)
    stopped = control("captured")
    assert not stopped["hold_active"] and stopped["samples"] == continuous["samples"], stopped
    assert stopped["drawn"] and all(row["position"][1] >= row["region"][1] * .8
                                   and row["size"] >= 18 for row in stopped["drawn"]), stopped
    time.sleep(1.05)
    assert not control("captured")["current"]
    send(kind="a", release=False)
    assert control("hold_status")["active"]
    control("deactivate")
    time.sleep(.25)
    assert not control("hold_status")["active"]
    control("capture", enabled=False)
    stable(started, control())

    joint_setup = control("setup", kind="joint")
    joint_evidence = control("joint_reference")
    assert joint_evidence["surface_group"] == A, joint_evidence
    joint_pick, _ = send(kind="joint")
    assert joint_pick["active_group"] == B, joint_pick
    stable(joint_setup, joint_pick)

    unsupported = control("setup")
    changed_mesh = control("topology_change")
    unchanged, _ = send(at=at_a)
    assert unchanged == changed_mesh and unchanged["active_group"] == UNBOUND, unchanged
    stable(unsupported, unchanged)

    control("setup")
    blocked = control("occlude")
    invisible, _ = send(kind="a")
    assert invisible["active_group"] == UNBOUND, invisible
    stable(blocked, invisible)
    control("occlude", hide=True)
    visible, _ = send(kind="a")
    assert visible["active_group"] == A, visible

    combined = control("setup", kind="combined")
    assert combined["context_mode"] == "PAINT_WEIGHT" and combined["rig_mode"] == "POSE", combined
    weighted, _ = send(kind="a")
    assert weighted["active_group"] == A, weighted
    missed, _ = send(kind="miss")
    send(kind="miss", key="TWO", unicode="2")
    missed_final, _ = send(kind="miss", key="RET")
    assert missed["active_group"] == A and missed_final["bone_scale"] == combined["bone_scale"], missed_final
    stable(combined, missed_final)

    pose = control("setup", kind="pose")
    assert pose["context_mode"] == "POSE", pose
    send(kind="miss")
    send(kind="miss", key="TWO", unicode="2")
    scaled, _ = send(kind="miss", key="RET")
    assert scaled["bone_scale"] == [2., 2., 2.] and scaled["active_group"] == UNBOUND, (pose, scaled)
    stable(pose, scaled)

    text_before = control("setup")
    typed, _ = send(text=True, unicode="s")
    assert typed["text"] == "s" and typed["active_group"] == UNBOUND, typed
    stable(text_before, typed)

    _, location = send(key=None)
    assert control("popup")["result"] == ["RUNNING_MODAL"]
    send(at=location, unicode="s")
    send(at=location, key="RET")
    dialog, _ = send(at=location, key="RET")
    assert dialog["popup_text"] == "s" and dialog["active_group"] == UNBOUND, dialog

    marker = control("conflict")
    original = control("bindings")
    rejected = configure("Ctrl+Alt+J", True, keyset)
    assert not rejected["ok"] and rejected["error"], (marker, rejected)
    assert control("bindings") == original and call(STATUS) == enabled

    other = control("keymap", name="Industry_Compatible")
    assert other["keyset"] != keyset, other
    blocked_status = call(STATUS)
    assert not blocked_status["enabled"] and blocked_status["configured"] and blocked_status["conflict"], blocked_status
    assert control("radial_binding")["binding"]
    initial_brush = control("brush")["brush_size"]
    send(kind="b", release=False)
    radial, _ = send(kind="b", key=None, move=(85, 0))
    assert radial["active_group"] == UNBOUND, radial
    canceled, _ = send(kind="b", key="ESC")
    send(kind="b", key="S", value="RELEASE")
    assert canceled["brush_size"] == initial_brush and canceled["active_group"] == UNBOUND, (initial_brush, canceled)
    previous = control("bindings")
    rejected_industry = configure("S", True, other["keyset"])
    assert not rejected_industry["ok"] and rejected_industry["error"], rejected_industry
    assert control("bindings") == previous, (previous, control("bindings"))
    custom = _successful(configure("Ctrl+Alt+F10", True, other["keyset"]))
    assert custom["enabled"] and custom["key"].lower() == "ctrl+alt+f10", custom
    no_modifiers, _ = send(kind="b", key="F10")
    assert no_modifiers["active_group"] == UNBOUND, no_modifiers
    release_only, _ = send(kind="b", key="F10", modifiers=["CTRL", "ALT"], value="RELEASE")
    assert release_only["active_group"] == UNBOUND, release_only
    changed, _ = send(kind="b", key="F10", modifiers=["CTRL", "ALT"])
    assert changed["active_group"] == B, changed
    control("keymap", name="Blender")
    persisted = _successful(configure("Ctrl+Alt+F10", True, keyset))
    return dict(status_before=initial, enabled=enabled, same_face=[at_a, at_b], base_point=base_point,
                same_face_groups=[first["active_group"], second["active_group"]], evaluated_only=True,
                occluded_joint_priority=joint_evidence, held_sample_intervals_ms=[round(i * 1000, 3) for i in intervals],
                release_and_stationary_stop=True, window_deactivation=True, large_upper_viewport_labels=stopped["drawn"],
                combined_without_picker=native_fallback["bone_scale"], combined_miss=missed_final["bone_scale"],
                miss_consumed=True, pose_scale=scaled["bone_scale"],
                text_typed=typed["text"], armature_weights_and_selection_preserved=True,
                viewport_popup_input=dialog["popup_text"], topology_change_preserved=True,
                solid_occlusion_blocked=True, conflict=rejected["error"],
                industry_conflict=rejected_industry["error"], changed_preset=blocked_status,
                native_radial_binding=True, native_radial_move_observed=radial["brush_size"] != initial_brush,
                native_radial_sizes=[initial_brush, radial["brush_size"], canceled["brush_size"]], custom=custom,
                persisted=persisted, modifiers_and_press_required=True)


def _offline(folder, executable, env, phase, expected):
    process = _blender(executable, folder, phase, env)

    def control(op, **params):
        return _file_control(folder, process, op, **params)

    try:
        state = control("setup")
        assert state["blender_bridge_absent"], state
        assert state["keyset"] == "Blender", state
        control("send", kind="b", key="F10", modifiers=["CTRL", "ALT"])
        time.sleep(.2)
        actual = control("state")
        assert actual["active_group"] == (B if expected else UNBOUND), actual
        assert actual["group_rows"] == state["group_rows"], actual
        report = dict(group=actual["active_group"], no_importable_qz_bridge=True,
                      keyset=actual["keyset"], bindings=control("bindings")["bindings"])
        assert bool(report["bindings"]) == expected, report
        assert control("quit")["scheduled"]
        assert process.wait(timeout=10) == 0
        return report
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def main(executable):
    sys.path.insert(0, str(ROOT))
    from dcc_bridge import DccClient

    (ROOT / "build").mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="blender-pick-skin-influence-", dir=ROOT / "build"))
    print(f"Native output: {folder}", flush=True)
    scratch = folder / "temp"
    scratch.mkdir()
    profile = folder / "profile"
    profile.mkdir()
    resource_dirs = {f"BLENDER_USER_{kind}": str(profile / kind.lower())
                     for kind in ("CONFIG", "SCRIPTS", "DATAFILES", "EXTENSIONS")}
    for path in resource_dirs.values():
        Path(path).mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (folder / "port.txt").write_text(str(port), encoding="ascii")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("BLENDER_USER_", "PYTHON"))}
    env.update(BLENDER_USER_RESOURCES=str(profile), TEMP=str(scratch), TMP=str(scratch), **resource_dirs,
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", **{ENV: str(folder)})

    process = _blender(executable, folder, "install", env)
    client = DccClient.for_dcc("blender", port=port)
    try:
        _wait_response(lambda: client.probe()["state"] == "ready", process, seconds=30)
        _successful(client.call("bridge_connect", client_id="native-skin-picker", timeout=8))
        report = _exercise(client, folder)
        _successful(client.call(FIXTURE, op="enable_file_loop", timeout=8))
        _successful(client.call("bridge_disconnect", timeout=8))
        assert client.probe()["state"] == "offline"
        before = _file_control(folder, process, "setup")
        assert before["active_group"] == UNBOUND, before
        _file_control(folder, process, "send", kind="b", key="F10", modifiers=["CTRL", "ALT"])
        time.sleep(.2)
        after = _file_control(folder, process, "state")
        assert after["active_group"] == B and after["group_rows"] == before["group_rows"], after
        report["after_bridge_disconnect"] = dict(group=after["active_group"], port_closed=True)
        _file_control(folder, process, "quit")
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    report["restart_without_qz"] = _offline(folder, executable, env, "restart", True)
    process = _blender(executable, folder, "disable", env)
    client = DccClient.for_dcc("blender", port=port)
    try:
        _wait_response(lambda: client.probe()["state"] == "ready", process, seconds=30)
        current = _successful(client.call(STATUS, timeout=8))
        assert current["enabled"] and current["key"].lower() == "ctrl+alt+f10", current
        _successful(client.call(FIXTURE, op="conflict", timeout=8))
        bindings_before = _successful(client.call(FIXTURE, op="bindings", timeout=8))["bindings"]
        native = [row for row in bindings_before if row[2] != OPERATOR]
        assert native, bindings_before
        _successful(client.call(FIXTURE, op="setup", timeout=8))
        _successful(client.call(FIXTURE, op="send", kind="b", key="F10", modifiers=["CTRL", "ALT"],
                                release=False, timeout=8))
        time.sleep(.17)
        assert _successful(client.call(FIXTURE, op="hold_status", timeout=8)) == dict(active=True, visible=True)
        disabled = _successful(client.call(CONFIGURE, timeout=8, enabled=False,
                                            key=current["key"], expected_keyset=current["keyset"]))
        assert not disabled["enabled"], disabled
        assert _successful(client.call(FIXTURE, op="hold_status", timeout=8)) == dict(active=False, visible=False)
        _successful(client.call(FIXTURE, op="send", kind="b", key="F10", modifiers=["CTRL", "ALT"],
                                value="RELEASE", move_event=False, timeout=8))
        bindings_after = _successful(client.call(FIXTURE, op="bindings", timeout=8))["bindings"]
        assert bindings_after == native, (bindings_before, bindings_after)
        report["disabled"] = dict(status=disabled, native_bindings_preserved=bindings_after,
                                  clears_active_hold_and_hud=True)
        _successful(client.call(FIXTURE, op="quit", timeout=8))
        _successful(client.call("bridge_disconnect", timeout=8))
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    report["disabled_restart_without_qz"] = _offline(folder, executable, env, "disabled", False)
    _write_json(folder / "result.json", dict(ok=True, tests=report))
    print("PASS Blender 5.2.5 native picker events and disconnected startup")


if __name__ == "__main__":
    if ENV in os.environ:
        host(Path(os.environ[ENV]), os.environ["QZ_PICKER_NATIVE_PHASE"])
    elif len(sys.argv) == 2:
        main(Path(sys.argv[1]).resolve(strict=True))
    else:
        raise SystemExit("Usage: blender_pick_skin_influence_integration.py <Blender 5.2.5 exe>")

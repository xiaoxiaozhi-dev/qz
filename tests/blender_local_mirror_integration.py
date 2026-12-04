"""Exercise indexed vertex mirror over TCP in a disposable Blender 5.2.5 GUI."""
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
from struct import pack
import subprocess
import sys
import tempfile
import time
from math import dist


HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
OUTPUT = "QZ_BLENDER_LOCAL_MIRROR_TEST"
ACTION = "local_mirror_blender"
PROBE = "test_local_mirror_fixture"
SHEET = ((0, 0, 0), (0, 200, 0), (100, 0, 20), (150, 200, 15),
         (-130, 12, -5), (-140, 210, 30), (-280, 10, -2), (-300, 230, 32))
SHEET_FACES = ((0, 2, 3, 1), (0, 1, 5, 4), (4, 5, 7, 6))
CROSS = ((100, 0, 0), (100, 200, 0), (300, 200, 0), (300, 0, 0),
         (-110, 0, 0), (-110, 200, 0), (-340, 200, 0), (-340, 0, 0))
CROSS_FACES = ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1))
CROSS_UV_SIDE = (1 + .1j, 1 + 2.3j, 3 + 2.5j, 3.5 + .2j)
CROSS_UV = CROSS_UV_SIDE + tuple(-uv.conjugate() for uv in CROSS_UV_SIDE)
MIDLINE_UV = (0j, .2 + 2.9j, 2 + .1j, 2.4 + 2.1j, 2 + .1j, 2.4 + 2.1j)
THIN = ((100, 0, 0), (100, 200, 0), (100, 0, 200), (-2e-5, 5, 5),
        (-40, 205, 2), (-65, 4, 150), (140, 400, 0), (-2e-5, 402, 0))
ZIGZAG = ((-2e-5, 0, 0), (2e-5, 200, 0), (-2e-5, 400, 0),
          (100, 0, 0), (145, 195, 9), (170, 399, 3),
          (-130, 5, 7), (-150, 200, 1), (-165, 405, 10), (60, 108, 10))
ZIGZAG_FACES = ((0, 3, 9), (3, 4, 9), (4, 1, 9), (1, 0, 9), (1, 4, 5, 2),
                (0, 1, 7, 6), (1, 2, 8, 7))
SHELLS = ((80, 0, 0), (80, 100, 0), (-300, 3, 0), (-300, 105, 0),
          (300, 1, 0), (300, 101, 0), (-90, 5, 0), (-90, 106, 0),
          (150, 1000, 0), (180, 1100, 20), (155, 1000, 90),
          (-250, 1002, 0), (-215, 1103, 25), (-180, 1000, 84))
SHELL_FACES = ((0, 2, 3, 1), (4, 6, 7, 5), (8, 9, 10), (11, 13, 12))
POINTS = ((100, 0, 0), (100, 300, 0), (120, 400, 200), (200, 100, 400), (150, -200, 100))
FACES = ((0, 1, 2, 3), (0, 3, 4))
PERM = (3, 1, 4, 0, 2)
TARGET_FACES = tuple(tuple(PERM.index(v) for v in reversed(face)) for face in reversed(FACES))
UV = (0j, 2 + .2j, 3 + 1.9j, .5 + 2.2j, -1 + .9j)


def reflect(point, axis=0):
    return tuple(-value if index == axis else value for index, value in enumerate(point))


def run_host(output):
    import bpy
    import bmesh
    from mathutils import Vector
    from blender_bridge import server

    assert bpy.app.version[:3] == (5, 2, 5), bpy.app.version_string
    bpy.context.preferences.view.show_splash = False
    bpy.context.preferences.edit.use_global_undo = True

    def window():
        return bpy.context.window_manager.windows[0]

    def units():
        scene = window().scene
        return scene.unit_settings.scale_length * 100

    def editor():
        return next(area for area in window().screen.areas if area.type in {"VIEW_3D", "IMAGE_EDITOR"})

    def mesh(name, points, faces, *, transformed=False, uv=None, seam=False):
        scene, layer = window().scene, window().view_layer
        data = bpy.data.meshes.new(name + " Data")
        data.from_pydata([(0, 0, 0)] * len(points), [], faces)
        obj = bpy.data.objects.new(name, data)
        scene.collection.objects.link(obj)
        if transformed:
            parent = bpy.data.objects.new(name + " Parent", None)
            scene.collection.objects.link(parent)
            parent.location, parent.rotation_euler = (1, -2, .25), (.2, -.1, .35)
            obj.parent = parent
            obj.location, obj.rotation_euler = (.3, -.2, .1), (.1, .25, -.3)
            obj.scale = (-.75, 1.6, .85)
        layer.update()
        inverse = obj.matrix_world.inverted()
        for vertex, point in zip(data.vertices, points):
            vertex.co = inverse @ (Vector(point) / units())
        uv_layer = data.uv_layers.new(name="Mirror UV")
        for polygon in data.polygons:
            for slot, index in enumerate(polygon.loop_indices):
                vertex = data.loops[index].vertex_index
                coord = uv[polygon.index][slot] if uv else complex(vertex / 10, vertex / 30 + polygon.index)
                uv_layer.uv[index].vector = (coord.real, coord.imag)
        if seam:
            shared = {0, 3} if name == "Source" else {PERM.index(0), PERM.index(3)}
            next(edge for edge in data.edges if set(edge.vertices) == shared).use_seam = True
        color = data.color_attributes.new(name="Mirror Tint", type="FLOAT_COLOR", domain="CORNER")
        for index, value in enumerate(color.data):
            value.color = (index / 64, .25, 1 - index / 64, 1)
        data.update()
        return obj

    def select(*objects):
        layer = window().view_layer
        for obj in layer.objects:
            if obj is not None:
                obj.select_set(obj in objects, view_layer=layer)
        layer.objects.active = objects[0] if objects else None

    def bind(obj):
        scene = window().scene
        rig = bpy.data.objects.new("Mirror Rig", bpy.data.armatures.new("Mirror Bones"))
        scene.collection.objects.link(rig)
        window().view_layer.update()
        select(rig)
        bpy.ops.object.mode_set(mode="EDIT")
        for index, name in enumerate(("Root", "Tip")):
            bone = rig.data.edit_bones.new(name)
            bone.head, bone.tail = (0, index, 0), (0, index, 1)
        bpy.ops.object.mode_set(mode="OBJECT")
        obj.modifiers.new("Mirror Armature", "ARMATURE").object = rig
        for column, name in enumerate(("Root", "Tip")):
            group = obj.vertex_groups.new(name=name)
            for index in range(len(obj.data.vertices)):
                value = (index + 1) / (len(obj.data.vertices) + 1)
                group.add([index], value if column == 0 else 1 - value, "REPLACE")

    def edit(objects, kind):
        settings = window().scene.tool_settings
        synced = kind != "uv_independent"
        settings.use_uv_select_sync = synced
        settings.uv_select_mode = "VERTEX"
        edge_mode = kind in {"edge", "disconnected_edges"}
        settings.mesh_select_mode = (kind == "vertex", edge_mode, kind != "vertex" and not edge_mode)
        select(*objects)
        bpy.ops.object.mode_set(mode="EDIT")
        for obj in objects:
            bm = bmesh.from_edit_mesh(obj.data)
            bm.verts.ensure_lookup_table()
            for seq in (bm.faces, bm.edges, bm.verts):
                for elem in seq:
                    elem.select_set(False)
            bm.select_history.clear()
            if kind == "vertex":
                for index in (2, 3, 4, 5):
                    bm.verts[index].select_set(True)
                bm.select_history.add(bm.verts[5])
            elif edge_mode:
                chosen = ({0, 2}, {1, 3}) if kind == "disconnected_edges" else ({2, 3}, {4, 5})
                for edge in bm.edges:
                    if {vertex.index for vertex in edge.verts} in chosen:
                        edge.select_set(True)
            else:
                face_ids = {0, 1} if len(objects) == 1 else {0 if obj.name == "Source" else 1}
                for face in bm.faces:
                    face.select_set(face.index in face_ids or not synced)
            bm.select_flush_mode()
            if not synced:
                for face in bm.faces:
                    face.uv_select_set(False)
                    for loop in face.loops:
                        loop.uv_select_edge_set(False)
                        loop.uv_select_vert_set(False)
                for face in bm.faces:
                    if face.index in face_ids:
                        face.uv_select_set(True)
                bm.uv_select_sync_valid = True
            elif kind == "uv_sync":
                bm.uv_select_sync_valid = False
            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        if kind.startswith("uv_"):
            editor().ui_type = "UV"

    def mesh_state(obj):
        editing = obj.mode == "EDIT"
        bm = bmesh.from_edit_mesh(obj.data) if editing else bmesh.new()
        if not editing:
            bm.from_mesh(obj.data)
        try:
            uv = bm.loops.layers.uv.active
            tint = bm.loops.layers.float_color.get("Mirror Tint")
            weights = bm.verts.layers.deform.active
            return {
                "points": [list((obj.matrix_world @ vert.co) * units()) for vert in bm.verts],
                "vertex_bits": [pack("<3f", *vert.co).hex() for vert in bm.verts],
                "face_vertices": [[vert.index for vert in face.verts] for face in bm.faces],
                "colors": [[list(loop[tint]) for loop in face.loops] for face in bm.faces],
                "uv": [[list(loop[uv].uv) for loop in face.loops] for face in bm.faces],
                "uv_name": obj.data.uv_layers.active.name,
                "vertex_groups": [group.name for group in obj.vertex_groups],
                "weights": [sorted(vert[weights].items()) for vert in bm.verts] if weights else [],
                "modifiers": [(modifier.name, modifier.type, modifier.object.name)
                              for modifier in obj.modifiers if modifier.type == "ARMATURE"],
                "matrix": [list(row) for row in obj.matrix_world],
                "mesh_selection": [[elem.index for elem in seq if elem.select]
                                   for seq in (bm.verts, bm.edges, bm.faces)],
                "uv_selection": [[(loop.uv_select_vert, loop.uv_select_edge)
                                  for loop in face.loops] for face in bm.faces] if editing else [],
                "selection_history": [(type(elem).__name__, elem.index) for elem in bm.select_history],
                "seam_edges": sorted(sorted(vert.index for vert in edge.verts) for edge in bm.edges if edge.seam),
            }
        finally:
            if not editing:
                bm.free()

    def state():
        layer = window().view_layer
        layer.update()
        settings = window().scene.tool_settings
        return dict(mode=bpy.context.mode, editor=editor().ui_type, sync=settings.use_uv_select_sync,
                    uv_mode=settings.uv_select_mode, mesh_mode=list(settings.mesh_select_mode), cm_per_unit=units(),
                    selected=sorted(obj.name for obj in layer.objects if obj and obj.select_get(view_layer=layer)),
                    active=layer.objects.active.name if layer.objects.active else None,
                    meshes={obj.name: mesh_state(obj) for obj in layer.objects if obj and obj.type == "MESH"})

    def setup(kind, component=None, variant=None, axis=0):
        editor().ui_type = "VIEW_3D"
        if bpy.context.mode == "EDIT_MESH":
            bpy.ops.object.mode_set(mode="OBJECT")
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        scene = window().scene
        scene.unit_settings.system = "METRIC"
        scene.unit_settings.scale_length = .25
        scene.tool_settings.use_uv_select_sync = True
        if kind == "sheet":
            obj = mesh("Sheet", SHEET, SHEET_FACES)
            bind(obj)
            objects = (obj,)
        elif kind == "cross":
            if variant == "only":
                indices = (0, 1, 4, 5)
                points = [CROSS[i] for i in indices]
                coords = [CROSS_UV[i] for i in indices]
                faces = ((0, 2, 3, 1),)
            else:
                points, coords, faces = CROSS, CROSS_UV, CROSS_FACES
            uv = [[coords[v] for v in face] for face in faces]
            objects = (mesh("Sheet", points, faces, uv=uv),)
        elif kind == "midline":
            offset = {"exact": 0., "near_negative": -2e-5, "near_positive": 2e-5}[variant]
            points = [(offset, *point[1:]) for point in SHEET[:2]] + list(SHEET[2:6])
            faces = SHEET_FACES[:2]
            uv = [[MIDLINE_UV[v] for v in face] for face in faces]
            objects = (mesh("Sheet", points, faces, uv=uv),)
        elif kind == "thin":
            points = [reflect(point) for point in THIN] if variant == "reverse" else THIN
            objects = (mesh("Sheet", points, ((0, 1, 2), (3, 4, 5))),)
        elif kind == "zigzag":
            objects = (mesh("Sheet", ZIGZAG, ZIGZAG_FACES),)
        elif kind == "shells":
            objects = (mesh("Sheet", SHELLS, SHELL_FACES),)
        elif kind == "touching_shells":
            points = ((0, 0, 0), (80, 100, 0), (-120, 100, 0), (80, -100, 0), (-120, -100, 0))
            objects = (mesh("Sheet", points, ((0, 2, 1), (0, 3, 4))),)
        elif kind == "axes":
            source = ((120, 0, 10), (160, 370, 0), (115, 90, 300))
            target = ((-110, -20, 10), (-172, 50, 56), (-100, 410, -10), (-152, 103, 322))
            sign = -1 if axis == 1 else 1

            def orient(point):
                coords = list(point)
                coords[0] *= sign
                coords[0], coords[axis] = coords[axis], coords[0]
                return coords

            objects = (mesh("Target", list(map(orient, target)), ((0, 1, 2, 3),), transformed=True),
                       mesh("Source", list(map(orient, source)), ((0, 1, 2),)))
        else:
            coords = list(UV)
            if variant == "overlap":
                coords[4] = coords[2]
            align = {
                "shift_scale": lambda value: 5 - 3j + (1.2 + .6j) * value,
                "flip_scale": lambda value: 2 + 6j + (.2 + 2j) * value.conjugate(),
            }.get(variant, lambda value: value)
            src_uv = [[coords[v] for v in face] for face in FACES]
            dst_uv = [[align(coords[PERM[v]]) for v in face] for face in TARGET_FACES]
            if variant == "wrong_uv":
                dst_uv[1][1] += .3j
            if variant == "seam":
                dst_uv[0] = [10 + 2j - 3j * value for value in dst_uv[0]]
            want = [reflect(POINTS[v]) for v in PERM]
            displaced = [(x - 40, y + 30, z + 15) for x, y, z in want]
            objects = (mesh("Source", POINTS, FACES, uv=src_uv, seam=variant == "seam"),
                       mesh("Target", displaced, TARGET_FACES, uv=dst_uv, seam=variant == "seam"))
        if component:
            edit(objects, component)
        else:
            select(*objects)
        bpy.ops.ed.undo_push(message="Local Mirror Fixture")
        return state()

    def fixture(op="state", **params):
        area = editor()
        region = next(item for item in area.regions if item.type == "WINDOW")
        with bpy.context.temp_override(window=window(), area=area, region=region):
            if op == "setup":
                return setup(**params)
            if op in {"undo", "redo"}:
                assert getattr(bpy.ops.ed, op)() == {"FINISHED"}, op
            elif op == "change":
                obj = window().scene.objects["Target"]
                kind = params["kind"]
                if kind == "selection":
                    obj.select_set(False)
                elif kind == "transform":
                    obj.location.y += .5
                elif kind == "geometry":
                    obj.data.vertices[0].co.z += .5
                    obj.data.update()
                elif kind == "uv":
                    obj.data.uv_layers.active.uv[0].vector.x += .5
                elif kind == "units":
                    window().scene.unit_settings.scale_length = .5
            elif op == "quit":
                def close():
                    bpy.ops.wm.quit_blender()
                    return None

                bpy.app.timers.register(close, first_interval=.5)
                return dict(scheduled=True)
            elif op == "delay_snapshot_and_apply":
                original = server.ACTIONS[ACTION]

                def delayed(**kwargs):
                    if kwargs["op"] == "apply":
                        server.ACTIONS[ACTION] = original
                    time.sleep(server.MAIN_THREAD_TIMEOUT + .2)
                    return original(**kwargs)

                server.ACTIONS[ACTION] = delayed
            elif op == "fail_while_writing":
                mesh_type = server.ACTIONS[ACTION].__globals__["_Mesh"]
                original = mesh_type.flush

                def fail_once(_mesh):
                    mesh_type.flush = original
                    raise RuntimeError("native fixture failure after assigning coordinates")

                mesh_type.flush = fail_once
            return state()

    def initialize():
        port = int((output / "port.txt").read_text(encoding="ascii"))
        server.run(port=port, user_root=output / "user-plugins")
        server.ACTIONS[PROBE] = fixture
        return None

    bpy.app.timers.register(initialize)


def exercise(client, process, output):
    from ui.local_mirror import run_mirror

    deadline = time.monotonic() + 30
    while client.probe()["state"] != "ready":
        assert process.poll() is None and time.monotonic() < deadline, "Blender bridge did not start"
        time.sleep(.05)
    version = client.last_ping_data["version"]
    assert version.startswith("5.2.5"), version
    client.connected = True
    checks = {}

    def call(action, **params):
        result = client.call(action, timeout=10, connect_timeout=2, **params)
        assert result["ok"], result
        return result["data"]

    def fixture(op="state", **params):
        return call(PROBE, op=op, **params)

    def metadata(state):
        return {**state, "meshes": {name: {k: v for k, v in mesh.items() if k not in {"points", "vertex_bits"}}
                                   for name, mesh in state["meshes"].items()}}

    def verify_points(before, after, desired):
        assert metadata(after) == metadata(before), (metadata(after), metadata(before))
        max_error = 0.
        for name, mesh in before["meshes"].items():
            for index, (old, new) in enumerate(zip(mesh["points"], after["meshes"][name]["points"], strict=True)):
                key = name, index
                if key in desired:
                    max_error = max(max_error, dist(desired[key], new))
                else:
                    old_bits = mesh["vertex_bits"][index]
                    new_bits = after["meshes"][name]["vertex_bits"][index]
                    assert new == old and old_bits == new_bits, (key, new, old, new_bits, old_bits)
        assert max_error <= 2e-4, (max_error, desired, after)
        return max_error

    def verify(label, before, desired, *, undo=True, **settings):
        result = run_mirror(client, "blender", **settings)
        assert result["ok"] and result["data"]["changed_vertices"] == len(desired), (label, result)
        after = fixture()
        error = verify_points(before, after, desired)
        if undo:
            assert fixture("undo") == before, label
            redo = fixture("redo")
            assert redo == after, label
        checks[label] = dict(changed_vertices=len(desired), max_world_error_cm=error, undo_redo=undo)
        return result["data"]

    class TracedClient:
        connected = True

        def __init__(self, *, version=None):
            self.operations = []
            self.version = version

        def call(self, action, **params):
            self.operations.append(params["op"])
            result = client.call(action, **params)
            if self.version is not None and result["ok"] and params["op"] == "snapshot":
                path = Path(params["directory"]) / "snapshot.json"
                document = json.loads(path.read_text(encoding="utf-8"))
                document["partition_version"] = self.version
                path.write_text(json.dumps(document), encoding="utf-8")
            return result

    def reject(label, before, *, message=None, before_apply=True, **settings):
        trace = TracedClient()
        result = run_mirror(trace, "blender", **settings)
        assert not result["ok"] and result["error"], (label, result)
        if message:
            assert message in result["error"], (label, result)
        assert trace.operations == (["snapshot"] if before_apply else ["snapshot", "apply"]), (label, result)
        assert fixture() == before, label
        checks[label] = dict(rejected=result["error"], operations=trace.operations, unchanged=True)

    def snapshot(mode, *, center=False):
        with tempfile.TemporaryDirectory(prefix="qz-local-mirror-", dir=output) as directory:
            call(ACTION, op="snapshot", directory=directory, axis="X",
                 direction="positive_to_negative", mode=mode, center=center)
            document = json.loads((Path(directory) / "snapshot.json").read_text(encoding="utf-8"))
            assert document["partition_version"] == 4, document
            return document["meshes"]

    def check_geometry_capture(label, before, *, incomplete=False):
        if incomplete:
            capture = snapshot("nearest")
            for mode in ("topology", "uv"):
                reject(f"{label}_incomplete_{mode}", before, mode=mode, message="需要完整的面")
            assert fixture() == before
            return [{k: mesh[k] for k in ("points", "faces", "edges")} for mesh in capture]
        captures = [snapshot(mode) for mode in ("nearest", "topology", "uv")]
        geometry = [[{k: mesh[k] for k in ("points", "faces", "edges")} for mesh in records]
                    for records in captures]
        assert geometry[0] == geometry[1] == geometry[2], captures
        assert all(not mesh["uv"] for records in captures[:2] for mesh in records)
        assert all(len(mesh["faces"]) == len(mesh["uv"]) for mesh in captures[2])
        assert fixture() == before
        checks[label] = dict(three_mode_geometry_identical=True, unchanged=True)
        return geometry[0]

    call("bridge_connect", client_id="native-local-mirror")
    before = fixture("setup", kind="sheet")
    assert before["meshes"]["Sheet"]["weights"] and before["meshes"]["Sheet"]["modifiers"]
    points = before["meshes"]["Sheet"]["points"]
    reflected = [reflect(points[i]) for i in (2, 3)]
    expected = {("Sheet", i): min(reflected, key=lambda p: dist(p, points[i])) for i in (4, 5, 6, 7)}
    verify("whole_skinned_model", before, expected)

    for axis, direction in enumerate(("positive_to_negative", "negative_to_positive", "positive_to_negative")):
        before = fixture("setup", kind="axes", axis=axis)
        src = [reflect(point, axis) for point in before["meshes"]["Source"]["points"]]
        dst = before["meshes"]["Target"]["points"]
        expected = {("Target", i): min(src, key=lambda p: dist(p, point)) for i, point in enumerate(dst)}
        assert len(set(expected.values())) < len(dst), expected
        result = verify("axis_" + "XYZ"[axis], before, expected, axis="XYZ"[axis], direction=direction)
        assert result["reused"] > 0, result
        checks["axis_" + "XYZ"[axis]]["reused"] = result["reused"]

    for component, mode in (("vertex", "nearest"), ("edge", "nearest"), ("face", "topology")):
        before = fixture("setup", kind="sheet", component=component)
        assert before["mode"] == "EDIT_MESH"
        points = before["meshes"]["Sheet"]["points"]
        expected = {("Sheet", i + 2): reflect(points[i]) for i in (2, 3)}
        geometry, = check_geometry_capture(f"capture_{component}", before, incomplete=component != "face")
        chosen = [0, 1, 2, 3, 4, 5] if component == "face" else [2, 3, 4, 5]
        assert [row[0] for row in geometry["points"]] == chosen
        verify("edit_" + component, before, expected, mode=mode)

    for mode in ("nearest", "topology", "uv"):
        for suffix, variant, width in (("", None, 4), ("_only", "only", 2)):
            before = fixture("setup", kind="cross", variant=variant)
            label = "crossing" + suffix + "_" + mode
            if mode == "nearest":
                points = before["meshes"]["Sheet"]["points"]
                verify(label, before, {("Sheet", i + width): reflect(points[i]) for i in range(width)}, mode=mode)
            else:
                reject(label, before, mode=mode, message="横跨中线")
        if mode != "nearest":
            before = fixture("setup", kind="cross", component="vertex")
            reject("incomplete_crossing_" + mode, before, mode=mode)

    before = fixture("setup", kind="cross", variant="only", component="disconnected_edges")
    geometry, = check_geometry_capture("capture_disconnected_edges", before, incomplete=True)
    assert geometry["faces"] == [] and sorted(map(sorted, geometry["edges"])) == [[0, 2], [1, 3]], geometry
    points = before["meshes"]["Sheet"]["points"]
    result = verify("two_disconnected_crossing_edges", before, {("Sheet", i + 2): reflect(points[i]) for i in range(2)})
    assert result["continuous_shells"] == 2, result

    before = fixture("setup", kind="shells")
    points = before["meshes"]["Sheet"]["points"]
    expected = {("Sheet", target): reflect(points[source])
                for source, target in ((0, 2), (1, 3), (4, 6), (5, 7), (8, 11), (9, 12), (10, 13))}
    assert dist(reflect(points[4]), points[2]) < dist(reflect(points[0]), points[2])
    result = verify("nearest_multiple_continuous_and_separate_shells", before, expected)
    assert result["continuous_shells"] == 2 and result["target_vertices"] == 7, result

    before = fixture("setup", kind="touching_shells")
    for mode in ("nearest", "topology", "uv"):
        reject(f"touching_only_at_vertex_{mode}", before, mode=mode, message="仅共享顶点")

    for variant in ("exact", "near_negative", "near_positive"):
        positive = variant != "near_positive"
        direction = "positive_to_negative" if positive else "negative_to_positive"
        source_ids, targets = ((2, 3), (4, 5)) if positive else ((4, 5), (2, 3))
        for mode in ("nearest", "topology", "uv"):
            for center in (False, True):
                before = fixture("setup", kind="midline", variant=variant)
                sheet = before["meshes"]["Sheet"]
                points = sheet["points"]
                centered = 2 if center and variant != "exact" else 0
                assert (abs(points[0][0]) > 1e-8) == (variant != "exact"), points
                expected = {("Sheet", t): reflect(points[s]) for s, t in zip(source_ids, targets, strict=True)}
                expected.update({("Sheet", i): (0., *points[i][1:]) for i in range(centered)})
                label = f"midline_{variant}_{mode}_{center}"
                stats = verify(label, before, expected, mode=mode, direction=direction, center=center)
                assert stats["source_vertices"] == stats["target_vertices"] == 2, (label, stats)
                assert stats["centered_vertices"] == centered, (label, stats)
                assert all(fixture()["meshes"]["Sheet"]["points"][i][0] == 0. for i in range(centered))
                if not centered:
                    checks[label]["preserved_midline_bits"] = sheet["vertex_bits"][:2]

    def nearest_expected(before, source_ids, target_ids):
        points = before["meshes"]["Sheet"]["points"]
        reflected = [reflect(points[i]) for i in source_ids]
        return {("Sheet", i): min(reflected, key=lambda p: dist(p, points[i])) for i in target_ids}

    for positive in (True, False):
        direction = "positive_to_negative" if positive else "negative_to_positive"
        suffix = "forward" if positive else "reverse"
        before = fixture("setup", kind="thin", variant=None if positive else "reverse")
        points = before["meshes"]["Sheet"]["points"]
        expected = nearest_expected(before, (0, 1, 2, 6), (4, 5))
        expected.update({("Sheet", i): (0., *points[i][1:]) for i in (3, 7)})
        stats = verify(f"thin_and_isolated_near_plane_self_hits_{suffix}", before, expected, direction=direction)
        assert (stats["source_vertices"], stats["target_vertices"], stats["center_vertices"]) == (4, 2, 2), stats

        before = fixture("setup", kind="zigzag")
        source_ids, targets = ((3, 4, 5, 9), (6, 7, 8)) if positive else ((6, 7, 8), (3, 4, 5, 9))
        expected = nearest_expected(before, source_ids, targets)
        label = f"zigzag_welded_midline_unequal_sides_{suffix}"
        stats = verify(label, before, expected, direction=direction, center=False)
        assert (stats["source_vertices"], stats["target_vertices"]) == (len(source_ids), len(targets)), (label, stats)
        checks[label]["preserved_midline_bits"] = before["meshes"]["Sheet"]["vertex_bits"][:3]

    for kind in ("substitute_midline", "omit_target", "center_nonzero", "center_tangent", "center_missing"):
        before = fixture("setup", kind="midline", variant="near_negative")
        center = kind.startswith("center_")
        with tempfile.TemporaryDirectory(prefix="qz-local-mirror-", dir=output) as directory:
            snap = call(ACTION, op="snapshot", directory=directory, axis="X",
                        direction="positive_to_negative", mode="nearest", center=center)
            assert fixture() == before
            document = json.loads((Path(directory) / "snapshot.json").read_text(encoding="utf-8"))
            meshes = document["meshes"]
            assert document["partition_version"] == 4 and len(meshes) == 1, document
            assert meshes[0]["faces"] == [list(face) for face in SHEET_FACES[:2]], document
            points = before["meshes"]["Sheet"]["points"]
            rows = [[0, target, *reflect(points[source])] for source, target in ((2, 4), (3, 5))]
            if center:
                rows.extend([0, i, 0., *points[i][1:]] for i in (0, 1))
                if kind == "center_missing":
                    rows.pop()
                    expected_error = "完整覆盖"
                else:
                    rows[-1][2 if kind == "center_nonzero" else 3] += .1
                    expected_error = "世界坐标投影"
            elif kind == "substitute_midline":
                rows[0][1] = 0
                expected_error = "中线"
            else:
                rows.pop()
                expected_error = "完整覆盖"
            (Path(directory) / "patch.json").write_text(json.dumps({"points": rows}), encoding="utf-8")
            result = client.call(ACTION, op="apply", directory=directory, token=snap["token"], timeout=10)
            assert not result["ok"] and expected_error in result["error"], (kind, result)
            assert fixture() == before, (kind, result)
            checks[f"guard_{kind}"] = dict(rejected=result["error"], unchanged=True, patch_rows=len(rows))

    for variant, mode in ((None, "topology"), ("shift_scale", "uv"), ("flip_scale", "uv"),
                          ("overlap", "uv"), ("seam", "uv")):
        before = fixture("setup", kind="permuted", variant=variant)
        src = before["meshes"]["Source"]["points"]
        want = {("Target", i): reflect(src[v]) for i, v in enumerate(PERM)}
        verify("permuted_" + (variant or mode), before, want, mode=mode)
    before = fixture("setup", kind="permuted", variant="wrong_uv")
    reject("wrong_uv", before, mode="uv")

    for component in ("uv_sync", "uv_independent"):
        before = fixture("setup", kind="permuted", component=component)
        assert before["editor"] == "UV" and before["sync"] == (component == "uv_sync"), before
        src = before["meshes"]["Source"]["points"]
        want = {("Target", i): reflect(src[v]) for i, v in enumerate(PERM) if v in FACES[0]}
        geometry = check_geometry_capture(f"capture_{component}", before)
        assert all(len(mesh["faces"]) == 1 and len(mesh["points"]) == 4 for mesh in geometry), geometry
        verify(component, before, want, mode="uv")

    before = fixture("setup", kind="permuted")
    assert fixture("fail_while_writing") == before
    reject("write_rollback", before, message="已恢复原顶点", before_apply=False)

    old = TracedClient(version=3)
    result = run_mirror(old, "blender")
    assert not result["ok"] and "重载" in result["error"] and old.operations == ["snapshot"], result
    assert fixture() == before
    checks["legacy_snapshot"] = dict(operations=old.operations, unchanged=True)

    before = fixture("setup", kind="permuted")
    src = before["meshes"]["Source"]["points"]
    desired = {("Target", i): reflect(src[v]) for i, v in enumerate(PERM)}
    verify("first_mirror_for_noop", before, desired, mode="topology", undo=False)
    after = fixture()
    trace = TracedClient()
    result = run_mirror(trace, "blender", mode="topology")
    assert result["ok"] and result["data"]["changed_vertices"] == 0, result
    assert trace.operations == ["snapshot", "apply"] and fixture() == after
    assert fixture("undo") == before and fixture("redo") == after
    checks["zero_change_keeps_single_undo"] = dict(changed_vertices=0, undo_redo=True)

    before = fixture("setup", kind="permuted")
    assert fixture("delay_snapshot_and_apply") == before
    src = before["meshes"]["Source"]["points"]
    want = {("Target", i): reflect(src[v]) for i, v in enumerate(PERM)}
    started = time.monotonic()
    verify("long_snapshot_and_apply", before, want, mode="topology")
    checks["long_snapshot_and_apply"]["elapsed_seconds"] = time.monotonic() - started
    assert checks["long_snapshot_and_apply"]["elapsed_seconds"] > 4

    for kind in ("selection", "transform", "geometry", "uv", "units", "duplicate", "missing", "source", "nonfinite"):
        before = fixture("setup", kind="permuted")
        with tempfile.TemporaryDirectory(prefix="qz-local-mirror-", dir=output) as directory:
            mode = "uv" if kind == "uv" else "nearest"
            snap = call(ACTION, op="snapshot", directory=directory, axis="X",
                        direction="positive_to_negative", mode=mode)
            assert fixture() == before
            document = json.loads((Path(directory) / "snapshot.json").read_text(encoding="utf-8"))
            assert document["partition_version"] == 4, document
            positive = [reflect(row[1:]) for mesh in document["meshes"] for row in mesh["points"] if row[1] > 0]
            assert all(dist(actual, reflect(expected)) < 2e-4 for actual, expected in zip(positive, POINTS, strict=True))
            rows = [[mesh_index, row[0], *min(positive, key=lambda p: dist(p, row[1:]))]
                    for mesh_index, mesh in enumerate(document["meshes"]) for row in mesh["points"] if row[1] < 0]
            assert len(rows) == 5
            if kind == "duplicate":
                rows[-1] = rows[0]
            elif kind == "missing":
                rows.pop()
            elif kind == "source":
                index, row = next((index, row) for index, mesh in enumerate(document["meshes"])
                                  for row in mesh["points"] if row[1] > 0)
                rows.append([index, *row])
            elif kind == "nonfinite":
                rows[-1][2] = float("nan")
            else:
                before = fixture("change", kind=kind)
            (Path(directory) / "patch.json").write_text(json.dumps({"points": rows}), encoding="utf-8")
            params = dict(op="apply", directory=directory, token=snap["token"])
            result = client.call(ACTION, timeout=10, **params)
            assert not result["ok"] and fixture() == before, (kind, result)
            replay = client.call(ACTION, timeout=10, **params)
            assert not replay["ok"] and replay["error"] != result["error"], (kind, result, replay)
            checks["guard_" + kind] = dict(rejected=result["error"], one_use=True, unchanged=True)

    assert fixture("quit")["scheduled"]
    assert call("bridge_disconnect")["stopped"]
    assert process.wait(timeout=10) == 0
    return dict(ok=True, version=version, checks=checks)


def main(executable):
    from dcc_bridge import DccClient

    sources = ("max_actions/_vertex_color_nearest.py", "maya_actions/_local_mirror_match.py",
               "maya_actions/_maya_mirror_snap.py", "maya_actions/_local_mirror_plan.py",
               "blender_actions/local_mirror.py", "ui/local_mirror.py")
    source_hashes = {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in sources}
    (ROOT / "build").mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="blender-local-mirror-", dir=ROOT / "build"))
    print(f"Native output: {output}", flush=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (output / "port.txt").write_text(str(port), encoding="ascii")
    scratch = output / "temp"
    scratch.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(("BLENDER_USER_", "PYTHON"))}
    env.update(BLENDER_USER_RESOURCES=str(output / "profile"), TEMP=str(scratch), TMP=str(scratch),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", **{OUTPUT: str(output)})
    command = [str(executable), "--factory-startup", "--offline-mode", "--no-window-focus",
               "--python-exit-code", "1", "--python", str(HERE)]
    with (output / "blender.log").open("wb") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            report = exercise(DccClient.for_dcc("blender", port=port), process, output)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    current = {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in sources}
    assert source_hashes == current, "Mirror source changed during native tests, run again against the final revision"
    report["source_sha256"] = source_hashes
    (output / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f'PASS {len(report["checks"])} Blender {report["version"]} native mirror checks')


if __name__ == "__main__":
    if OUTPUT in os.environ:
        run_host(Path(os.environ[OUTPUT]))
    elif len(sys.argv) == 2:
        main(Path(sys.argv[1]).resolve(strict=True))
    else:
        raise SystemExit("Usage: blender_local_mirror_integration.py <Blender 5.2.5 exe>")

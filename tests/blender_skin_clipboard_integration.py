"""Exercise Blender's component skin clipboard in an isolated Blender 5.2 GUI over TCP."""
import json
import math
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIXTURE_PORT = "QZ_BLENDER_SKIN_CLIPBOARD_PORT"
SOURCE = "Coarse"
TARGET = "Dense"
N = 13


def blender_host():
    import bmesh
    import bpy
    from blender_bridge import server

    def create_rig(name, names, heads=None, offset=0.):
        data = bpy.data.armatures.new(name)
        armature = bpy.data.objects.new(name, data)
        bpy.context.scene.collection.objects.link(armature)
        bpy.context.view_layer.objects.active = armature
        armature.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        for index, name in enumerate(names):
            bone = data.edit_bones.new(name)
            x = heads[index] if heads is not None else 0.
            bone.head, bone.tail = (x, 0, 0), (x, 0, 1)
        bpy.ops.object.mode_set(mode="OBJECT")
        armature.select_set(False)
        armature.location.x = offset
        return armature

    def make_strip(name, length, rig, offset=0., loose=False):
        points = [(i * 2. / (length - 1) - offset, y, 0.) for i in range(length) for y in (-.2, .2)]
        if loose:
            points.extend([(3. - offset, 0., 0.), (4. - offset, 0., 0.)])
        faces = [(2*i, 2*i+2, 2*i+3, 2*i+1) for i in range(length - 1)]
        return make_mesh(name, rig, points, faces, offset)

    def make_mesh(name, rig, points, faces, offset=0., *, edges=()):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(points, edges, faces)
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        obj.location.x = offset
        armature = obj.modifiers.new("Skin", "ARMATURE")
        armature.object = rig
        obj.vertex_groups.new(name="Unrelated").add(list(range(len(points))), .271828, "REPLACE")
        return obj

    def reset():
        if bpy.context.mode == "EDIT_MESH":
            bpy.ops.object.mode_set(mode="OBJECT")
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        rig = create_rig("SourceRig", ["Base Bone", "Bend"])
        co = make_strip(SOURCE, 2, rig, loose=True)
        for name, indices in (("Base Bone", [0, 1, 5]), ("Bend", [2, 3, 4])):
            co.vertex_groups.new(name=name).add(indices, 1., "REPLACE")
        target_rig = create_rig("TargetRig", ["Old", "Bend", "Base Bone"])
        dense = make_strip(TARGET, N, target_rig, offset=.75, loose=True)
        dense.vertex_groups.new(name="Old").add(list(range(len(dense.data.vertices))), .42, "REPLACE")
        absent = create_rig("MissingRig", ["Base Bone"])
        missing = make_strip("Missing", 2, absent)
        missing.vertex_groups.new(name="Base Bone").add([0, 1, 2, 3], .3, "REPLACE")
        conflict = create_rig("AmbiguousRig", ["Base Bone", "BaseFBXASC032Bone", "Bend"])
        ambiguous = make_strip("Ambiguous", 2, conflict)
        ambiguous.vertex_groups.new(name="Bend").add([0, 1, 2, 3], .3, "REPLACE")
        # Rename the source influence to an FBX-spelled name for the ambiguity case.
        encoding_rig = create_rig("EncodingRig", ["BaseFBXASC032Bone", "Bend"])
        encoded = make_strip("Encoded", 2, encoding_rig)
        encoded.vertex_groups.new(name="BaseFBXASC032Bone").add([0, 1, 2, 3], 1., "REPLACE")

        bind_source_rig = create_rig("BindSourceRig", ["BaseFBXASC032Bone", "SrcRev"], heads=[0., 4.], offset=10.)
        bind_source_rig.pose.bones["BaseFBXASC032Bone"].location.x = 100.
        bind_source = make_strip("BindSource", 2, bind_source_rig)
        for name, weights in (("BaseFBXASC032Bone", (.25, .75)), ("SrcRev", (.75, .25))):
            group = bind_source.vertex_groups.new(name=name)
            for index, weight in enumerate(weights):
                group.add([index], weight, "REPLACE")
        near_rig = create_rig("NearRig", ["Distant", "NearTip", "NoDeform", "NearBase"],
                              heads=[35., 8.75, 5., 5.25], offset=5.)
        near_rig.data.bones["NoDeform"].use_deform = False
        near_rig.pose.bones["NearBase"].location.x = -100.
        near = make_strip("Renamed", 2, near_rig)
        near.vertex_groups.new(name="Distant").add([0, 1, 2, 3], .37, "REPLACE")
        priority_rig = create_rig("PriorityRig", ["Base Bone", "SrcRev", "CloserBase", "CloserTip"],
                                  heads=[100., 120., 10., 14.])
        make_strip("Priority", 2, priority_rig)
        tied_rig = create_rig("TiedRig", ["TieLeft", "TieRight", "OnlyEnd"], heads=[9., 11., 14.])
        tied = make_strip("BoneTie", 2, tied_rig)
        tied.vertex_groups.new(name="OnlyEnd").add([0, 1, 2, 3], .31, "REPLACE")

        probes = make_strip("Probes", 2, target_rig, loose=True)
        probes.data.vertices[5].co.x = 3.5
        surface_coords = [(x, y, z) for z in (-1., 1.)
                          for x, y in ((0., -.2), (2., -.2), (2., .2), (0., .2))]
        surface_faces = [(0, 1, 2, 3), (4, 5, 6, 7)]
        for suffix, faces in (("", surface_faces), ("Reversed", surface_faces[::-1])):
            equal_surfaces = make_mesh("EqualSurfaces" + suffix, rig, surface_coords, faces)
            base_group = equal_surfaces.vertex_groups.new(name="Base Bone")
            base_group.add([0, 1, 2, 3], 1., "REPLACE")
            base_group.add([4, 7], .5, "REPLACE")
            top = equal_surfaces.vertex_groups.new(name="Bend")
            top.add([4, 7], .5, "REPLACE")
            top.add([5, 6], 1., "REPLACE")

        # Vertex 0 sees an anchor, 2 sees only another ambiguous vertex, 3
        # ties on two anchors and 5 has a neighbor outside the target selection.
        edges = [(0, 1), (2, 0), (3, 1), (3, 4), (5, 6)]
        point_probes = [(3.5, 0., 0.), (4., 0., 0.), (3.5, .2, 0.), (3.5, .4, 0.),
                        (3., .4, 0.), (3.5, .8, 0.), (4., .8, 0.), (4., .21, 0.)]
        surface_probes = [(1., 0., 0.), (1., 0., .9), (1., .1, 0.), (1., -.1, 0.),
                          (1., -.1, -.9), (1., .12, 0.), (1., .12, .9)]
        for name, points in (("PointTopology", point_probes), ("SurfaceTopology", surface_probes)):
            reverse_edges = [tuple(len(points) - 1 - index for index in edge) for edge in reversed(edges)]
            for suffix, coordinates, links in (("", points, edges), ("Reversed", points[::-1], reverse_edges)):
                probe = make_mesh(name + suffix, target_rig, coordinates, [], edges=links)
                probe.vertex_groups.new(name="Old").add(list(range(len(points))), .42, "REPLACE")
                probe.vertex_groups.new(name="Bend").add(list(range(len(points))), .8, "REPLACE")
        bpy.context.view_layer.update()
        return dict(ready=True)

    def select(name, vertices=(), edges=(), faces=(), modes=(True, False, False)):
        obj = bpy.data.objects[name]
        if bpy.context.mode == "EDIT_MESH":
            bpy.ops.object.mode_set(mode="OBJECT")
        layer = bpy.context.view_layer
        for other in layer.objects:
            other.select_set(other == obj)
        layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.context.tool_settings.mesh_select_mode = modes
        mesh = bmesh.from_edit_mesh(obj.data)
        for elements in (mesh.faces, mesh.edges, mesh.verts):
            elements.ensure_lookup_table()
            elements.index_update()
            for element in elements:
                element.select_set(False)
        mesh.select_history.clear()
        for elements, indices in ((mesh.verts, vertices), (mesh.edges, edges), (mesh.faces, faces)):
            for index in indices:
                element = elements[index]
                element.select_set(True)
                mesh.select_history.add(element)
        mesh.select_flush_mode()
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        return state(name)

    def state(name):
        obj = bpy.data.objects[name]
        groups = [group.name for group in obj.vertex_groups]
        if obj.mode != "EDIT":
            rows = [{groups[item.group]: item.weight for item in vertex.groups} for vertex in obj.data.vertices]
            return dict(rows=rows, mode=obj.mode, groups=groups)
        mesh = bmesh.from_edit_mesh(obj.data)
        deform = mesh.verts.layers.deform.active
        rows = [{groups[index]: weight for index, weight in vertex[deform].items()} if deform else {}
                for vertex in mesh.verts]
        selection = [[item.index for item in elements if item.select]
                     for elements in (mesh.verts, mesh.edges, mesh.faces)]
        history = [item.index for item in mesh.select_history]
        return dict(rows=rows, mode=obj.mode, groups=groups, selection=selection, history=history,
                    select_mode=list(bpy.context.tool_settings.mesh_select_mode))

    def mutate_source():
        obj = bpy.data.objects[SOURCE]
        mesh = bmesh.from_edit_mesh(obj.data)
        deform = mesh.verts.layers.deform.active
        for vertex in mesh.verts:
            vertex.co.x += 10.
            vertex[deform][obj.vertex_groups["Base Bone"].index] = .25
            vertex[deform][obj.vertex_groups["Bend"].index] = .75
        bmesh.update_edit_mesh(obj.data)
        return dict(mutated=True)

    def move_rig(name, x, half_turn=False):
        rig = bpy.data.objects[name]
        rig.location.x = x
        if half_turn:
            rig.rotation_euler.z = math.pi
        bpy.context.view_layer.update()
        return dict(moved=True)

    def change_topology():
        obj = bpy.context.view_layer.objects.active
        mesh = bmesh.from_edit_mesh(obj.data)
        mesh.verts.ensure_lookup_table()
        mesh.edges.new((mesh.verts[0], mesh.verts[4]))
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=True)
        return state(obj.name)

    def pose_setup():
        reset()
        source = bpy.data.objects[SOURCE]
        source.modifiers[0].show_in_editmode = True
        bend_bone = source.modifiers[0].object.pose.bones["Bend"]
        bend_bone.rotation_mode = "XYZ"
        for frame, angle in ((1, 0.), (8, 60.), (20, 0.)):
            bend_bone.rotation_euler.z = math.radians(angle)
            bend_bone.keyframe_insert(data_path="rotation_euler", frame=frame)
        target_rig = bpy.data.objects["TargetRig"]
        old_bone = target_rig.pose.bones["Old"]
        old_bone.rotation_mode = "XYZ"
        old_bone.rotation_euler.z = math.pi / 2
        for name in ("PoseBind", "PoseCurrent", "PoseGuard"):
            target = make_strip(name, 3, target_rig)
            target.modifiers[0].show_in_editmode = True
            target.vertex_groups.new(name="Old").add(list(range(len(target.data.vertices))), 1., "REPLACE")
        bpy.context.scene.frame_set(8)
        return dict(ready=True)

    def set_frame(frame):
        bpy.context.scene.frame_set(frame)
        return dict(frame=bpy.context.scene.frame_current)

    def pose_state(name):
        obj = bpy.data.objects[name]
        rig = obj.modifiers[0].object
        scene = bpy.context.scene
        return dict(state(name), frame=scene.frame_current, subframe=scene.frame_subframe,
                    pose={bone.name: [list(row) for row in bone.matrix_basis] for bone in rig.pose.bones},
                    visibility=[(mod.name, mod.show_viewport, mod.show_in_editmode) for mod in obj.modifiers])

    def clipboard_points():
        clip = bpy.app.driver_namespace["_qz_skin_weight_clipboard"]
        return dict(points=clip["points"], clipboard_mode=clip["clipboard_mode"])

    def change_evaluation(kind):
        obj = bpy.context.view_layer.objects.active
        if kind == "hidden_armature":
            obj.modifiers[0].show_in_editmode = False
        elif kind == "subdivide":
            modifier = obj.modifiers.new("Topology-changing subdivision", "SUBSURF")
            modifier.show_in_editmode = True
        elif kind == "reorder":
            modifier = obj.modifiers.new("Unproven same-count modifier", "NODES")
            tree = bpy.data.node_groups.new("Index order test", "GeometryNodeTree")
            tree.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
            tree.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
            incoming = tree.nodes.new("NodeGroupInput")
            outgoing = tree.nodes.new("NodeGroupOutput")
            resort = tree.nodes.new("GeometryNodeSortElements")
            resort.domain = "POINT"
            index = tree.nodes.new("GeometryNodeInputIndex")
            inverse = tree.nodes.new("ShaderNodeMath")
            inverse.operation = "MULTIPLY"
            inverse.inputs[1].default_value = -1.
            tree.links.new(index.outputs["Index"], inverse.inputs[0])
            tree.links.new(inverse.outputs[0], resort.inputs["Sort Weight"])
            tree.links.new(incoming.outputs["Geometry"], resort.inputs["Geometry"])
            tree.links.new(resort.outputs["Geometry"], outgoing.inputs["Geometry"])
            modifier.node_group = tree
            modifier.show_in_editmode = True
        else:
            for modifier in list(obj.modifiers)[1:]:
                obj.modifiers.remove(modifier)
            obj.modifiers[0].show_in_editmode = True
        bpy.context.view_layer.update()
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.to_mesh()
        try:
            return dict(count=len(mesh.vertices), first=list(mesh.vertices[0].co))
        finally:
            evaluated.to_mesh_clear()

    def bend():
        obj = bpy.data.objects[TARGET]
        bpy.ops.object.mode_set(mode="OBJECT")
        rig = obj.modifiers[0].object
        bone = rig.pose.bones["Bend"]
        bone.rotation_mode = "XYZ"
        bone.rotation_euler.z = math.radians(65.)
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        posed = obj.evaluated_get(depsgraph)
        matrix = rig.matrix_world @ bone.matrix @ bone.bone.matrix_local.inverted() @ rig.matrix_world.inverted()
        rest = [obj.matrix_world @ v.co for v in obj.data.vertices]
        actual = [obj.matrix_world @ v.co for v in posed.data.vertices]
        expected = [point.lerp(matrix @ point, (index // 2) / (N - 1))
                    for index, point in enumerate(rest[:2 * N])]
        error = max((a - b).length for a, b in zip(actual, expected))
        line = [tuple(point) for point in actual[:2*N:2]]
        steps = [math.dist(a, b) for a, b in zip(line, line[1:])]
        return dict(error=error, strip=line, step_min=min(steps), step_max=max(steps))

    def protect(kind):
        obj = bpy.context.view_layer.objects.active
        if kind == "lock":
            obj.vertex_groups["Old"].lock_weight = True
        elif kind == "volume":
            obj.modifiers[0].use_deform_preserve_volume = True
        elif kind == "write_failure":
            update = bmesh.update_edit_mesh

            def fail_once(*args, **kwargs):
                bmesh.update_edit_mesh = update
                raise RuntimeError("fixture write failure")

            bmesh.update_edit_mesh = fail_once
        return dict(ready=True)

    def finish():
        def quit_blender():
            bpy.ops.wm.quit_blender()
            return None
        bpy.app.timers.register(quit_blender, first_interval=1)
        return dict(queued=True)

    def initialize():
        assert bpy.app.version[:2] == (5, 2), bpy.app.version_string
        bpy.context.preferences.view.show_splash = False
        reset()
        server.run(port=int(os.environ[FIXTURE_PORT]))
        fixture_actions = dict(test_clip_reset=reset, test_clip_select=select, test_clip_state=state,
                               test_clip_mutate=mutate_source, test_clip_bend=bend,
                               test_clip_protect=protect, test_clip_finish=finish, test_clip_move_rig=move_rig,
                               test_clip_change_topology=change_topology, test_clip_pose_setup=pose_setup,
                               test_clip_pose_state=pose_state, test_clip_set_frame=set_frame,
                               test_clip_points=clipboard_points, test_clip_change_evaluation=change_evaluation)

        def reload_actions():
            result = server.reload_actions()
            server.ACTIONS.update(fixture_actions)
            return result

        fixture_actions["test_clip_reload"] = reload_actions
        server.ACTIONS.update(fixture_actions)
        return None

    bpy.app.timers.register(initialize)


def exercise(process, port):
    from dcc_bridge import DccClient
    from ui.skin_weight_mapping import interpolate_weights

    ops = runpy.run_path(str(ROOT / "plugins/blender/skin_weights/operations.py"))
    run_operation, host = ops["run_operation"], ops["_host"]
    client = DccClient.for_dcc("blender", port=port)
    deadline = time.monotonic() + 20
    while client.probe()["state"] != "ready":
        assert process.poll() is None and time.monotonic() < deadline, "Blender bridge did not start"
        time.sleep(.05)
    version = client.last_ping_data["version"]

    def call(action, **params):
        result = client.call(action, timeout=5, **params)
        assert result["ok"], result
        return result["data"]

    def select(name, **params):
        return call("test_clip_select", name=name, **params)

    def state(name):
        return call("test_clip_state", name=name)

    def op(name, error=None, *, mode="bind"):
        response = run_operation(client, name, threshold=1, clipboard_mode=mode)
        if error:
            assert not response["ok"] and error in response["error"], response
        else:
            assert response["ok"], response
            return response["data"]

    def same_selection(before, after):
        for key in ("mode", "selection", "history", "select_mode"):
            assert before[key] == after[key], (key, before[key], after[key])

    def row(actual, wanted):
        selected = {key: value for key, value in actual.items() if key != "Unrelated"}
        assert selected.keys() == wanted.keys(), (actual, wanted)
        for key, value in wanted.items():
            assert math.isclose(selected[key], value, abs_tol=1e-6), (actual, wanted)
        assert math.isclose(actual["Unrelated"], .271828, abs_tol=1e-6), actual

    def assert_pose_modes():
        def pose(name):
            return call("test_clip_pose_state", name=name)

        def assert_paste(name, mode, factor):
            select(name, vertices=[2, 3])
            before = pose(name)
            result = op("paste_selection", mode=mode)
            assert result["clipboard_mode"] == mode and result["surface_vertices"] == 2, result
            after = pose(name)
            same_selection(before, after)
            for key in ("frame", "subframe", "pose", "visibility"):
                assert before[key] == after[key], (key, before, after)
            for index, actual in enumerate(after["rows"]):
                if index in (2, 3):
                    row(actual, {"Base Bone": 1. - factor, "Bend": factor})
                else:
                    assert actual == before["rows"][index], (actual, before)

        call("test_clip_pose_setup")
        select(SOURCE, faces=[0], modes=[False, False, True])
        before = pose(SOURCE)
        assert op("copy_selection")["clipboard_mode"] == "bind"
        frozen_bind = call("test_clip_points")
        assert frozen_bind["points"][2][0] == 2. and frozen_bind["points"][2][2] == 0., frozen_bind
        assert pose(SOURCE) == before
        assert_paste("PoseBind", "bind", .5)
        select("PoseGuard", vertices=[2, 3])
        before = pose("PoseGuard")
        op("paste_selection", "重新复制选区", mode="current")
        assert pose("PoseGuard") == before

        select(SOURCE, faces=[0], modes=[False, False, True])
        before = pose(SOURCE)
        assert before["frame"] == 8
        assert op("copy_selection", mode="current")["clipboard_mode"] == "current"
        frozen_current = call("test_clip_points")
        x, _, z = frozen_current["points"][2]
        assert math.isclose(x, 1., abs_tol=1e-6) and math.isclose(abs(z), math.sqrt(3.), abs_tol=1e-6), frozen_current
        assert pose(SOURCE) == before
        assert call("test_clip_set_frame", frame=20)["frame"] == 20
        assert call("test_clip_points") == frozen_current
        current_factor = math.sqrt(3.) / 4.
        assert_paste("PoseCurrent", "current", current_factor)

        select("PoseGuard", vertices=[2, 3])
        before = pose("PoseGuard")
        op("paste_selection", "重新复制选区")
        assert pose("PoseGuard") == before
        for kind, error in (("subdivide", "保留顶点编号"), ("reorder", "保留顶点编号"),
                            ("hidden_armature", "编辑模式显示")):
            effect = call("test_clip_change_evaluation", kind=kind)
            if kind == "subdivide":
                assert effect["count"] > 6, effect
            elif kind == "reorder":
                assert effect["count"] == 6 and abs(effect["first"][2]) > 1.9, effect
            before = pose("PoseGuard")
            op("paste_selection", error, mode="current")
            assert pose("PoseGuard") == before
            op("copy_selection", error, mode="current")
            assert pose("PoseGuard") == before
            assert call("test_clip_points") == frozen_current
            call("test_clip_change_evaluation", kind="reset")

        with tempfile.TemporaryDirectory(prefix="qz-skin-transfer-clipboard-") as directory:
            path = Path(directory)
            mapped = host(client, "clipboard_map", path, clipboard_mode="current")
            entry = interpolate_weights(path, mapped, dict(direct_vertices=0, interpolated_vertices=2))
            entry["copied_bones"] = mapped["bones"]
            assert call("test_clip_set_frame", frame=21)["frame"] == 21
            before = pose("PoseGuard")
            try:
                host(client, "clipboard_apply", path, meshes=[entry], clipboard_mode="current")
            except RuntimeError as exc:
                assert "帧和姿势" in str(exc), exc
            else:
                raise AssertionError("A stale frame was accepted")
            assert pose("PoseGuard") == before
        return dict(bind_factor=.5, current_factor=current_factor)

    def assert_topology_paste(name, expected, size, sampling, reverse_source=None):
        results = []
        for reversed_indices in (False, True):
            if reversed_indices:
                obj = name + "Reversed"
                indices = {index: size - 1 - index for index in range(size)}
                if reverse_source:
                    select(reverse_source, faces=[0, 1], modes=[False, False, True])
                    assert op("copy_selection")["triangles"] == 4
            else:
                obj = name
                indices = {index: index for index in range(size)}
            before = select(obj, vertices=[indices[index] for index in expected])
            pasted = op("paste_selection")
            assert pasted[sampling] == len(expected), pasted
            counts = pasted["neighbor_resolved"], pasted["fixed_resolved"]
            assert counts == (1, 3), pasted
            logs = dict(ok=True, data=pasted)
            assert ("info", "同类等距取样：邻接择一 1 个，固定择一 3 个") in list(ops["format_result"](logs))
            after = state(obj)
            same_selection(before, after)
            for index, mapped_index in indices.items():
                if index in expected:
                    row(after["rows"][mapped_index], expected[index])
                else:
                    assert after["rows"][mapped_index] == before["rows"][mapped_index]
            results.append([after["rows"][indices[index]] for index in range(size)])
        assert results[0] == results[1], results

    assert call("bridge_connect", client_id="skin-clipboard-native")["connected"]
    client.connected = True
    op("paste_selection", "请先复制")
    source = select(SOURCE, faces=[0], modes=[False, False, True])
    copy = op("copy_selection")
    assert (copy["vertices"], copy["triangles"]) == (4, 2), copy
    assert state(SOURCE) == source
    assert call("test_clip_mutate")["mutated"]
    assert "skin_weights_blender" in call("test_clip_reload")["actions"]
    before = select(TARGET, vertices=list(range(2*N)))
    pasted = op("paste_selection")
    assert pasted["surface_vertices"] == 2*N and pasted["point_vertices"] == 0, pasted
    assert pasted["neighbor_resolved"] == pasted["fixed_resolved"] == 0, pasted
    dense = state(TARGET)
    same_selection(before, dense)
    for index, values in enumerate(dense["rows"][:2*N]):
        blend = (index // 2) / (N - 1)
        row(values, {name: weight for name, weight in (("Base Bone", 1. - blend), ("Bend", blend)) if weight})
    assert before["rows"][2*N:] == dense["rows"][2*N:]
    bent = call("test_clip_bend")
    assert bent["error"] < 1e-6 and abs(bent["strip"][-1][2]) > 1., bent
    assert bent["step_min"] > .1 and bent["step_max"] < .45, bent

    call("test_clip_reset")
    source = select(SOURCE, vertices=[0, 4], edges=[0], modes=[True, True, False])
    expected = set(source["selection"][0])
    assert 4 in expected and 0 in expected and len(expected) < 4, source
    copy = op("copy_selection")
    assert copy["vertices"] == len(expected) and copy["triangles"] == 0, (copy, source)
    target = select(SOURCE, vertices=[5])
    pasted = op("paste_selection")
    assert pasted["point_vertices"] == 1
    current = state(SOURCE)
    same_selection(target, current)
    row(current["rows"][5], {"Bend": 1.})
    assert current["rows"][:5] == target["rows"][:5]

    # One copied loose point competes with the surface; uncopied loose points
    # on each side must not be used as interpolation sources.
    call("test_clip_reset")
    select(SOURCE, vertices=[4], faces=[0], modes=[True, False, True])
    copy = op("copy_selection")
    assert (copy["vertices"], copy["triangles"]) == (5, 2), copy
    before = select(TARGET, vertices=[12, 2*N, 2*N + 1])
    pasted = op("paste_selection")
    assert (pasted["point_vertices"], pasted["surface_vertices"]) == (2, 1), pasted
    mixed = state(TARGET)
    row(mixed["rows"][12], {"Base Bone": .5, "Bend": .5})
    for index in (2*N, 2*N + 1):
        row(mixed["rows"][index], {"Bend": 1.})
    assert all(a == b for i, (a, b) in enumerate(zip(before["rows"], mixed["rows"])) if i not in {12, 2*N, 2*N+1})
    for selection in (dict(edges=[0], modes=[False, True, False]),
                      dict(faces=[0], modes=[False, False, True])):
        before = select(TARGET, **selection)
        ids = set(before["selection"][0])
        assert op("paste_selection")["vertices"] == len(ids) and ids
        after = state(TARGET)
        same_selection(before, after)
        assert all(a == b for i, (a, b) in enumerate(zip(before["rows"], after["rows"])) if i not in ids)
        for index in ids:
            blend = (index // 2) / (N - 1)
            row(after["rows"][index], {name: weight for name, weight in (("Base Bone", 1. - blend), ("Bend", blend)) if weight})

    before = select("Missing", faces=[0], modes=[False, False, True])
    op("paste_selection", "多个源选区骨骼匹配同一目标骨骼")
    assert state("Missing") == before
    select("Encoded", vertices=[0])
    op("copy_selection")
    before = select("Ambiguous", vertices=[1])
    op("paste_selection", "无法唯一匹配")
    assert state("Ambiguous") == before

    select(SOURCE, vertices=[5], faces=[0], modes=[True, False, True])
    assert op("copy_selection")["triangles"] == 2
    before = select("Probes", vertices=[4, 5])
    pasted = op("paste_selection")
    assert (pasted["surface_vertices"], pasted["point_vertices"]) == (1, 1), pasted
    probes = state("Probes")
    row(probes["rows"][4], {"Bend": 1.})
    row(probes["rows"][5], {"Base Bone": 1.})
    assert probes["rows"][:4] == before["rows"][:4]
    same_selection(before, probes)

    select(SOURCE, vertices=[4, 5])
    op("copy_selection")
    base, bend_only = {"Base Bone": 1.}, {"Bend": 1.}
    assert_topology_paste("PointTopology",
                          {0: base, 1: base, 2: bend_only, 3: bend_only, 4: bend_only, 5: bend_only, 7: base},
                          8, "point_vertices")
    select("EqualSurfaces", faces=[0, 1], modes=[False, False, True])
    assert op("copy_selection")["triangles"] == 4
    blended = {"Base Bone": .25, "Bend": .75}
    assert_topology_paste("SurfaceTopology", {0: blended, 1: blended, 2: base, 3: base, 4: base, 5: base},
                          7, "surface_vertices", reverse_source="EqualSurfacesReversed")
    old_topology = select("SurfaceTopology", vertices=[0, 1, 4])
    with tempfile.TemporaryDirectory(prefix="qz-skin-transfer-clipboard-") as directory:
        path = Path(directory)
        mapped = host(client, "clipboard_map", path)
        entry = interpolate_weights(path, mapped, dict(direct_vertices=0, interpolated_vertices=3))
        entry["copied_bones"] = mapped["bones"]
        before = call("test_clip_change_topology")
        same_selection(old_topology, before)
        try:
            host(client, "clipboard_apply", path, meshes=[entry])
        except RuntimeError as exc:
            assert "选区已变化" in str(exc), exc
        else:
            raise AssertionError("Changed target one-ring was accepted")
        assert state("SurfaceTopology") == before

    select("BindSource", vertices=[0, 1])
    op("copy_selection")
    assert call("test_clip_move_rig", name="BindSourceRig", x=50.)["moved"]
    before = select("Renamed", vertices=[0, 1])
    pasted = op("paste_selection")
    assert pasted["position_matched_bones"] == 2, pasted
    assert ("info", "按最近绑定位置匹配了 2 根骨骼") in list(ops["format_result"](dict(ok=True, data=pasted)))
    renamed = state("Renamed")
    row(renamed["rows"][0], {"NearBase": .25, "NearTip": .75})
    row(renamed["rows"][1], {"NearBase": .75, "NearTip": .25})
    assert renamed["rows"][2:] == before["rows"][2:]
    same_selection(before, renamed)
    select("Priority", vertices=[0, 1])
    assert op("paste_selection")["position_matched_bones"] == 0
    row(state("Priority")["rows"][0], {"Base Bone": .25, "SrcRev": .75})
    before = select("BoneTie", vertices=[0, 1])
    op("paste_selection", "最近目标骨骼无法唯一确定")
    assert state("BoneTie") == before
    before = select("Renamed", vertices=[2, 3])
    with tempfile.TemporaryDirectory(prefix="qz-skin-transfer-clipboard-") as directory:
        base = Path(directory)
        mapped = host(client, "clipboard_map", base)
        entry = interpolate_weights(base, mapped, dict(direct_vertices=2, interpolated_vertices=0))
        entry["copied_bones"] = mapped["bones"]
        call("test_clip_move_rig", name="NearRig", x=19., half_turn=True)
        try:
            host(client, "clipboard_apply", base, meshes=[entry])
        except RuntimeError as exc:
            assert "目标骨骼匹配已变化" in str(exc), exc
        else:
            raise AssertionError("A changed bind-position mapping was accepted")
        assert state("Renamed") == before

    select(SOURCE, vertices=[0, 1, 2, 3])
    op("copy_selection")
    before = select(TARGET, vertices=[5, 6, 7])
    call("test_clip_protect", kind="write_failure")
    op("paste_selection", "已恢复原权重")
    assert state(TARGET) == before
    call("test_clip_protect", kind="lock")
    op("paste_selection", "已锁定")
    assert state(TARGET) == before
    call("test_clip_protect", kind="volume")
    op("paste_selection", "保留体积")
    assert state(TARGET) == before

    select(SOURCE, vertices=[0])
    op("copy_selection")
    select(TARGET, vertices=[1])
    call("test_clip_reset")
    select(TARGET, vertices=[1])
    with tempfile.TemporaryDirectory(prefix="qz-skin-transfer-clipboard-") as directory:
        base = Path(directory)
        mapped = host(client, "clipboard_map", base)
        entry = interpolate_weights(base, mapped, dict(direct_vertices=1, interpolated_vertices=0))
        entry["copied_bones"] = mapped["bones"]
        changed = select(TARGET, vertices=[2])
        try:
            host(client, "clipboard_apply", base, meshes=[entry])
        except RuntimeError as exc:
            assert "选区已变化" in str(exc), exc
        else:
            raise AssertionError("A changed destination selection was overwritten")
        assert state(TARGET) == changed

    poses = assert_pose_modes()
    assert call("test_clip_finish")["queued"]
    assert call("bridge_disconnect")["stopped"]
    assert process.wait(timeout=10) == 0
    return dict(ok=True, version=version, vertices=2*N, bent=bent, poses=poses,
                checks=["snapshot", "reload", "face_edge_vertex_selection", "same_mesh", "cross_mesh",
                        "mixed_surface_and_points", "mixed_tie_prefers_surface", "point_and_surface_ties",
                        "neighbor_and_fixed_resolution", "selection_only_anchors", "traversal_independence",
                        "changed_one_ring",
                        "frozen_world_bind_positions", "name_and_alias_priority", "ambiguous_name",
                        "ambiguous_nearest_bone", "duplicate_assignment", "changed_bone_mapping",
                        "write_rollback", "locked_group", "preserve_volume", "selection_changed",
                        "bind_and_current_pose", "pose_mode_mismatch", "frozen_source_pose", "frame_changed",
                        "topology_modifier_rejected", "same_count_reordering_rejected", "hidden_edit_modifier"])


def main(executable):
    output = Path(tempfile.mkdtemp(prefix="blender-skin-clipboard-", dir=ROOT / "build"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith(("BLENDER_USER_", "PYTHON"))}
    scratch = output / "temp"
    scratch.mkdir()
    env.update(BLENDER_USER_RESOURCES=str(output / "profile"), TEMP=str(scratch), TMP=str(scratch),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", **{FIXTURE_PORT: str(port)})
    command = [str(executable), "--factory-startup", "--offline-mode", "--no-window-focus",
               "--python-exit-code", "1", "--python", __file__]
    print(f"Native output: {output}", flush=True)
    with (output / "blender.log").open("wb") as stream:
        process = subprocess.Popen(command, env=env, stdout=stream, stderr=subprocess.STDOUT)
        try:
            report = exercise(process, port)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    (output / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f'PASS Blender {report["version"]}: bind/current poses, index guards, sampling and rollback')


if __name__ == "__main__":
    if FIXTURE_PORT in os.environ:
        blender_host()
    elif len(sys.argv) == 2:
        main(Path(sys.argv[1]).resolve(strict=True))
    else:
        raise SystemExit("Usage: blender_skin_clipboard_integration.py <path to Blender 5.2 executable>")

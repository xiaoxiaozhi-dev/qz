"""Run with desktop Python, passing the Blender executable and Max direct.json."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
NAMES = ["UpperFBXASC032Arm", "JointFBXASC046End",
         "FBXASC233FBXASC170FBXASC168FBXASC233FBXASC170FBXASC188"]


def blender_host(folder, report):
    import bpy
    import threading
    from blender_bridge import server

    rig_data = bpy.data.armatures.new("Fixture Rig")
    rig = bpy.data.objects.new("Fixture Rig", rig_data)
    bpy.context.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    for i, name in enumerate(NAMES):
        bone = rig_data.edit_bones.new(name)
        bone.head, bone.tail = (i, 0, 0), (i, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    # Match only the count. Coordinates and faces differ from the Max source.
    points = [(2, 3, 4), (15, 7, 6), (3, 22, 9), (4, 6, 31)]
    mesh = bpy.data.meshes.new("Original Mesh")
    mesh.from_pydata(points, [], [(0, 1, 2, 3)])
    obj = bpy.data.objects.new(report["source"]["name"], mesh)
    bpy.context.collection.objects.link(obj)
    obj.modifiers.new("Skin", "ARMATURE").object = rig
    obj.vertex_groups.new(name="Unrelated").add([0], .5, "REPLACE")

    def weights():
        return [{obj.vertex_groups[g.group].name: g.weight for g in v.groups} for v in mesh.vertices]

    server.reload_actions()
    tracked = []
    def track(action, original):
        def wrapped(**params):
            tracked.append(action)
            return original(**params)
        return wrapped
    for action in ("skin_weights_target_transfer", "skin_weights_receive_transfer"):
        server.ACTIONS[action] = track(action, server.ACTIONS[action])
    with server._Bridge(0, bpy.app.version_string) as bridge:
        worker = threading.Thread(target=bridge.serve_forever, daemon=True)
        worker.start()
        try:
            bridge.tick()
            (folder / "port").write_text(str(bridge.server_address[1]))
            while not (folder / "verify").exists():
                bridge.tick()
                time.sleep(.01)
        finally:
            bridge.shutdown()
            worker.join(2)
    actual = weights()
    expected = report["expected"]
    errors = [max(abs(row.get(name, 0) - expected[str(vertex)].get(str(i), 0))
                  for i, name in enumerate(NAMES, 1)) for vertex, row in enumerate(actual, 1)]
    status = dict(ok=max(errors) < 1e-6 and actual[0]["Unrelated"] == .5,
                  blender=bpy.app.version_string, actual=actual, errors=errors, requests=tracked)
    (folder / "result.json").write_text(json.dumps(status, indent=2), encoding="utf-8")


def run(executable, max_report):
    from dcc_bridge import DccClient
    from plugins.max.skin_weights.transfer import send_weights

    report = json.loads(max_report.read_text(encoding="utf-8"))["result"]
    folder = Path(tempfile.mkdtemp(prefix="qz-max-blender-tcp-"))
    print(folder, flush=True)
    env = dict(os.environ, BLENDER_USER_RESOURCES=str(folder / "profile"))
    with (folder / "console.log").open("wb") as log:
        process = subprocess.Popen(
            [str(executable), "--background", "--factory-startup", "--python-exit-code", "1",
             "--python", __file__, "--", str(folder), str(max_report)],
            env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic() + 25
            while not (folder / "port").exists() and time.monotonic() < deadline and process.poll() is None:
                time.sleep(.05)
            client = DccClient.for_dcc("blender", port=int((folder / "port").read_text()))
            client.connected = True

            def export(action, **params):
                assert action == "skin_weights_export_direct_max"
                name = "mesh-0.weights"
                shutil.copyfile(Path(report["directory"]) / name, Path(params["directory"]) / name)
                return dict(ok=True, data=report["source"])

            source = SimpleNamespace(connected=True, call=export)
            result = send_weights(source, client, "send_blender")
            assert result["ok"], result
            # A missing influence must reject a second independent request before writing.
            normal_export = source.call
            def missing(action, **params):
                response = normal_export(action, **params)
                metadata = response["data"]
                response["data"] = dict(metadata, bone_names=["MissingBoundBone"] + metadata["bone_names"][1:])
                return response
            source.call = missing
            rejected = send_weights(source, client, "send_blender")
            assert not rejected["ok"] and "MissingBoundBone" in rejected["error"], rejected
            (folder / "verify").touch()
            assert process.wait(timeout=15) == 0
            evidence = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            assert evidence["ok"] and evidence["requests"] == [
                "skin_weights_target_transfer", "skin_weights_receive_transfer"] * 2, evidence
            evidence["missing_bone_rejection"] = rejected["error"]
            (folder / "result.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


if __name__ == "__main__":
    if "--" in sys.argv:
        path, report = map(Path, sys.argv[-2:])
        blender_host(path, json.loads(report.read_text(encoding="utf-8"))["result"])
    else:
        run(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

"""Isolated native TCP tests of all six indexed skin-weight sends."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import time


HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
PORT = "QZ_BLENDER_SKIN_SEND_PORT"
OUTPUT = "QZ_BLENDER_SKIN_SEND_OUTPUT"
POINTS = ((0, 0, 0), (2, .5, .3), (-.25, 1.5, .7), (.75, 2.75, 1.25), (-1.1, .7, 1.5))
BONES = ("Root Space", "Tip.Dot", "指 Bone")
ROWS = ((.25, .75, 0.), (0., .625, .375), (.5, 0., .5), (.125, .375, .5), (0., 1., 0.))
MODEL = "网格. 5"
EXTRA = "StaleBinding"


def escaped(name):
    return "".join(f"FBXASC{byte:03d}" if byte in (32, 46) or byte >= 128 else chr(byte)
                   for byte in name.encode("utf-8"))


MAYA_MODEL = escaped(MODEL)
MAYA_BONES = tuple(map(escaped, BONES))
HOST_BONES = {"blender": BONES, "maya": MAYA_BONES, "max": (BONES[0], MAYA_BONES[1], BONES[2])}


def _call(bridge, action, **options):
    response = bridge.call(action, **options)
    assert response.get("ok"), response
    return response["data"]


def _assert_rows(actual, names, rows=ROWS):
    assert len(actual) == len(rows), actual
    max_error = 0.
    for index, (row, expected) in enumerate(zip(actual, rows)):
        want = {name: value for name, value in zip(names, expected) if value}
        assert row.keys() == want.keys(), (index, row, want)
        max_error = max(max_error, *(abs(row[name] - value) for name, value in want.items()))
    assert max_error <= 1e-7, max_error
    return max_error


def _process_env():
    return {key: value for key, value in os.environ.items()
            if not key.startswith(("BLENDER_USER_", "PYTHON", "ADSK_3DSMAX_"))}


def _wait_port(folder, process, host, timeout=30):
    from dcc_bridge import DccClient

    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        try:
            port = int((folder / f"{host}.port").read_text(encoding="ascii"))
            client = DccClient.for_dcc(host, port=port)
            ping = client.call("ping", timeout=.5)
            if ping.get("ok") and ping["data"].get("main_thread_ready", True):
                client.connected = True
                return client
        except (OSError, ValueError, RuntimeError):
            pass
        time.sleep(.05)
    raise RuntimeError(f"Isolated {host} did not start, see {folder / (host + '.log')}")


@contextmanager
def launch_blender(executable, folder):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    scratch = folder / "blender-temp"
    scratch.mkdir()
    env = dict(_process_env(), BLENDER_USER_RESOURCES=str(folder / "blender-profile"), TEMP=str(scratch),
               TMP=str(scratch), PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", **{PORT: str(port), OUTPUT: str(folder)})
    command = [str(executable), "--factory-startup", "--offline-mode", "--no-window-focus",
               "--python-exit-code", "1", "--python", str(HERE)]
    with (folder / "blender.log").open("wb") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield _wait_port(folder, process, "blender"), process
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def blender_host():
    import bpy
    from blender_bridge import server

    def state():
        obj = bpy.context.scene.objects[MODEL]
        groups = obj.vertex_groups
        rows = [{groups[item.group].name: item.weight for item in vertex.groups
                 if groups[item.group].name != "Unrelated" and item.weight} for vertex in obj.data.vertices]
        unrelated = groups["Unrelated"].index
        marker = [next((item.weight for item in vertex.groups if item.group == unrelated), 0.)
                  for vertex in obj.data.vertices]
        return dict(rows=rows, marker=marker, selected=obj.select_get(), skin=bool(obj.modifiers),
                    selection=[item.name for item in bpy.context.view_layer.objects if item.select_get()],
                    bones=[group.name for group in groups if group.name != "Unrelated"])

    def configure(kind, selected=False):
        existing = bpy.data.objects.get(MODEL)
        if existing is not None:
            bpy.data.objects.remove(existing, do_unlink=True)
        data = bpy.data.meshes.new("IndexedFixture")
        points = POINTS + ((3, 8, 1),) if kind == "wrong_count" else POINTS
        data.from_pydata(points, (), [(0, 1, 2, 3), (0, 3, 4)])
        obj = bpy.data.objects.new(MODEL, data)
        bpy.context.collection.objects.link(obj)
        obj.location, obj.scale = (4, 15, 2), (.5, 1.5, 2)
        if kind in ("partial", "source"):
            obj.modifiers.new("Skin", "ARMATURE").object = rig
            names = BONES if kind == "source" else (BONES[0], EXTRA)
            for column, name in enumerate(names):
                group = obj.vertex_groups.new(name=name)
                for vertex, row in enumerate(ROWS):
                    value = row[column] if kind == "source" else .5
                    if value:
                        group.add([vertex], value, "REPLACE")
        elif kind == "empty_skin":
            obj.modifiers.new("Unassigned", "ARMATURE")
        obj.vertex_groups.new(name="Unrelated").add([1, 3], .625, "REPLACE")
        layer = bpy.context.view_layer
        layer.update()
        active = None if selected is None else obj if selected else rig
        for item in layer.objects:
            item.select_set(item == active)
        layer.objects.active = active
        return state()

    def change(kind, enable):
        if kind == "missing":
            name = BONES[1] if enable else "Unavailable"
            rig.data.bones[name].name = "Unavailable" if enable else BONES[1]
        elif kind == "ambiguity":
            if enable:
                other = rig.copy()
                other.data = rig.data.copy()
                other.name = "OtherRig"
                bpy.context.collection.objects.link(other)
                bpy.context.view_layer.update()
                other.select_set(False)
            else:
                bpy.data.objects.remove(bpy.data.objects["OtherRig"], do_unlink=True)
        elif kind == "geometry":
            bpy.context.scene.objects[MODEL].location.z += 50 if enable else -50
        return dict(done=True)

    def slow(name):
        original = server.ACTIONS[name]

        def delayed(**params):
            server.ACTIONS[name] = original
            time.sleep(server.MAIN_THREAD_TIMEOUT + .2)
            return original(**params)

        server.ACTIONS[name] = delayed
        return dict(ready=True)

    def finish():
        bpy.app.timers.register(bpy.ops.wm.quit_blender, first_interval=.5)
        return dict(scheduled=True)

    def initialize():
        nonlocal rig
        bpy.context.preferences.view.show_splash = False
        for item in list(bpy.data.objects):
            bpy.data.objects.remove(item, do_unlink=True)
        bpy.context.scene.unit_settings.system = "METRIC"
        bpy.context.scene.unit_settings.scale_length = .25
        armature = bpy.data.armatures.new("FixtureArmature")
        rig = bpy.data.objects.new("FixtureRig", armature)
        bpy.context.collection.objects.link(rig)
        bpy.context.view_layer.objects.active = rig
        rig.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        for index, name in enumerate((*BONES, EXTRA)):
            bone = armature.edit_bones.new(name)
            bone.head, bone.tail = (index, 0, 0), (index, 0, 1)
        bpy.ops.object.mode_set(mode="OBJECT")
        configure("source", True)
        port = int(os.environ[PORT])
        server.run(port=port)
        server.ACTIONS.update(test_transfer_configure=configure, test_transfer_state=state,
                              test_transfer_change=change, test_transfer_slow=slow, test_transfer_finish=finish)
        (Path(os.environ[OUTPUT]) / "blender.port").write_text(str(port), encoding="ascii")
        return None

    rig = None
    bpy.app.timers.register(initialize)


def run():
    """Run the Maya TCP actions on the isolated batch's main thread."""
    from queue import Empty, Queue
    from threading import Event

    from maya import cmds
    from maya.api import OpenMaya as om
    from maya_actions.skin_weights import _Mesh
    from maya_bridge import ACTIONS, server

    assert cmds.about(batch=True)
    folder = Path(os.environ[OUTPUT])
    cmds.file(new=True, force=True)
    cmds.currentUnit(linear="m")
    cmds.upAxis(axis="z")
    joints = [cmds.createNode("joint", name=name) for name in (*MAYA_BONES, EXTRA)]
    for index, joint in enumerate(joints):
        cmds.xform(joint, ws=True, translation=(index, 0, 0))
    distractor = cmds.createNode("transform", name="Distractor")
    node = shape = None

    def state():
        skins = cmds.ls(cmds.listHistory(shape) or [], type="skinCluster")
        names, rows, limit = [], [{} for _ in ROWS], None
        if skins:
            mesh = _Mesh(shape)
            names = [bone.fullPathName().rsplit("|", 1)[-1] for bone in mesh.influences]
            weights = list(mesh.read(list(range(mesh.vertices))))
            rows = [{name: weights[start + col] for col, name in enumerate(names) if weights[start + col]}
                    for start in range(0, len(weights), len(names))]
            limit = cmds.getAttr(mesh.skin + ".maxInfluences")
        selection = cmds.ls(selection=True, long=False) or []
        return dict(rows=rows, bones=names, selected=selection == [node], selection=selection,
                    marker=cmds.getAttr(node + ".fixtureMarker"), skin=bool(skins), limit=limit)

    def configure(kind, selected=False):
        nonlocal node, shape
        if node:
            cmds.delete(node)
        node = cmds.createNode("transform", name=MAYA_MODEL)
        parent = om.MSelectionList().add(node).getDependNode(0)
        mesh = om.MFnMesh()
        points = POINTS + ((3, 8, 1),) if kind == "wrong_count" else POINTS
        mesh.create([om.MPoint(x * 200, y * -100, z * 600) for x, y, z in points],
                    [5], [0, 1, 2, 3, 4], parent=parent)
        shape = mesh.fullPathName()
        cmds.xform(node, ws=True, translation=(12., 3., -.6))
        cmds.addAttr(node, longName="fixtureMarker", attributeType="long", defaultValue=7)
        if kind in ("partial", "source"):
            influences = joints[:3] if kind == "source" else [joints[0], joints[3]]
            skin, = cmds.skinCluster(influences, shape, toSelectedBones=True, normalizeWeights=0)
            binding = _Mesh(shape)
            rows = ROWS if kind == "source" else ((.5, .5),) * len(ROWS)
            binding.write(list(range(len(ROWS))), sum(rows, ()))
            if kind == "partial":
                cmds.setAttr(skin + ".maxInfluences", 1)
                cmds.setAttr(skin + ".maintainMaxInfluences", 1)
        if selected is None:
            cmds.select(clear=True)
        else:
            cmds.select(node if selected else distractor, replace=True)
        return state()

    def change(kind, enable):
        if kind == "missing":
            joints[1] = cmds.rename(joints[1], "Unavailable" if enable else MAYA_BONES[1])
        elif kind == "ambiguity":
            if enable:
                group = cmds.createNode("transform", name="OtherRig")
                cmds.createNode("joint", name=MAYA_BONES[0], parent=group)
            else:
                cmds.delete("OtherRig")
        elif kind == "geometry":
            cmds.move(50 if enable else -50, 0, 0, node, relative=True)
        return dict(done=True)

    configure("source", True)
    jobs = Queue()
    original = server._run_in_main

    def in_main(call):
        done, result = Event(), {}
        jobs.put((call, done, result))
        assert done.wait(10), "Maya native batch queue stalled"
        if "error" in result:
            raise result["error"]
        return result["data"]

    server._run_in_main = in_main
    try:
        server.run(port=0)
        ACTIONS.update(test_transfer_configure=configure, test_transfer_state=state, test_transfer_change=change)
        port = server._server_sock.getsockname()[1]
        (folder / "maya.port").write_text(str(port), encoding="ascii")
        deadline = time.monotonic() + 54
        stop = folder / "maya.stop"
        while not stop.exists() and time.monotonic() < deadline:
            try:
                call, done, result = jobs.get(timeout=.02)
            except Empty:
                continue
            try:
                result["data"] = call()
            except BaseException as exc:
                result["error"] = exc
            finally:
                done.set()
        assert stop.exists(), "Maya test did not complete"
    finally:
        server.stop()
        server._run_in_main = original
    return dict(ok=True, version=cmds.about(version=True))


@contextmanager
def launch_maya(executable, folder):
    command = [sys.executable, "-B", str(HERE.with_name("run_maya_native.py")), str(HERE),
               "--maya", str(executable), "--timeout", "60"]
    with (folder / "maya.log").open("wb") as log:
        process = subprocess.Popen(command, env=dict(_process_env(), **{OUTPUT: str(folder)}),
                                   stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            yield _wait_port(folder, process, "maya")
        finally:
            (folder / "maya.stop").touch()
            assert process.wait(timeout=60) == 0, (folder / "maya.log").read_text(errors="replace")


@contextmanager
def launch_max(executable, folder):
    native = folder / "max-profile"
    native.mkdir()
    directories = ["[Directories]"]
    for key, name in (("Additional Macros", "macros"), ("Additional Scripts", "scripts"),
                      ("Additional Startup Scripts", "startup"), ("MaxData", "appdata"),
                      ("PlugCFG", "plugcfg"), ("PlugCFG_ln", "plugcfg_ln"), ("Additional Icons", "icons")):
        (native / name).mkdir()
        directories.append(f"{key}={native / name}")
    (native / "settings").mkdir()
    config = native / "3dsmax.ini"
    config.write_text("\n".join(directories), encoding="ascii")
    plugins = native / "plugins.ini"
    plugins.write_text(f"[Directories]\nStandard MAX plug-ins={executable.parent / 'stdplugs'}\n", encoding="ascii")
    fixture = HERE.with_name("blender_skin_transfer_max_fixture.py")
    (folder / "max-fixture.json").write_text(
        json.dumps(dict(model=MODEL, points=POINTS, bones=HOST_BONES["max"], rows=ROWS, extra=EXTRA)), encoding="ascii")
    wrapper = native / "run.py"
    wrapper.write_text(f"import runpy\nrunpy.run_path({ascii(fixture.as_posix())}, run_name='__main__')\n",
                       encoding="ascii")
    script = native / "run.ms"
    stop = folder / "max.stop"
    script.write_text(
        f'global qzBridgeRollout\n(\npython.ExecuteFile @"{wrapper.as_posix()}"\n'
        f'local deadline = timeStamp() + 65000\n'
        f'while not doesFileExist @"{stop.as_posix()}" and timeStamp() < deadline do '
        '(windows.processPostedMessages(); sleep 0.01)\n'
        'try (destroyDialog qzBridgeRollout) catch ()\nquitMAX quiet:true exitCode:0\n)\n',
        encoding="ascii",
    )
    env = dict(_process_env(), ADSK_3DSMAX_APPDATA_DIR=str(native / "appdata"),
               ADSK_3DSMAX_USERSETTINGS_DIR=str(native / "settings"), **{OUTPUT: str(folder)})
    command = [str(executable), str(script), "-i", str(config), "-p", str(plugins), "-dm", "on",
               "-log", str(native / "system.log"), "-listenerlog", str(native / "listener.log")]
    with (folder / "max.log").open("wb") as log:
        process = subprocess.Popen(command, env=env, cwd=executable.parent, stdout=log,
                                   stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            yield _wait_port(folder, process, "max")
        finally:
            stop.touch()
            try:
                assert process.wait(timeout=18) == 0, (folder / "max.log").read_text(encoding="utf-16-le",
                                                                                     errors="replace")
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
                process.wait(timeout=5)
                raise


def verify_direction(source, destination, send, target, *, long_actions=False):
    source_before = _call(source, "test_transfer_configure", kind="source", selected=True)
    _call(destination, "test_transfer_configure", kind="unbound")
    for kind, message in (("missing", "骨骼"), ("ambiguity", "骨架" if target == "blender" else "唯一匹配")):
        _call(destination, "test_transfer_change", kind=kind, enable=True)
        before = _call(destination, "test_transfer_state")
        result = send(source, destination)
        assert message in str(result) and _call(destination, "test_transfer_state") == before, (kind, result)
        _call(destination, "test_transfer_change", kind=kind, enable=False)
    before = _call(destination, "test_transfer_configure", kind="wrong_count")
    result = send(source, destination)
    assert "顶点数不一致" in str(result), result
    assert _call(destination, "test_transfer_state") == before

    errors = {}
    for kind in ("unbound", "partial", "empty_skin") if target != "maya" else ("unbound", "partial"):
        before = _call(destination, "test_transfer_configure", kind=kind, selected=None if kind == "unbound" else False)
        if target == "blender" and long_actions and kind == "unbound":
            for action in ("skin_weights_target_transfer", "skin_weights_receive_transfer"):
                _call(destination, "test_transfer_slow", name=action)
        _call(destination, "test_transfer_change", kind="geometry", enable=True)
        response = send(source, destination)
        assert response["ok"] and not response["data"].get("errors"), response
        if "count" in response["data"]:
            assert response["data"]["count"] == 1, response
        after = _call(destination, "test_transfer_state")
        assert after["skin"] and after["marker"] == before["marker"], (target, kind, before, after)
        expected_bones = set(HOST_BONES[target]) | ({EXTRA} if kind == "partial" else set())
        assert set(after["bones"]) == expected_bones, (target, kind, after)
        assert _call(source, "test_transfer_state") == source_before
        if target in ("max", "maya"):
            assert after["limit"] >= 3
        if "count" not in response["data"]:  # Original Maya -> Max entry activates the imported model.
            assert not after["selected"], (target, kind, after)
            assert after["selection"] == before["selection"], (target, kind, after)
        errors[kind] = _assert_rows(after["rows"], HOST_BONES[target])
    return dict(max_weight_errors=errors, preflight_rejections=["missing_bone", "ambiguity", "vertex_count"])


def main():
    from plugins.max.skin_weights.transfer import send_weights
    from ui.maya_blender_skin_transfer import run_blender_transfer
    from ui.skin_transfer import run_transfer

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", required=True, type=Path)
    parser.add_argument("--maya", required=True, type=Path)
    parser.add_argument("--max", required=True, type=Path)
    parser.add_argument("--long", action="store_true")
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="blender-skin-direct-index-", dir=ROOT / "build"))
    print(f"Native output: {folder}", flush=True)
    operations = runpy.run_path(str(ROOT / "plugins/blender/skin_weights/operations.py"))
    with launch_blender(args.blender.resolve(strict=True), folder) as (blender, process):
        with ExitStack() as hosts:
            clients = dict(blender=blender, maya=hosts.enter_context(launch_maya(args.maya, folder)),
                           max=hosts.enter_context(launch_max(args.max, folder)))
            directions = (
                ("maya", "max", run_transfer),
                ("maya", "blender", run_blender_transfer),
                ("max", "maya", lambda a, b: send_weights(a, b, "send_maya")),
                ("max", "blender", lambda a, b: send_weights(a, b, "send_blender")),
                ("blender", "maya", lambda a, b: operations["run_send"](a, b, "send_maya")),
                ("blender", "max", lambda a, b: operations["run_send"](a, b, "send_max")),
            )
            report = {}
            for origin, target, send in directions:
                key = f"{origin}_to_{target}"
                report[key] = verify_direction(clients[origin], clients[target], send, target,
                                               long_actions=args.long and origin == "max")
                print(key, report[key], flush=True)
        _call(blender, "test_transfer_finish")
        _call(blender, "bridge_disconnect")
        assert process.wait(timeout=10) == 0
    (folder / "result.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    if PORT in os.environ:
        blender_host()
    else:
        main()

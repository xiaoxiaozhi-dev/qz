"""Isolated Maya 2024 correctness and detection timing."""
from statistics import median


def run():
    from maya import cmds
    from maya_actions.skin_weights import _Mesh, skin_weights
    from ui.skin_weights import run_operation

    cmds.file(new=True, force=True)
    cmds.undoInfo(state=True)
    obj = cmds.polyPlane(sx=199, sy=189)[0]
    joints = [cmds.createNode("joint", name="cleanupJoint#") for _ in range(4)]
    skin = cmds.skinCluster(joints, obj, tsb=True, normalizeWeights=0)[0]
    mesh = _Mesh(cmds.listRelatives(obj, shapes=True, fullPath=True)[0])
    ids = list(range(mesh.vertices))
    rows = [[.4, .3, .2, .1] for _ in ids]
    rows[0:4] = [[-.1, .2, .3, .6], [.2, .3, 0, 0], [0, 0, 0, 0], [-.2, 0, 0, 0]]
    initial = [value for row in rows for value in row]
    expected = initial[:]
    expected[:16] = [0, .2/1.1, .3/1.1, .6/1.1, .4, .6, 0, 0] + [0]*8

    class Client:
        def call(self, action, timeout, **params):
            return dict(ok=True, data=skin_weights(**params))

    old_times, new_times = [], []
    for _ in range(5):
        mesh.write(ids, initial)
        cmds.select(obj, replace=True)
        before = run_operation(Client(), "check")["data"]
        assert list(mesh.read(ids)) == initial
        after = run_operation(Client(), "check", clean=True)["data"]
        actual = list(mesh.read(ids))
        assert all(abs(a - b) < 1e-12 for a, b in zip(actual, expected))
        assert before["invalid_vertices"] == 3 and after["invalid_vertices"] == 2
        assert after["cleaned_meshes"] == 1 and after["max_influences"] == 4
        assert cmds.getAttr(skin + ".normalizeWeights") == 0
        cmds.undo()
        assert list(mesh.read(ids)) == initial
        old_times.append(before["elapsed_seconds"])
        new_times.append(after["elapsed_seconds"])
    return dict(ok=True, vertices=mesh.vertices, influences=mesh.width, samples=len(old_times),
                old_seconds=median(old_times), new_seconds=median(new_times),
                residual=after["invalid_vertices"], undo=True)

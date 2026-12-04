from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ui import vertex_color_match
from ui.vertex_color_match import build_patch, MatchError, run_match_operation


MASK = [True, True, True]


def pair():
    source = {"points": [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0)],
              "faces": [[1, 2, 3, 4]], "uv": [[(0, 0), (1, 0), (1, 1), (0, 1)]],
              "colors": [(1, (.12345, .2, .3)), (2, (.8, .4, .7))], "object": "Source"}
    target = {"points": [(14, -3, 0), (10, -1, 0), (14, -1, 0), (10, -3, 0)],
              "faces": [[3, 2, 4, 1]], "uv": [[(1, 1), (0, 1), (0, 0), (1, 0)]],
              "selected": [4, 3], "token": "test target"}
    return source, target


class VertexColorMatchTests(unittest.TestCase):
    def test_compact_snapshot_keeps_original_vertex_ids_in_patch(self):
        source, target = pair()
        for mesh, ids in ((source, [10, 20, 30, 40]), (target, [101, 202, 303, 404])):
            face, = mesh["faces"]
            mesh.update(scope="selection", selected=ids,
                        edge_incidence=[sorted((v, w)) + [1] for v, w in zip(face, face[1:] + face[:1])])
        source["colors"] = [(v, (i / 10, .2, .3)) for i, v in enumerate(source["selected"], 1)]
        expected = {404: [.1, .2, .3], 101: [.2, .2, .3], 303: [.3, .2, .3], 202: [.4, .2, .3]}
        self.assertEqual(dict(build_patch(source, target, MASK)), expected)

    def test_insufficient_local_snapshot_requests_explicit_full_recopy(self):
        source, target = pair()
        source.update(scope="selection", selected=[1, 2])
        calls = []

        class Client:
            def call(self, action, **params):
                calls.append((action, params))
                return {"ok": True, "data": target}

        client = Client()
        result = run_match_operation(client, "paste", source, MASK)
        self.assertIn("再次复制", result["data"]["warning"])
        self.assertGreaterEqual(result["elapsed_seconds"], 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["scope"], "selection")
        self.assertFalse(calls[0][1]["extra_maps"])
        run_match_operation(client, "copy", source, MASK)
        self.assertEqual(calls[1][1]["scope"], "full")

    def test_full_clipboard_can_expand_target_without_rereading_source(self):
        source, target = pair()
        source["selected"] = [1, 2]
        source["uv_channels"] = {"2": source["uv"]}
        calls = []
        local = dict(target, scope="selection", token="local")

        class Client:
            def call(self, action, **params):
                calls.append((action, params))
                if action.endswith("apply"):
                    return {"ok": True, "data": {"vertices": 1}}
                return {"ok": True, "data": local if params["scope"] == "selection" else target}

        result = run_match_operation(Client(), "paste", source, MASK)
        self.assertEqual(result["data"]["vertices"], 1)
        self.assertTrue(calls[0][1]["extra_maps"])
        self.assertEqual(calls[1][1]["previous_token"], "local")
        self.assertEqual(calls[2][1]["token"], target["token"])

    def test_matching_selections_can_transfer_between_different_mesh_regions(self):
        source, target = pair()
        source["selected"] = [1, 2, 3, 4]
        source["colors"] = [(v, (v / 10, .2, .3)) for v in source["selected"]]
        target["selected"] = [4, 1, 3, 2]
        for mesh in (source, target):
            mesh["uv_channels"] = {"2": list(mesh["uv"])}
            mesh["uv"] = [[(0, 0)] * 4]
        # Unselected repeating quads on the source are irrelevant to the local match.
        for i in range(100):
            start = len(source["points"]) + 1
            source["points"].extend([(i + 8, 0, 0), (i + 9, 0, 0), (i + 9, 1, 0), (i + 8, 1, 0)])
            source["faces"].append(list(range(start, start + 4)))
            source["uv"].append([(0, 0)] * 4)
            source["uv_channels"]["2"].append(source["uv_channels"]["2"][0])
        with patch.object(vertex_color_match, "_match_options", wraps=vertex_color_match._match_options) as options:
            actual = dict(build_patch(source, target, [True, False, True]))
            self.assertEqual(options.call_count, 1)
            self.assertEqual([len(mesh.points) for mesh in options.call_args.args], [4, 4])
        self.assertEqual(actual, {4: [.1, .2, .3], 1: [.2, .2, .3], 3: [.3, .2, .3], 2: [.4, .2, .3]})

    def test_partial_overlap_still_uses_whole_mesh_correspondence(self):
        for copied in ([1, 2], [1, 2, 3]):
            with self.subTest(copied=copied):
                source, target = pair()
                source["selected"] = copied
                source["colors"] = [(v, (v / 10, .2, .3)) for v in copied]
                target["selected"] = [4, 2, 3]
                expected = {4: [.1, .2, .3]}
                if 3 in copied:
                    expected[3] = [.3, .2, .3]
                self.assertEqual(dict(build_patch(source, target, MASK)), expected)

    def test_identical_selected_faces_with_different_boundary_incidence_are_rejected(self):
        source, target = pair()
        source["selected"] = target["selected"] = [1, 2, 3, 4]
        source["colors"] = [(v, (v / 10, .2, .3)) for v in source["selected"]]
        # An unselected triangle touches one edge of the source region. Every
        # target edge is on the actual mesh border, so the boundaries differ.
        source["points"].append((1, -1, 0))
        source["faces"].append([2, 1, 5])
        source["uv"].append([(1, 0), (0, 0), (.5, -.5)])
        with self.assertRaises(MatchError):
            build_patch(source, target, MASK)

    def test_symmetric_local_selection_with_different_colors_refuses_apply(self):
        source, target = pair()
        source["selected"] = target["selected"] = [1, 2, 3, 4]
        source["colors"] = [(v, (v / 10, .2, .3)) for v in source["selected"]]
        for mesh in (source, target):
            mesh["points"].extend([(20, 0, 0), (21, 0, 0), (20, 1, 0)])
            mesh["faces"].append([5, 6, 7])
            mesh["uv"] = None
        calls = []

        class Client:
            def call(self, action, **params):
                calls.append(action)
                return {"ok": True, "data": target}

        result = run_match_operation(Client(), "paste", source, MASK)
        self.assertIn("未粘贴", result["data"]["warning"])
        self.assertEqual(calls, ["vertex_color_match_snapshot"])

    def test_local_symmetry_is_safe_when_only_unchecked_components_differ(self):
        source, target = pair()
        source["selected"] = target["selected"] = [1, 2, 3, 4]
        source["colors"] = [(v, (.2, v / 10, v / 10)) for v in source["selected"]]
        source["uv"] = target["uv"] = None
        source["points"].extend([(20, 0, 0), (21, 0, 0), (20, 1, 0)])
        source["faces"].append([5, 6, 7])
        mask = [True, False, False]
        apply = {}

        class Client:
            def call(self, action, **params):
                if action == "vertex_color_match_snapshot":
                    return {"ok": True, "data": target}
                apply.update(params)
                return {"ok": True, "data": {"vertices": 4}}

        result = run_match_operation(Client(), "paste", source, mask)
        self.assertEqual(result["data"]["vertices"], 4)
        self.assertEqual(apply["mask"], mask)
        self.assertEqual({v: rgb[0] for v, rgb in apply["patch"]}, dict.fromkeys(range(1, 5), .2))

    def test_reindexed_scaled_translated_mesh_pastes_only_the_selection_overlap(self):
        source, target = pair()
        target["uv"][0][2] = (.005, 0)
        self.assertEqual(build_patch(source, target, MASK), [[4, [.12345, .2, .3]]])

    def test_secondary_map_resolves_repeated_primary_uvs_with_selection_and_mask(self):
        source, target = pair()
        for mesh in (source, target):
            mesh["uv_channels"] = {"2": mesh["uv"]}
            mesh["uv"] = [[(0, 0)] * 4]
        calls = []

        class Client:
            def call(self, action, **params):
                calls.append((action, params))
                return {"ok": True, "data": target if action.endswith("snapshot") else {"vertices": 1}}

        mask = [True, False, False]
        result = run_match_operation(Client(), "paste", source, mask)
        self.assertEqual(result["data"]["vertices"], 1)
        self.assertEqual(calls[1][0], "vertex_color_match_apply")
        self.assertEqual(calls[1][1]["patch"], [[4, [.12345, .2, .3]]])
        self.assertEqual(calls[1][1]["mask"], mask)

    def test_unusable_auxiliary_map_falls_back_to_legacy_map(self):
        for rows in (None, [[(0, 0)]], [[(0, 0), (8, 0), (8, 8), (0, 8)]]):
            with self.subTest(rows=rows):
                source, target = pair()
                source["uv_channels"] = {"2": source["uv"]}
                if rows is not None:
                    target["uv_channels"] = {"2": rows}
                self.assertEqual(build_patch(source, target, MASK), [[4, [.12345, .2, .3]]])

    def test_joint_maps_that_conflict_with_face_order_fall_back_to_map1(self):
        source, target = pair()
        source["uv"] = target["uv"] = [[(0, 0)] * 4]
        source["uv_channels"] = {"2": [[(0, 0), (1, 0), (2, 0), (3, 0)]]}
        target["uv_channels"] = {"2": [[(0, 0), (2, 0), (1, 0), (3, 0)]]}
        # Same UV values with incompatible cyclic adjacency are ignored. The
        # remaining ambiguity has no effect when the whole face is one color.
        source["colors"] = [(v, (.3, .4, .5)) for v in range(1, 5)]
        self.assertEqual(dict(build_patch(source, target, MASK)), {3: [.3, .4, .5], 4: [.3, .4, .5]})

    def test_multi_map_color_ambiguity_does_not_call_apply(self):
        source, target = pair()
        for mesh in (source, target):
            mesh["uv"] = [[(0, 0)] * 4]
            mesh["uv_channels"] = {"2": [[(1, 1)] * 4]}
        calls = []

        class Client:
            def call(self, action, **params):
                calls.append(action)
                return {"ok": True, "data": target}

        result = run_match_operation(Client(), "paste", source, MASK)
        self.assertIn("未粘贴", result["data"]["warning"])
        self.assertEqual(calls, ["vertex_color_match_snapshot"])

    def test_ambiguity_in_whether_to_write_is_rejected_even_if_colors_are_equal(self):
        source, target = pair()
        source["uv"] = target["uv"] = None
        source["colors"] = [(1, (.15, .3, .8)), (2, (.15, .3, .8))]
        with self.assertRaises(MatchError):
            build_patch(source, target, MASK)
        source["colors"] = [(i, (.15, .3, .8)) for i in range(1, 5)]
        self.assertEqual(dict(build_patch(source, target, MASK)), {3: [.15, .3, .8], 4: [.15, .3, .8]})

    def test_no_overlap_never_calls_max_apply(self):
        source, target = pair()
        target["selected"] = [2, 3]
        calls = []

        class Client:
            def call(self, action, **kwargs):
                calls.append(action)
                return {"ok": True, "data": target}

        result = run_match_operation(Client(), "paste", source, MASK)
        self.assertTrue(result["ok"])
        self.assertIn("warning", result["data"])
        self.assertEqual(calls, ["vertex_color_match_snapshot"])

    def test_alpha_uses_its_own_channel_and_ignores_rgb_selection(self):
        source, target = pair()
        source["channel"] = -2
        target["channel"] = -2
        calls = []

        class Client:
            def call(self, action, **kwargs):
                calls.append((action, kwargs))
                return {"ok": True, "data": target if action.endswith("snapshot") else {"vertices": 1}}

        client = Client()
        result = run_match_operation(client, "paste", source, [False] * 3, channel=-2)
        self.assertEqual(result["data"]["vertices"], 1)
        self.assertEqual(calls[0][1]["channel"], -2)
        self.assertEqual(calls[1][1]["mask"], MASK)
        self.assertEqual(calls[1][1]["patch"], [[4, [.12345, .2, .3]]])
        calls.clear()
        mismatch = run_match_operation(client, "paste", source, MASK, channel=0)
        self.assertIn("warning", mismatch["data"])
        self.assertEqual(calls, [])

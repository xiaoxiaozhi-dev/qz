# Qz Tools managed Blender skin influence picker
"""Blender startup module. Runs from the user profile without the Qz bridge."""

from math import isfinite
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

import blf
import bpy
from bpy_extras import view3d_utils
from mathutils import Vector
from mathutils.bvhtree import BVHTree


OPERATOR = "mesh.qz_pick_skin_influence"
DEFAULT = (False, "S")
MODIFIERS = ("Ctrl", "Alt", "Shift")
_DIGITS = ("ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE")
_KEY_TYPES = {**dict(zip("0123456789", _DIGITS)), **{c: c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
              **{f"F{i}": f"F{i}" for i in range(1, 13)}}
_SCOPES = {"Weight Paint", "3D View", "3D View Generic", "Object Non-modal",
           "Frames", "Window", "Screen", "Screen Editing"}
_DEFORM_ONLY = {"ARMATURE", "DISPLACE", "SIMPLE_DEFORM"}
_SAMPLE_INTERVAL = .2
_JOINT_RADIUS_PX = 10
_HUD_SECONDS = 1.
_MOUSE_MOTION = {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}
_binding = None
_registered = False
_settings = DEFAULT
_holds = {}
_labels = {}
_draw_handler = None


def key_spec(key):
    if not isinstance(key, str):
        raise ValueError("快捷键无效")
    *pressed, base = key.split("+")
    if base not in _KEY_TYPES or pressed != [m for m in MODIFIERS if m in pressed]:
        raise ValueError("请选择 A–Z、0–9 或 F1–F12，可搭配 Ctrl、Alt、Shift")
    return _KEY_TYPES[base], dict(zip(("ctrl", "alt", "shift"), (m in pressed for m in MODIFIERS)))


def _settings_path():
    directory = bpy.utils.user_resource("CONFIG")
    if not directory or not Path(directory).is_absolute():
        raise RuntimeError("无法读取 Blender 用户配置目录")
    return Path(directory) / "qz_pick_skin_influence.json"


def _read_settings():
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        enabled, key = data["enabled"], data["key"]
        if type(enabled) is not bool:
            raise ValueError
        key_spec(key)
        return enabled, key
    except FileNotFoundError:
        return DEFAULT
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise RuntimeError("无法读取 Qz 拾取蒙皮影响配置") from exc


def _write_settings(enabled, key):
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(dict(enabled=enabled, key=key), stream)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _configs():
    manager = bpy.context.window_manager
    if manager is None or manager.keyconfigs.active is None or manager.keyconfigs.user is None:
        raise RuntimeError("Blender 当前没有可用键位配置")
    return manager.keyconfigs


def _same_key(item, event_type, modifiers):
    return (item.active and item.type == event_type and item.key_modifier == "NONE"
            and (item.any or all(getattr(item, flag) in (-1, value) for flag, value in
                                 {**modifiers, "oskey": False, "hyper": False}.items())))


def _scopes(context):
    scopes = set(_SCOPES)
    obj = getattr(context, "weight_paint_object", None)
    if obj is not None:
        for attribute, name in (
                ("use_paint_mask", "Paint Face Mask (Weight, Vertex, Texture)"),
                ("use_paint_mask_vertex", "Paint Vertex Selection (Weight, Vertex)")):
            if getattr(obj.data, attribute):
                scopes.add(name)
        brush = context.tool_settings.weight_paint.brush
        if brush is not None and brush.stroke_method == "CURVE":
            scopes.add("Paint Curve")
    if context.mode == "PAINT_WEIGHT" and context.workspace is not None:
        from bl_ui.space_toolsystem_toolbar import VIEW3D_PT_tools_active

        tool = context.workspace.tools.from_space_view3d_mode("PAINT_WEIGHT", create=False)
        if tool is not None:
            for name in (tool.idname, tool.idname_fallback):
                definition, _ = VIEW3D_PT_tools_active._tool_get_by_id(context, name)
                if definition is not None and definition.keymap:
                    scopes.update(definition.keymap)
    return scopes


def _conflict(configs, key, context):
    event_type, modifiers = key_spec(key)
    scopes = _scopes(context)
    for keymap in configs.user.keymaps:
        if (keymap.name not in scopes or keymap.is_modal or keymap.region_type != "WINDOW"
                or keymap.space_type not in {"EMPTY", "VIEW_3D"}):
            continue
        for item in keymap.keymap_items:
            if item.idname != OPERATOR and _same_key(item, event_type, modifiers):
                return f"{key} 与 {configs.active.name} 的 {keymap.name} 键位冲突（{item.name}）"
    return ""


def _add_binding(configs, key):
    event_type, modifiers = key_spec(key)
    keymap = configs.addon.keymaps.new(name="Weight Paint", space_type="EMPTY", region_type="WINDOW")
    return keymap, keymap.keymap_items.new(OPERATOR, event_type, "PRESS", **modifiers)


def _remove_binding(binding):
    if binding is not None:
        keymap, item = binding
        keymap.keymap_items.remove(item)


def status():
    configs = _configs()
    enabled, key = _settings if _registered else _read_settings()
    conflict = _conflict(configs, key, bpy.context) if enabled else ""
    current = configs.user.keymaps.find("Weight Paint")
    effective = False
    if enabled and not conflict:
        if _binding is None:
            conflict = "Blender 未加载 Qz 拾取快捷键，请重新启用"
        elif current is not None:
            event_type, modifiers = key_spec(key)
            effective = any(item.idname == OPERATOR and item.value in {"PRESS", "ANY"}
                            and _same_key(item, event_type, modifiers)
                            for item in current.keymap_items)
            if not effective:
                conflict = "Blender 当前键位忽略了 Qz 拾取绑定，请检查偏好设置中的用户覆盖"
    return dict(enabled=effective, configured=enabled, key=key, keyset=configs.active.name, conflict=conflict)


def validate(enabled, key, expected_keyset):
    if type(enabled) is not bool:
        raise ValueError("启用状态必须是布尔值")
    key_spec(key)
    configs = _configs()
    if expected_keyset != configs.active.name:
        raise ValueError("Blender 当前键位配置已改变，请刷新后重试")
    if enabled:
        conflict = _conflict(configs, key, bpy.context)
        if conflict:
            raise ValueError(conflict)
    return configs


def configure(enabled, key, expected_keyset):
    global _settings, _binding
    configs = validate(enabled, key, expected_keyset)
    if not _registered:
        ensure_runtime()
    if not enabled:
        key = _settings[1]
    if (enabled, key) == _settings:
        return status()
    new = _add_binding(configs, key) if enabled else None
    try:
        _write_settings(enabled, key)
    except Exception:
        _remove_binding(new)
        configs.update()
        raise
    previous = _binding
    _binding, _settings = new, (enabled, key)
    _stop_holds(bpy.context.window_manager)
    _clear_labels()
    _remove_binding(previous)
    configs.update()
    return status()


def _scope(context):
    obj = context.weight_paint_object
    return (context.mode == "PAINT_WEIGHT" and obj is not None and obj.type == "MESH"
            and context.area is not None and context.area.type == "VIEW_3D"
            and context.region is not None and context.region.type == "WINDOW"
            and context.region_data is not None)


def _binding_rig(obj):
    modifiers = [m for m in obj.modifiers if m.show_viewport]
    if any(m.type not in _DEFORM_ONLY for m in modifiers):
        return None
    rigs = {m.object for m in modifiers
            if m.type == "ARMATURE" and m.use_vertex_groups and m.object is not None
            and m.object.type == "ARMATURE"}
    return next(iter(rigs)) if len(rigs) == 1 else None


def _joint_group(context, rig, groups, xy):
    region, view = context.region, context.region_data
    transform = view.perspective_matrix @ rig.matrix_world
    clip_planes = view.clip_planes if view.use_clip_planes else ()
    nearest = None
    for index, name in groups.items():
        joint = rig.pose.bones.get(name)
        if joint is None:
            continue
        clip = transform @ joint.head.to_4d()
        if clip.w <= 0 or abs(clip.z) > clip.w:
            continue
        x = (1 + clip.x / clip.w) * region.width / 2
        y = (1 + clip.y / clip.w) * region.height / 2
        if not (0 <= x < region.width and 0 <= y < region.height):
            continue
        distance = (x - xy[0]) ** 2 + (y - xy[1]) ** 2
        if distance > _JOINT_RADIUS_PX ** 2:
            continue
        if clip_planes:
            location = rig.matrix_world @ joint.head
            if any(plane.xyz.dot(location) + plane.w < 0. for plane in clip_planes):
                continue
        candidate = distance, name, index
        if nearest is None or candidate < nearest:
            nearest = candidate
    return None if nearest is None else nearest[2]


def _evaluate_triangle(mesh, evaluated, origin, direction, distance, cull_sign):
    if (len(mesh.vertices) != len(evaluated.vertices) or len(mesh.edges) != len(evaluated.edges)
            or len(mesh.polygons) != len(evaluated.polygons)
            or any(tuple(a.vertices) != tuple(b.vertices) for a, b in zip(mesh.polygons, evaluated.polygons))
            or any(tuple(a.vertices) != tuple(b.vertices) for a, b in zip(mesh.edges, evaluated.edges))):
        return None
    coordinates = [v.co.copy() for v in evaluated.vertices]
    evaluated.calc_loop_triangles()
    triangles = []
    for triangle in evaluated.loop_triangles:
        if mesh.polygons[triangle.polygon_index].hide or evaluated.polygons[triangle.polygon_index].hide:
            continue
        a, b, c = triangle.vertices
        if cull_sign and cull_sign * (coordinates[b] - coordinates[a]).cross(
                coordinates[c] - coordinates[a]).dot(direction) >= 0:
            continue
        triangles.append((a, b, c))
    if not triangles:
        return None
    bvh = BVHTree.FromPolygons(coordinates, triangles, all_triangles=True)
    hit, _, index, hit_distance = bvh.ray_cast(origin, direction, distance)
    if hit is None:
        return None
    ids = triangles[index]
    return hit, hit_distance, ids, [coordinates[i] for i in ids]


def _dominant(vertices, ids, triangle, hit, allowed):
    a, b, c = triangle
    u, v, p = b - a, c - a, hit - a
    uu, uv, vv = u.dot(u), u.dot(v), v.dot(v)
    denominator = uu * vv - uv * uv
    if denominator <= 0 or not isfinite(denominator):
        return None
    beta = (vv * p.dot(u) - uv * p.dot(v)) / denominator
    gamma = (uu * p.dot(v) - uv * p.dot(u)) / denominator
    scores = {}
    for vertex_id, fraction in zip(ids, (1 - beta - gamma, beta, gamma)):
        for group in vertices[vertex_id].groups:
            if group.group in allowed and group.weight > 0 and isfinite(group.weight):
                scores[group.group] = scores.get(group.group, 0.) + min(1., max(0., fraction)) * group.weight
    best = max(scores.values(), default=0.)
    # Treat differences at float-coordinate rounding scale as a tie.
    return min((i for i, weight in scores.items() if weight > 0 and best - weight <= best * 1e-7), default=None)


def _view_ray(region, view, xy):
    start = view3d_utils.region_2d_to_origin_3d(region, view, xy, clamp=1e4)
    direction = view3d_utils.region_2d_to_vector_3d(region, view, xy)
    # Clip the sampling ray to the viewport frustum, including orthographic/quad views.
    inverse = view.perspective_matrix.inverted()
    x, y = (2 * xy[0] / region.width - 1, 2 * xy[1] / region.height - 1)
    ends = []
    for depth in (-1., 1.):
        homogeneous = inverse @ Vector((x, y, depth, 1.))
        ends.append((homogeneous.to_3d() / homogeneous.w - start).dot(direction))
    return start + direction * ends[0], direction, ends[1] - ends[0]


def _clip_ray(view, origin, direction, distance):
    if not view.use_clip_planes:
        return origin, distance
    near, far = 0., distance
    for plane in view.clip_planes:
        height = plane.xyz.dot(origin) + plane.w
        rate = plane.xyz.dot(direction)
        if rate > 0:
            near = max(near, -height / rate)
        elif rate < 0:
            far = min(far, -height / rate)
        elif height < 0:
            return origin, 0.
    return origin + near * direction, far - near


def _surface_group(context, obj, depsgraph, groups, xy):
    viewport = context.space_data
    origin, direction, distance = _view_ray(context.region, context.region_data, xy)
    origin, distance = _clip_ray(context.region_data, origin, direction, distance)
    if distance <= 0:
        return
    evaluated = obj.evaluated_get(depsgraph)
    matrix = evaluated.matrix_world
    inverse = matrix.inverted()
    local_ray = inverse.to_3x3() @ direction
    factor = local_ray.length
    cull_sign = 0
    if viewport.shading.show_backface_culling:
        cull_sign = 1 if matrix.to_3x3().determinant() > 0 else -1
    evaluated_mesh = evaluated.to_mesh()
    if evaluated_mesh is None:
        return
    try:
        result = _evaluate_triangle(obj.data, evaluated_mesh, inverse @ origin, local_ray.normalized(),
                                    distance * factor, cull_sign)
        if result is None:
            return
        hit, hit_distance, ids, vertices = result
        if not viewport.shading.show_xray and not obj.show_in_front:
            visible, _, _, _, blocker, _ = context.scene.ray_cast(
                depsgraph, origin, direction, distance=max(0., hit_distance / factor - 1e-5))
            if (visible and blocker is not None and blocker.original != obj
                    and blocker.display_type not in {"WIRE", "BOUNDS"}
                    and blocker.visible_get(view_layer=context.view_layer, viewport=viewport)):
                return
        return _dominant(obj.data.vertices, ids, vertices, hit, groups)
    finally:
        evaluated.to_mesh_clear()


def _pick(context, xy, initial=False):
    obj = context.weight_paint_object
    viewport = context.space_data
    if not obj.visible_get(view_layer=context.view_layer, viewport=viewport) or obj.display_type in {"BOUNDS", "WIRE"}:
        return
    rig = _binding_rig(obj)
    if rig is None:
        return
    groups = {group.index: group.name for group in obj.vertex_groups
              if (bone := rig.data.bones.get(group.name)) is not None and bone.use_deform}
    if not groups:
        return
    depsgraph = context.evaluated_depsgraph_get()
    index = _joint_group(context, rig.evaluated_get(depsgraph), groups, xy)
    if index is None:
        index = _surface_group(context, obj, depsgraph, groups, xy)
    if index is None:
        return
    changed = obj.vertex_groups.active_index != index
    if changed:
        obj.vertex_groups.active_index = index
        for area in context.screen.areas:
            if area.type in {"VIEW_3D", "PROPERTIES"}:
                area.tag_redraw()
    if initial or changed:
        _show_label(context, groups[index])


def _view_key(context):
    return context.window.as_pointer(), context.area.as_pointer(), context.region.as_pointer()


def _redraw_views():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _draw_label():
    context = bpy.context
    if not _scope(context):
        return
    view = _view_key(context)
    label = _labels.get(view[0])
    if label is None or label[0] != view or monotonic() >= label[2]:
        return
    _, name, _ = label
    scale = context.preferences.system.ui_scale
    font = 0
    blf.size(font, 20 * scale)
    width, height = blf.dimensions(font, name)
    blf.position(font, max(0., (context.region.width - width) / 2),
                 max(0., context.region.height - 24 * scale - height), 0)
    blf.color(font, 1., 1., 1., 1.)
    blf.enable(font, blf.SHADOW)
    try:
        blf.shadow(font, 3, 0., 0., 0., 1.)
        blf.shadow_offset(font, 1, -1)
        blf.draw(font, name)
    finally:
        blf.disable(font, blf.SHADOW)


def _remove_draw_handler():
    global _draw_handler
    if _draw_handler is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handler, "WINDOW")
        _draw_handler = None


def _expire_labels():
    now = monotonic()
    expired = [window for window, (_, _, until) in _labels.items() if now >= until]
    for window in expired:
        del _labels[window]
    if expired:
        _redraw_views()
    if _labels:
        return min(until for _, _, until in _labels.values()) - now
    _remove_draw_handler()
    return None


def _show_label(context, name):
    global _draw_handler
    view = _view_key(context)
    _labels[view[0]] = view, name, monotonic() + _HUD_SECONDS
    if _draw_handler is None:
        _draw_handler = bpy.types.SpaceView3D.draw_handler_add(_draw_label, (), "WINDOW", "POST_PIXEL")
    if not bpy.app.timers.is_registered(_expire_labels):
        bpy.app.timers.register(_expire_labels, first_interval=_HUD_SECONDS)
    _redraw_views()


def _clear_labels():
    if bpy.app.timers.is_registered(_expire_labels):
        bpy.app.timers.unregister(_expire_labels)
    _remove_draw_handler()
    if _labels:
        _labels.clear()
        _redraw_views()


def _stop_holds(manager):
    for _, timer in _holds.values():
        manager.event_timer_remove(timer)
    _holds.clear()


class MESH_OT_qz_pick_skin_influence(bpy.types.Operator):
    bl_idname = OPERATOR
    bl_label = "Qz 拾取蒙皮影响"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return _settings[0] and _scope(context) and context.region_popup is None

    def _sample(self, context, xy, initial=False):
        self._last_position = xy
        self._last_sample = monotonic()
        try:
            _pick(context, xy, initial=initial)
        except (RuntimeError, ValueError, TypeError, OverflowError, ZeroDivisionError):
            # An evaluated mesh or its transform may be temporarily unavailable.
            pass

    def invoke(self, context, event):
        event_type, modifiers = key_spec(_settings[1])
        x, y = event.mouse_region_x, event.mouse_region_y
        if (not self.poll(context) or event.type != event_type or event.value != "PRESS"
                or event.oskey or event.hyper or any(getattr(event, k) != v for k, v in modifiers.items())
                or not (0 <= x < context.region.width and 0 <= y < context.region.height)
                or _conflict(context.window_manager.keyconfigs, _settings[1], context)):
            return {"PASS_THROUGH"}
        self._view = _view_key(context)
        if event.is_repeat or self._view[0] in _holds:
            return {"FINISHED"}
        self._key_type = event_type
        self._modifiers = modifiers
        self._object = context.weight_paint_object.as_pointer()
        self._pending = None
        self._token = object()
        self._sample(context, (x, y), initial=True)
        manager = context.window_manager
        timer = manager.event_timer_add(_SAMPLE_INTERVAL, window=context.window)
        _holds[self._view[0]] = self._token, timer
        if not manager.modal_handler_add(self):
            self.cancel(context)
            return {"FINISHED"}
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        active = _holds.get(self._view[0])
        if (active is None or active[0] is not self._token or event.type in {"WINDOW_DEACTIVATE", "ESC"}
                or not self.poll(context) or _view_key(context) != self._view
                or context.weight_paint_object.as_pointer() != self._object):
            self.cancel(context)
            return {"FINISHED", "PASS_THROUGH"}
        if event.type == self._key_type:
            if event.value == "RELEASE":
                self.cancel(context)
                return {"FINISHED"}
            return {"RUNNING_MODAL"}
        if (event.type.startswith(("LEFT_", "RIGHT_")) and event.value == "RELEASE"
                and self._modifiers.get(event.type.partition("_")[2].lower())):
            self.cancel(context)
            return {"FINISHED", "PASS_THROUGH"}
        if event.type in _MOUSE_MOTION:
            region = context.region
            x, y = event.mouse_x - region.x, event.mouse_y - region.y
            self._pending = (x, y) if 0 <= x < region.width and 0 <= y < region.height else None
        if (event.type in _MOUSE_MOTION or event.type == "TIMER") and self._pending is not None:
            if self._pending != self._last_position and monotonic() - self._last_sample >= _SAMPLE_INTERVAL:
                if _conflict(context.window_manager.keyconfigs, _settings[1], context):
                    self.cancel(context)
                    return {"FINISHED", "PASS_THROUGH"}
                self._sample(context, self._pending)
        return {"RUNNING_MODAL", "PASS_THROUGH"}

    def cancel(self, context):
        window, _, _ = self._view
        active = _holds.get(window)
        if active is not None and active[0] is self._token:
            del _holds[window]
            context.window_manager.event_timer_remove(active[1])


def ensure_runtime():
    global _registered, _settings, _binding
    if bpy.app.background or _registered:
        return
    settings = _read_settings()
    bpy.utils.register_class(MESH_OT_qz_pick_skin_influence)
    try:
        configs = _configs()
        _binding = _add_binding(configs, settings[1]) if settings[0] else None
        configs.update()
    except Exception:
        _remove_binding(_binding)
        _binding = None
        bpy.utils.unregister_class(MESH_OT_qz_pick_skin_influence)
        raise
    _settings, _registered = settings, True


def _startup():
    ensure_runtime()
    return None


def register():
    # Blender imports startup scripts under a restricted context. Wait for the
    # effective preset and add-on maps before touching them.
    if not bpy.app.background and not bpy.app.timers.is_registered(_startup):
        bpy.app.timers.register(_startup, first_interval=.1, persistent=True)


def unregister():
    global _registered, _settings, _binding
    if bpy.app.timers.is_registered(_startup):
        bpy.app.timers.unregister(_startup)
    if _registered:
        _stop_holds(bpy.context.window_manager)
        _clear_labels()
        _remove_binding(_binding)
        _binding, _settings, _registered = None, DEFAULT, False
        bpy.utils.unregister_class(MESH_OT_qz_pick_skin_influence)
        _configs().update()

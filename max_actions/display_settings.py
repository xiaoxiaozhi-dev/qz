# -*- coding: utf-8 -*-
"""Read and update Max viewport display settings (Python 2.7 and 3)."""
from __future__ import unicode_literals

from max_bridge.server import register_action

_OBJECT = {'vertex_colors': 'showVertexColors', 'vertex_shaded': 'vertexColorsShaded'}
_OBJECT_COLOR = {'wire_object': 'wireframe', 'shade_object': 'shaded'}


def _set_viewport_preset(rt, enabled):
    label = 'DX 模式' if enabled else '标准'
    try:
        manager = rt.NitrousGraphicsManager
        index = int(rt.viewport.activeViewport)
        if not manager.IsEnabled() or index < 1:
            return '当前没有可用的 Nitrous 活动视口，无法切换到' + label
        settings = manager.GetViewportSetting(index)
        preset = rt.Name('DXMode' if enabled else 'Standard')
        settings.ViewportPreset = preset
        if settings.ViewportPreset != preset:
            return '活动视口未能切换到' + label
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return '当前 Max 或活动视口不支持切换到' + label


def _targets(rt, nodes):
    # Keep both checkboxes on the same selection of supported objects.
    return [node for node in nodes if all(rt.isProperty(node, rt.Name(prop))
                                         for prop in _OBJECT.values())]


@register_action('display_settings_max')
def display_settings(option, enabled):
    from pymxs import runtime as rt

    if not isinstance(enabled, bool):
        raise ValueError('显示设置需要布尔值')
    if option in _OBJECT:
        targets = _targets(rt, rt.selection)
        if not targets:
            return dict(error='请选择支持顶点颜色的对象')
        for node in targets:
            setattr(node, _OBJECT[option], enabled)
    elif option in _OBJECT_COLOR:
        setattr(rt.displayColor, _OBJECT_COLOR[option], rt.Name('object' if enabled else 'material'))
    elif option == 'dx_mode':
        error = _set_viewport_preset(rt, enabled)
        if error:
            return dict(error=error)
    elif option == 'hide_bones':
        rt.hideByCategory.bones = enabled
    elif option == 'selection_black':
        rt.SetUIColor(0, rt.Point3(0, 0, 0) if enabled else rt.GetDefaultUIColor(0))
        rt.colorMan.repaintUI(rt.Name('repaintAll'))
    else:
        raise ValueError('未知显示设置')
    rt.redrawViews()
    return dict(enabled=enabled)

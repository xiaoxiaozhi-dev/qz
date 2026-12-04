"""Exercise all display options in an isolated Max session."""
from __future__ import unicode_literals


def run(rt):
    from max_bridge.server import dispatch, reload_actions

    assert rt.maxOps.isInNonInteractiveMode()
    assert 'display_settings_max' in reload_actions()

    def call(**params):
        result = dispatch('display_settings_max', **params)
        assert result['ok'], result
        return result['data']

    first, second, other = [rt.convertToPoly(rt.Box()) for _ in range(3)]
    rt.polyop.setMapSupport(first, 0, True)
    rt.polyop.setMapVert(first, 0, 1, rt.Point3(.2, .3, .4))
    color = tuple(rt.polyop.getMapVert(first, 0, 1))
    first.showVertexColors = False
    second.showVertexColors = True
    first.vertexColorsShaded = True
    second.vertexColorsShaded = False
    outside = (other.showVertexColors, other.vertexColorsShaded)
    rt.select(rt.Array(first, second))
    for option, check in (
            ('selection_black', lambda: not any(rt.GetUIColor(0))),
            ('wire_object', lambda: rt.displayColor.wireframe == rt.Name('object')),
            ('shade_object', lambda: rt.displayColor.shaded == rt.Name('object')),
            ('hide_bones', lambda: bool(rt.hideByCategory.bones))):
        for enabled in (True, False):
            assert call(option=option, enabled=enabled)['enabled'] == enabled
            assert check() == enabled
    assert tuple(rt.GetUIColor(0)) == tuple(rt.GetDefaultUIColor(0))
    assert rt.displayColor.wireframe == rt.displayColor.shaded == rt.Name('material')
    call(option='vertex_colors', enabled=False)
    assert not first.showVertexColors and not second.showVertexColors
    assert first.vertexColorsShaded and not second.vertexColorsShaded
    call(option='vertex_shaded', enabled=True)
    assert first.vertexColorsShaded and second.vertexColorsShaded
    assert not first.showVertexColors and not second.showVertexColors
    call(option='vertex_colors', enabled=True)
    call(option='vertex_shaded', enabled=False)
    assert first.showVertexColors and second.showVertexColors
    assert not first.vertexColorsShaded and not second.vertexColorsShaded
    assert (other.showVertexColors, other.vertexColorsShaded) == outside
    assert tuple(rt.polyop.getMapVert(first, 0, 1)) == color
    rt.select(other)
    call(option='vertex_colors', enabled=not outside[0])
    assert other.showVertexColors != outside[0]
    rt.clearSelection()
    assert call(option='vertex_shaded', enabled=False)['error']
    rt.viewport.setLayout(rt.Name('layout_4'))
    rt.viewport.activeViewport = 4
    manager = rt.NitrousGraphicsManager
    settings = [manager.GetViewportSetting(i) for i in range(1, 5)]
    others = [setting.ViewportPreset for setting in settings[:3]]
    driver = manager.API()
    for enabled, name in ((True, 'DXMode'), (False, 'Standard')):
        data = call(option='dx_mode', enabled=enabled)
        assert not data.get('error'), data
        assert settings[3].ViewportPreset == rt.Name(name)
        assert [setting.ViewportPreset for setting in settings[:3]] == others
        assert rt.viewport.activeViewport == 4 and manager.API() == driver
    return {'seven_options': True, 'independent': True, 'color_data_preserved': True,
            'dx_active_viewport_only': True}

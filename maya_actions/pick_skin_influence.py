"""Bridge management for the Maya-local paint influence shortcut."""

from pathlib import Path
import re

from maya_actions import _qz_pick_skin_influence as local
from maya_bridge import register_action


_START = b"# >>> qz-pick-skin-influence v1 >>>"
_END = b"# <<< qz-pick-skin-influence v1 <<<"
_BLOCK = re.compile(rb"(?:\r?\n|^)" + re.escape(_START) + rb"\r?\n.*?^" + re.escape(_END)
                    + rb"(?:\r?\n|$)", re.MULTILINE | re.DOTALL)


def _startup_source(before, enabled):
    content = before or b""
    matches = list(_BLOCK.finditer(content))
    if (len(matches) > 1 or content.count(_START) != len(matches)
            or content.count(_END) != len(matches)):
        raise ValueError("Maya userSetup.py 的 Qz 拾取启动块不完整")
    replacement = b""
    if enabled:
        filename = ascii(str(Path(local.__file__).resolve())).encode("ascii")
        nl = b"\r\n" if b"\r\n" in content else b"\n"
        prefix = nl if (matches[0].start() if matches else len(content)) else b""
        replacement = prefix + nl.join((
            _START,
            b"import maya.utils as _qz_picker_utils",
            b"_qz_picker_utils.executeDeferred(lambda: __import__('runpy').run_path("
            + filename + b")['refresh']())",
            _END,
            b"",
        ))
    if not matches:
        return content + replacement
    start, end = matches[0].span()
    return content[:start] + replacement + content[end:]


def _status(cmds):
    configured, key = local.read_settings(cmds)
    keyset = cmds.hotkeySet(q=True, current=True) or ""
    conflict = local.paint_hotkey_conflict(cmds, key) if configured else ""
    active = configured and not conflict and local.active_key(cmds) == key
    return dict(enabled=active, configured=configured, key=key, keyset=keyset,
                conflict=f"此键已被绘制蒙皮权重工具使用：{conflict}" if conflict else "")


@register_action("pick_skin_influence_status")
def pick_skin_influence_status():
    from maya import cmds

    return _status(cmds)


@register_action("pick_skin_influence_configure")
def pick_skin_influence_configure(enabled, key, expected_keyset):
    from maya import cmds

    if type(enabled) is not bool:
        raise ValueError("启用状态无效")
    if (cmds.hotkeySet(q=True, current=True) or "") != expected_keyset:
        raise ValueError("Maya 当前快捷键集已切换，请刷新后重试")
    previous = local.read_settings(cmds)
    key = local.parse_key(key) if enabled else previous[1]
    if enabled:
        if cmds.about(batch=True):
            raise ValueError("拾取蒙皮影响需要 Maya 图形界面")
        conflict = local.paint_hotkey_conflict(cmds, key)
        if conflict:
            raise ValueError(f"此键已被绘制蒙皮权重工具使用：{conflict}")
    startup = Path(cmds.internalVar(userScriptDir=True)) / "userSetup.py"
    old_startup = startup.read_bytes() if startup.is_file() else None
    new_startup = _startup_source(old_startup, enabled)
    path = local.settings_path(cmds)
    existed = path.is_file()
    startup_changed = new_startup != (old_startup or b"")
    local.write_settings(cmds, enabled, key)
    try:
        if startup_changed:
            local.write_preference(startup, new_startup)
        if local.refresh() != (key if enabled else ""):
            raise RuntimeError("Maya 本地快捷键状态读回不一致")
        result = _status(cmds)
        if result["enabled"] != enabled:
            raise RuntimeError("Maya 本地快捷键状态读回不一致")
        return result
    except Exception:
        if existed:
            local.write_settings(cmds, *previous)
        else:
            path.unlink()
        if startup_changed and startup.is_file():
            if old_startup is None:
                startup.unlink()
            else:
                local.write_preference(startup, old_startup)
        local.refresh()
        raise

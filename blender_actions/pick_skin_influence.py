"""Manage the independent skin-picker startup script in this Blender profile."""

import importlib
import importlib.util
import os
from pathlib import Path
import stat
import sys
from tempfile import NamedTemporaryFile


_MODULE = "qz_pick_skin_influence"
_MARKER = "# Qz Tools managed Blender skin influence picker"
_SOURCE = Path(__file__).with_name("_pick_skin_influence_addon.py")


def _local_path():
    import bpy

    directory = bpy.utils.user_resource("SCRIPTS", path="startup")
    if not directory or not Path(directory).is_absolute():
        raise RuntimeError("无法获取 Blender 用户启动目录")
    return Path(directory) / f"{_MODULE}.py"


def _managed_source(path):
    """Reject occupied names and links without modifying the destination."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Blender 拾取蒙皮影响启动路径不是普通文件")
    content = path.read_bytes()
    if not content.splitlines() or content.splitlines()[0] != _MARKER.encode("ascii"):
        raise ValueError("Blender 启动目录存在同名脚本，无法替换或删除")
    return content


def _install(path):
    source = _managed_source(_SOURCE)
    if source is None:
        raise RuntimeError("找不到 Qz 拾取蒙皮影响启动模块")
    if _managed_source(path) == source:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(source)
        _managed_source(path)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def _loaded(path):
    module = sys.modules.get(_MODULE)
    if module is not None and Path(getattr(module, "__file__", "")).resolve() != path.resolve():
        raise ValueError("Blender 已载入另一个同名启动脚本")
    return module


def _load(path):
    importlib.invalidate_caches()
    spec = importlib.util.spec_from_file_location(_MODULE, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(_MODULE, None)
        raise
    return module


def _settings_api(path):
    from blender_actions import _pick_skin_influence_addon

    return _loaded(path) or _pick_skin_influence_addon


def pick_skin_influence_status():
    path = _local_path()
    return _settings_api(path).status()


def pick_skin_influence_configure(enabled, key, expected_keyset):
    import bpy

    if bpy.app.background:
        raise RuntimeError("需要 Blender 图形界面才能配置拾取快捷键")
    path = _local_path()
    api = _settings_api(path)
    api.validate(enabled, key, expected_keyset)
    previous = _managed_source(path)
    loaded = _loaded(path)
    if not enabled and previous is None:
        if not api.status()["configured"]:
            return api.status()
        result = api.configure(enabled, key, expected_keyset)
        api.unregister()
        return result
    if enabled and loaded is not None and previous not in (None, _managed_source(_SOURCE)):
        raise RuntimeError("Blender 已加载旧版拾取模块，请重启 Blender 后再更新")
    installed = enabled and _install(path)
    try:
        if loaded is None:
            loaded = _load(path)
        result = loaded.configure(enabled, key, expected_keyset)
    except Exception:
        if installed and previous is None:
            if loaded is not None:
                loaded.unregister()
                sys.modules.pop(_MODULE, None)
            _managed_source(path)
            path.unlink(missing_ok=True)
        raise
    if not enabled:
        loaded.unregister()
        _managed_source(path)
        path.unlink(missing_ok=True)
        # Blender still tracks startup modules for shutdown, even after their
        # file and all live registrations have been removed.
    return result


ACTIONS = {
    "pick_skin_influence_status": pick_skin_influence_status,
    "pick_skin_influence_configure": pick_skin_influence_configure,
}

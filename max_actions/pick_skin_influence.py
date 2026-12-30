# -*- coding: utf-8 -*-
"""Manage the local Max skin-picker shortcut without requiring a bridge to use it."""
from __future__ import unicode_literals

import json
import os
import re
import sys
import xml.etree.ElementTree as ET

from max_actions._pick_skin_influence_hotkey import Router, key_spec
from max_actions.user_scripts import _text, string_types
from max_actions.user_toolbar import _bytes, _qt, _write
from max_bridge.server import _exception_text, register_action


_OWNER = 'Qz.PickSkinInfluence'
_STARTUP_MARKER = b'-- Qz.PickSkinInfluence startup v1\n'
_RUNTIME = '_qz_pick_skin_influence_router'
_TABLE_ID = re.compile(r'^(-?[0-9]+)-')


def _keyset(rt):
    value = rt.actionMan.getKeyboardFile()
    return os.path.normpath(_text(value)) if value else ''


def _keyset_label(path):
    if path.lower().endswith('.hsx'):
        try:
            description = ET.parse(path).getroot().get('Description')
            if description:
                return description
        except (IOError, OSError, ET.ParseError):
            pass
    return os.path.splitext(os.path.basename(path))[0]


def _skin_conflict(rt, keyset, key):
    # Main UI is the fallback outside our Skin viewport scope. Other modifier
    # and editor contexts also cannot conflict while this router is eligible.
    skin_tables = set()
    for index in range(1, int(rt.actionMan.numActionTables) + 1):
        table = rt.actionMan.getActionTable(index)
        if _text(table.contextName).strip().lower() in ('skin', '蒙皮'):
            skin_tables.add(int(table.id) & 0xffffffff)
    if not skin_tables or not keyset or not os.path.isfile(keyset):
        return ''
    root = ET.parse(keyset).getroot()
    if root.tag == 'MaxHotkeyTransformations':
        matches = []
        for item in root.findall('Assign_Hotkey'):
            table_id = _TABLE_ID.match(item.get('Id', ''))
            if table_id:
                matches.append((item.get('Shortcut', ''), table_id.group(1)))
    else:
        matches = []
        for item in root.findall('shortcut'):
            virtual, flags = int(item.get('accleleratorKey', '0')), int(item.get('fVirt', '0'))
            if not (flags & 1):
                continue
            names = [name for name, mask in (('Ctrl', 8), ('Alt', 16), ('Shift', 4)) if flags & mask]
            if 0x70 <= virtual <= 0x7b:
                names.append('F%d' % (virtual - 0x6f))
            elif 0x30 <= virtual <= 0x39 or 0x41 <= virtual <= 0x5a:
                names.append(chr(virtual))
            else:
                continue
            matches.append(('+'.join(names), item.get('actionTableID', '')))
    for candidate, table_id in matches:
        if not table_id.lstrip('-').isdigit() or (int(table_id) & 0xffffffff) not in skin_tables:
            continue
        try:
            candidate = key_spec(candidate)[0]
        except ValueError:
            continue
        if candidate == key:
            return '快捷键 %s 已在 Max Skin 编辑作用域中绑定' % key
    return ''


def _paths(rt):
    settings = _text(rt.getDir(rt.name('userSettings')))
    if not settings:
        raise RuntimeError('Max 用户设置目录不可用')
    return (os.path.join(settings, 'Qz', 'pick_skin_influence.json'),
            os.path.join(_text(rt.getDir(rt.name('userStartupScripts'))), 'qz_pick_skin_influence.ms'))


def _config(path):
    raw = _bytes(path)
    if raw is None:
        return dict(owner=_OWNER, version=1, enabled=False, key='S')
    data = json.loads(raw.decode('utf-8'))
    if (not isinstance(data, dict) or data.get('owner') != _OWNER or data.get('version') != 1
            or type(data.get('enabled')) is not bool or not isinstance(data.get('key'), string_types)):
        raise ValueError('Max 此路径的快捷键配置不属于拾取蒙皮影响')
    data['key'] = key_spec(data['key'])[0]
    return data


def _startup():
    root = _text(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    command = ('import sys; sys.path.insert(0, u%s); '
               'from max_actions.pick_skin_influence import restore; restore()' %
               json.dumps(root.replace('\\', '/'), ensure_ascii=True))
    command = command.replace('\\', '\\\\').replace('"', '\\"')
    return _STARTUP_MARKER + ('try (python.Execute "' + command + '") '
                            'catch (format "[Qz.PickSkinInfluence] startup failed: %\\n" '
                            '(getCurrentException()))\n').encode('ascii')


def _runtime(rt, enabled, key):
    previous = getattr(sys, _RUNTIME, None)
    if previous is not None and enabled and previous.key == key and previous.handle:
        return
    if not enabled:
        if previous is not None:
            previous.close()
            delattr(sys, _RUNTIME)
        return
    from max_actions import _pick_skin_influence_geometry as geometry
    qt_core, qt_widgets = _qt()
    router = Router(rt, qt_core, qt_widgets, geometry, key,
                    lambda exc: rt.format('[Qz.PickSkinInfluence] %\n', _exception_text(exc)),
                    lambda active_key: _live_conflict(rt, active_key))
    router.install()
    try:
        if previous is not None:
            previous.close()
    except Exception:
        router.close()
        raise
    setattr(sys, _RUNTIME, router)


def _live_conflict(rt, key):
    keyset = _keyset(rt)
    router = getattr(sys, _RUNTIME, None)
    fingerprint = (keyset, key, os.path.getmtime(keyset) if os.path.isfile(keyset) else None)
    cached = getattr(router, 'conflict_cache', None)
    if cached and cached[0] == fingerprint:
        return cached[1]
    conflict = _skin_conflict(rt, keyset, key)
    if router is not None:
        router.conflict_cache = (fingerprint, conflict)
    return conflict


def restore():
    # User startup code only. The action decorators merely register handlers.
    from pymxs import runtime as rt
    config = _config(_paths(rt)[0])
    if config['enabled']:
        _runtime(rt, True, config['key'])


@register_action('pick_skin_influence_status')
def status():
    from pymxs import runtime as rt
    config = _config(_paths(rt)[0])
    router = getattr(sys, _RUNTIME, None)
    keyset = _keyset(rt)
    conflict = _live_conflict(rt, config['key']) if config['enabled'] else ''
    enabled = bool(config['enabled'] and router and router.handle and router.key == config['key'] and not conflict)
    result = dict(enabled=enabled, configured=config['enabled'], key=config['key'], keyset=keyset,
                  keyset_label=_keyset_label(keyset))
    if config['enabled'] and not enabled:
        result['conflict'] = conflict or 'Max 本地快捷键未加载，请重新应用或检查 Max 启动脚本'
    return result


@register_action('pick_skin_influence_configure')
def configure(enabled, key, expected_keyset):
    from pymxs import runtime as rt
    try:
        return _configure(rt, enabled, key, expected_keyset)
    except (ValueError, RuntimeError) as exc:
        if sys.version_info[0] < 3:
            exc.args = (_exception_text(exc).encode('utf-8'),)
        raise


def _configure(rt, enabled, key, expected_keyset):
    if type(enabled) is not bool or not isinstance(key, string_types) or not isinstance(expected_keyset, string_types):
        raise ValueError('无效的拾取蒙皮影响配置')
    keyset = _keyset(rt)
    if expected_keyset != keyset:
        raise ValueError('Max 当前快捷键集已变更，请刷新后重试')
    config_path, startup = _paths(rt)
    if os.path.islink(startup) or os.path.islink(config_path):
        raise ValueError('拾取蒙皮影响的配置或启动文件是外部链接')
    original = _config(config_path)
    old_script = _bytes(startup)
    if old_script is not None and not old_script.startswith(_STARTUP_MARKER):
        raise ValueError('Max 存在不属于 Qz 的同名启动脚本')
    key = key_spec(key)[0] if enabled else original['key']
    if enabled:
        conflict = _skin_conflict(rt, keyset, key)
        if conflict:
            raise ValueError(conflict)
    old = getattr(sys, _RUNTIME, None)
    _runtime(rt, enabled, key)
    try:
        if enabled:
            _write(startup, _startup())
        elif old_script is not None:
            os.remove(startup)
        data = dict(owner=_OWNER, version=1, enabled=enabled, key=key)
        _write(config_path, json.dumps(data, ensure_ascii=True).encode('ascii'))
    except Exception:
        try:
            if old_script is None:
                if os.path.exists(startup):
                    os.remove(startup)
            else:
                _write(startup, old_script)
        finally:
            _runtime(rt, old is not None, old.key if old is not None else original['key'])
        raise
    return status()

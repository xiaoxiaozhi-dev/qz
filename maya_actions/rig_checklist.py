"""Bridge for Maya rig checks. Keep scene objects and component ranges in Maya."""
import uuid
from dataclasses import dataclass

from maya_bridge import register_action
from ._rig_checklist_settings import Settings


@dataclass
class _Report:
    ticket: str
    issues: list
    settings: Settings
    preview: tuple = None


# Only the latest report for each rule is addressable. Reloading clears them.
_reports = {}


def _identities(key, issues):
    """Do not apply an old confirmation to a replacement with the same name."""
    from maya import cmds
    from maya.api import OpenMaya as om

    names = set()
    for issue in issues:
        if key == "namespace":
            names.update(cmds.namespaceInfo(issue.node, listOnlyDependencyNodes=True,
                                            dagPath=True, recurse=True) or [])
        else:
            names.add(issue.node)
            if key == "unused_influence":
                names.update(issue.attrs)
    nodes = om.MSelectionList()
    for name in sorted(names):
        nodes.add(name)
    return tuple(om.MObjectHandle(nodes.getDependNode(i)) for i in range(nodes.length()))


def _publish(rule, result, settings, preview=False):
    can_fix = bool(rule.fix and result.issues and not result.errors)
    report = _Report(uuid.uuid4().hex, result.issues, settings)
    if preview and can_fix:
        report.preview = _identities(rule.key, result.issues)
    _reports[rule.key] = report
    return dict(status=result.status, seconds=result.seconds, errors=result.errors,
                skipped=result.skipped, issues=[str(i) for i in result.issues],
                locatable=any(i.selection() for i in result.issues),
                warning=rule.warning if can_fix else "", ticket=report.ticket)


def _validate_selection(key, ticket, indices, fixing, settings):
    report = _reports.get(key)
    if not report or report.ticket != ticket or (fixing and report.preview is None):
        raise ValueError("结果已过期，请重新检测并确认对象。")
    if report.settings != settings:
        raise ValueError("检查设置已变化，请重新检测并确认对象。")
    if not isinstance(indices, list) or not indices or any(
            type(i) is not int or i < 0 or i >= len(report.issues) for i in indices):
        raise ValueError("请选择有效的检查明细。")
    # Preserve child-before-parent order for animation layers and namespaces.
    return report, sorted(set(indices))


@register_action("rig_checklist")
def rig_checklist(operation="check", keys=None, ticket=None, indices=None, settings=None):
    from maya import cmds
    from . import _rig_checklist as core

    if not isinstance(keys, list) or not keys or any(
            not isinstance(k, str) or k not in core.BY_KEY for k in keys):
        raise ValueError("请选择有效的检查项目。")
    options = Settings() if settings is None else Settings.parse(settings)
    if operation == "check":
        results = core.run_checks(keys, options)
        return {"results": {k: _publish(core.BY_KEY[k], r, options) for k, r in results.items()}}

    if len(keys) != 1 or operation not in ("locate", "preview", "fix"):
        raise ValueError("请对一个检查项目执行定位或修复。")
    key = keys[0]
    rule = core.BY_KEY[key]
    if operation == "preview":
        if not rule.fix:
            raise ValueError("该检查项不支持自动修复。")
        fresh = core.run_checks(keys, options)[key]
        return {"results": {key: _publish(rule, fresh, options, preview=True)}}

    fixing = operation == "fix"
    report, indices = _validate_selection(key, ticket, indices, fixing, options)
    if fixing:
        del _reports[key]  # A confirmation can be consumed only once.
    fresh = core.run_checks(keys, options)[key]
    if fresh.issues != report.issues or (fixing and (
            fresh.errors or any(not obj.isValid() for obj in report.preview)
            or _identities(key, fresh.issues) != report.preview)):
        raise ValueError("场景中的检查对象已变化，请重新检测。")
    chosen = [fresh.issues[i] for i in indices]
    if fixing:
        errors = core.apply_fixes(rule, chosen)
        return {"requested": len(chosen), "errors": errors}

    targets = list(dict.fromkeys(node for issue in chosen for node in issue.selection()))
    if not targets:
        raise ValueError("所选明细没有可定位的对象。")
    cmds.select(targets, replace=True, noExpand=True)
    return {"count": len(chosen)}

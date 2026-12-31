"""Controller manager action for the Qz Maya bridge."""
from maya_bridge import register_action
from . import _controller_data as data
from ._controller_core import Editor, identical, mapped, transaction


def _color(c, node, shape):
    return dict(enabled=c.getAttr(shape+".overrideEnabled"), rgb_mode=c.getAttr(shape+".overrideRGBColors"),
                index=c.getAttr(shape+".overrideColor"), rgb=list(c.getAttr(shape+".overrideColorRGB")[0]),
                out_enabled=c.getAttr(node+".useOutlinerColor"), out=list(c.getAttr(node+".outlinerColor")[0]))


def _appearance(editor, nodes, op, options):
    c = editor.c
    edits = {}

    def put(node, attr, *values):
        plug = node+"."+attr
        if not c.getAttr(plug, settable=True) or c.listConnections(plug, source=True, destination=False):
            raise ValueError(f"{plug} 已锁定或有驱动，未修改")
        old = c.getAttr(plug)
        old = old[0] if isinstance(old, list) else [old]
        if any(abs(a-b) > 1e-6 for a, b in zip(old, values)):
            edits[plug] = values

    if op == "width":
        width = data.number(options.get("value"))
        if width != -1 and not 1 <= width <= 10:
            raise ValueError("线宽必须为 1 至 10 或默认值")
    else:
        viewport, outliner = options.get("viewport", True), options.get("outliner", False)
        if not (viewport or outliner):
            raise ValueError("请选择视口或大纲")
        color = options.get("color", {})
        if not isinstance(color, dict):
            raise ValueError("无效颜色")
        index = color.get("index", 0)
        if type(index) is not int or not 0 <= index < 32:
            raise ValueError("无效颜色索引")
        rgb = data.vector(color.get("rgb", [0, 0, 0]))
        out = color.get("out")
        if out is None:
            out = rgb
            if outliner and not color.get("rgb_mode") and op != "reset_color":
                out = c.colorIndex(index, q=True) or data.PALETTE[index]
        out = data.vector(out)
        if any(v < 0 or v > 1 for v in out + rgb):
            raise ValueError("RGB 颜色必须在 0 到 1 之间")
        reset = op == "reset_color"
    for node in nodes:
        editor.unlocked(node)
        for s in editor.shapes(node):
            editor.unlocked(s)
            if op == "width":
                put(s, "lineWidth", width)
            elif viewport:
                put(s, "overrideEnabled", not reset and bool(color.get("enabled", True)))
                put(s, "overrideRGBColors", not reset and bool(color.get("rgb_mode", False)))
                put(s, "overrideColor", index)
                put(s, "overrideColorRGB", *rgb)
        if op != "width" and outliner:
            put(node, "useOutlinerColor", not reset and bool(color.get("out_enabled", True)))
            put(node, "outlinerColor", *out)
    if edits:
        with transaction(editor):
            for plug, values in edits.items():
                c.setAttr(plug, *values)
                editor.written = True
    return len(nodes) if edits else 0


def _execute(op, options):
    ed = Editor()
    if op == "create":
        made = ed.create(options.get("shapes"), options.get("radius", 1.0),
                         create_options=options.get("create_options"), soft=options.get("soft", False),
                         driver=options.get("driver", "none"), zero=options.get("zero"))
        return {"count": len(made), "names": made}
    nodes = ed.targets()
    if op in ("capture", "copy_color"):
        if len(nodes) != 1:
            raise ValueError("请只选一个源控制器")
        node = nodes[0]
        if op == "copy_color":
            return {"count": 1, "color": _color(ed.c, node, ed.shapes(node)[0])}
        return {"count": 1, "name": node.rsplit("|", 1)[-1], "shapes": ed.read(node)}
    if op in ("color", "reset_color", "width"):
        return {"count": _appearance(ed, nodes, op, options)}
    if op == "merge":
        return {"count": ed.merge(nodes)}
    axis, space = options.get("axis", "X"), options.get("space", "world")
    if axis not in ("X", "Y", "Z") and not (op == "scale" and axis == "XYZ"):
        raise ValueError("轴向无效")
    replace = op in ("replace", "paste")
    if replace:
        incoming = data.geometry(options.get("shapes"))
    elif op == "mirror":
        if len(nodes) > 2 or space not in ("self", "world"):
            raise ValueError("镜像请选择一个控制器，或按源、目标顺序选两个")
        source, target = nodes[0], nodes[-1]
        incoming = ed.mirror(source, target, ed.read(source), axis, space)
        replace = len(nodes) == 2
        nodes = [target]
    elif op in ("scale", "rotate", "offset"):
        value = data.number(options.get("value"))
    else:
        raise ValueError("未知控制器操作")

    plans = []
    for node in nodes:
        original = ed.read(node)
        if op == "replace":
            result = data.sized(incoming, data.radius(original))
        elif op in ("mirror", "paste"):
            result = incoming
        else:
            result = mapped(original, axis, op, value)
        result = data.geometry(result)
        if identical(result, original):
            continue
        if replace:
            ed.prepare_replace(node, result)
        else:
            ed.editable(node)
        plans.append((node, result))
    if plans:
        with transaction(ed):
            for node, specs in plans:
                if replace:
                    ed.replace(node, specs)
                else:
                    ed.set_cvs(node, specs)
    return {"count": len(plans)}


@register_action("controller_manager")
def controller_manager(operation, **options):
    try:
        return _execute(operation, options)
    except ValueError as exc:
        return {"count": 0, "warning": str(exc)}

"""Maya controller editing. All scene writes use undoable commands on the main thread."""
import math
import re
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

from . import _controller_data as data


@contextmanager
def transaction(editor):
    cmds = editor.c
    editor.written = False
    if not cmds.undoInfo(q=True, state=True):
        raise ValueError("请先开启 Maya 撤销")
    # Never consume an earlier user command if the first edit itself failed.
    tag = "QzController_" + uuid.uuid4().hex
    cmds.undoInfo(openChunk=True, chunkName=tag)
    try:
        try:
            yield
        finally:
            cmds.undoInfo(closeChunk=True)
    except Exception as error:
        # Batch Maya returns an empty undoName even for named chunks.
        name = cmds.undoInfo(q=True, undoName=True)
        if name == tag or (not name and editor.written):
            try:
                cmds.undo()
            except Exception as rollback:
                raise RuntimeError(f"操作失败且未能完成撤销，请检查场景。{rollback}") from error
        raise


def mapped(shapes, axis, operation, value):
    if operation == "scale":
        factor = 1 + abs(value)/100
        if value < 0:
            factor = 1/factor
        return data.transform(shapes, lambda p: [v*factor if a in axis else v for a, v in zip("XYZ", p)])
    index = "XYZ".index(axis)
    if operation == "rotate":
        return data.transform(shapes, lambda p: data.rotate(p, index, value))
    return data.transform(shapes, lambda p: [v+value if i == index else v for i, v in enumerate(p)])


def close(a, b):
    return math.isclose(a, b, rel_tol=1e-8, abs_tol=1e-8)


def identical(first, second):
    if len(first) != len(second):
        return False
    for a, b in zip(first, second):
        if any(a[k] != b[k] for k in ("degree", "form")):
            return False
        for key in ("knots", "weights"):
            x, y = a.get(key, []), b.get(key, [])
            if len(x) != len(y) or any(not close(i, j) for i, j in zip(x, y)):
                return False
        if len(a["points"]) != len(b["points"]):
            return False
        if any(not close(x, y) for p, q in zip(a["points"], b["points"]) for x, y in zip(p, q)):
            return False
    return True


@dataclass
class _Creation:
    target: str
    world: object
    placement: object
    joint: bool = False
    driver: str = ""

    @property
    def parent(self):
        return self.target.rpartition("|")[0]


class Editor:
    def __init__(self):
        from maya import cmds, mel
        from maya.api import OpenMaya as om
        self.c, self.om, self.mel = cmds, om, mel
        self.unit = om.MDistance(1, om.MDistance.uiUnit()).asCentimeters()
        self.selection = cmds.ls(selection=True, long=True, flatten=True) or []

    def path(self, node):
        items = self.om.MSelectionList()
        items.add(node)
        return items.getDagPath(0)

    def shapes(self, node):
        return self.c.listRelatives(node, shapes=True, noIntermediate=True, type="nurbsCurve",
                                    fullPath=True) or []

    def targets(self):
        result = []
        for item in self.selection:
            node = item.partition(".")[0]
            if self.c.nodeType(node) == "nurbsCurve":
                node = node.rsplit("|", 1)[0]
            if self.c.nodeType(node) not in ("transform", "joint") or not self.shapes(node):
                raise ValueError(f"{item} 不是曲线控制器")
            if node not in result:
                result.append(node)
        if not result:
            raise ValueError("请在 Maya 选择曲线控制器")
        return result

    def read(self, node):
        return self._read_shapes(self.shapes(node))

    def _read_shapes(self, paths):
        shapes = []
        for s in paths:
            fn = self.om.MFnNurbsCurve(self.path(s))
            cvs = fn.cvPositions()
            shape = dict(degree=fn.degree, form=data.FORMS[fn.form-1],
                         points=[[p.x, p.y, p.z] for p in cvs], knots=list(fn.knots()))
            if any(p.w != 1 for p in cvs):
                shape["weights"] = [p.w for p in cvs]
            shapes.append(shape)
        return data.geometry(shapes)

    def verify(self, node, shapes):
        if not identical(self.read(node), shapes):
            raise RuntimeError(f"{node} 的曲线读回与预期不一致，已停止操作")

    def write_curve(self, shape, spec):
        # Python setAttr unpacks the nested NURBS arrays differently between Maya builds.
        # Serialize only validated numeric data and a Maya-resolved DAG name, never imported text.
        if not re.fullmatch(r"[\w:|]+", shape):
            raise ValueError("无法安全定位曲线节点")
        points, d, knots = spec["points"], spec["degree"], spec["knots"]
        weights = spec.get("weights")
        header = [d, len(points)-d, data.FORMS.index(spec["form"]),
                  "yes" if weights else "no", 3, len(knots), *knots, len(points)]
        for i, p in enumerate(points):
            header.extend(v / self.unit for v in p)
            if weights:
                header.append(weights[i])
        self.mel.eval('setAttr "' + shape + '.cc" -type "nurbsCurve" ' + " ".join(map(str, header)) + ";")
        self.written = True

    def new_shape(self, node, spec):
        name = node.rsplit("|", 1)[-1] + "Shape"
        created = self.c.createNode("nurbsCurve", parent=node, name=":"+name, skipSelect=True)
        self.written = True
        shape = node + "|" + created.rsplit("|", 1)[-1]
        self.write_curve(shape, spec)
        self.c.setAttr(shape + ".isHistoricallyInteresting", 0)
        return shape

    def unlocked(self, node):
        c = self.c
        if self.path(node).isInstanced() or c.referenceQuery(node, isNodeReferenced=True) or c.lockNode(node, q=True)[0]:
            raise ValueError(f"{node} 已锁定、属于引用或为实例，未修改")

    def editable(self, node, replace=False):
        self.unlocked(node)
        c = self.c
        paths = self.shapes(node)
        for shape in paths:
            self.unlocked(shape)
            for attr in ("controlPoints", "cached"):
                if c.getAttr(shape + "." + attr, lock=True):
                    raise ValueError(f"{shape} 的曲线数据已锁定")
            if c.listConnections(shape+".controlPoints", source=True, destination=False):
                raise ValueError(f"{shape} 的 CV 已连接驱动")
            for attr in ("worldSpace", "local", "controlPoints"):
                if c.listConnections(shape+"."+attr, source=False, destination=True):
                    raise ValueError(f"{shape} 正在驱动其他节点，已保护")
            source = c.listConnections(shape+".create", source=True, destination=False) or []
            if source and (replace or c.nodeType(source[0]) != "makeNurbCircle"):
                raise ValueError(f"{shape} 带有曲线创建历史，无法安全改写外形")
        return paths

    def write_points(self, shape, spec):
        # A live makeNurbCircle keeps its generator and accepts editable CV offsets.
        if not self.c.listConnections(shape+".create", source=True, destination=False):
            self.write_curve(shape, spec)
            return
        n = len(spec["points"]) - (spec["degree"] if spec["form"] == "periodic" else 0)
        for i, point in enumerate(spec["points"][:n]):
            self.c.xform(f"{shape}.cv[{i}]", os=True, translation=[v/self.unit for v in point])
            self.written = True

    def set_cvs(self, node, specs):
        for shape, spec in zip(self.shapes(node), specs):
            self.write_points(shape, spec)
        self.verify(node, specs)

    def _creation_targets(self, mode):
        c, om = self.c, self.om
        seen, records = set(), []
        for item in self.selection or [""]:
            if not item or "." in item:
                if mode != "none":
                    raise ValueError("驱动需要选择物体或关节，空选区、顶点和 CV 只能使用「无」")
                matrix = om.MMatrix()
                if item:
                    if not re.fullmatch(r".+\.(?:vtx|cv)\[\d+\]", item):
                        raise ValueError("请选物体、关节、网格顶点或曲线 CV 创建")
                    pos = c.pointPosition(item, world=True)
                    translation = om.MTransformationMatrix()
                    translation.setTranslation(om.MVector(*pos) * self.unit, om.MSpace.kTransform)
                    matrix = translation.asMatrix()
                records.append(_Creation("", matrix, matrix))
                continue

            if not item.startswith("|"):
                raise ValueError(f"不支持的创建目标 {item}")
            path = self.path(item)
            if path.node().hasFn(om.MFn.kShape):
                path.pop()
            if not path.length() or not path.node().hasFn(om.MFn.kTransform):
                raise ValueError(f"不支持的创建目标 {item}")
            target = path.fullPathName()
            if target in seen:
                continue
            seen.add(target)
            world = path.inclusiveMatrix()
            if world.isSingular():
                raise ValueError(f"{target} 的世界矩阵不可逆，请检查零缩放")
            # Keep the object's axes and scale, but place the control at its pivot.
            values = list(world)
            values[12:15] = list(om.MFnTransform(path).rotatePivot(om.MSpace.kWorld))[:3]
            records.append(_Creation(target, world, om.MMatrix(values), path.node().hasFn(om.MFn.kJoint)))
        if mode != "none":
            for record in records:
                self._check_driver(record, mode, seen)
        return records

    def _check_driver(self, record, mode, selected):
        c, target = self.c, record.target
        self.unlocked(target)
        if mode == "matrix":
            if not c.attributeQuery("offsetParentMatrix", node=target, exists=True):
                raise ValueError("当前 Maya 不支持偏移矩阵")
            plugs = ["offsetParentMatrix"]
        else:
            attrs = ["translate", "rotate", "scale"]
            if mode == "child":
                if not c.getAttr(target + ".inheritsTransform"):
                    raise ValueError(f"{target} 未继承父级变换，无法使用子级驱动")
                if record.joint:
                    if c.listConnections(target, source=False, destination=True, type="skinCluster"):
                        raise ValueError(f"{target} 已参与蒙皮，无法在子级模式下归零关节方向")
                    if any(not close(v, 1) for v in c.getAttr(target + ".scale")[0]):
                        for child in c.listRelatives(target, children=True, fullPath=True, type="joint") or []:
                            if (child not in selected and c.getAttr(child + ".segmentScaleCompensate")
                                    and c.isConnected(target + ".scale", child + ".inverseScale")):
                                raise ValueError(f"归零 {target} 会改变未选关节 {child} 的缩放补偿，请改用偏移矩阵")
                    attrs.append("jointOrient")
            plugs = [attr + axis for attr in attrs for axis in "XYZ"]
        for attr in plugs:
            plug = target + "." + attr
            if not c.getAttr(plug, settable=True) or c.connectionInfo(plug, isDestination=True):
                raise ValueError(f"{plug} 已锁定或已有输入连接，无法使用当前驱动方式")

    def _stack_names(self, record, ctrl, grp, offset, start):
        raw = record.target.rpartition("|")[2]
        if ctrl and record.joint:
            namespace, sep, leaf = raw.rpartition(":")
            stem = re.sub(r"_?(joint|jnt)$", "", leaf, flags=re.IGNORECASE).rstrip("_")
            raw = namespace + sep + (stem or leaf)
        # Allocate the entire set once. The suffix always precedes "_ctrl".
        index = 0 if raw else start
        while True:
            serial = f"{index:02d}" if index else ""
            if raw:
                base = raw + serial + ("_ctrl" if ctrl else "")
            else:
                base = ("ctrl_" if ctrl else "group_") + serial
            names = []
            if offset:
                names.append(base + "_offset")
            if grp:
                names.append(base + "_grp")
            if ctrl:
                names.append(base)
            if not any(self.c.objExists(":" + n) for n in names):
                return names
            index += 1

    def _create_stack(self, record, parent, names, specs):
        c = self.c
        node = parent
        for name in names:
            kwargs = {"parent": node} if node else {}
            created = c.createNode("transform", name=":" + name, skipSelect=True, **kwargs)
            self.written = True
            node += "|" + created.rpartition("|")[2]
            if name == names[0]:
                local = record.placement
                if parent:
                    local = local * self.path(parent).inclusiveMatrixInverse()
                # The matrix form of xform takes internal centimetres, including in m/mm scenes.
                c.xform(node, objectSpace=True, matrix=list(local))
        if not self.path(node).inclusiveMatrix().isEquivalent(record.placement, 1e-6):
            raise ValueError(f"{node} 无法准确匹配目标的世界变换")
        if specs:
            for spec in specs:
                self.new_shape(node, spec)
            self.verify(node, specs)
        record.driver = node

    def _matrix_driver(self, record):
        c, om = self.c, self.om
        target, driver = record.target, record.driver
        # Maya uses row vectors. Capture the effective parent (including the old
        # static OPM) once. Reading target.parentInverseMatrix live feeds back
        # into offsetParentMatrix. Only the actual DAG parent supplies an inverse.
        rest = om.MMatrix(c.getAttr(target + ".parentMatrix[0]"))
        offset = rest * self.path(driver).inclusiveMatrixInverse()
        mm = c.createNode("multMatrix", name=":" + driver.rpartition("|")[2] + "_matrix", skipSelect=True)
        c.setAttr(mm + ".matrixIn[0]", *list(offset), type="matrix")
        c.connectAttr(driver + ".worldMatrix[0]", mm + ".matrixIn[1]")
        if record.parent and c.getAttr(target + ".inheritsTransform"):
            c.connectAttr(record.parent + ".worldInverseMatrix[0]", mm + ".matrixIn[2]")
        c.connectAttr(mm + ".matrixSum", target + ".offsetParentMatrix")

    def _parent_source(self, record):
        c, target, driver = self.c, record.target, record.driver
        if record.joint:
            # Avoid Maya inserting a transform above a joint on absolute parenting.
            # Remove only the old joint parent's automatic scale compensation.
            scale = record.parent + ".scale"
            if record.parent and c.isConnected(scale, target + ".inverseScale"):
                c.disconnectAttr(scale, target + ".inverseScale")
                c.setAttr(target + ".inverseScale", 1, 1, 1)
            result = c.parent(target, driver, relative=True, noInvScale=True)
        else:
            result = c.parent(target, driver, absolute=True)
        record.target = driver + "|" + result[0].rpartition("|")[2]
        if record.joint:
            for attr in ("translate", "rotate", "jointOrient"):
                c.setAttr(record.target + "." + attr, 0, 0, 0)
            c.setAttr(record.target + ".scale", 1, 1, 1)

    def _apply_driver(self, record, mode):
        c, target, driver = self.c, record.target, record.driver
        if mode == "child":
            self._parent_source(record)
        elif mode == "matrix":
            self._matrix_driver(record)
        else:
            if mode == "prs":
                c.pointConstraint(driver, target, maintainOffset=True)
                c.orientConstraint(driver, target, maintainOffset=True)
            else:
                c.parentConstraint(driver, target, maintainOffset=True)
            c.scaleConstraint(driver, target, maintainOffset=True)

    def create(self, specs, size, create_options=None, soft=False, driver="none", zero=None):
        if create_options is None:
            create_options = {"ctrl": True, "grp": True if zero is None else zero}
        if (not isinstance(create_options, dict)
                or any(key not in ("ctrl", "grp", "offset") or type(value) is not bool
                       for key, value in create_options.items())):
            raise ValueError("创建选项无效")
        ctrl, grp, offset = (create_options.get(key, False) for key in ("ctrl", "grp", "offset"))
        if not (ctrl or grp or offset):
            raise ValueError("请至少勾选 Ctrl、Grp 或 Offset 中的一项")
        if driver not in ("none", "prs", "parent_scale", "matrix", "child"):
            raise ValueError("未知驱动方式")
        if ctrl:
            if soft:
                size = self.c.softSelect(q=True, softSelectDistance=True) * self.unit
            specs = data.geometry(data.sized(data.geometry(specs), size))
        else:
            specs = None
        records = self._creation_targets(driver)
        ordered = sorted(records, key=lambda r: r.target.count("|"))
        joints = {r.target: r for r in records if r.joint}
        with transaction(self):
            serial = 1
            for record in ordered:
                parent = joints.get(record.parent) if record.joint else None
                names = self._stack_names(record, ctrl, grp, offset, serial)
                if not record.target:
                    serial += 1
                self._create_stack(record, parent.driver if parent else "", names, specs)
            if driver != "none":
                # Children leave first, while their original paths still resolve.
                for record in (reversed(ordered) if driver == "child" else ordered):
                    self._apply_driver(record, driver)
                for record in records:
                    if not self.path(record.target).inclusiveMatrix().isEquivalent(record.world, 1e-6):
                        raise ValueError(f"{record.target} 驱动后无法保持原世界变换，已撤销整批创建")
            made = [r.driver for r in records]
            self.c.select(made, replace=True)
        return made

    def mirror(self, source, target, specs, axis, space):
        om = self.om
        i = "XYZ".index(axis)
        src = self.path(source).inclusiveMatrix()
        dst = self.path(target).inclusiveMatrix()
        if space == "world" and dst.isSingular():
            raise ValueError("目标世界矩阵不可逆，请检查零缩放")
        inv = dst.inverse() if space == "world" else None

        def reflect(p):
            point = om.MPoint(*p)
            if inv is not None:
                point = point * src
            point[i] *= -1
            if inv is not None:
                point = point * inv
            return point.x, point.y, point.z
        return data.transform(specs, reflect)

    def prepare_replace(self, node, specs):
        old = self.editable(node, replace=True)
        for s in old[len(specs):]:
            if self.c.listConnections(s) or self.c.listAttr(s, userDefined=True):
                raise ValueError(f"{s} 有自定义属性或连接，无法安全移除多余形状")
        if len(specs) > len(old):
            for attr in ("visibility", "overrideColor", "overrideRGBColors", "overrideColorRGB", "overrideEnabled"):
                if self.c.listConnections(old[0]+"."+attr, s=True, d=False):
                    raise ValueError("原形状显示属性由连接控制，无法安全增加 Shape")

    def replace(self, node, specs):
        old = self.shapes(node)
        for s, spec in zip(old, specs):
            self.write_curve(s, spec)
        for spec in specs[len(old):]:
            shape = self.new_shape(node, spec)
            for attr in ("lineWidth", "visibility", "overrideEnabled", "overrideRGBColors",
                         "overrideColor", "overrideColorRGB", "overrideDisplayType"):
                value = self.c.getAttr(old[0]+"."+attr)
                if attr == "overrideColorRGB":
                    self.c.setAttr(shape+"."+attr, *value[0])
                else:
                    self.c.setAttr(shape+"."+attr, value)
        if len(old) > len(specs):
            self.c.delete(old[len(specs):])
        self.verify(node, specs)

    def merge(self, nodes):
        if len(nodes) < 2:
            raise ValueError("请至少选择两个控制器，最后一个为合并目标")
        target = nodes[-1]
        self.unlocked(target)
        matrix = self.path(target).inclusiveMatrix()
        if matrix.isSingular():
            raise ValueError("合并目标包含零缩放")
        inverse = matrix.inverse()
        original = self.read(target)
        c, om = self.c, self.om
        steps = []
        for node in nodes[:-1]:
            paths = self.editable(node)
            children = c.listRelatives(node, children=True, fullPath=True) or []
            if (c.nodeType(node) != "transform" or set(children) != set(paths)
                    or c.listConnections(node) or c.listAttr(node, userDefined=True)):
                raise ValueError(f"{node} 存在子级、连接或自定义属性，不能安全合并")
            convert = self.path(node).inclusiveMatrix() * inverse
            shapes = data.transform(self._read_shapes(paths), lambda p, m=convert: list(om.MPoint(*p)*m)[:3])
            for s, spec in zip(paths, shapes):
                # editable() has already checked the generator. Reparent the live shape
                # and keep the incoming create connection, but refuse other dependencies.
                connected = c.listConnections(s, plugs=True, connections=True) or []
                if (any(plug.rsplit(".", 1)[-1] != "create" for plug in connected[::2])
                        or c.listAttr(s, userDefined=True)):
                    raise ValueError(f"{s} 有连接或自定义属性，无法安全合并")
                steps.append((s, spec))
        expected = data.geometry(original + [spec for _, spec in steps])
        with transaction(self):
            for s, spec in steps:
                result = c.parent(s, target, relative=True, shape=True)[0]
                self.written = True
                self.write_points(target+"|"+result.rsplit("|", 1)[-1], spec)
            self.verify(target, expected)
            for node in nodes[:-1]:
                if c.listRelatives(node, children=True):
                    raise RuntimeError("合并后仍有子节点，已停止")
                c.delete(node)
            c.select(target, replace=True)
        return len(steps)

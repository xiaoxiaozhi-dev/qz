"""Maya controller editing. All scene writes use undoable commands on the main thread."""
import math
import re
import uuid
from contextlib import contextmanager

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

    def positions(self):
        c, om = self.c, self.om
        if not self.selection:
            return [om.MMatrix()]
        placements = []
        for item in self.selection:
            if "." in item:
                if not re.fullmatch(r".+\.(?:vtx|cv)\[\d+\]", item):
                    raise ValueError("请选物体、关节、网格顶点或曲线 CV 创建")
                pos = [x*self.unit for x in c.pointPosition(item, world=True)]
                align = om.MTransformationMatrix()
            else:
                if c.nodeType(item) not in ("joint", "transform"):
                    raise ValueError(f"不支持的创建目标 {item}")
                pos = [x*self.unit for x in c.xform(item, q=True, ws=True, rotatePivot=True)]
                matrix = om.MTransformationMatrix(self.path(item).inclusiveMatrix())
                align = om.MTransformationMatrix()
                align.setRotation(matrix.rotation(asQuaternion=True))
            align.setTranslation(om.MVector(*pos), om.MSpace.kTransform)
            placements.append(align.asMatrix())
        return placements

    def create(self, specs, size, zero, soft):
        c = self.c
        placements = self.positions()
        if soft:
            size = c.softSelect(q=True, softSelectDistance=True) * self.unit
        specs = data.geometry(data.sized(specs, size))
        made = []
        with transaction(self):
            i = 0
            for placement in placements:
                while True:
                    i += 1
                    name = "ctrl_%02d" % i
                    if not c.objExists(":"+name) and not c.objExists(":"+name+"_grp"):
                        break
                top = c.createNode("transform", name=":"+name+("_grp" if zero else ""), skipSelect=True)
                self.written = True
                matrix = list(placement)
                matrix[12:15] = [t/self.unit for t in matrix[12:15]]
                c.xform(top, ws=True, matrix=matrix)
                node = c.createNode("transform", name=":"+name, parent=top, skipSelect=True) if zero else top
                node = c.ls(node, long=True)[0]
                for spec in specs:
                    self.new_shape(node, spec)
                self.verify(node, specs)
                made.append(node)
            c.select(made, replace=True)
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

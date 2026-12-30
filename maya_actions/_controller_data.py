"""Portable controller geometry. Points are local Cartesian centimetres, knots use Maya's convention."""
import math

# Maya 2024 factory colorIndex values (batch Maya returns None).
PALETTE = (
    (0.47, 0.47, 0.47), (0.0, 0.0, 0.0), (0.25, 0.25, 0.25),
    (0.6, 0.6, 0.6), (0.608, 0.0, 0.157), (0.0, 0.016, 0.376),
    (0.0, 0.0, 1.0), (0.0, 0.275, 0.098), (0.149, 0.0, 0.263),
    (0.784, 0.0, 0.784), (0.541, 0.282, 0.2), (0.247, 0.137, 0.122),
    (0.6, 0.149, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0),
    (0.0, 0.255, 0.6), (1.0, 1.0, 1.0), (1.0, 1.0, 0.0),
    (0.392, 0.863, 1.0), (0.263, 1.0, 0.639), (1.0, 0.69, 0.69),
    (0.894, 0.675, 0.475), (1.0, 1.0, 0.388), (0.0, 0.6, 0.329),
    (0.8549, 0.56863, 0.42745), (0.87843, 0.78431, 0.30588), (0.63529, 0.81176, 0.27843),
    (0.23137, 0.75686, 0.58039), (0.2549, 0.81961, 0.72549), (0.22745, 0.61569, 0.80784),
    (0.61176, 0.41961, 0.80784), (0.80784, 0.34902, 0.6549),
)

FORMS = ("open", "closed", "periodic")


def number(value):
    if type(value) not in (float, int) or not -1e12 <= value <= 1e12:
        raise ValueError("曲线参数必须为有效数字")
    return float(value)


def vector(values):
    if not isinstance(values, (tuple, list)) or len(values) != 3:
        raise ValueError("需要三个坐标分量")
    return [number(v) for v in values]


def curve(raw):
    if not isinstance(raw, dict):
        raise ValueError("曲线格式错误")
    d, form = raw.get("degree"), raw.get("form")
    if type(d) is not int or d not in (1, 2, 3, 5, 7) or form not in FORMS:
        raise ValueError("不支持的曲线次数或形式")
    points, knots = raw.get("points"), raw.get("knots")
    if not isinstance(points, list) or not d < len(points) <= 50000:
        raise ValueError("控制点数与曲线次数不匹配")
    n = len(points)
    if not isinstance(knots, list) or len(knots) != n + d - 1:
        raise ValueError("节点向量长度错误")
    p = [vector(v) for v in points]
    k = [number(v) for v in knots]
    if any(a > b for a, b in zip(k, k[1:])) or any(a == b for a, b in zip(k, k[d:])) or k[d-1] >= k[n-1]:
        raise ValueError("节点向量顺序或重数无效")
    result = dict(degree=d, form=form, points=p, knots=k)
    if "weights" in raw:
        w = raw["weights"]
        if not isinstance(w, list) or len(w) != n or any(number(x) <= 0 for x in w):
            raise ValueError("曲线控制点权重无效")
        result["weights"] = list(w)
    overlap = {"periodic": d, "closed": 1, "open": 0}[form]
    if overlap:
        if form == "periodic" and (n < 2*d+1 or k[0] == k[1] or k[-1] == k[-2]):
            raise ValueError("周期曲线的控制点或节点向量无效")
        for i in range(overlap):
            if math.dist(p[i], p[i-overlap]) > 1e-7:
                raise ValueError("闭合或周期曲线的首尾不匹配")
            if "weights" in result and w[i] != w[i-overlap]:
                raise ValueError("首尾控制点权重不一致")
    return result


def geometry(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 256:
        raise ValueError("请选择包含曲线的控制器")
    result = [curve(s) for s in raw]
    if sum(len(s["points"]) for s in result) > 50000:
        raise ValueError("单个控制器超过 50000 个控制点")
    return result


def document(raw):
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("无法识别控制器文件版本")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 160 or not name.isprintable():
        raise ValueError("形状名称无效")
    result = dict(version=1, name=name.strip(), shapes=geometry(raw.get("shapes")))
    if raw.get("preview") is not None:
        if not isinstance(raw["preview"], dict):
            raise ValueError("预览角度无效")
        result["preview"] = {"rotation": vector(raw["preview"].get("rotation"))}
    return result


def radius(shapes):
    return max(math.hypot(*p) for s in shapes for p in s["points"])


def transform(shapes, fn):
    return [dict(s, points=[list(fn(p)) for p in s["points"]]) for s in shapes]


def sized(shapes, size):
    r = radius(shapes)
    if r <= 0 or number(size) <= 0:
        raise ValueError("控制器半径必须大于 0")
    return transform(shapes, lambda p: [v * size / r for v in p])


def rotate(point, axis, degrees):
    a = math.radians(degrees)
    i, j = (axis+1) % 3, (axis+2) % 3
    p = list(point)
    p[i] = point[i]*math.cos(a) - point[j]*math.sin(a)
    p[j] = point[i]*math.sin(a) + point[j]*math.cos(a)
    return p

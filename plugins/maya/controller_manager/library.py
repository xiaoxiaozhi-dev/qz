"""Shape library and importers. This module runs without Maya or PyMEL."""
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import uuid

import paths

# Import the standalone data validator without running maya_actions/__init__.py.
_spec = importlib.util.spec_from_file_location("_qz_controller_data",
                                              Path(paths.dcc_dir("maya_actions")) / "_controller_data.py")
data = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(data)
BUILTIN = Path(__file__).with_name("shapes")


def _controls(items):
    result = []
    for block in items:
        coords = block["points"]
        if not isinstance(coords, list) or len(coords) % 3 or type(block["periodic"]) is not bool:
            raise ValueError("controls 控制点格式错误")
        points = [coords[i:i+3] for i in range(0, len(coords), 3)]
        if block["periodic"]:
            points.extend(points[:block["degree"]])
        result.append(dict(points=points, knots=block["knot"], degree=block["degree"],
                           form="periodic" if block["periodic"] else "open"))
    return result


def _cs(text):
    # Treat .cs strictly as data. Ignore component sets and never source any MEL.
    curves = []
    for payload in re.findall(r'setAttr\s+"\.cc"\s+-type\s+"nurbsCurve"\s+([^;]+);', text):
        fields = payload.split()
        degree, spans, form = map(int, fields[:3])
        if fields[4] != "3" or fields[3] not in ("yes", "no") or form not in (0, 1, 2):
            raise ValueError("仅支持三维 NURBS 曲线")
        nk = int(fields[5])
        if not 1 < nk < len(fields)-6:
            raise ValueError("节点数无效")
        knots = list(map(float, fields[6:6+nk]))
        count = int(fields[6+nk])
        values = list(map(float, fields[7+nk:]))
        stride = 4 if fields[3] == "yes" else 3
        if len(values) != count * stride or spans != count-degree:
            raise ValueError("控制点数据不完整")
        item = dict(degree=degree, form=data.FORMS[form], knots=knots,
                    points=[values[i:i+3] for i in range(0, len(values), stride)])
        if stride == 4:
            item["weights"] = values[3::4]
        curves.append(item)
    return curves


def read(path):
    path = Path(path)
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("形状文件超过 8 MB")
    try:
        if path.suffix.lower() == ".cs":
            shapes = _cs(path.read_text(encoding="latin-1"))
        else:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                return data.document(raw)
            shapes = _controls(raw)
        return data.document(dict(version=1, name=path.stem, shapes=shapes))
    except (IndexError, KeyError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("文件不是有效的控制器数据") from exc


def write(path, doc):
    doc = data.document(doc)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".controller-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class Library:
    def __init__(self):
        self.root = Path(paths.user_data_dir()) / "controller_manager" / "shapes"
        self.items = {}
        self.errors = []
        for base in (BUILTIN, self.root):
            for path in sorted(base.glob("*.json"), key=lambda p: p.stat().st_mtime_ns if base == self.root else p.name):
                try:
                    self.items[path] = read(path)
                except (OSError, ValueError) as exc:
                    self.errors.append(f"{path.name} · {exc}")

    def save(self, doc, path=None, unique=False):
        doc = data.document(doc)
        if path is not None:
            self._check(path)
        else:
            path = self.root / (uuid.uuid4().hex + ".json")
        names = {d["name"].casefold() for k, d in self.items.items() if k != path}
        name, i = doc["name"], 2
        while doc["name"].casefold() in names:
            if not unique:
                raise ValueError("名称已存在，请更换名称或右键覆盖自定义形状")
            doc["name"] = f"{name[:150]} ({i})"
            i += 1
        write(path, doc)
        self.items[path] = doc
        return path

    def _check(self, path):
        if path not in self.items or path.parent != self.root or path.is_symlink():
            raise ValueError("只能修改自己的形状")

    def delete(self, path):
        self._check(path)
        path.unlink()
        del self.items[path]


def sample(shape):
    """Sample each non-empty knot span with de Boor's algorithm in homogeneous space."""
    d, points = shape["degree"], shape["points"]
    if d == 1:
        return points
    knots = shape["knots"]
    k = [knots[0], *knots, knots[-1]]
    weights = shape.get("weights", [1.0]*len(points))
    control = [(x*w, y*w, z*w, w) for (x, y, z), w in zip(points, weights)]
    result = []
    steps = max(1, min(12, 1200 // len(points)))
    for i in range(d, len(points)):
        if k[i] == k[i+1]:
            continue
        for step in range(1 if result else 0, steps+1):
            u = k[i]+(k[i+1]-k[i])*step/steps
            row = control[i-d:i+1]
            for depth in range(1, d+1):
                for j in range(d, depth-1, -1):
                    a, b = k[j+i-d], k[j+i+1-depth]
                    t = (u-a)/(b-a)
                    row[j] = tuple(x*(1-t)+y*t for x, y in zip(row[j-1], row[j]))
            x, y, z, w = row[d]
            result.append((x/w, y/w, z/w))
    return result


def projection(doc):
    lines = [sample(shape) for shape in doc["shapes"]]
    angles = doc.get("preview", {}).get("rotation")
    if angles is None:
        spans = [max(v)-min(v) for v in zip(*(p for line in lines for p in line))]
        if min(spans) < max(spans)*1e-5:
            angles = ([0, 90, 0], [90, 0, 0], [0, 0, 0])[spans.index(min(spans))]
        else:
            angles = [24, -32, 0]

    def project(p):
        for i, degrees in enumerate(angles):
            if degrees:
                p = data.rotate(p, i, degrees)
        return p[0], -p[1]

    projected = [[project(p) for p in line] for line in lines]
    x, y = zip(*(p for line in projected for p in line))
    cx, cy = (min(x)+max(x))/2, (min(y)+max(y))/2
    span = max(max(x)-min(x), max(y)-min(y), 1e-12)
    return [[((a-cx)/span, (b-cy)/span) for a, b in line] for line in projected]

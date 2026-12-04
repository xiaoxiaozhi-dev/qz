# -*- coding: utf-8 -*-
"""Host-neutral name matching for direct skin transfer, including Max Python 2."""
from __future__ import unicode_literals

from collections import defaultdict
import re
import struct


_ESCAPE = re.compile(r"FBXASC([0-9]{3})")


def _decode(name):
    parts = []
    cursor = 0
    for match in _ESCAPE.finditer(name):
        byte = int(match.group(1))
        if not 32 <= byte <= 255 or byte == 127:
            continue
        parts.extend((name[cursor:match.start()].encode("utf-8"), struct.pack("B", byte)))
        cursor = match.end()
    parts.append(name[cursor:].encode("utf-8"))
    try:
        return b"".join(parts).decode("utf-8")
    except UnicodeDecodeError:
        return name


class SceneNames(object):
    def __init__(self, entries):
        self.full = defaultdict(list)
        self.base = defaultdict(list)
        for name, value in entries:
            full = _decode(name.rsplit("|", 1)[-1])
            self.full[full].append(value)
            self.base[full.rsplit(":", 1)[-1]].append(value)

    def find(self, name):
        full = _decode(name.rsplit("|", 1)[-1])
        return self.full.get(full) or self.base.get(full.rsplit(":", 1)[-1], ())

    def require(self, name, kind):
        matches = self.find(name)
        if not matches:
            raise ValueError("场景缺少%s：%s" % (kind, name))
        if len(matches) != 1:
            raise ValueError("%s名称无法唯一匹配：%s（%d 个候选）" % (kind, name, len(matches)))
        return matches[0]

    def bones(self, names):
        matched = [self.require(name, "骨骼") for name in names]
        if len(set(matched)) != len(matched):
            raise ValueError("多个源骨骼对应同一根目标骨骼")
        return matched

# -*- coding: utf-8 -*-
"""Portable selection plan shared by the desktop and the Max/Blender hosts."""
from __future__ import unicode_literals

from collections import Counter, namedtuple
import os


SNAPSHOT_VERSION = 4
SelectionRegion = namedtuple('SelectionRegion', 'faces source target plane continuous')
SelectionPlan = namedtuple('SelectionPlan', 'regions write_ids center_updates center_ids')


def _pure_module(filename):
    # The host package initializer imports Maya. Keep the pure module's own
    # namespace alive on Python 2.7, where runpy's temporary globals can clear.
    path = os.path.normpath(os.path.join(os.path.dirname(__file__), filename))
    namespace = {'__file__': path, '__name__': os.path.basename(filename)[:-3]}
    with open(path, 'rb') as stream:
        eval(compile(stream.read(), path, 'exec', 0, True), namespace)
    return namespace


_snap = _pure_module('_maya_mirror_snap.py')
selection_shells = _snap['selection_shells']
reflect = _snap['reflect']
# Reuse the Python 2.7-compatible spatial index so Max and the desktop
# calculate identical write sets, including the lowest-ID tie rule.
NearestIndex = _pure_module(os.path.join('..', 'max_actions', '_vertex_color_nearest.py'))['NearestIndex']


def _distance2(a, b):
    x, y, z = a
    u, v, w = b
    # Match Maya's addition order even on Python versions with compensated sum().
    return (x - u) ** 2 + (y - v) ** 2 + (z - w) ** 2


def plan_selection(points, rings, edges, axis, direction, center=True):
    """Partition original world-centimeter points with (mesh, vertex) IDs.

    `rings` contains only complete selected original faces. `edges` contains
    selected connections usable even when their incident face is incomplete.
    Regions and the permitted write set are independent of the matching mode.
    """
    if axis not in ('X', 'Y', 'Z') or direction not in ('positive_to_negative', 'negative_to_positive'):
        raise ValueError('镜像轴或方向无效')
    index = 'XYZ'.index(axis)
    if not any(p[index] > 0 for p in points.values()) or not any(p[index] < 0 for p in points.values()):
        raise ValueError('选区必须包含世界 %s=0 平面两侧的顶点' % axis)

    original = NearestIndex(((v, p, ()) for v, p in points.items()), squared_distance=_distance2)
    plane = {v for v, p in points.items() if original.nearest(reflect(p, index))[0] == v}
    sign = 1 if direction == 'positive_to_negative' else -1
    source = {v for v, p in points.items() if v not in plane and p[index] * sign > 0}
    target = {v for v, p in points.items() if v not in plane and p[index] * sign < 0}
    center_updates = {}
    if center:
        for v in plane:
            point = points[v]
            if point[index] != 0:
                center_updates[v] = point[:index] + (0.,) + point[index + 1:]

    shells = list(selection_shells(rings, edges))
    occurrences = Counter(v for _, vertices in shells for v in vertices)
    remaining, consumed = set(points), set()
    regions = []
    for faces, vertices in shells:
        if source.isdisjoint(vertices) or target.isdisjoint(vertices):
            continue
        if any(occurrences[v] > 1 for v in vertices):
            raise ValueError('连续选区面片与其他选中面片仅共享顶点，请分别选择')
        regions.append(SelectionRegion(faces, source & vertices, target & vertices, plane & vertices, True))
        remaining.difference_update(vertices)
        consumed.update(faces)

    if source & remaining or target & remaining:
        faces = [i for i in range(len(rings)) if i not in consumed]
        left, right = source & remaining, target & remaining
        if not left or not right:
            raise ValueError('分离选区需要同时选择镜像源侧和目标侧')
        regions.append(SelectionRegion(faces, left, right, plane & remaining, False))

    write_ids = set(center_updates)
    for region in regions:
        write_ids.update(region.target)
    return SelectionPlan(regions, write_ids, center_updates, plane)

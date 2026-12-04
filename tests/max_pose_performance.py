# -*- coding: utf-8 -*-
"""Disposable Max-only pose timing; no bridge or user scene."""
from __future__ import print_function, unicode_literals
import cProfile
import io
import json
import os
import pstats
import sys
import time
import traceback

OUTPUT = os.environ['QZ_RIG_NATIVE_OUTPUT']
sys.path.insert(0,os.environ['QZ_RIG_PROJECT'])


def run():
    from pymxs import runtime as rt
    from max_actions import rigging_toolbox as tool
    rt.resetMaxFile(rt.Name('noPrompt'))
    root = rt.boneSys.createBone(rt.Point3(0,0,0),rt.Point3(0,0,2),rt.Point3(1,0,0))
    bones = [root]
    for branch in range(6):
        parent = root
        for level in range(16):
            bone = rt.boneSys.createBone(rt.Point3(branch*3,0,level*2+2),
                                        rt.Point3(branch*3,0,level*2+4),rt.Point3(1,0,0))
            bone.parent = parent
            bones.append(bone)
            parent = bone
    com = rt.biped.createNew(100.,-90.,rt.Point3(0,0,0))
    bip = [n for n in rt.objects if tool._is_biped(rt,n) and n != com
           and 'Footsteps' not in unicode(n.name)]
    bones += bip
    mesh = rt.plane(name='PoseTimingMesh')
    skin = rt.Skin()
    rt.addModifier(mesh,skin)
    tool._activate(rt,mesh,skin)
    for bone in bones:
        rt.skinOps.addBone(skin,bone,1)
    for vertex in range(1,int(rt.skinOps.GetNumberVertices(skin))+1):
        rt.skinOps.ReplaceVertexWeights(skin,vertex,rt.Array(1,len(bones)),rt.Array(.5,.5))
    rt.rotate(root,rt.eulerAngles(15,10,5))
    for index in (10,30,50,70,90):
        rt.rotate(bones[index],rt.eulerAngles(5,7,9))
    arm = next(n for n in bip if unicode(n.name).endswith('L UpperArm'))
    rotation = rt.biped.getTransform(arm,rt.Name('rotation'))
    rt.biped.setTransform(arm,rt.Name('rotation'),rt.quat(20.,rt.Point3(1,0,0))*rotation,False)
    rt.select(mesh)
    timings = dict(bind_pose=[],apply_last_pose=[])
    traces = []
    for function in ('_bind_pose','_apply_last_pose'):
        original = getattr(tool,function)
        # Separate wrapper closures, not a shared loop variable.
        def wrapper(fn):
            def call(*args,**kwargs):
                try:
                    return fn(*args,**kwargs)
                except Exception:
                    traces.append(traceback.format_exc())
                    raise
            return call
        setattr(tool,function,wrapper(original))
    def pair(record):
        for operation in ('bind_pose','apply_last_pose'):
            started = time.time()
            result = tool.run(operation)
            elapsed = time.time()-started
            assert not result['failed'] and not result['errors'],(result,traces[-1:])
            if record:
                timings[operation].append(elapsed)
    profiler = cProfile.Profile()
    profiler.runcall(pair,True)
    stats = pstats.Stats(profiler)
    repeated = dict(bind_pose=[],apply_last_pose=[])
    if tool.VERSION >= 7:
        for _ in range(3):
            for operation in ('bind_pose','apply_last_pose'):
                started = time.time()
                result = tool.run(operation)
                assert not result['failed'] and not result['errors'],(result,traces[-1:])
                repeated[operation].append(time.time()-started)
    rows = []
    for (filename,line,function),(primitive,total,self_time,cumulative,callers) in stats.stats.items():
        if 'rigging_toolbox' in filename or 'fbx_to_maya' in filename:
            rows.append(dict(function=function,line=line,calls=total,self_seconds=self_time,
                             cumulative_seconds=cumulative))
    rows.sort(key=lambda row:row['cumulative_seconds'],reverse=True)
    return dict(ok=True,version=tool.VERSION,bones=len(bones),vertices=int(rt.skinOps.GetNumberVertices(skin)),timings=timings,
                profiled_first_pair=True,repeated_timings=repeated,
                median={key:sorted(values)[len(values)//2] for key,values in timings.items()},profile=rows[:35])


try:
    result=run()
except Exception:
    result=dict(ok=False,error=traceback.format_exc())
with io.open(os.path.join(OUTPUT,'result.json'),'w',encoding='utf-8') as stream:
    data=json.dumps(result,ensure_ascii=True,indent=2)
    stream.write(data if isinstance(data,type(u'')) else data.decode('ascii'))
print('POSE_PERFORMANCE: '+str(result['ok']))

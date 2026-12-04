# -*- coding: utf-8 -*-
"""Independent Max batch only: measure the five non-pose operations."""
from __future__ import print_function,unicode_literals
import cProfile
import io
import json
import os
import pstats
import sys
import time
import traceback

OUTPUT=os.environ['QZ_RIG_NATIVE_OUTPUT']
sys.path.insert(0,os.environ['QZ_RIG_PROJECT'])


def run():
    from pymxs import runtime as rt
    from max_actions import rigging_toolbox as tool
    rt.resetMaxFile(rt.Name('noPrompt'))
    bones=[]
    for index in range(20):
        bones.append(rt.boneSys.createBone(rt.Point3(index*5,0,0),rt.Point3(index*5,0,5),rt.Point3(1,0,0)))
    def model(name,influences,segments=24):
        node=rt.plane(name=name,lengthsegs=segments,widthsegs=segments)
        skin=rt.Skin()
        rt.addModifier(node,skin)
        tool._activate(rt,node,skin)
        for bone in influences:
            rt.skinOps.addBone(skin,bone,1)
        rt.execute('fn qzRigTimingInit s = (for v=1 to skinOps.GetNumberVertices s do '
                   '(skinOps.ReplaceVertexWeights s v #(1,2) #(0.4,0.6); '
                   'skinOps.setVertexDQWeight s v 0.375))')
        rt.qzRigTimingInit(skin)
        rt.skinOps.unNormalizeVertex(skin,1,True)
        rt.skinOps.ReplaceVertexWeights(skin,1,rt.Array(1,2),rt.Array(.2,.4))
        return node,skin
    prune,prune_s=model('Prune',bones[:12])
    addition,add_s=model('Add',bones[:4])
    removal,remove_s=model('Remove',bones[:4])
    target,target_s=model('Target',bones[:4])
    source,source_s=model('Source',bones[:12],1)
    plain=rt.plane(name='Reset',lengthsegs=80,widthsegs=80)
    plain.scale=rt.Point3(2,3,-.5)
    original_points=tool._world_points(rt,plain)
    before_add=tool._snapshot(rt,addition,add_s)
    before_target=tool._snapshot(rt,target,target_s)
    timings,results,profiles={},{},{}
    traces=[]
    if hasattr(tool,'_edit_influences'):
        original_edit=tool._edit_influences
        def traced_edit(*args,**kwargs):
            try:
                return original_edit(*args,**kwargs)
            except Exception:
                traces.append(traceback.format_exc())
                raise
        tool._edit_influences=traced_edit
    cases=[('prune_bones',[prune]),('add_influences',[bones[-1],addition]),
           ('remove_influences',[bones[1],removal]),('transfer_influences',[source,target]),
           ('reset_xform',[plain]),('transfer_noop',[source,target])]
    for name,selected in cases:
        rt.select(rt.Array(*selected))
        operation='transfer_influences' if name=='transfer_noop' else name
        profiler=cProfile.Profile()
        started=time.time()
        result=profiler.runcall(tool.run,operation)
        timings[name]=time.time()-started
        assert not result['failed'] and not result['errors'],(result,traces[-1:])
        results[name]=result
        rows=[]
        for (filename,line,function),(primitive,total,self_time,cumulative,callers) in pstats.Stats(profiler).stats.items():
            if 'rigging_toolbox' in filename:
                rows.append(dict(function=function,calls=total,self_seconds=self_time,cumulative_seconds=cumulative))
        rows.sort(key=lambda row:row['cumulative_seconds'],reverse=True)
        profiles[name]=rows[:25]
    assert results['prune_bones']['reports'][0]['removed']==10
    assert results['transfer_influences']['reports'][0]['added']==8
    assert results['transfer_noop']['count']==0
    assert tool._weights_equal(before_add,tool._snapshot(rt,addition,add_s))
    assert tool._weights_equal(before_target,tool._snapshot(rt,target,target_s))
    assert tool._points_equal(original_points,tool._world_points(rt,plain))
    return dict(ok=True,version=tool.VERSION,profiled=True,skin_vertices=625,reset_vertices=6561,
                timings=timings,profiles=profiles,weights_preserved=True,reset_shape_preserved=True)


try:
    result=run()
except Exception:
    result=dict(ok=False,error=traceback.format_exc())
with io.open(os.path.join(OUTPUT,'result.json'),'w',encoding='utf-8') as stream:
    data=json.dumps(result,ensure_ascii=True,indent=2)
    stream.write(data if isinstance(data,type(u'')) else data.decode('ascii'))
print('TOOLBOX_PERFORMANCE: '+str(result['ok']))

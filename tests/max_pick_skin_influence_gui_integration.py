"""Native Max GUI fixture started on the runner's isolated inactive desktop."""
from __future__ import unicode_literals
import ctypes as c
from ctypes import wintypes as w
import io
import json
import os
import sys
import traceback
from pymxs import runtime as rt
from PySide2 import QtCore, QtWidgets

sys.path.insert(0, os.environ['QZ_PROJECT'])
from max_actions import pick_skin_influence as controller
from max_actions._pick_skin_influence_geometry import active_skin
from max_bridge import server

out=os.environ['QZ_PROBE']
restart=bool(os.environ.get('QZ_PICK_RESTART'))
u=c.windll.user32
u.SetFocus.restype=w.HWND
u.SetFocus.argtypes=(w.HWND,)
u.PostMessageW.argtypes=(w.HWND,w.UINT,w.WPARAM,w.LPARAM)
u.PeekMessageW.argtypes=(c.POINTER(w.MSG),w.HWND,w.UINT,w.UINT,w.UINT)
u.TranslateMessage.argtypes=(c.POINTER(w.MSG),)
u.DispatchMessageW.argtypes=(c.POINTER(w.MSG),)
u.DispatchMessageW.restype=c.c_ssize_t
u.GetKeyState.argtypes=(c.c_int,)
u.GetKeyState.restype=c.c_short
u.GetClientRect.argtypes=(w.HWND,c.POINTER(w.RECT))
u.GetWindowRect.argtypes=(w.HWND,c.POINTER(w.RECT))
u.ClientToScreen.argtypes=(w.HWND,c.POINTER(w.POINT))
u.WindowFromPoint.argtypes=(w.POINT,)
u.WindowFromPoint.restype=w.HWND
u.GetParent.restype=w.HWND
u.GetParent.argtypes=(w.HWND,)
u.GetFocus.restype=w.HWND
u.GetActiveWindow.restype=w.HWND
u.GetForegroundWindow.restype=w.HWND

report=dict(ok=False, version=sys.version, checks=[], restart=restart)
def check(name, condition, detail=None):
    assert condition,(name,detail)
    report['checks'].append(name)

def finish(error=None):
    report['ok']=error is None
    if error:
        report['error']=error
    with io.open(os.environ['QZ_PICK_RESULT'], 'w', encoding='utf-8') as stream:
        stream.write(unicode(json.dumps(report,ensure_ascii=True,indent=2)))
    def end():
        try:
            rt.execute('quitMAX quiet:true')
        except RuntimeError:
            pass
    QtCore.QTimer.singleShot(100,end)

def main():
    config, script=controller._paths(rt)
    check('isolated GUI and isolated profile', not rt.maxOps.isInNonInteractiveMode()
          and all(os.path.normcase(p).startswith(os.path.normcase(out)+os.sep) for p in (config,script)))
    check('no Qz TCP server', server._server_sock is None)
    before=controller.status()
    check('keyset name and identity',before['keyset_label']=='3ds Max Default Keyset' and os.path.isfile(before['keyset']),before)
    keyset=before['keyset']
    if not restart:
        check('opening default status is read-only',not before['enabled'] and before['key']=='S' and not os.path.exists(config))
        try:
            controller.configure(True,'S','old')
        except ValueError:
            check('stale configuration rejected', not os.path.isfile(config))
        else:
            raise AssertionError('stale expected_keyset')
        check('enable and read back default S',controller.configure(True,'S',keyset)['enabled'])
        check('startup loader installed',os.path.isfile(script))
    else:
        check('fresh startup restores saved F8 without a bridge', before['enabled'] and before['key']=='F8',before)

    pt=rt.Point3
    obj=rt.mesh(vertices=rt.Array(pt(0,0,0),pt(12,0,0),pt(0,12,0)),faces=rt.Array(pt(1,2,3)))
    rt.convertToPoly(obj)
    skin=rt.Skin()
    rt.addModifier(obj,skin)
    rt.select(obj)
    rt.setCommandPanelTaskMode(rt.name('modify'))
    rt.modPanel.setCurrentObject(skin)
    rt.subObjectLevel=1
    for i in range(2):
        p=pt(-6+i*20,-8,0)
        bone=rt.boneSys.createBone(p,p+pt(0,0,10),pt(0,1,0))
        bone.isHidden=True
        rt.skinOps.addBone(skin,bone,1,node=obj)
    for vertex,value in ((1,.875),(2,.125),(3,.625)):
        rt.skinOps.ReplaceVertexWeights(skin,vertex,rt.Array(1,2),rt.Array(value,1.-value),node=obj)
    def weights():
        return [[(int(rt.skinOps.GetVertexWeightBoneID(skin, v, i, node=obj)),
                  float(rt.skinOps.GetVertexWeight(skin, v, i, node=obj))) for i in (1,2)] for v in (1,2,3)]
    original=weights()
    rt.skinOps.selectVertices(skin,rt.Array())
    bone.pos=bone.pos+pt(10,0,0)
    rt.viewport.setType(rt.name('view_top'))
    rt.viewport.zoomToBounds(False,pt(-10,-10,-1),pt(30,25,1))
    rt.redrawViews()
    check('posed native fixture ready',active_skin(rt)==(obj,skin))
    hwnd=int(rt.viewport.getHWnd())
    panel=u.GetParent(hwnd)
    u.SetFocus(panel)
    box=w.RECT()
    u.GetClientRect(hwnd,c.byref(box))
    def world_ray(x,y):
        return rt.mapScreenToWorldRay(rt.Point2(x,y),applyUIScaling=False)
    top_left=world_ray(0,0).pos
    bottom_right=world_ray(box.right,box.bottom).pos
    def screen(x,y):
        coordinate=w.POINT(int((x-top_left.x)*box.right/(bottom_right.x-top_left.x)),
                           int((y-top_left.y)*box.bottom/(bottom_right.y-top_left.y)))
        assert u.ClientToScreen(hwnd,c.byref(coordinate))
        return coordinate
    evaluated=rt.snapshotAsMesh(obj)
    def pose(weights):
        return sum((rt.getVert(evaluated,v)*factor for v,factor in enumerate(weights,1)),pt(0,0,0))
    point_a,point_b=pose((.8,.1,.1)),pose((.1,.85,.05))
    rt.delete(evaluated)
    pixels=[screen(point_a.x,point_a.y),screen(point_b.x,point_b.y),screen(-8,-8)]
    cursor=[pixels[0]]
    router=getattr(sys,controller._RUNTIME)
    # Only the cursor position is supplied by the fixture. The desktop stays inactive.
    router._pointer=lambda: w.POINT(cursor[0].x,cursor[0].y)
    report['inactive_desktop']=not bool(u.GetForegroundWindow())
    report['input']='thread-local, queued Windows keyboard messages and isolated cursor coordinates'
    def queue_key(key, message, flags, target=panel):
        assert u.PostMessageW(target,message,key,flags)
        msg=w.MSG()
        assert u.PeekMessageW(c.byref(msg),target,message,message,1)
        return msg.message
    def post(key, target=panel):
        found=[queue_key(key, message, flags, target)
               for message, flags in ((0x100,0x001f0001),(0x101,0xc01f0001))]
        router._deliver()
        return found
    def native_passed(key,target=panel):
        return post(key,target)==[0x100,0x101]
    def intercepted(key):
        received = post(key)
        if received != [0, 0]:
            report['last_routing_probe'] = dict(messages=received, key=key, focus=u.GetFocus(),
                                                active=u.GetActiveWindow(), surface=router._surface(),
                                                modifiers=[u.GetKeyState(k) for k in (0x10, 0x11, 0x12)])
        return received == [0, 0]
    current=lambda: int(rt.skinOps.GetSelectedBone(skin))
    key=0x77 if restart else ord('S')
    cursor[0]=pixels[1]
    check('same triangle location B changes to influence 2',intercepted(key) and current()==2,current())
    cursor[0]=pixels[0]
    check('same triangle location A changes to influence 1',intercepted(key) and current()==1,current())
    check('weights and vertex selection unchanged',weights()==original and not list(rt.skinOps.getSelectedVertices(skin)))
    for _ in range(8):
        for pixel, bone_id in ((pixels[1], 2), (pixels[0], 1)):
            cursor[0] = pixel
            assert intercepted(key) and current() == bone_id
    check('16 consecutive Editable Poly picks preserve weight rows', weights() == original)
    def wait(milliseconds):
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(milliseconds, loop.quit)
        loop.exec_()

    def hud_bounds(view_window):
        label = router.hud
        hud_rect, view_rect, view_origin = w.RECT(), w.RECT(), w.POINT()
        assert label is not None and label.isVisible()
        assert u.GetWindowRect(int(label.winId()), c.byref(hud_rect))
        assert u.GetClientRect(view_window, c.byref(view_rect))
        assert u.ClientToScreen(view_window, c.byref(view_origin))
        return (hud_rect, abs((hud_rect.left + hud_rect.right) / 2. - view_origin.x - view_rect.right / 2.),
                hud_rect.top - view_origin.y)

    focus = u.GetFocus()
    label = router.hud
    hud_rect, center_error, top = hud_bounds(hwnd)
    label_cursor = w.POINT((hud_rect.left + hud_rect.right) // 2, (hud_rect.top + hud_rect.bottom) // 2)
    check('HUD is large and centred near the top of the hovered viewport',
          label.font().pointSize() == 20 and center_error <= 1 and abs(top - 24 * label.devicePixelRatioF()) <= 1,
          (center_error, top, label.devicePixelRatioF()))
    check('HUD does not take focus or intercept the native viewport hit',
          focus == panel and u.WindowFromPoint(label_cursor) == hwnd,
          (focus, panel, u.WindowFromPoint(label_cursor), hwnd))
    hud_clock = QtCore.QElapsedTimer()
    hud_clock.start()
    check('explicit tap on the same influence refreshes the HUD', intercepted(key))
    while hud_clock.elapsed() < 850:
        wait(25)
    check('HUD remains visible through the first 850 milliseconds', label.isVisible())
    wait(250)
    check('HUD hides after its one-second timeout', not label.isVisible())

    sample_clock = QtCore.QElapsedTimer()
    sample_clock.start()
    samples = []
    original_pick = router.geometry.pick
    def tracked_pick(*args, **kwargs):
        samples.append(sample_clock.elapsed())
        return original_pick(*args, **kwargs)
    def wait_picks(count):
        deadline = sample_clock.elapsed() + 1400
        while len(samples) < count and sample_clock.elapsed() < deadline:
            wait(25)
        assert len(samples) == count, (count, samples, router.held, router.hold_target)
    router.geometry.pick = tracked_pick
    try:
        cursor[0] = pixels[0]
        check('hold key-down is intercepted before native S', queue_key(key, 0x100, 0x001f0001) == 0)
        wait_picks(1)
        cursor[0] = pixels[1]
        for _ in range(12):
            assert queue_key(key, 0x100, 0x401f0001) == 0
        wait_picks(2)
        check('movement while held switches the active influence', current() == 2)
        cursor[0] = pixels[0]
        wait_picks(3)
        gaps = [late - early for early, late in zip(samples, samples[1:])]
        check('held geometry queries are spaced by at least 200 milliseconds', min(gaps) >= 199, gaps)
        report['hold_sample_gaps_ms'] = gaps
        wait(450)
        check('stationary pointer and auto-repeat do not queue extra picks', len(samples) == 3 and current() == 1)
        check('hold release is intercepted', queue_key(key, 0x101, 0xc01f0001) == 0)
        cursor[0] = pixels[1]
        wait(250)
        check('pointer movement after release does not pick', len(samples) == 3 and current() == 1)
    finally:
        router.geometry.pick = original_pick
        if router.held:
            queue_key(key, 0x101, 0xc01f0001)

    unused = rt.boneSys.createBone(pt(-24,-24,0),pt(-24,-24,6),pt(0,1,0))
    pivot = pt(point_a.x, point_a.y, point_a.z - 10)
    priority = rt.boneSys.createBone(pivot, pivot + pt(0,0,6), pt(0,1,0))
    unused.name, priority.name = 'Qz unused slot', 'Qz occluded influence'
    for extension in (unused, priority):
        extension.isHidden = True
        rt.skinOps.addBone(skin, extension, 1, node=obj)
    rt.skinOps.removeBone(skin, 3, node=obj)
    ids = [int(rt.skinOps.GetBoneIDByListID(skin, list_id))
           for list_id in range(1, int(rt.skinOps.GetNumberBones(skin)) + 1)]
    priority_id = next(bone_id for bone_id in ids if rt.skinOps.GetBoneName(skin, bone_id, 1) == priority.name)
    cursor[0] = pixels[0]
    surface = router._surface()
    check('mesh surface at the occluded pivot chooses the original influence',
          original_pick(rt, obj, skin, router._ray(surface)) == 1)
    check('the occluded pivot wins with an earlier Skin bone slot removed',
          intercepted(key) and current() == priority_id and router.hud.text() == priority.name,
          (current(), priority_id, ids, router.hud.text()))
    report['priority_system_bone_id'] = priority_id

    active_index = int(rt.viewport.activeViewport)
    other = next(index for index in range(1, int(rt.viewport.numViews) + 1) if index != active_index)
    rt.viewport.activeViewport = other
    rt.viewport.setType(rt.name('view_persp_user'))
    rt.viewport.activeViewport = active_index
    rt.redrawViews()
    other_hwnd = int(rt.viewport.getHWnd(index=other))
    other_rect = w.RECT()
    assert u.GetClientRect(other_hwnd, c.byref(other_rect))
    other_x, other_y = other_rect.right // 2, other_rect.bottom // 2
    other_point = w.POINT(other_x, other_y)
    assert u.ClientToScreen(other_hwnd, c.byref(other_point))
    cursor[0] = other_point
    u.SetFocus(panel)
    other_surface = router._surface()
    assert other_surface and other_surface[0] == other, (other_surface, other, active_index, u.GetFocus())
    other_ray = router._ray(other_surface)
    if other_ray is None:
        import MaxPlus
        raise AssertionError((other_surface, [(view.IsValid(), view.GetHWnd(), view.IsEnabled())
                                             for view in MaxPlus.ViewportManager.Viewports]))
    priority.pos = other_ray.pos + other_ray.dir * 100.
    rt.skinOps.SelectBone(skin, 1, node=obj)
    check('nonactive perspective viewport picks by its own projected coordinates',
          intercepted(key) and current() == priority_id and int(rt.viewport.activeViewport) == active_index,
          (current(), priority_id, int(rt.viewport.activeViewport)))
    _, center_error, top = hud_bounds(other_hwnd)
    check('nonactive hovered viewport receives the HUD without stealing focus',
          center_error <= 1 and abs(top - 24 * label.devicePixelRatioF()) <= 1 and u.GetFocus() == panel,
          (center_error, top, u.GetFocus()))
    rt.skinOps.SelectBone(skin, 1, node=obj)
    check('priority picks and continuous samples preserve all original weight rows', weights() == original)

    cursor[0]=pixels[2]
    check('scoped background miss consumes key and retains influence',intercepted(key) and current()==1)
    rt.subObjectLevel=0
    check('envelopes off leaves key message intact',native_passed(key))
    rt.subObjectLevel=1
    check('envelopes re-enabled',active_skin(rt)==(obj,skin))
    alternative=rt.Edit_Poly()
    rt.addModifier(obj,alternative)
    rt.modPanel.setCurrentObject(alternative)
    rt.subObjectLevel=1
    cursor[0]=pixels[0]
    check('different modifier at the same sub-object level is not Skin',
          rt.subObjectLevel == 1 and active_skin(rt) is None)
    check('different modifier leaves key message intact',all(native_passed(key) for _ in range(8)))
    rt.deleteModifier(obj,alternative)
    rt.modPanel.setCurrentObject(skin)
    rt.subObjectLevel=1
    cursor[0]=w.POINT(-1,-1)
    check('outside viewport leaves key message intact',native_passed(key))
    cursor[0]=pixels[0]
    from max_actions.user_toolbar import _main_window
    qt_parent=_main_window()
    editor=QtWidgets.QLineEdit(qt_parent)
    editor.setGeometry(25,25,125,25)
    editor.show()
    editor.setFocus()
    edit_hwnd=int(editor.winId())
    u.SetFocus(edit_hwnd)
    check('focused text input leaves key message intact',all(native_passed(key,edit_hwnd) for _ in range(8)))
    editor.close()
    u.SetFocus(panel)
    check('viewport focus restored and picks again',intercepted(key) and current() == 1 and weights() == original)
    # Confirm Max's live action table still binds the default native S.
    import MaxPlus
    matches=[]
    for i in range(1,int(rt.actionMan.numActionTables)+1):
        table=rt.actionMan.getActionTable(i)
        if int(table.id)!=0:
            continue
        main=MaxPlus.ActionManager.GetActionTable(i-1)
        for j in range(main.GetNumActions()):
            action=main.GetAction(j)
            if 'S' in [s.strip() for s in unicode(action.GetShortcutString()).split(',')]:
                matches.append(unicode(action.GetDescriptionText()))
    check('native main UI S assignment survives configuration', matches!=[],matches)
    report['main_ui_S']=matches
    report['native_accelerator_status'] = 'assignment and unmodified delivery verified; physical input not injected'
    if not restart:
        # Close the live hook before Max 2020 clears action module globals.
        old_router = router
        check('disable drops original router before Reload',
              not controller.configure(False, 'S', keyset)['enabled'] and not old_router.handle)
        check('Reload registers picker actions',
              'pick_skin_influence_configure' in server.reload_actions())
        from max_actions import pick_skin_influence as refreshed
        check('re-enable uses fresh picker geometry with the same key',
              refreshed.configure(True, 'S', keyset)['enabled']
              and getattr(sys, refreshed._RUNTIME).geometry is not old_router.geometry)
        check('change to F8 without rewriting native keyset',refreshed.configure(True,'F8',keyset)['key']=='F8')
        router=getattr(sys,refreshed._RUNTIME)
        router._pointer=lambda: w.POINT(cursor[0].x,cursor[0].y)
        check('old S passes immediately when changed',native_passed(ord('S')))
        cursor[0]=pixels[1]
        check('edited F8 invokes the picker',intercepted(0x77) and current()==2)
    else:
        result=controller.configure(False,'S',keyset)
        check('disabling unregisters hook and removes Qz startup file',not result['enabled'] and result['key']=='F8'
              and not os.path.isfile(script) and not hasattr(sys,controller._RUNTIME))
        check('disabled binding is delivered intact',native_passed(0x77))

def run():
    try:
        main()
    except BaseException:
        finish(traceback.format_exc().decode('mbcs','replace'))
    else:
        finish()
QtCore.QTimer.singleShot(700, run)

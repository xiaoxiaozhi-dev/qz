"""Launch two disposable Max 2020 GUIs on an inactive Windows desktop."""
import ctypes as ct
from ctypes import wintypes as win
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


class StartupInfo(ct.Structure):
    _fields_ = [('size', win.DWORD), ('reserved', win.LPWSTR), ('desktop', win.LPWSTR), ('title', win.LPWSTR),
                ('position_size_flags', win.DWORD * 8), ('show', win.WORD), ('reserved_length', win.WORD),
                ('reserved_data', ct.c_void_p), ('std_handles', win.HANDLE * 3)]


class ProcessInfo(ct.Structure):
    _fields_ = [('process', win.HANDLE), ('thread', win.HANDLE), ('pid', win.DWORD), ('tid', win.DWORD)]


def launch(out, maxdir, desktop_name, restart):
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    kernel.CreateProcessW.argtypes = (win.LPCWSTR, win.LPWSTR, ct.c_void_p, ct.c_void_p, win.BOOL, win.DWORD,
                                     ct.c_void_p, win.LPCWSTR, ct.POINTER(StartupInfo), ct.POINTER(ProcessInfo))
    kernel.WaitForSingleObject.argtypes = (win.HANDLE, win.DWORD)
    kernel.TerminateProcess.argtypes = (win.HANDLE, win.UINT)
    kernel.CloseHandle.argtypes = (win.HANDLE,)
    kernel.GetExitCodeProcess.argtypes = (win.HANDLE, ct.POINTER(win.DWORD))
    info, process = StartupInfo(), ProcessInfo()
    info.size = ct.sizeof(info)
    info.desktop = 'WinSta0\\' + desktop_name
    exe = maxdir / '3dsmax.exe'
    log = out / 'system.log'
    previous_size = log.stat().st_size if log.exists() else 0
    args = [str(exe), '-q', '-silent', '-U', 'MAXScript', str(out / 'launch.ms'), '-i', str(out / 'test.ini'),
            '-p', str(out / 'plugins.ini'), '-log', str(log)]
    result = out / ('restart.json' if restart else 'gui.json')
    os.environ.update(QZ_PICK_RESTART='1' if restart else '', QZ_PICK_RESULT=str(result))
    if not kernel.CreateProcessW(str(exe), ct.create_unicode_buffer(subprocess.list2cmdline(args)), None, None,
                                 False, 0, None, str(maxdir), ct.byref(info), ct.byref(process)):
        raise ct.WinError(ct.get_last_error())
    print(f'Isolated desktop {desktop_name}, Max PID {process.pid}', flush=True)
    try:
        if kernel.WaitForSingleObject(process.process, 90000) == 258:
            kernel.TerminateProcess(process.process, 1)
            kernel.WaitForSingleObject(process.process, 10000)
            raise RuntimeError('The isolated Max GUI exceeded the fixture timeout')
        status = win.DWORD()
        kernel.GetExitCodeProcess(process.process, ct.byref(status))
        if not result.is_file():
            raise RuntimeError(f'Max exited with {status.value} before producing {result.name}')
        report = json.loads(result.read_text(encoding='utf-8'))
        pid = f'[{process.pid:05d}]'.encode('ascii')
        output = log.read_bytes()
        # Some Max versions may truncate the -log file on restart.
        current_lines = output[previous_size:].splitlines()
        if not any(pid in line for line in current_lines):
            current_lines = output.splitlines()
        entries = [line for line in current_lines if pid in line]
        wrapper_errors = [line for line in entries if b'MXSWrapperBase' in line]
        report.update(max_pid=process.pid, system_log=str(log), wrapper_errors=len(wrapper_errors))
        report['ok'] = report['ok'] and bool(entries) and not wrapper_errors and status.value == 0
        result.write_text(json.dumps(report, ensure_ascii=True, indent=2), encoding='utf-8')
        print(f'{result.name}: {len(report["checks"])} checks, OK={report["ok"]}, exit={status.value}', flush=True)
        return report['ok']
    finally:
        kernel.CloseHandle(process.thread)
        kernel.CloseHandle(process.process)


def main():
    out = Path(tempfile.mkdtemp(prefix='qz-max-pick-influence-gui-'))
    root = Path(__file__).resolve().parents[1]
    maxdir = Path(r'C:\Program Files\Autodesk\3ds Max 2020')
    fixture = Path(__file__).with_name('max_pick_skin_influence_gui_integration.py')
    directories = {'Additional Macros': 'macros', 'Additional Scripts': 'scripts',
                   'Additional Startup Scripts': 'startup', 'MaxData': 'appdata', 'PlugCFG': 'plugcfg',
                   'PlugCFG_ln': 'plugcfg_ln', 'Additional Icons': 'icons', 'ProjectFolder': 'project',
                   'User Settings': 'settings', 'AutoBackup': 'autoback', 'Temp': 'temp'}
    for subdir in directories.values():
        (out / subdir).mkdir()
    os.environ.update(ADSK_3DSMAX_APPDATA_DIR=str(out / 'appdata'),
                      ADSK_3DSMAX_USERSETTINGS_DIR=str(out / 'settings'),
                      ADSK_3DSMAX_AUTOBACKUP_DIR=str(out / 'autoback'),
                      PYTHONDONTWRITEBYTECODE='1', QZ_PROBE=str(out), QZ_PROJECT=str(root))
    (out / 'test.ini').write_text('[Directories]\n' + '\n'.join(
        key + '=' + str(out / subdir) for key, subdir in directories.items()) +
        '\n[AutoBackup]\nAutoBackupEnabled=0\n', encoding='ascii')
    (out / 'plugins.ini').write_text('[Directories]\nStandard MAX plug-ins=' + str(maxdir / 'stdplugs') + '\n',
                                     encoding='ascii')
    (out / 'launch.ms').write_text('python.ExecuteFile @"' + fixture.as_posix() + '"\n', encoding='ascii')
    user32 = ct.WinDLL('user32', use_last_error=True)
    user32.CreateDesktopW.argtypes = (win.LPCWSTR, win.LPCWSTR, ct.c_void_p, win.DWORD, win.DWORD, ct.c_void_p)
    user32.CreateDesktopW.restype = win.HANDLE
    user32.CloseDesktop.argtypes = (win.HANDLE,)
    desktop_name = 'QzPickMaxFixture' + str(os.getpid())
    desktop = user32.CreateDesktopW(desktop_name, None, None, 0, 0x1ff, None)
    if not desktop:
        raise ct.WinError(ct.get_last_error())
    print(out, flush=True)
    try:
        return 0 if launch(out, maxdir, desktop_name, False) and launch(out, maxdir, desktop_name, True) else 1
    finally:
        user32.CloseDesktop(desktop)


if __name__ == '__main__':
    sys.exit(main())

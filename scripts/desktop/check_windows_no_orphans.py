# SPDX-License-Identifier: Apache-2.0
"""Windows G10 smoke check: hard-kill the desktop app and assert no Python sidecar survives >5 s.

Identifies sidecars by (pid, Win32 FILETIME creation time) via kernel32
Toolhelp32 + GetProcessTimes (no WMI, no PID-only matching, no tree kill).
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Any

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
MAX_PATH = 260


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * MAX_PATH),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


def _filetime_to_int(ft: FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def _process_creation_if_alive(kernel32: Any, pid: int) -> int | None:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        creation = FILETIME()
        exit_time = FILETIME()
        kernel = FILETIME()
        user = FILETIME()
        ok = kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
        if not ok:
            return None
        if _filetime_to_int(exit_time) != 0:
            return None
        return _filetime_to_int(creation)
    finally:
        kernel32.CloseHandle(handle)


def _python_children(kernel32: Any, parent_pid: int) -> list[tuple[int, int]]:
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        raise OSError("CreateToolhelp32Snapshot failed")
    children: list[tuple[int, int]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return children
        while True:
            if entry.th32ParentProcessID == parent_pid:
                exe_name = entry.szExeFile.lower()
                if exe_name.startswith("python"):
                    pid = int(entry.th32ProcessID)
                    ct = _process_creation_if_alive(kernel32, pid)
                    if ct is not None:
                        children.append((pid, ct))
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return children


def main() -> int:
    if sys.platform != "win32":
        print("check_windows_no_orphans.py is Windows-only", file=sys.stderr)
        return 2
    if len(sys.argv) != 2:
        print("usage: check_windows_no_orphans.py <app_pid>", file=sys.stderr)
        return 2

    app_pid = int(sys.argv[1])
    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]

    sidecars = _python_children(kernel32, app_pid)
    if not sidecars:
        print(
            f"G10 check failed: no Python sidecar child found under app pid {app_pid}",
            file=sys.stderr,
        )
        return 1

    app_handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, app_pid)
    if not app_handle:
        print(
            f"G10 check failed: OpenProcess(PROCESS_TERMINATE) failed for app pid {app_pid}",
            file=sys.stderr,
        )
        return 1
    try:
        if not kernel32.TerminateProcess(app_handle, 1):
            print(
                f"G10 check failed: TerminateProcess failed for app pid {app_pid}",
                file=sys.stderr,
            )
            return 1
    finally:
        kernel32.CloseHandle(app_handle)

    deadline = time.monotonic() + 5.0
    alive: list[int] = []
    while time.monotonic() < deadline:
        alive = []
        for pid, recorded_ct in sidecars:
            cur_ct = _process_creation_if_alive(kernel32, pid)
            if cur_ct is not None and cur_ct == recorded_ct:
                alive.append(pid)
        if not alive:
            pids_str = ",".join(str(p) for p, _ in sidecars)
            print(
                f"NO_ORPHANS_VERIFIED: os=windows app_pid={app_pid} "
                f"sidecars={pids_str} gone_within_5s=true"
            )
            return 0
        time.sleep(0.1)

    print(
        f"G10 check failed: sidecar orphan(s) survived >5s after "
        f"TerminateProcess({app_pid}): {alive}",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

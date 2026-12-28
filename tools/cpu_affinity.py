"""Keep heavy check jobs off logical CPU 0. Child processes inherit the affinity, so the entry point of a
check run calls avoid_cpu0() once. Stdlib only."""
import os
import sys


def avoid_cpu0() -> None:
    """Drop CPU 0 from this process's affinity mask. Does nothing if it is the only CPU left or if
    anything fails; never raises."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.argtypes = []
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            mask_p = ctypes.POINTER(ctypes.c_size_t)   # DWORD_PTR
            k32.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, mask_p, mask_p]
            k32.GetProcessAffinityMask.restype = wintypes.BOOL
            k32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
            k32.SetProcessAffinityMask.restype = wintypes.BOOL
            me = k32.GetCurrentProcess()
            mine, system = ctypes.c_size_t(), ctypes.c_size_t()
            if k32.GetProcessAffinityMask(me, ctypes.byref(mine), ctypes.byref(system)) and mine.value & ~1:
                k32.SetProcessAffinityMask(me, mine.value & ~1)
        else:
            rest = os.sched_getaffinity(0) - {0}
            if rest:
                os.sched_setaffinity(0, rest)
    except Exception:  # noqa: BLE001 -- an optimisation: a check run must not fail over it
        pass

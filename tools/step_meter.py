"""Wall time and peak memory of one step of a data check, said in its log."""
from __future__ import annotations

import contextlib
import os
import threading
import time


def tree_gb() -> float:
    """Private bytes of this process and everything it started (Windows)."""
    import ctypes
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("ppid", w.DWORD), ("priority", ctypes.c_long),
                    ("flags", w.DWORD), ("exe", ctypes.c_char * 260)]

    class Memory(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("faults", w.DWORD), ("sizes", ctypes.c_size_t * 9)]  # the last: private

    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = k.OpenProcess.restype = w.HANDLE
    k.Process32First.argtypes = k.Process32Next.argtypes = [w.HANDLE, ctypes.c_void_p]
    k.K32GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD]
    k.CloseHandle.argtypes = [w.HANDLE]
    snap, entry, parents = k.CreateToolhelp32Snapshot(2, 0), Entry(size=ctypes.sizeof(Entry)), {}
    ok = k.Process32First(snap, ctypes.byref(entry))
    while ok:
        parents[entry.pid] = entry.ppid
        ok = k.Process32Next(snap, ctypes.byref(entry))
    k.CloseHandle(snap)
    mine, more = set(), {os.getpid()}
    while more:
        mine |= more
        more = {p for p, q in parents.items() if q in mine} - mine
    total = 0
    for pid in mine:
        handle = k.OpenProcess(0x1000, False, pid)
        if handle:
            memory = Memory(cb=ctypes.sizeof(Memory))
            if k.K32GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
                total += memory.sizes[8]
            k.CloseHandle(handle)
    return total / 2**30


def _sample() -> float | None:
    try:
        return tree_gb()
    except Exception:  # noqa: BLE001 - a number for the log: it must never stop a check
        return None


@contextlib.contextmanager
def step(say, name: str, every: float = 1.0):
    """Says how long the block took and the most memory this process tree held in it (sampled)."""
    seen, done = [_sample()], threading.Event()

    def sample():
        while not done.wait(every):
            seen.append(_sample())

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    began = time.perf_counter()
    try:
        yield
    finally:
        seconds = time.perf_counter() - began
        done.set()
        thread.join()
        seen.append(_sample())
        peak = max((x for x in seen if x is not None), default=None)
        say(f"step {name}: {seconds:.1f} s, peak {'unknown' if peak is None else f'{peak:.2f} GB'}")

"""Own Tor and its transport children as one Windows process job."""
import ctypes
from ctypes import wintypes
import os


class _BasicLimits(ctypes.Structure):
    """Native JOBOBJECT_BASIC_LIMIT_INFORMATION layout on Windows x64."""
    _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                ('flags', wintypes.DWORD), ('minimum_set', ctypes.c_size_t),
                ('maximum_set', ctypes.c_size_t), ('active_processes', wintypes.DWORD),
                ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]


class _IOCounters(ctypes.Structure):
    """Native IO_COUNTERS layout used by extended job limits."""
    _fields_ = [(name, ctypes.c_ulonglong) for name in ('read_ops', 'write_ops', 'other_ops',
                                                     'read_bytes', 'write_bytes', 'other_bytes')]


class _ExtendedLimits(ctypes.Structure):
    """Native extended job limits with kill-on-close enabled by the owner."""
    _fields_ = [('basic', _BasicLimits), ('io', _IOCounters),
                ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                ('peak_process_memory', ctypes.c_size_t), ('peak_job_memory', ctypes.c_size_t)]


class ProcessJob:
    """Terminate the owned process tree when its sole job handle is closed."""
    def __init__(self, process):
        """Assign a newly started asyncio subprocess to a non-inherited job."""
        self.handle = None
        if os.name != 'nt':
            return
        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        self.api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = self.api.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        # asyncio exposes the stdlib Popen through this transport extension.
        popen = process._transport.get_extra_info('subprocess')
        if (not self.api.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                or not self.api.AssignProcessToJobObject(handle, int(popen._handle))):
            error = ctypes.WinError(ctypes.get_last_error())
            self.api.CloseHandle(handle)
            raise error
        self.handle = handle

    def close(self):
        """Release the native job handle and terminate any remaining children."""
        if self.handle is not None:
            self.api.CloseHandle(self.handle)
            self.handle = None

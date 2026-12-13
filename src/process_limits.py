"""对子进程施加操作系统内存限制；设置失败时拒绝执行查询。"""

import os

_PROC_STATM_PATH = "/proc/self/statm"
try:
    _PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
except (AttributeError, OSError, ValueError):
    _PAGE_SIZE = 4096


def _is_windows():
    return os.name == "nt"


def _virtual_memory_bytes():
    """返回当前进程虚拟地址空间字节数；无法测量时返回 None，由调用方失败关闭。"""
    try:
        with open(_PROC_STATM_PATH, "r", encoding="ascii") as handle:
            pages = int(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    if pages <= 0:
        return None
    return pages * _PAGE_SIZE


def _limit_posix_memory(byte_limit):
    """以当前虚拟地址空间为基线，只允许多分配 byte_limit 字节。

    spawn 子进程进入本函数前已导入 pandas 等依赖，Linux 上其虚拟地址空间
    通常已经超过固定 1 GB；若直接把 RLIMIT_AS 设为绝对 1 GB，后续的模块
    导入和任何内存分配都会失败。相对基线既跨平台一致，也仍把查询可增长的
    空间锁在 byte_limit 内，软硬上限一并锁定，不提供解除限制的途径。
    """
    import resource

    baseline = _virtual_memory_bytes()
    if baseline is None:
        raise OSError("无法测量查询进程虚拟内存基线，拒绝执行查询。")
    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    ceiling = baseline + byte_limit
    if hard != resource.RLIM_INFINITY and hard < ceiling:
        ceiling = hard
    if ceiling <= baseline:
        raise OSError("查询进程可用虚拟地址空间不足，拒绝执行查询。")
    resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
    return None


def limit_process_memory(megabytes: int):
    """Windows 限制进程提交内存；POSIX 在虚拟地址空间基线上限制可增长量。

    返回需要保留到进程结束的句柄（POSIX 无句柄）。参数非法、基线不可测、
    已有硬限制不足或系统调用失败一律抛异常，由 sql_analysis._worker 转成
    拒绝执行，绝不降级为无限制运行。
    """
    if not isinstance(megabytes, int) or isinstance(megabytes, bool) or megabytes <= 0:
        raise OSError("查询内存限制参数无效，拒绝执行查询。")
    byte_limit = megabytes * 1024 * 1024
    if not _is_windows():
        return _limit_posix_memory(byte_limit)

    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IOCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits), ("IoInfo", IOCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise OSError("无法创建查询内存限制。")
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    limits.ProcessMemoryLimit = byte_limit
    if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        kernel.CloseHandle(handle)
        raise OSError("无法配置查询内存限制。")
    if not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
        kernel.CloseHandle(handle)
        raise OSError("无法应用查询内存限制。")
    # 不提前关闭句柄，保持 Job Object 生效，进程退出后由操作系统回收。
    return handle

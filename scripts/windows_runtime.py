"""Windows-only process jobs and ACL-protected local named-pipe IPC."""

from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from ctypes import wintypes
from typing import Any, Callable

CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_NOWAIT = 0x00000001
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255
ERROR_PIPE_CONNECTED = 535
ERROR_PIPE_LISTENING = 536
ERROR_NO_DATA = 232
ERROR_BROKEN_PIPE = 109
ERROR_MORE_DATA = 234
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
THREAD_SUSPEND_RESUME = 0x0002
TH32CS_SNAPTHREAD = 0x00000004
TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS = 1
SDDL_REVISION_1 = 1
PIPE_REQUEST_LIMIT = 65_536
PIPE_IO_TIMEOUT_SECONDS = 8.0


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_ulonglong)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]


class _TokenUser(ctypes.Structure):
    _fields_ = [("User", _SidAndAttributes)]


class _ThreadEntry32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", wintypes.LONG),
        ("tpDeltaPri", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
    ]


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _windows_apis() -> tuple[Any, Any]:
    if os.name != "nt":
        raise OSError("Windows process and named-pipe APIs are required")
    return ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL(
        "advapi32", use_last_error=True
    )


def _configure_io_apis(kernel32: Any) -> None:
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL


def _raise_last_error(message: str) -> None:
    error = ctypes.get_last_error()
    raise OSError(error, f"{message} (Windows error {error})")


class WindowsJob:
    """Own a Windows Job Object configured to terminate members on close."""

    def __init__(self) -> None:
        kernel32, _ = _windows_apis()
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32 = kernel32
        self.handle = kernel32.CreateJobObjectW(None, None)
        if not self.handle:
            _raise_last_error("Could not create a Windows Job Object")
        limits = _ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            self.handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            error = ctypes.get_last_error()
            self.close()
            raise OSError(
                error, f"Could not configure the Windows Job Object (Windows error {error})"
            )

    def assign_suspended_process(self, process: Any) -> None:
        self._kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        process_handle = wintypes.HANDLE(int(process._handle))
        if not self._kernel32.AssignProcessToJobObject(self.handle, process_handle):
            _raise_last_error("Could not assign the owned process to its Job Object")

    def contains_process(self, process_handle: wintypes.HANDLE) -> bool:
        self._kernel32.IsProcessInJob.argtypes = [
            wintypes.HANDLE,
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.BOOL),
        ]
        self._kernel32.IsProcessInJob.restype = wintypes.BOOL
        result = wintypes.BOOL()
        if not self._kernel32.IsProcessInJob(process_handle, self.handle, ctypes.byref(result)):
            return False
        return bool(result.value)

    def close(self) -> None:
        handle = getattr(self, "handle", None)
        if handle:
            self.handle = None
            if not self._kernel32.CloseHandle(handle):
                _raise_last_error("Could not close the owned Windows Job Object")


def start_owned_process(
    job: WindowsJob,
    command: list[str],
    *,
    on_suspended: Callable[[Any], None] | None = None,
    **kwargs: Any,
) -> Any:
    """Create suspended, assign before children can spawn, then resume."""
    if os.name != "nt":
        raise OSError("Owned process startup is supported only on Windows")
    import subprocess

    flags = int(kwargs.pop("creationflags", 0)) | CREATE_SUSPENDED
    process = subprocess.Popen(command, creationflags=flags, shell=False, **kwargs)
    try:
        job.assign_suspended_process(process)
        if on_suspended is not None:
            on_suspended(process)
        kernel32, _ = _windows_apis()
        thread_handle = _open_primary_thread(kernel32, process.pid)
        kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel32.ResumeThread.restype = wintypes.DWORD
        try:
            previous_suspend_count = kernel32.ResumeThread(thread_handle)
            if previous_suspend_count == 0xFFFFFFFF:
                _raise_last_error("Could not resume the owned process")
            if previous_suspend_count != 1:
                raise RuntimeError("Owned process had an unexpected suspended-thread state")
        finally:
            kernel32.CloseHandle(thread_handle)
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        raise
    return process


def _open_primary_thread(kernel32: Any, process_id: int) -> wintypes.HANDLE:
    """Find the only thread in a newly created, still-suspended process."""
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ThreadEntry32)]
    kernel32.Thread32First.restype = wintypes.BOOL
    kernel32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ThreadEntry32)]
    kernel32.Thread32Next.restype = wintypes.BOOL
    kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenThread.restype = wintypes.HANDLE
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        _raise_last_error("Could not inspect the suspended process thread")
    try:
        entry = _ThreadEntry32()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while found:
            if entry.th32OwnerProcessID == process_id:
                handle = kernel32.OpenThread(THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if not handle:
                    _raise_last_error("Could not open the suspended process thread")
                return handle
            found = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
        _raise_last_error("Could not find the suspended process thread")
    finally:
        kernel32.CloseHandle(snapshot)


def _parent_process_id(kernel32: Any, process_id: int) -> int | None:
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        _raise_last_error("Could not inspect the provisioner process ancestry")
    try:
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            if entry.th32ProcessID == process_id:
                return int(entry.th32ParentProcessID)
            found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return None
    finally:
        kernel32.CloseHandle(snapshot)


def _current_user_sid(advapi32: Any, kernel32: Any) -> str:
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    kernel32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not kernel32.OpenProcessToken(
        kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)
    ):
        _raise_last_error("Could not read the current Windows user SID")
    try:
        needed = wintypes.DWORD()
        advapi32.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(needed))
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(
            token, TOKEN_USER_CLASS, buffer, needed.value, ctypes.byref(needed)
        ):
            _raise_last_error("Could not read the current Windows user SID")
        token_user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
        sid_string = wintypes.LPWSTR()
        advapi32.ConvertSidToStringSidW.argtypes = [
            wintypes.LPVOID,
            ctypes.POINTER(wintypes.LPWSTR),
        ]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        if not advapi32.ConvertSidToStringSidW(token_user.User.Sid, ctypes.byref(sid_string)):
            _raise_last_error("Could not format the current Windows user SID")
        try:
            return sid_string.value
        finally:
            kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
            kernel32.LocalFree.restype = wintypes.HLOCAL
            kernel32.LocalFree(sid_string)
    finally:
        kernel32.CloseHandle(token)


def _pipe_security_attributes(advapi32: Any, kernel32: Any) -> tuple[_SecurityAttributes, Any]:
    sid = _current_user_sid(advapi32, kernel32)
    descriptor = wintypes.LPVOID()
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    # Set the object owner and grant access only to that user and SYSTEM.
    sddl = f"O:{sid}D:P(A;;GA;;;SY)(A;;GA;;;{sid})"
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        _raise_last_error("Could not create the named-pipe access policy")
    attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
    return attributes, descriptor


def send_named_pipe_message(
    pipe_name: str, message: dict[str, Any], timeout: float = 8.0
) -> dict[str, Any]:
    """Exchange one bounded newline-delimited JSON message with a local pipe."""
    kernel32, _ = _windows_apis()
    _configure_io_apis(kernel32)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    kernel32.WaitNamedPipeW.restype = wintypes.BOOL
    deadline = time.monotonic() + timeout
    handle = wintypes.HANDLE(-1).value
    last_error = 0
    while time.monotonic() < deadline:
        handle = kernel32.CreateFileW(
            pipe_name,
            GENERIC_READ | GENERIC_WRITE,
            0,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if handle != wintypes.HANDLE(-1).value:
            break
        last_error = ctypes.get_last_error()
        kernel32.WaitNamedPipeW(pipe_name, 100)
    if handle == wintypes.HANDLE(-1).value:
        raise TimeoutError(f"Local test IPC was unavailable (Windows error {last_error})")
    try:
        kernel32.SetNamedPipeHandleState.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
            wintypes.LPVOID,
        ]
        kernel32.SetNamedPipeHandleState.restype = wintypes.BOOL
        mode = wintypes.DWORD(PIPE_READMODE_BYTE | PIPE_NOWAIT)
        if not kernel32.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None):
            _raise_last_error("Could not configure local test IPC")
        payload = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(payload) > PIPE_REQUEST_LIMIT:
            raise ValueError("Local test IPC message exceeded its size limit")
        _write_pipe(kernel32, handle, payload, deadline)
        response = _read_pipe_line(kernel32, handle, min(deadline, time.monotonic() + timeout))
        result = json.loads(response.decode("utf-8"))
        _write_pipe(
            kernel32,
            handle,
            b'{"ack":true}\n',
            time.monotonic() + timeout,
        )
        return result
    finally:
        kernel32.CloseHandle(handle)


def _write_pipe(kernel32: Any, handle: Any, payload: bytes, deadline: float) -> None:
    offset = 0
    while offset < len(payload):
        written = wintypes.DWORD()
        chunk = payload[offset : offset + 4096]
        buffer = ctypes.create_string_buffer(chunk)
        if kernel32.WriteFile(handle, buffer, len(chunk), ctypes.byref(written), None):
            offset += written.value
            continue
        error = ctypes.get_last_error()
        if error not in (ERROR_NO_DATA,):
            _raise_last_error("Could not write local test IPC message")
        if time.monotonic() >= deadline:
            raise TimeoutError("Local test IPC write timed out")
        time.sleep(0.01)


def _read_pipe_line(kernel32: Any, handle: Any, deadline: float) -> bytes:
    result = bytearray()
    while b"\n" not in result and len(result) <= PIPE_REQUEST_LIMIT:
        buffer = ctypes.create_string_buffer(4096)
        read = wintypes.DWORD()
        ok = kernel32.ReadFile(handle, buffer, len(buffer) - 1, ctypes.byref(read), None)
        if ok or ctypes.get_last_error() == ERROR_MORE_DATA:
            result.extend(buffer.raw[: read.value])
            continue
        error = ctypes.get_last_error()
        if error == ERROR_BROKEN_PIPE:
            break
        if error != ERROR_NO_DATA:
            _raise_last_error("Could not read local test IPC response")
        if time.monotonic() >= deadline:
            raise TimeoutError("Local test IPC response timed out")
        time.sleep(0.01)
    if b"\n" not in result or len(result) > PIPE_REQUEST_LIMIT:
        raise ValueError("Invalid local test IPC response")
    return bytes(result).split(b"\n", 1)[0]


class WindowsNamedPipeServer:
    """Local-only pipe with current-user ACL and Job Object client checks."""

    def __init__(
        self,
        pipe_name: str,
        handler: Callable[[dict[str, Any], int, str], dict[str, Any]],
        *,
        e2e_job: WindowsJob,
        provisioner_job: WindowsJob,
        expected_node_image: str,
        expected_provisioner_image: str,
    ) -> None:
        self.pipe_name = pipe_name
        self.handler = handler
        self.e2e_job = e2e_job
        self.provisioner_job = provisioner_job
        self.expected_node_image = os.path.normcase(os.path.abspath(expected_node_image))
        self.expected_provisioner_image = os.path.normcase(
            os.path.abspath(expected_provisioner_image)
        )
        self.provisioner_pid: int | None = None
        self.stopping = threading.Event()
        self.ready = threading.Event()
        self.startup_failed = False
        self.startup_error_code: int | None = None
        self.runtime_error_code: int | None = None
        self.connection_error_code: int | None = None
        self.last_client_auth: tuple[bool, bool, bool, bool] | None = None
        self.last_client_pid: int | None = None
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self._handle_lock = threading.Lock()
        self._active_handle: Any = None

    def set_provisioner(self, pid: int) -> None:
        self.provisioner_pid = pid

    def start(self) -> None:
        self.thread.start()
        if not self.ready.wait(5):
            self.close()
            raise RuntimeError("Restricted local IPC failed to start")
        if self.startup_failed:
            self.close()
            raise RuntimeError(
                f"Restricted local IPC failed to start (Windows error {self.startup_error_code})."
            )

    def close(self) -> None:
        self.stopping.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=PIPE_IO_TIMEOUT_SECONDS + 2)
            if self.thread.is_alive():
                raise RuntimeError("Local IPC server did not stop within its bound")

    def _serve(self) -> None:
        kernel32 = None
        descriptor = None
        try:
            kernel32, advapi32 = _windows_apis()
            _configure_io_apis(kernel32)
            kernel32.CreateNamedPipeW.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(_SecurityAttributes),
            ]
            kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
            kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
            kernel32.ConnectNamedPipe.restype = wintypes.BOOL
            kernel32.GetNamedPipeClientProcessId.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.ULONG),
            ]
            kernel32.GetNamedPipeClientProcessId.restype = wintypes.BOOL
            kernel32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
            kernel32.DisconnectNamedPipe.restype = wintypes.BOOL
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            security, descriptor = _pipe_security_attributes(advapi32, kernel32)
            while not self.stopping.is_set():
                handle = kernel32.CreateNamedPipeW(
                    self.pipe_name,
                    PIPE_ACCESS_DUPLEX,
                    PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_NOWAIT | PIPE_REJECT_REMOTE_CLIENTS,
                    PIPE_UNLIMITED_INSTANCES,
                    65_536,
                    65_536,
                    0,
                    ctypes.byref(security),
                )
                if handle == wintypes.HANDLE(-1).value:
                    _raise_last_error("Could not create the restricted local IPC pipe")
                self.ready.set()
                with self._handle_lock:
                    self._active_handle = handle
                try:
                    if not self._connect(kernel32, handle):
                        continue
                    self._serve_connection(kernel32, handle)
                finally:
                    kernel32.DisconnectNamedPipe(handle)
                    kernel32.CloseHandle(handle)
                    with self._handle_lock:
                        self._active_handle = None
        except Exception as error:
            self.startup_failed = not self.ready.is_set()
            self.startup_error_code = getattr(error, "winerror", None) or getattr(
                error, "errno", None
            )
            self.runtime_error_code = self.startup_error_code or ctypes.get_last_error()
            self.ready.set()
        finally:
            if descriptor is not None and kernel32 is not None:
                kernel32.LocalFree(descriptor)

    def _connect(self, kernel32: Any, handle: Any) -> bool:
        while not self.stopping.is_set():
            if kernel32.ConnectNamedPipe(handle, None):
                return True
            error = ctypes.get_last_error()
            if error == ERROR_PIPE_CONNECTED:
                return True
            if error != ERROR_PIPE_LISTENING:
                _raise_last_error("Could not accept local test IPC client")
            time.sleep(0.01)
        return False

    def _serve_connection(self, kernel32: Any, handle: Any) -> None:
        try:
            request = _read_pipe_line(kernel32, handle, time.monotonic() + PIPE_IO_TIMEOUT_SECONDS)
            value = json.loads(request.decode("utf-8"))
        except Exception as error:
            self.connection_error_code = getattr(error, "winerror", None) or getattr(
                error, "errno", None
            )
            self._write_rejection(kernel32, handle)
            return
        if not isinstance(value, dict):
            self._write_rejection(kernel32, handle)
            return
        pid = wintypes.ULONG()
        if not kernel32.GetNamedPipeClientProcessId(handle, ctypes.byref(pid)):
            self._write_rejection(kernel32, handle)
            return
        client_handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not client_handle:
            self._write_rejection(kernel32, handle)
            return
        try:
            image_buffer = ctypes.create_unicode_buffer(32_768)
            image_size = wintypes.DWORD(len(image_buffer))
            if not kernel32.QueryFullProcessImageNameW(
                client_handle, 0, image_buffer, ctypes.byref(image_size)
            ):
                self._write_rejection(kernel32, handle)
                return
            image = os.path.normcase(os.path.abspath(image_buffer.value))
            in_e2e_job = self.e2e_job.contains_process(client_handle)
            in_provisioner_job = self.provisioner_job.contains_process(client_handle)
            parent_id = _parent_process_id(kernel32, int(pid.value))
            self.last_client_pid = int(pid.value)
            self.last_client_auth = (
                in_e2e_job,
                in_provisioner_job,
                parent_id == self.provisioner_pid,
                image == self.expected_node_image,
            )
            if not (
                (in_e2e_job and image == self.expected_node_image)
                or (
                    in_provisioner_job
                    and parent_id == self.provisioner_pid
                    and image == self.expected_provisioner_image
                )
            ):
                self._write_rejection(kernel32, handle)
                return
            role = "provisioner" if in_provisioner_job else "playwright"
            response = self.handler(value, int(pid.value), role)
            payload = json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n"
            if len(payload) > PIPE_REQUEST_LIMIT:
                payload = b'{"ok":false}\n'
            self._send_response(kernel32, handle, payload)
        except Exception:
            self._write_rejection(kernel32, handle)
        finally:
            kernel32.CloseHandle(client_handle)

    def _write_rejection(self, kernel32: Any, handle: Any) -> None:
        try:
            self._send_response(kernel32, handle, b'{"ok":false}\n')
        except OSError as error:
            self.connection_error_code = getattr(error, "winerror", None) or getattr(
                error, "errno", None
            )

    @staticmethod
    def _send_response(kernel32: Any, handle: Any, payload: bytes) -> None:
        _write_pipe(kernel32, handle, payload, time.monotonic() + PIPE_IO_TIMEOUT_SECONDS)
        acknowledgement = _read_pipe_line(
            kernel32, handle, time.monotonic() + PIPE_IO_TIMEOUT_SECONDS
        )
        if acknowledgement != b'{"ack":true}':
            raise ValueError("Invalid local IPC acknowledgement")

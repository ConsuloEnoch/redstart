"""Windows kernel handles used by the library maintenance gate."""
import ctypes as ct
from ctypes import wintypes as wt
from contextlib import contextmanager


class SecurityAttributes(ct.Structure):
    _fields_ = [("length", wt.DWORD), ("descriptor", wt.LPVOID), ("inherit", wt.BOOL)]


class WindowsGate:
    def __init__(self):
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        security = ct.WinDLL("advapi32", use_last_error=True)
        pointer = ct.POINTER

        def bind(module, name, result, *arguments):
            fn = getattr(module, name)
            fn.argtypes, fn.restype = list(arguments), result
            return fn

        self.close = bind(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
        self.wait = bind(kernel, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
        self._release = bind(kernel, "ReleaseMutex", wt.BOOL, wt.HANDLE)
        self._mutex = bind(kernel, "CreateMutexW", wt.HANDLE, pointer(SecurityAttributes), wt.BOOL, wt.LPCWSTR)
        self._event = bind(kernel, "CreateEventW", wt.HANDLE, pointer(SecurityAttributes), wt.BOOL, wt.BOOL, wt.LPCWSTR)
        self._open_event = bind(kernel, "OpenEventW", wt.HANDLE, wt.DWORD, wt.BOOL, wt.LPCWSTR)
        self._file = bind(kernel, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD,
                          wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
        self.final_path = bind(kernel, "GetFinalPathNameByHandleW", wt.DWORD, wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD)
        self.free = bind(kernel, "LocalFree", wt.HANDLE, wt.HANDLE)
        self.make_sd = bind(security, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                            wt.BOOL, wt.LPCWSTR, wt.DWORD, pointer(wt.LPVOID), pointer(wt.DWORD))
        process = bind(kernel, "GetCurrentProcess", wt.HANDLE)
        open_token = bind(security, "OpenProcessToken", wt.BOOL, wt.HANDLE, wt.DWORD, pointer(wt.HANDLE))
        info = bind(security, "GetTokenInformation", wt.BOOL, wt.HANDLE, ct.c_int, wt.LPVOID,
                    wt.DWORD, pointer(wt.DWORD))
        to_string = bind(security, "ConvertSidToStringSidW", wt.BOOL, wt.LPVOID, pointer(wt.LPWSTR))
        token = wt.HANDLE()
        if not open_token(process(), 8, ct.byref(token)):
            self.fail()
        try:
            length = wt.DWORD()
            info(token, 1, None, 0, ct.byref(length))
            data = ct.create_string_buffer(length.value)
            if not info(token, 1, data, len(data), ct.byref(length)):
                self.fail()
            sid = wt.LPWSTR()
            if not to_string(ct.c_void_p.from_buffer(data).value, ct.byref(sid)):
                self.fail()
            try:
                self.sid = sid.value
            finally:
                self.free(ct.cast(sid, wt.LPVOID))
        finally:
            self.close(token)

    @staticmethod
    def fail():
        raise ct.WinError(ct.get_last_error())

    @contextmanager
    def attributes(self):
        descriptor = wt.LPVOID()
        if not self.make_sd(f"D:P(A;;GA;;;{self.sid})", 1, ct.byref(descriptor), None):
            self.fail()
        try:
            yield ct.byref(SecurityAttributes(ct.sizeof(SecurityAttributes), descriptor, False))
        finally:
            self.free(descriptor)

    @contextmanager
    def mutex(self, name):
        with self.attributes() as attr:
            handle = self._mutex(attr, False, name)
        if not handle:
            self.fail()
        try:
            yield handle
        finally:
            self.close(handle)

    def ticket(self, name):
        with self.attributes() as attr:
            handle = self._event(attr, True, False, name)
        if not handle:
            self.fail()
        return handle

    def occupied(self, name):
        handle = self._open_event(0x100000, False, name)
        if handle:
            self.close(handle)
            return True
        if ct.get_last_error() != 2:
            self.fail()
        return False

    def release(self, handle):
        if not self._release(handle):
            self.fail()

    def open_path(self, path, *, share=7, read=False):
        handle = self._file(str(path), 0x80000000 if read else 0, share, None, 3, 0x02000000, None)
        if handle == ct.c_void_p(-1).value:
            self.fail()
        return handle

from __future__ import annotations

import base64
import ctypes
import sys


_PREFIX = "dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class SecretError(RuntimeError):
    pass


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _crypt32():
    library = ctypes.WinDLL("crypt32", use_last_error=True)
    library.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.c_wchar_p, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_DataBlob),
    ]
    library.CryptProtectData.restype = ctypes.c_int
    library.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_ulong, ctypes.POINTER(_DataBlob),
    ]
    library.CryptUnprotectData.restype = ctypes.c_int
    return library


def protect_secret(value: str) -> str:
    if not value:
        return ""
    if sys.platform != "win32":
        raise SecretError("credential protection requires Windows DPAPI")
    raw = value.encode("utf-8")
    buffer = ctypes.create_string_buffer(raw, len(raw))
    source = _DataBlob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    protected = _DataBlob()
    try:
        library = _crypt32()
        if not library.CryptProtectData(
                ctypes.byref(source), None, None, None, None,
                _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(protected)):
            raise SecretError("credential protection failed")
        return _PREFIX + base64.b64encode(
            ctypes.string_at(protected.pbData, protected.cbData)).decode("ascii")
    except SecretError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
        raise SecretError("credential protection failed") from exc
    finally:
        if protected.pbData:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.LocalFree.restype = ctypes.c_void_p
            kernel32.LocalFree(protected.pbData)


def unprotect_secret(value: str) -> str:
    if not value:
        return ""
    if not value.startswith(_PREFIX):
        raise SecretError("credential unprotection failed")
    if sys.platform != "win32":
        raise SecretError("protected credentials require Windows")
    try:
        raw = base64.b64decode(value[len(_PREFIX):], validate=True)
        if not raw:
            raise ValueError("empty protected value")
        buffer = ctypes.create_string_buffer(raw, len(raw))
        source = _DataBlob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
        protected = _DataBlob()
        library = _crypt32()
        if not library.CryptUnprotectData(
                ctypes.byref(source), None, None, None, None,
                _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(protected)):
            raise SecretError("credential unprotection failed")
        return ctypes.string_at(protected.pbData, protected.cbData).decode("utf-8")
    except SecretError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, UnicodeDecodeError) as exc:
        raise SecretError("credential unprotection failed") from exc
    finally:
        if "protected" in locals() and protected.pbData:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.LocalFree.restype = ctypes.c_void_p
            kernel32.LocalFree(protected.pbData)

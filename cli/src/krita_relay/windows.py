"""Windows-only local IPC and private-directory checks for the CLI."""
from __future__ import annotations

from contextlib import suppress
import math
from pathlib import Path
import stat

import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32security as security
import winerror


def _token_sids():
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user = security.GetTokenInformation(token, security.TokenUser)[0]
        return user, security.GetTokenInformation(token, security.TokenOwner)
    finally:
        token.Close()


def check_private_path(path: Path) -> None:
    """Accept the current user's private ACL, including Python's mkdir(0700) ACL."""
    if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PermissionError(f"Unexpected reparse point in private path: {path}")
    try:
        user, default_owner = _token_sids()
        admins = security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid, None)
        info = security.GetFileSecurity(
            str(path), security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
        owner = info.GetSecurityDescriptorOwner()
        acl = info.GetSecurityDescriptorDacl()
        # Elevated tokens can create files owned by BUILTIN\Administrators.
        # Accept that group only when it is this process's default owner.
        if acl is None or (owner != user and not (owner == admins == default_owner)):
            raise PermissionError(f"Expected private permissions and ownership for {path}")
        trusted = (
            user,
            security.CreateWellKnownSid(security.WinLocalSystemSid, None),
            admins,
            security.ConvertStringSidToSid("S-1-3-4"),  # OWNER RIGHTS
        )
        for index in range(acl.GetAceCount()):
            ace = acl.GetAce(index)
            kind, _ = ace[0]
            if kind == security.ACCESS_DENIED_ACE_TYPE:
                continue
            if kind != security.ACCESS_ALLOWED_ACE_TYPE or ace[2] not in trusted:
                raise PermissionError(f"Expected private permissions for {path}, check its Windows ACL")
    except pywintypes.error as exc:
        raise OSError(f"Cannot read Windows permissions for {path}: {exc}") from None


class NamedPipe:
    """One local Qt byte stream. Only one I/O operation is outstanding at a time."""

    def __init__(self, address: str):
        prefix = "\\\\.\\pipe\\krita-relay-"
        name = address[len(prefix):] if isinstance(address, str) and address.startswith(prefix) else ""
        if not name or any(c in name for c in "\\/:\0"):
            raise ValueError("Expected a local KritaRelay named pipe")
        try:
            # SECURITY_SQOS_PRESENT with the anonymous level prevents impersonation.
            handle = win32file.CreateFile(
                address, win32con.GENERIC_READ | win32con.GENERIC_WRITE, 0, None,
                win32con.OPEN_EXISTING, win32con.FILE_FLAG_OVERLAPPED | win32con.SECURITY_SQOS_PRESENT, None)
            try:
                info = security.GetSecurityInfo(handle, security.SE_KERNEL_OBJECT, security.OWNER_SECURITY_INFORMATION)
                user, _ = _token_sids()
                if info.GetSecurityDescriptorOwner() != user:
                    raise PermissionError("The Bridge pipe belongs to another user")
            except BaseException:
                handle.Close()
                raise
        except pywintypes.error as exc:
            raise OSError(str(exc)) from None
        self._handle = handle
        self._timeout = win32event.INFINITE

    def close(self):
        self._handle.Close()

    def settimeout(self, seconds):
        # WaitForSingleObject takes a DWORD in milliseconds and reserves 0xffffffff.
        self._timeout = math.ceil(min(seconds, 0xfffffffe / 1000) * 1000)

    def _transfer(self, operation, buffer):
        try:
            pending = pywintypes.OVERLAPPED()
            pending.hEvent = win32event.CreateEvent(None, True, False, None)
            status, _ = operation(self._handle, buffer, pending)
            if status == winerror.ERROR_IO_PENDING:
                try:
                    if win32event.WaitForSingleObject(pending.hEvent, self._timeout) != win32event.WAIT_OBJECT_0:
                        raise TimeoutError("Bridge pipe operation timed out")
                except BaseException:
                    # Keep the buffer and OVERLAPPED alive until cancellation completes.
                    with suppress(pywintypes.error):
                        win32file.CancelIo(self._handle)
                    with suppress(pywintypes.error):
                        win32file.GetOverlappedResult(self._handle, pending, True)
                    raise
            return win32file.GetOverlappedResult(self._handle, pending, False)
        except pywintypes.error as exc:
            raise OSError(str(exc)) from None

    def sendall(self, payload):
        if self._transfer(win32file.WriteFile, payload) != len(payload):
            raise OSError("Incomplete Bridge pipe write")

    def recv(self, size):
        buffer = win32file.AllocateReadBuffer(size)
        count = self._transfer(win32file.ReadFile, buffer)
        return bytes(buffer[:count])

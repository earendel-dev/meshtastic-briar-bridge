"""Atomic configuration protected by Windows DPAPI for the current user."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile
import threading
from profile_crypto import PASSWORD_MAGIC, DATA_MAGIC, ProfileCipher

MAGIC = b'MESHBRIARBRIDGE-CONFIG\x00\x01'
MAX_SIZE = 2 * 1024 * 1024
_LOCK = threading.RLock()
_CONTEXTS = {}
_WRITE_BLOCKED = set()


class ConfigError(RuntimeError):
    pass


class PasswordRequired(ConfigError):
    pass


class PasswordError(ConfigError):
    pass


def _canonical(path):
    """Canonicalize the profile path used by storage and key ownership."""
    return str(Path(path).resolve()).casefold()


def _payload(values):
    """Encode bounded profile values before authenticated encryption."""
    result = json.dumps(values, ensure_ascii=False, default=_encode, separators=(',', ':')).encode('utf-8')
    if len(result) > MAX_SIZE // 2:
        raise ConfigError('Configuration exceeds the size limit.')
    return result


def _parse(payload, protected):
    """Validate the decrypted profile document and reject invalid structure."""
    try:
        result = json.loads(payload.decode('utf-8-sig'), object_hook=_decode if protected else None)
    except (ValueError, UnicodeError) as exc:
        raise ConfigError('Configuration is damaged or has an unsupported format.') from exc
    if not isinstance(result, dict):
        raise ConfigError('Configuration must contain an object.')
    return result


class _Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(data: bytes, protect: bool) -> bytes:
    """Call current-user Windows DPAPI and release its native output buffer."""
    if os.name != 'nt':
        raise ConfigError('Protected configuration requires Windows 10 or 11.')
    crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    operation = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    operation.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    operation.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    entropy_buffer = ctypes.create_string_buffer(b'MeshBriarBridge/config/v1')
    entropy = _Blob(len(entropy_buffer.raw), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = _Blob()
    # UI_FORBIDDEN; LOCAL_MACHINE is deliberately not used.
    if not operation(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(result)):
        raise ConfigError('Windows could not protect/unprotect this configuration for the current account '
                          f'(error {ctypes.get_last_error()}). The existing file was not replaced.')
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(result.data, 0, result.size)
        kernel32.LocalFree(result.data)


def _private_acl(path: Path, *, directory=False) -> None:
    """Allow the file owner and SYSTEM; remove inherited access entries."""
    advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = wintypes.BOOL
    apply = advapi32.SetFileSecurityW
    apply.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    apply.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    flags = 'OICI' if directory else ''
    if not convert(f'D:P(A;{flags};FA;;;SY)(A;{flags};FA;;;OW)', 1, ctypes.byref(descriptor), None):
        raise ConfigError('Could not prepare private configuration permissions.')
    try:
        if not apply(str(path), 0x80000004, descriptor):
            raise ConfigError(f'Could not restrict configuration access (error {ctypes.get_last_error()}).')
    finally:
        kernel32.LocalFree(descriptor)


def _encode(value):
    """Encode byte arrays and sets as JSON-compatible profile values."""
    if isinstance(value, (bytes, bytearray)):
        return {'__mesh_bytes__': base64.b64encode(value).decode('ascii')}
    if isinstance(value, set):
        return list(value)
    raise TypeError(f'Unsupported configuration type: {type(value).__name__}')


def _decode(value):
    """Restore explicitly tagged byte arrays while decoding protected profile JSON."""
    if set(value) == {'__mesh_bytes__'}:
        return base64.b64decode(value['__mesh_bytes__'], validate=True)
    return value


def _read_envelope(path):
    """Read at most one byte beyond the protected document limit."""
    with Path(path).open('rb') as stream:
        return stream.read(MAX_SIZE + 1)


def _read_document(raw, owner):
    """Authenticate a bounded document using the owning profile's unlocked key."""
    if len(raw) > MAX_SIZE:
        raise ConfigError('Configuration exceeds the size limit.')
    if raw.startswith((PASSWORD_MAGIC, DATA_MAGIC)):
        context = _CONTEXTS.get(owner)
        if context is None:
            raise PasswordRequired('Unlock the protected profile first.')
        magic = PASSWORD_MAGIC if raw.startswith(PASSWORD_MAGIC) else DATA_MAGIC
        try:
            payload = context.decrypt(_crypt(raw[len(magic):], False), profile=magic == PASSWORD_MAGIC)
        except Exception as exc:
            raise ConfigError('Protected data could not be authenticated.') from exc
        return _parse(payload, True), True
    protected = raw.startswith(MAGIC)
    if raw.startswith(b'MESHBRIARBRIDGE-CONFIG') and not protected:
        raise ConfigError('Unsupported protected configuration version.')
    payload = _crypt(raw[len(MAGIC):], False) if protected else raw
    return _parse(payload, protected), protected


def read(path: str | Path, *, profile=None) -> tuple[dict, bool]:
    """Read and authenticate the protected profile within its size limit."""
    with _LOCK:
        return _read_document(_read_envelope(path), _canonical(profile or path))


def write(path: str | Path, values: dict, *, profile=None) -> None:
    """Persist validated profile values unless this lifecycle has blocked writes."""
    with _LOCK:
        owner = profile or path
        if _canonical(owner) in _WRITE_BLOCKED:
            raise ConfigError('Profile writes are disabled for this session.')
        context = _CONTEXTS.get(_canonical(owner))
        if context:
            is_profile = _canonical(path) == _canonical(owner)
            magic = PASSWORD_MAGIC if is_profile else DATA_MAGIC
            encrypted = magic + _crypt(context.encrypt(_payload(values), profile=is_profile), True)
        else:
            if password_protected(owner):
                raise PasswordRequired('Unlock the protected profile first.')
            encrypted = MAGIC + _crypt(_payload(values), True)
        _atomic_write(Path(path), encrypted)


def _atomic_write(path, encrypted):
    """Replace one protected file atomically with restricted permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            _private_acl(temporary)
            stream.write(encrypted)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _profile_sidecars(path):
    """Return the exact app-owned history and queue names for this profile."""
    history = path.with_name(path.stem + '.history')
    return (history, path.with_name('public.seen')) if path.name == 'profile.config' else (history,)


def password_protected(path):
    """Inspect the bounded profile envelope without decrypting its contents."""
    if not path or not Path(path).exists():
        return False
    with Path(path).open('rb') as stream:
        return stream.read(len(PASSWORD_MAGIC)) == PASSWORD_MAGIC


def unlock(path, password):
    """Unlock the current state for protected profile storage."""
    with _LOCK:
        if _canonical(path) in _WRITE_BLOCKED:
            raise PasswordError('Profile access is disabled for this session.')
        path = Path(path)
        raw = _read_envelope(path)
        if len(raw) > MAX_SIZE or not raw.startswith(PASSWORD_MAGIC):
            raise PasswordError('Invalid protected profile.')
        context = None
        try:
            context, plaintext = ProfileCipher.unlock(_crypt(raw[len(PASSWORD_MAGIC):], False), password)
            _parse(plaintext, True)
        except Exception as exc:
            if context:
                context.close()
            raise PasswordError('Incorrect password or damaged profile.') from exc
        try:
            for sidecar in _profile_sidecars(path):
                if not sidecar.is_file():
                    continue
                # An older build or a stopped password change may have left a DPAPI-only sidecar.
                with sidecar.open('rb') as stream:
                    if stream.read(len(MAGIC)) != MAGIC:
                        continue
                    protected = stream.read(MAX_SIZE)
                if len(protected) > MAX_SIZE - len(MAGIC):
                    raise ConfigError('Configuration exceeds the size limit.')
                payload = _crypt(protected, False)
                _parse(payload, True)
                _atomic_write(sidecar, DATA_MAGIC + _crypt(context.encrypt(payload, profile=False), True))
        except Exception:
            context.close()
            raise
        previous = _CONTEXTS.pop(_canonical(path), None)
        if previous:
            previous.close()
        _CONTEXTS[_canonical(path)] = context


def verify_password(path, password):
    """Authenticate the supplied password without replacing the saved profile."""
    with _LOCK:
        raw = _read_envelope(path)
        try:
            if len(raw) > MAX_SIZE or not raw.startswith(PASSWORD_MAGIC):
                raise ValueError('Invalid profile')
            context, plaintext = ProfileCipher.unlock(_crypt(raw[len(PASSWORD_MAGIC):], False), password)
            try:
                _parse(plaintext, True)
            finally:
                context.close()
        except Exception as exc:
            raise PasswordError('Incorrect password or damaged profile.') from exc


def change_password(path, password, *, current_password=None):
    """Reprotect the profile and its owned sidecars together without plaintext backups."""
    with _LOCK:
        path = Path(path)
        owner = _canonical(path)
        if owner in _WRITE_BLOCKED:
            raise ConfigError('Profile writes are disabled for this session.')
        if password_protected(path):
            if current_password is None:
                raise PasswordRequired('Current password required.')
            verify_password(path, current_password)
        sidecars = tuple(file for file in _profile_sidecars(path) if file.exists())
        files = (path, *sidecars) if password else (*sidecars, path)
        originals = {file: _read_envelope(file) for file in files}
        values = {}
        for file, raw in originals.items():
            data, protected = _read_document(raw, owner)
            if file != path and not protected:
                raise ConfigError('Unprotected profile companion refused.')
            values[file] = data
        previous = _CONTEXTS.get(owner)
        replacement = ProfileCipher.create(password, previous.key if previous else None) if password else None
        changed = []
        try:
            # Commit the wrapped key before its sidecars when adding a password.
            # Erase the wrapped key only after all sidecars have been converted when removing it.
            for file, data in values.items():
                if replacement:
                    is_profile = file == path
                    magic = PASSWORD_MAGIC if is_profile else DATA_MAGIC
                    encoded = magic + _crypt(replacement.encrypt(_payload(data), profile=is_profile), True)
                else:
                    encoded = MAGIC + _crypt(_payload(data), True)
                _atomic_write(file, encoded)
                changed.append(file)
        except Exception:
            if replacement:
                replacement.close()
            for file in reversed(changed):
                _atomic_write(file, originals[file])
            raise
        if previous:
            previous.close()
        if replacement:
            _CONTEXTS[owner] = replacement
        else:
            _CONTEXTS.pop(owner, None)


def block_writes(path):
    """Reject subsequent writes from stale work targeting this profile."""
    if path:
        with _LOCK:
            _WRITE_BLOCKED.add(_canonical(path))


def allow_writes(path):
    """Permit writes for the explicitly active profile lifecycle."""
    if path:
        with _LOCK:
            _WRITE_BLOCKED.discard(_canonical(path))


def forget(path):
    """Release cached profile keys and decrypted storage state."""
    if path:
        with _LOCK:
            context = _CONTEXTS.pop(_canonical(path), None)
            if context:
                context.close()


def copy_protected_profile(source, destination):
    """Migration preserves password protection byte-for-byte, including history."""
    with _LOCK:
        source, destination = Path(source), Path(destination)
        if _canonical(destination) in _WRITE_BLOCKED:
            raise ConfigError('Profile writes are disabled for this session.')
        raw = _read_envelope(source)
        if len(raw) > MAX_SIZE or not raw.startswith((MAGIC, PASSWORD_MAGIC)):
            raise ConfigError('Migration requires a protected profile.')
        if destination.exists():
            raise ConfigError('Migration destination already exists.')
        old_history = source.with_name(source.stem + '.history')
        if old_history.exists():
            history = _read_envelope(old_history)
            if len(history) > MAX_SIZE or not history.startswith((MAGIC, DATA_MAGIC)):
                raise ConfigError('Invalid protected history.')
            _atomic_write(destination.with_name(destination.stem + '.history'), history)
        _atomic_write(destination, raw)

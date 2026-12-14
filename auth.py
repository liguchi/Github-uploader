"""Gestión de credenciales y detección de cuenta existente de GitHub en Windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import shutil
import subprocess
from typing import Optional

CRED_TARGET_NAME = "GitHubUploader:github.com"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2


@dataclass
class CredentialResult:
    """Resultado de la detección o carga de credenciales."""

    token: str
    source: str
    username_hint: Optional[str] = None


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_PCREDENTIALW = ctypes.POINTER(_CREDENTIALW)


def _get_advapi32():
    if os.name != "nt":
        return None
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_PCREDENTIALW),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL

    advapi32.CredWriteW.argtypes = [_PCREDENTIALW, wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL

    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL

    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    return advapi32


def save_token_to_windows_vault(
    token: str,
    username: str = "",
    target_name: str = CRED_TARGET_NAME,
) -> bool:
    """Guarda el token en el Administrador de credenciales de Windows (DPAPI)."""
    if not token:
        return False
    advapi32 = _get_advapi32()
    if advapi32 is None:
        return False

    blob = token.encode("utf-8")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)

    cred = _CREDENTIALW()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target_name
    cred.Comment = "Token de acceso para GitHub Uploader"
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = username or "github-user"

    return bool(advapi32.CredWriteW(ctypes.byref(cred), 0))


def load_token_from_windows_vault(
    target_name: str = CRED_TARGET_NAME,
) -> Optional[CredentialResult]:
    """Lee un token guardado previamente en el Administrador de credenciales."""
    advapi32 = _get_advapi32()
    if advapi32 is None:
        return None

    cred_ptr = _PCREDENTIALW()
    ok = advapi32.CredReadW(target_name, CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr))
    if not ok or not cred_ptr:
        return None

    try:
        cred = cred_ptr.contents
        size = cred.CredentialBlobSize
        if size <= 0 or not cred.CredentialBlob:
            return None
        raw = bytes(cred.CredentialBlob[:size])
        try:
            token = raw.decode("utf-8")
        except UnicodeDecodeError:
            token = raw.decode("utf-16-le", errors="ignore")
        token = token.strip("\x00 \r\n\t")
        if not token:
            return None
        return CredentialResult(
            token=token,
            source="Administrador de credenciales de Windows",
            username_hint=cred.UserName or None,
        )
    finally:
        advapi32.CredFree(cred_ptr)


def delete_token_from_windows_vault(target_name: str = CRED_TARGET_NAME) -> bool:
    """Elimina el token guardado de la aplicación del Administrador de credenciales."""
    advapi32 = _get_advapi32()
    if advapi32 is None:
        return False
    return bool(advapi32.CredDeleteW(target_name, CRED_TYPE_GENERIC, 0))


def _subprocess_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def parse_git_credential_output(output: str) -> tuple[Optional[str], Optional[str]]:
    """Extrae usuario y contraseña/token de la salida de `git credential fill`."""
    username: Optional[str] = None
    password: Optional[str] = None
    for line in output.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "username" and value:
            username = value
        elif key == "password" and value:
            password = value
    return username, password


def detect_from_git_credential_manager(
    interactive: bool = False,
) -> Optional[CredentialResult]:
    """Obtiene credenciales existentes de GitHub mediante Git Credential Manager."""
    if not shutil.which("git"):
        return None

    env = os.environ.copy()
    if interactive:
        env["GCM_INTERACTIVE"] = "always"
        env["GIT_TERMINAL_PROMPT"] = "1"
        timeout = 180
    else:
        env["GCM_INTERACTIVE"] = "never"
        env["GIT_TERMINAL_PROMPT"] = "0"
        timeout = 6

    try:
        proc = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            text=True,
            capture_output=True,
            env=env,
            timeout=timeout,
            creationflags=_subprocess_flags() if not interactive else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if proc.returncode != 0:
        return None

    username, password = parse_git_credential_output(proc.stdout)
    if not password:
        return None

    return CredentialResult(
        token=password,
        source="Git Credential Manager",
        username_hint=username,
    )


def detect_from_gh_cli() -> Optional[CredentialResult]:
    """Intenta leer el token de sesión activa de GitHub CLI (`gh`)."""
    if not shutil.which("gh"):
        return None
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            text=True,
            capture_output=True,
            timeout=5,
            creationflags=_subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None

    token = (proc.stdout or "").strip()
    if proc.returncode == 0 and token:
        return CredentialResult(token=token, source="GitHub CLI (gh)")
    return None


def detect_from_env() -> Optional[CredentialResult]:
    """Busca un token existente en variables de entorno estándar."""
    for var_name in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(var_name, "").strip()
        if value:
            return CredentialResult(
                token=value,
                source=f"Variable de entorno {var_name}",
            )
    return None


def auto_detect_existing_account() -> Optional[CredentialResult]:
    """Detecta automáticamente credenciales de una cuenta existente de GitHub."""
    detectors = (
        load_token_from_windows_vault,
        lambda: detect_from_git_credential_manager(interactive=False),
        detect_from_gh_cli,
        detect_from_env,
    )
    for detector in detectors:
        result = detector()
        if result and result.token:
            return result
    return None

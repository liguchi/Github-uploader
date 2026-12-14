"""Utilidades de accesibilidad para lectores de pantalla en Windows con wxPython."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from typing import Optional

import wx

NOTIFICATION_KIND_ACTION_COMPLETED = 2
NOTIFICATION_KIND_ACTION_ABORTED = 3
NOTIFICATION_KIND_OTHER = 4

NOTIFICATION_PROCESSING_MOST_RECENT = 3
NOTIFICATION_PROCESSING_IMPORTANT_MOST_RECENT = 2


class _WinUIAAnnouncer:
    """Emite notificaciones de UI Automation (NVDA, JAWS, Narrador) sin mover el foco."""

    def __init__(self) -> None:
        self._available = False
        if os.name != "nt":
            return
        try:
            self._uia = ctypes.WinDLL("uiautomationcore.dll")
            self._oleaut = ctypes.WinDLL("oleaut32.dll")

            self._uia.UiaHostProviderFromHwnd.argtypes = [
                wintypes.HWND,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            self._uia.UiaHostProviderFromHwnd.restype = ctypes.c_long

            self._uia.UiaRaiseNotificationEvent.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
            ]
            self._uia.UiaRaiseNotificationEvent.restype = ctypes.c_long

            self._oleaut.SysAllocString.argtypes = [wintypes.LPCWSTR]
            self._oleaut.SysAllocString.restype = ctypes.c_void_p

            self._oleaut.SysFreeString.argtypes = [ctypes.c_void_p]
            self._oleaut.SysFreeString.restype = None

            # Ajustar argtypes para aceptar BSTR (c_void_p) explícitamente
            self._uia.UiaRaiseNotificationEvent.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            self._release_proto = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
            self._available = True
        except OSError:
            self._available = False

    def _release_com(self, ptr: ctypes.c_void_p) -> None:
        if not ptr or not ptr.value:
            return
        vtable_ptr = ctypes.cast(ptr.value, ctypes.POINTER(ctypes.c_void_p)).contents
        vtable = ctypes.cast(vtable_ptr.value, ctypes.POINTER(ctypes.c_void_p))
        release_fn = self._release_proto(vtable[2])
        release_fn(ptr)

    def announce(
        self,
        window: Optional[wx.Window],
        message: str,
        important: bool = True,
        kind: int = NOTIFICATION_KIND_OTHER,
    ) -> bool:
        if not self._available or window is None or not message:
            return False
        try:
            hwnd = window.GetHandle()
            if not hwnd:
                return False
            provider = ctypes.c_void_p()
            hr = self._uia.UiaHostProviderFromHwnd(hwnd, ctypes.byref(provider))
            if hr < 0 or not provider.value:
                return False
            bstr_msg = self._oleaut.SysAllocString(message)
            bstr_id = self._oleaut.SysAllocString("GitHubUploader")
            try:
                processing = (
                    NOTIFICATION_PROCESSING_IMPORTANT_MOST_RECENT
                    if important
                    else NOTIFICATION_PROCESSING_MOST_RECENT
                )
                hr_evt = self._uia.UiaRaiseNotificationEvent(
                    provider, kind, processing, bstr_msg, bstr_id
                )
                return hr_evt >= 0
            finally:
                if bstr_msg:
                    self._oleaut.SysFreeString(bstr_msg)
                if bstr_id:
                    self._oleaut.SysFreeString(bstr_id)
                self._release_com(provider)
        except Exception:
            return False


_ANNOUNCER = _WinUIAAnnouncer()


def announce(
    window: Optional[wx.Window],
    message: str,
    important: bool = True,
    kind: int = NOTIFICATION_KIND_OTHER,
) -> bool:
    """Anuncia un mensaje al lector de pantalla activo mediante UI Automation."""
    return _ANNOUNCER.announce(window, message, important=important, kind=kind)


def set_accessible_name(control: wx.Window, name: str, help_text: str = "") -> None:
    """Asigna un nombre accesible explícito y texto de ayuda opcional al control."""
    control.SetName(name)
    if help_text:
        control.SetHelpText(help_text)
        control.SetToolTip(help_text)

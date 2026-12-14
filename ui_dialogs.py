"""Diálogos accesibles de la aplicación GitHub Uploader."""

from __future__ import annotations

import shutil
import threading
from typing import Optional
import webbrowser

import wx

from accessibility import (
    NOTIFICATION_KIND_ACTION_ABORTED,
    NOTIFICATION_KIND_ACTION_COMPLETED,
    announce,
    set_accessible_name,
)
from auth import (
    CredentialResult,
    auto_detect_existing_account,
    delete_token_from_windows_vault,
    detect_from_git_credential_manager,
    save_token_to_windows_vault,
)
from github_client import GitHubAPIError, GitHubClient, UserProfile, normalize_repo_path

NEW_TOKEN_URL = (
    "https://github.com/settings/tokens/new?scopes=repo&description=GitHub+Uploader"
)


class AccountDialog(wx.Dialog):
    """Diálogo para conectar o cambiar una cuenta existente de GitHub."""

    def __init__(
        self,
        parent: Optional[wx.Window],
        current_profile: Optional[UserProfile] = None,
        current_source: str = "",
        current_token: str = "",
    ) -> None:
        super().__init__(
            parent,
            title="Cuenta de GitHub",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self.connected_token: str = current_token
        self.connected_profile: Optional[UserProfile] = current_profile
        self.connected_source: str = current_source
        self.session_cleared: bool = False
        self._busy = False

        self._build_ui()
        self._update_status_text()
        self.SetMinSize((540, 440))
        self.Fit()
        self.CentreOnParent()

    def _build_ui(self) -> None:
        panel = wx.Panel(self, style=wx.TAB_TRAVERSAL)
        root = wx.BoxSizer(wx.VERTICAL)

        lbl_status = wx.StaticText(panel, label="&Estado de la cuenta:")
        self.txt_status = wx.TextCtrl(
            panel,
            style=wx.TE_MULTILINE | wx.TE_READONLY,
            size=(-1, 68),
        )
        set_accessible_name(self.txt_status, "Estado actual de la cuenta de GitHub")

        root.Add(lbl_status, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        root.Add(self.txt_status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)

        # Sección de detección automática y Git Credential Manager
        sizer_existing = wx.StaticBoxSizer(
            wx.VERTICAL, panel, "Usar sesión existente en este equipo"
        )
        box_existing = sizer_existing.GetStaticBox()

        self.btn_auto_detect = wx.Button(
            box_existing,
            label="&Detectar cuenta existente automáticamente",
        )
        set_accessible_name(
            self.btn_auto_detect,
            "Detectar cuenta existente automáticamente",
            "Busca credenciales guardadas en Windows, Git Credential Manager, GitHub CLI o variables de entorno.",
        )

        self.btn_gcm_login = wx.Button(
            box_existing,
            label="Iniciar sesión con &Git Credential Manager (navegador)",
        )
        has_git = shutil.which("git") is not None
        self.btn_gcm_login.Enable(has_git)
        set_accessible_name(
            self.btn_gcm_login,
            "Iniciar sesión con Git Credential Manager en el navegador",
            "Abre el asistente oficial de Git para iniciar sesión en tu cuenta existente de GitHub.",
        )

        sizer_existing.Add(self.btn_auto_detect, 0, wx.EXPAND | wx.ALL, 6)
        sizer_existing.Add(self.btn_gcm_login, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        root.Add(sizer_existing, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

        # Sección de Token de acceso personal (PAT)
        sizer_pat = wx.StaticBoxSizer(
            wx.VERTICAL, panel, "Conectar con Token de acceso personal (PAT)"
        )
        box_pat = sizer_pat.GetStaticBox()

        lbl_token = wx.StaticText(box_pat, label="&Token de acceso personal:")
        self.txt_token_masked = wx.TextCtrl(box_pat, style=wx.TE_PASSWORD)
        self.txt_token_plain = wx.TextCtrl(box_pat)
        self.txt_token_plain.Hide()
        set_accessible_name(
            self.txt_token_masked,
            "Token de acceso personal de GitHub (oculto)",
        )
        set_accessible_name(
            self.txt_token_plain,
            "Token de acceso personal de GitHub (visible)",
        )

        self.chk_show_token = wx.CheckBox(box_pat, label="&Mostrar token")
        self.chk_save_vault = wx.CheckBox(
            box_pat,
            label="&Guardar token en el Administrador de credenciales de Windows",
        )
        self.chk_save_vault.SetValue(True)

        pat_btns = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_connect_pat = wx.Button(box_pat, label="&Conectar y verificar token")
        self.btn_connect_pat.SetDefault()
        self.btn_open_tokens = wx.Button(
            box_pat,
            label="Crear token en &GitHub (navegador)",
        )
        pat_btns.Add(self.btn_connect_pat, 0, wx.RIGHT, 8)
        pat_btns.Add(self.btn_open_tokens, 0)

        sizer_pat.Add(lbl_token, 0, wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer_pat.Add(self.txt_token_masked, 0, wx.EXPAND | wx.ALL, 6)
        sizer_pat.Add(self.txt_token_plain, 0, wx.EXPAND | wx.ALL, 6)
        sizer_pat.Add(self.chk_show_token, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        sizer_pat.Add(self.chk_save_vault, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        sizer_pat.Add(pat_btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        root.Add(sizer_pat, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

        # Botones inferiores
        bottom = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_forget = wx.Button(panel, label="&Olvidar token guardado")
        self.btn_close = wx.Button(panel, id=wx.ID_CANCEL, label="&Cerrar")
        bottom.Add(self.btn_forget, 0, wx.RIGHT, 8)
        bottom.AddStretchSpacer(1)
        bottom.Add(self.btn_close, 0)

        root.Add(bottom, 0, wx.EXPAND | wx.ALL, 12)

        panel.SetSizer(root)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.SetEscapeId(wx.ID_CANCEL)

        # Enlaces de eventos
        self.chk_show_token.Bind(wx.EVT_CHECKBOX, self._on_toggle_show_token)
        self.btn_auto_detect.Bind(wx.EVT_BUTTON, self._on_auto_detect)
        self.btn_gcm_login.Bind(wx.EVT_BUTTON, self._on_gcm_login)
        self.btn_connect_pat.Bind(wx.EVT_BUTTON, self._on_connect_pat)
        self.btn_open_tokens.Bind(wx.EVT_BUTTON, self._on_open_tokens)
        self.btn_forget.Bind(wx.EVT_BUTTON, self._on_forget)

        self.btn_auto_detect.SetFocus()

    def _active_token_ctrl(self) -> wx.TextCtrl:
        return (
            self.txt_token_plain
            if self.chk_show_token.GetValue()
            else self.txt_token_masked
        )

    def _get_entered_token(self) -> str:
        return self._active_token_ctrl().GetValue().strip()

    def _on_toggle_show_token(self, _event: wx.CommandEvent) -> None:
        show = self.chk_show_token.GetValue()
        if show:
            val = self.txt_token_masked.GetValue()
            self.txt_token_plain.ChangeValue(val)
            self.txt_token_masked.Hide()
            self.txt_token_plain.Show()
            self.txt_token_plain.MoveAfterInTabOrder(self.txt_token_masked)
            self.txt_token_plain.SetFocus()
            self.txt_token_plain.SetInsertionPointEnd()
        else:
            val = self.txt_token_plain.GetValue()
            self.txt_token_masked.ChangeValue(val)
            self.txt_token_plain.Hide()
            self.txt_token_masked.Show()
            self.txt_token_masked.SetFocus()
            self.txt_token_masked.SetInsertionPointEnd()
        self.Layout()

    def _update_status_text(self) -> None:
        if self.connected_profile:
            name_part = (
                f" ({self.connected_profile.name})"
                if self.connected_profile.name
                else ""
            )
            scopes = (
                ", ".join(self.connected_profile.scopes)
                if self.connected_profile.scopes
                else "Token de acceso fino o estándar"
            )
            text = (
                f"Conectado como @{self.connected_profile.login}{name_part}.\n"
                f"Origen: {self.connected_source or 'Manual'}\n"
                f"Permisos: {scopes}"
            )
        else:
            text = (
                "No hay ninguna cuenta conectada todavía.\n"
                "Usa la detección automática, Git Credential Manager o pega un token personal."
            )
        self.txt_status.ChangeValue(text)

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        for ctrl in (
            self.btn_auto_detect,
            self.btn_gcm_login,
            self.btn_connect_pat,
            self.btn_open_tokens,
            self.btn_forget,
            self.txt_token_masked,
            self.txt_token_plain,
        ):
            ctrl.Enable(not busy)
        if not busy:
            self.btn_gcm_login.Enable(shutil.which("git") is not None)
        if message:
            self.txt_status.ChangeValue(message)
            announce(self, message, important=False)

    def _verify_and_apply(
        self,
        token: str,
        source: str,
        save_to_vault: bool,
    ) -> None:
        try:
            client = GitHubClient(token)
            profile = client.get_user()
            if save_to_vault:
                save_token_to_windows_vault(token, username=profile.login)
            wx.CallAfter(self._on_verify_success, token, profile, source)
        except (GitHubAPIError, ValueError) as exc:
            wx.CallAfter(self._on_verify_error, str(exc))

    def _on_verify_success(
        self, token: str, profile: UserProfile, source: str
    ) -> None:
        if not self:
            return
        self.connected_token = token
        self.connected_profile = profile
        self.connected_source = source
        self.session_cleared = False
        self._set_busy(False)
        self._update_status_text()
        msg = f"Cuenta conectada correctamente: @{profile.login}."
        announce(self, msg, important=True, kind=NOTIFICATION_KIND_ACTION_COMPLETED)
        wx.MessageBox(msg, "Conexión exitosa", wx.OK | wx.ICON_INFORMATION, parent=self)
        self.EndModal(wx.ID_OK)

    def _on_verify_error(self, error_message: str) -> None:
        if not self:
            return
        self._set_busy(False)
        self._update_status_text()
        announce(
            self,
            f"Error al conectar: {error_message}",
            important=True,
            kind=NOTIFICATION_KIND_ACTION_ABORTED,
        )
        wx.MessageBox(
            error_message,
            "No se pudo conectar",
            wx.OK | wx.ICON_ERROR,
            parent=self,
        )

    def _on_auto_detect(self, _event: wx.CommandEvent) -> None:
        if self._busy:
            return
        self._set_busy(True, "Buscando credenciales existentes en el equipo...")

        def worker() -> None:
            cred: Optional[CredentialResult] = auto_detect_existing_account()
            if not cred:
                wx.CallAfter(
                    self._on_verify_error,
                    "No se encontraron credenciales guardadas en Windows, Git Credential Manager, GitHub CLI ni variables de entorno.",
                )
                return
            self._verify_and_apply(cred.token, cred.source, save_to_vault=False)

        threading.Thread(target=worker, daemon=True).start()

    def _on_gcm_login(self, _event: wx.CommandEvent) -> None:
        if self._busy:
            return
        self._set_busy(
            True,
            "Abriendo Git Credential Manager... Completa el inicio de sesión en tu navegador.",
        )

        def worker() -> None:
            cred = detect_from_git_credential_manager(interactive=True)
            if not cred:
                wx.CallAfter(
                    self._on_verify_error,
                    "No se completó el inicio de sesión con Git Credential Manager.",
                )
                return
            self._verify_and_apply(cred.token, cred.source, save_to_vault=True)

        threading.Thread(target=worker, daemon=True).start()

    def _on_connect_pat(self, _event: wx.CommandEvent) -> None:
        if self._busy:
            return
        token = self._get_entered_token()
        if not token:
            announce(self, "Ingresa un token de acceso personal.", important=True)
            wx.MessageBox(
                "Ingresa un token de acceso personal antes de conectar.",
                "Falta el token",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            self._active_token_ctrl().SetFocus()
            return

        save_to_vault = self.chk_save_vault.GetValue()
        self._set_busy(True, "Verificando token con GitHub...")
        threading.Thread(
            target=self._verify_and_apply,
            args=(token, "Token de acceso personal (PAT)", save_to_vault),
            daemon=True,
        ).start()

    def _on_open_tokens(self, _event: wx.CommandEvent) -> None:
        webbrowser.open(NEW_TOKEN_URL)
        announce(
            self,
            "Se abrió la página de creación de tokens en tu navegador.",
            important=False,
        )

    def _on_forget(self, _event: wx.CommandEvent) -> None:
        deleted = delete_token_from_windows_vault()
        self.connected_token = ""
        self.connected_profile = None
        self.connected_source = ""
        self.session_cleared = True
        self.txt_token_masked.Clear()
        self.txt_token_plain.Clear()
        self._update_status_text()
        msg = (
            "Token guardado eliminado y sesión cerrada."
            if deleted
            else "Sesión cerrada en la aplicación."
        )
        announce(self, msg, important=True)


class NewRepoDialog(wx.Dialog):
    """Diálogo accesible para crear un nuevo repositorio en GitHub."""

    def __init__(self, parent: Optional[wx.Window]) -> None:
        super().__init__(
            parent,
            title="Crear nuevo repositorio en GitHub",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._build_ui()
        self.SetMinSize((440, 290))
        self.Fit()
        self.CentreOnParent()

    def _build_ui(self) -> None:
        panel = wx.Panel(self, style=wx.TAB_TRAVERSAL)
        sizer = wx.BoxSizer(wx.VERTICAL)

        lbl_name = wx.StaticText(panel, label="&Nombre del repositorio:")
        self.txt_name = wx.TextCtrl(panel)
        set_accessible_name(self.txt_name, "Nombre del nuevo repositorio")

        lbl_desc = wx.StaticText(panel, label="&Descripción (opcional):")
        self.txt_desc = wx.TextCtrl(panel)
        set_accessible_name(self.txt_desc, "Descripción del repositorio")

        self.chk_private = wx.CheckBox(panel, label="Repositorio &privado")
        self.chk_readme = wx.CheckBox(
            panel,
            label="&Inicializar con un archivo README",
        )
        self.chk_readme.SetValue(True)

        btns = wx.StdDialogButtonSizer()
        btn_ok = wx.Button(panel, wx.ID_OK, "&Crear repositorio")
        btn_ok.SetDefault()
        btn_cancel = wx.Button(panel, wx.ID_CANCEL, "&Cancelar")
        btns.AddButton(btn_ok)
        btns.AddButton(btn_cancel)
        btns.Realize()

        sizer.Add(lbl_name, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        sizer.Add(self.txt_name, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(lbl_desc, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        sizer.Add(self.txt_desc, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(self.chk_private, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        sizer.Add(self.chk_readme, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sizer.Add(btns, 0, wx.EXPAND | wx.ALL, 12)

        panel.SetSizer(sizer)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.SetAffirmativeId(wx.ID_OK)
        self.SetEscapeId(wx.ID_CANCEL)

        btn_ok.Bind(wx.EVT_BUTTON, self._on_validate_ok)
        self.txt_name.SetFocus()

    def _on_validate_ok(self, event: wx.CommandEvent) -> None:
        if not self.txt_name.GetValue().strip():
            announce(self, "El nombre del repositorio es obligatorio.", important=True)
            wx.MessageBox(
                "Ingresa un nombre para el nuevo repositorio.",
                "Nombre requerido",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            self.txt_name.SetFocus()
            return
        event.Skip()

    def get_values(self) -> tuple[str, str, bool, bool]:
        return (
            self.txt_name.GetValue().strip(),
            self.txt_desc.GetValue().strip(),
            self.chk_private.GetValue(),
            self.chk_readme.GetValue(),
        )


class EditRepoPathDialog(wx.Dialog):
    """Diálogo para editar la ruta destino dentro del repositorio."""

    def __init__(
        self,
        parent: Optional[wx.Window],
        local_path: str,
        current_repo_path: str,
    ) -> None:
        super().__init__(
            parent,
            title="Editar ruta destino en el repositorio",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._build_ui(local_path, current_repo_path)
        self.SetMinSize((460, 210))
        self.Fit()
        self.CentreOnParent()

    def _build_ui(self, local_path: str, current_repo_path: str) -> None:
        panel = wx.Panel(self, style=wx.TAB_TRAVERSAL)
        sizer = wx.BoxSizer(wx.VERTICAL)

        lbl_local = wx.StaticText(panel, label="Archivo &local:")
        txt_local = wx.TextCtrl(panel, value=local_path, style=wx.TE_READONLY)
        set_accessible_name(txt_local, "Ruta del archivo local")

        lbl_dest = wx.StaticText(panel, label="Ruta &destino en el repositorio:")
        self.txt_dest = wx.TextCtrl(panel, value=current_repo_path)
        set_accessible_name(
            self.txt_dest,
            "Ruta destino en el repositorio, por ejemplo docs/manual.md",
        )

        btns = wx.StdDialogButtonSizer()
        btn_ok = wx.Button(panel, wx.ID_OK, "&Guardar ruta")
        btn_ok.SetDefault()
        btn_cancel = wx.Button(panel, wx.ID_CANCEL, "&Cancelar")
        btns.AddButton(btn_ok)
        btns.AddButton(btn_cancel)
        btns.Realize()

        sizer.Add(lbl_local, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        sizer.Add(txt_local, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(lbl_dest, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        sizer.Add(self.txt_dest, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        sizer.Add(btns, 0, wx.EXPAND | wx.ALL, 12)

        panel.SetSizer(sizer)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.SetAffirmativeId(wx.ID_OK)
        self.SetEscapeId(wx.ID_CANCEL)

        btn_ok.Bind(wx.EVT_BUTTON, self._on_validate_ok)
        self.txt_dest.SetFocus()
        self.txt_dest.SelectAll()

    def _on_validate_ok(self, event: wx.CommandEvent) -> None:
        try:
            normalize_repo_path(self.txt_dest.GetValue())
        except ValueError as exc:
            announce(self, str(exc), important=True)
            wx.MessageBox(
                str(exc),
                "Ruta inválida",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            self.txt_dest.SetFocus()
            return
        event.Skip()

    def get_repo_path(self) -> str:
        return normalize_repo_path(self.txt_dest.GetValue())


class ShortcutsDialog(wx.Dialog):
    """Diálogo accesible con la lista de atajos de teclado y consejos de uso."""

    HELP_TEXT = (
        "Atajos de teclado principales:\n"
        "- Tab / Shift+Tab: Moverse entre los controles en orden lógico.\n"
        "- Alt + letra subrayada: Ir directamente a cualquier sección o botón.\n"
        "- Ctrl+O: Agregar uno o más archivos a la lista.\n"
        "- Ctrl+Shift+O: Agregar una carpeta completa manteniendo su estructura.\n"
        "- F2 (en la lista de archivos): Editar la ruta destino del archivo seleccionado.\n"
        "- Supr / Delete (en la lista de archivos): Quitar los archivos seleccionados.\n"
        "- Ctrl+R: Actualizar repositorios y ramas desde GitHub.\n"
        "- Ctrl+N: Crear un nuevo repositorio en GitHub.\n"
        "- Ctrl+L: Abrir configuración de cuenta existente de GitHub.\n"
        "- Ctrl+Enter o F5: Publicar los archivos en GitHub.\n"
        "- Escape: Cerrar diálogos abiertos.\n"
        "- F1: Abrir esta ayuda de atajos.\n\n"
        "Consejos para lectores de pantalla (NVDA, JAWS, Narrador):\n"
        "- Los cambios de progreso y finalización se anuncian automáticamente sin mover el foco.\n"
        "- En el campo 'Carpeta destino en el repo' puedes escribir una ruta como 'docs/v1' "
        "y los nuevos archivos que agregues se ubicarán allí.\n"
        "- También puedes escribir manualmente 'usuario/repositorio' si no aparece en la lista, "
        "o escribir un nombre de rama nuevo para crearla al publicar."
    )

    def __init__(self, parent: Optional[wx.Window]) -> None:
        super().__init__(
            parent,
            title="Atajos de teclado y accesibilidad",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        panel = wx.Panel(self, style=wx.TAB_TRAVERSAL)
        sizer = wx.BoxSizer(wx.VERTICAL)

        lbl = wx.StaticText(panel, label="&Guía rápida:")
        txt = wx.TextCtrl(
            panel,
            value=self.HELP_TEXT,
            style=wx.TE_MULTILINE | wx.TE_READONLY,
            size=(540, 320),
        )
        set_accessible_name(txt, "Lista de atajos de teclado y consejos de accesibilidad")

        btn_close = wx.Button(panel, wx.ID_CANCEL, "&Cerrar")
        btn_close.SetDefault()

        sizer.Add(lbl, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        sizer.Add(txt, 1, wx.EXPAND | wx.ALL, 12)
        sizer.Add(btn_close, 0, wx.ALIGN_RIGHT | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        panel.SetSizer(sizer)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.SetEscapeId(wx.ID_CANCEL)
        self.SetMinSize((560, 390))
        self.Fit()
        self.CentreOnParent()
        txt.SetFocus()
        txt.SetInsertionPoint(0)

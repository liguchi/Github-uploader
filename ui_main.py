"""Ventana principal accesible de GitHub Uploader en wxPython."""

from __future__ import annotations

from datetime import datetime
import os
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
from auth import auto_detect_existing_account
from github_client import (
    WARN_FILE_BYTES,
    GitHubAPIError,
    GitHubClient,
    PublishCancelledError,
    PublishResult,
    RepositoryInfo,
    UploadItem,
    UserProfile,
    collect_directory_items,
    format_file_size,
    join_repo_path,
    normalize_repo_path,
    parse_repo_slug,
)
from ui_dialogs import (
    AccountDialog,
    EditRepoPathDialog,
    NewRepoDialog,
    ShortcutsDialog,
)


class _QueueDropTarget(wx.FileDropTarget):
    """Permite arrastrar archivos o carpetas a la cola de publicación."""

    def __init__(self, frame: "MainFrame") -> None:
        super().__init__()
        self._frame = frame

    def OnDropFiles(self, _x: int, _y: int, filenames: list[str]) -> bool:
        self._frame.add_paths(filenames)
        return True


class MainFrame(wx.Frame):
    """Ventana principal compatible con lectores de pantalla para publicar en GitHub."""

    def __init__(self) -> None:
        super().__init__(
            None,
            title="GitHub Uploader — Publicar archivos en GitHub",
            size=(860, 740),
        )
        self.SetMinSize((720, 620))

        self._token: str = ""
        self._source: str = ""
        self._profile: Optional[UserProfile] = None
        self._client: Optional[GitHubClient] = None
        self._repos: list[RepositoryInfo] = []
        self._repo_map: dict[str, RepositoryInfo] = {}
        self._queue: list[UploadItem] = []
        self._is_publishing: bool = False
        self._cancel_event: Optional[threading.Event] = None

        self._build_menu()
        self._build_ui()
        self._build_accelerators()
        self._bind_events()

        self.CreateStatusBar(2)
        self.SetStatusWidths([-1, 230])
        self._set_status("Listo.", announce_sr=False)
        self._update_queue_summary()
        self._update_controls_state()

        self.Centre()
        wx.CallAfter(self._startup_auto_connect)

    def _build_menu(self) -> None:
        menubar = wx.MenuBar()

        menu_file = wx.Menu()
        self.mi_add_files = menu_file.Append(
            wx.ID_ANY, "&Agregar archivos...\tCtrl+O", "Seleccionar uno o más archivos"
        )
        self.mi_add_folder = menu_file.Append(
            wx.ID_ANY,
            "Agregar &carpeta...\tCtrl+Shift+O",
            "Agregar todos los archivos de una carpeta",
        )
        menu_file.AppendSeparator()
        self.mi_publish = menu_file.Append(
            wx.ID_ANY, "&Publicar en GitHub\tCtrl+Enter", "Subir y confirmar archivos"
        )
        menu_file.AppendSeparator()
        self.mi_exit = menu_file.Append(wx.ID_EXIT, "&Salir\tAlt+F4", "Cerrar aplicación")

        menu_account = wx.Menu()
        self.mi_account = menu_account.Append(
            wx.ID_ANY,
            "&Configurar o cambiar cuenta...\tCtrl+L",
            "Conectar cuenta existente de GitHub",
        )
        self.mi_auto_detect = menu_account.Append(
            wx.ID_ANY,
            "&Detectar cuenta existente automáticamente",
            "Buscar credenciales en Windows, Git o GitHub CLI",
        )

        menu_repo = wx.Menu()
        self.mi_refresh_repos = menu_repo.Append(
            wx.ID_ANY,
            "&Actualizar repositorios y ramas\tCtrl+R",
            "Recargar la lista de repositorios",
        )
        self.mi_new_repo = menu_repo.Append(
            wx.ID_ANY,
            "&Nuevo repositorio...\tCtrl+N",
            "Crear un repositorio en tu cuenta",
        )
        self.mi_open_repo_web = menu_repo.Append(
            wx.ID_ANY,
            "A&brir repositorio en el navegador",
            "Abrir el repositorio seleccionado en GitHub",
        )

        menu_help = wx.Menu()
        self.mi_shortcuts = menu_help.Append(
            wx.ID_HELP,
            "Atajos de &teclado y accesibilidad\tF1",
            "Ver atajos disponibles",
        )

        menubar.Append(menu_file, "&Archivo")
        menubar.Append(menu_account, "&Cuenta")
        menubar.Append(menu_repo, "&Repositorio")
        menubar.Append(menu_help, "A&yuda")
        self.SetMenuBar(menubar)

    def _build_ui(self) -> None:
        self.panel = wx.Panel(self, style=wx.TAB_TRAVERSAL)
        root = wx.BoxSizer(wx.VERTICAL)

        # 1. Cuenta conectada
        sizer_acc = wx.StaticBoxSizer(wx.HORIZONTAL, self.panel, "Cuenta de GitHub")
        box_acc = sizer_acc.GetStaticBox()

        lbl_acc = wx.StaticText(box_acc, label="C&uenta conectada:")
        self.txt_account = wx.TextCtrl(
            box_acc,
            value="Sin conectar",
            style=wx.TE_READONLY,
        )
        set_accessible_name(
            self.txt_account,
            "Cuenta de GitHub conectada actualmente",
        )
        self.btn_account = wx.Button(box_acc, label="Ca&mbiar cuenta...")
        set_accessible_name(
            self.btn_account,
            "Configurar o cambiar cuenta existente de GitHub",
        )

        sizer_acc.Add(lbl_acc, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        sizer_acc.Add(self.txt_account, 1, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 8)
        sizer_acc.Add(self.btn_account, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        root.Add(sizer_acc, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)

        # 2. Repositorio y rama destino
        sizer_dest = wx.StaticBoxSizer(wx.VERTICAL, self.panel, "Destino en GitHub")
        box_dest = sizer_dest.GetStaticBox()
        grid = wx.FlexGridSizer(rows=3, cols=2, vgap=8, hgap=8)
        grid.AddGrowableCol(1, 1)

        lbl_repo = wx.StaticText(box_dest, label="&Repositorio (usuario/repo):")
        repo_row = wx.BoxSizer(wx.HORIZONTAL)
        self.cmb_repo = wx.ComboBox(box_dest, style=wx.CB_DROPDOWN)
        set_accessible_name(
            self.cmb_repo,
            "Repositorio destino en GitHub, selecciona uno o escribe usuario barra repositorio",
        )
        self.btn_refresh_repos = wx.Button(box_dest, label="Act&ualizar")
        self.btn_new_repo = wx.Button(box_dest, label="&Nuevo repo...")
        repo_row.Add(self.cmb_repo, 1, wx.EXPAND | wx.RIGHT, 6)
        repo_row.Add(self.btn_refresh_repos, 0, wx.RIGHT, 6)
        repo_row.Add(self.btn_new_repo, 0)

        lbl_branch = wx.StaticText(box_dest, label="Ra&ma:")
        self.cmb_branch = wx.ComboBox(box_dest, value="main", style=wx.CB_DROPDOWN)
        set_accessible_name(
            self.cmb_branch,
            "Rama destino; puedes elegir una existente o escribir un nombre nuevo",
        )

        lbl_base_dir = wx.StaticText(
            box_dest, label="Carpeta &base en el repo (opcional):"
        )
        base_dir_row = wx.BoxSizer(wx.HORIZONTAL)
        self.txt_base_folder = wx.TextCtrl(box_dest)
        self.txt_base_folder.SetHint("Ej.: docs/manual (vacío = raíz del repo)")
        set_accessible_name(
            self.txt_base_folder,
            "Carpeta base opcional dentro del repositorio",
        )
        self.btn_apply_base = wx.Button(
            box_dest, label="A&plicar a lista actual"
        )
        set_accessible_name(
            self.btn_apply_base,
            "Aplicar la carpeta base a los archivos actualmente en la lista",
        )
        base_dir_row.Add(self.txt_base_folder, 1, wx.EXPAND | wx.RIGHT, 6)
        base_dir_row.Add(self.btn_apply_base, 0)

        grid.Add(lbl_repo, 0, wx.ALIGN_CENTER_VERTICAL)
        grid.Add(repo_row, 1, wx.EXPAND)
        grid.Add(lbl_branch, 0, wx.ALIGN_CENTER_VERTICAL)
        grid.Add(self.cmb_branch, 1, wx.EXPAND)
        grid.Add(lbl_base_dir, 0, wx.ALIGN_CENTER_VERTICAL)
        grid.Add(base_dir_row, 1, wx.EXPAND)

        sizer_dest.Add(grid, 1, wx.EXPAND | wx.ALL, 8)
        root.Add(sizer_dest, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)

        # 3. Archivos a publicar
        sizer_files = wx.StaticBoxSizer(wx.VERTICAL, self.panel, "Archivos a publicar")
        box_files = sizer_files.GetStaticBox()

        lbl_queue = wx.StaticText(
            box_files,
            label="Cola de archi&vos (F2 edita ruta, Supr quita seleccionados):",
        )
        self.list_files = wx.ListCtrl(
            box_files,
            style=wx.LC_REPORT | wx.BORDER_SUNKEN,
        )
        set_accessible_name(
            self.list_files,
            "Lista de archivos preparados para publicar en GitHub",
        )
        self.list_files.InsertColumn(0, "Archivo local", width=260)
        self.list_files.InsertColumn(1, "Ruta en el repositorio", width=260)
        self.list_files.InsertColumn(2, "Tamaño", width=95)
        self.list_files.InsertColumn(3, "Estado", width=130)
        self.list_files.SetDropTarget(_QueueDropTarget(self))

        file_btns = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_add_files = wx.Button(box_files, label="&Agregar archivos...")
        self.btn_add_folder = wx.Button(box_files, label="Agregar car&peta...")
        self.btn_edit_path = wx.Button(box_files, label="&Editar ruta...")
        self.btn_remove_files = wx.Button(box_files, label="&Quitar")
        self.btn_clear_files = wx.Button(box_files, label="&Vaciar lista")

        file_btns.Add(self.btn_add_files, 0, wx.RIGHT, 6)
        file_btns.Add(self.btn_add_folder, 0, wx.RIGHT, 6)
        file_btns.Add(self.btn_edit_path, 0, wx.RIGHT, 6)
        file_btns.Add(self.btn_remove_files, 0, wx.RIGHT, 6)
        file_btns.AddStretchSpacer(1)
        file_btns.Add(self.btn_clear_files, 0)

        sizer_files.Add(lbl_queue, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sizer_files.Add(self.list_files, 1, wx.EXPAND | wx.ALL, 8)
        sizer_files.Add(file_btns, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        root.Add(sizer_files, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)

        # 4. Commit y publicación
        sizer_commit = wx.StaticBoxSizer(
            wx.VERTICAL, self.panel, "Confirmación (Commit) y envío"
        )
        box_commit = sizer_commit.GetStaticBox()

        lbl_msg = wx.StaticText(box_commit, label="Mensa&je del commit:")
        self.txt_commit_msg = wx.TextCtrl(box_commit)
        self.txt_commit_msg.SetHint("Ej.: Agregar documentación y recursos iniciales")
        set_accessible_name(self.txt_commit_msg, "Mensaje del commit")

        lbl_desc = wx.StaticText(
            box_commit, label="&Descripción extendida (opcional):"
        )
        self.txt_commit_desc = wx.TextCtrl(
            box_commit,
            style=wx.TE_MULTILINE,
            size=(-1, 52),
        )
        set_accessible_name(
            self.txt_commit_desc, "Descripción extendida opcional del commit"
        )

        self.gauge = wx.Gauge(box_commit, range=100)
        set_accessible_name(self.gauge, "Progreso de publicación")

        pub_btns = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_publish = wx.Button(box_commit, label="&Publicar en GitHub")
        self.btn_publish.SetDefault()
        self.btn_cancel_upload = wx.Button(box_commit, label="Cance&lar subida")
        self.btn_cancel_upload.Disable()
        pub_btns.Add(self.btn_publish, 0, wx.RIGHT, 8)
        pub_btns.Add(self.btn_cancel_upload, 0)

        sizer_commit.Add(lbl_msg, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sizer_commit.Add(self.txt_commit_msg, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 4)
        sizer_commit.Add(lbl_desc, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sizer_commit.Add(
            self.txt_commit_desc, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 4
        )
        sizer_commit.Add(self.gauge, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sizer_commit.Add(pub_btns, 0, wx.ALL, 8)
        root.Add(sizer_commit, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)

        # 5. Registro de actividad
        lbl_log = wx.StaticText(self.panel, label="Re&gistro de actividad:")
        self.txt_log = wx.TextCtrl(
            self.panel,
            style=wx.TE_MULTILINE | wx.TE_READONLY,
            size=(-1, 84),
        )
        set_accessible_name(self.txt_log, "Registro de actividad de la aplicación")

        root.Add(lbl_log, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        root.Add(self.txt_log, 0, wx.EXPAND | wx.ALL, 10)

        self.panel.SetSizer(root)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(self.panel, 1, wx.EXPAND)
        self.SetSizer(outer)

    def _build_accelerators(self) -> None:
        self._id_publish_f5 = wx.NewIdRef()
        accel = wx.AcceleratorTable(
            [
                (wx.ACCEL_CTRL, ord("O"), self.mi_add_files.GetId()),
                (wx.ACCEL_CTRL | wx.ACCEL_SHIFT, ord("O"), self.mi_add_folder.GetId()),
                (wx.ACCEL_CTRL, wx.WXK_RETURN, self.mi_publish.GetId()),
                (wx.ACCEL_NORMAL, wx.WXK_F5, self._id_publish_f5),
                (wx.ACCEL_CTRL, ord("R"), self.mi_refresh_repos.GetId()),
                (wx.ACCEL_CTRL, ord("N"), self.mi_new_repo.GetId()),
                (wx.ACCEL_CTRL, ord("L"), self.mi_account.GetId()),
                (wx.ACCEL_NORMAL, wx.WXK_F1, self.mi_shortcuts.GetId()),
            ]
        )
        self.SetAcceleratorTable(accel)

    def _bind_events(self) -> None:
        self.Bind(wx.EVT_MENU, self._on_add_files, self.mi_add_files)
        self.Bind(wx.EVT_MENU, self._on_add_folder, self.mi_add_folder)
        self.Bind(wx.EVT_MENU, self._on_publish, self.mi_publish)
        self.Bind(wx.EVT_MENU, self._on_publish, id=self._id_publish_f5)
        self.Bind(wx.EVT_MENU, lambda _e: self.Close(), self.mi_exit)

        self.Bind(wx.EVT_MENU, self._on_open_account_dialog, self.mi_account)
        self.Bind(wx.EVT_MENU, self._on_auto_detect_account, self.mi_auto_detect)

        self.Bind(wx.EVT_MENU, self._on_refresh_repos, self.mi_refresh_repos)
        self.Bind(wx.EVT_MENU, self._on_new_repo, self.mi_new_repo)
        self.Bind(wx.EVT_MENU, self._on_open_repo_in_browser, self.mi_open_repo_web)
        self.Bind(wx.EVT_MENU, self._on_show_shortcuts, self.mi_shortcuts)

        self.btn_account.Bind(wx.EVT_BUTTON, self._on_open_account_dialog)
        self.btn_refresh_repos.Bind(wx.EVT_BUTTON, self._on_refresh_repos)
        self.btn_new_repo.Bind(wx.EVT_BUTTON, self._on_new_repo)
        self.cmb_repo.Bind(wx.EVT_COMBOBOX, self._on_repo_selected)
        self.btn_apply_base.Bind(wx.EVT_BUTTON, self._on_apply_base_folder)

        self.btn_add_files.Bind(wx.EVT_BUTTON, self._on_add_files)
        self.btn_add_folder.Bind(wx.EVT_BUTTON, self._on_add_folder)
        self.btn_edit_path.Bind(wx.EVT_BUTTON, self._on_edit_selected_path)
        self.btn_remove_files.Bind(wx.EVT_BUTTON, self._on_remove_selected)
        self.btn_clear_files.Bind(wx.EVT_BUTTON, self._on_clear_queue)
        self.list_files.Bind(wx.EVT_KEY_DOWN, self._on_list_key_down)
        self.list_files.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._on_edit_selected_path)
        self.list_files.Bind(wx.EVT_LIST_ITEM_SELECTED, lambda _e: self._update_controls_state())
        self.list_files.Bind(wx.EVT_LIST_ITEM_DESELECTED, lambda _e: self._update_controls_state())

        self.btn_publish.Bind(wx.EVT_BUTTON, self._on_publish)
        self.btn_cancel_upload.Bind(wx.EVT_BUTTON, self._on_cancel_upload)
        self.Bind(wx.EVT_CLOSE, self._on_close)

    # ---- Utilidades de estado, registro y accesibilidad ----

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        if self.txt_log.GetValue():
            self.txt_log.AppendText("\n" + line)
        else:
            self.txt_log.SetValue(line)

    def _set_status(
        self,
        message: str,
        announce_sr: bool = True,
        important: bool = False,
        kind: int = 4,
    ) -> None:
        self.SetStatusText(message, 0)
        if announce_sr:
            announce(self, message, important=important, kind=kind)

    def _update_queue_summary(self) -> None:
        count = len(self._queue)
        total_bytes = sum(item.size_bytes for item in self._queue)
        if count == 0:
            summary = "0 archivos"
        elif count == 1:
            summary = f"1 archivo ({format_file_size(total_bytes)})"
        else:
            summary = f"{count} archivos ({format_file_size(total_bytes)})"
        self.SetStatusText(summary, 1)

    def _update_controls_state(self) -> None:
        connected = self._client is not None
        has_items = len(self._queue) > 0
        has_selection = self.list_files.GetSelectedItemCount() > 0
        busy = self._is_publishing

        self.btn_account.Enable(not busy)
        self.btn_refresh_repos.Enable(connected and not busy)
        self.btn_new_repo.Enable(connected and not busy)
        self.cmb_repo.Enable(not busy)
        self.cmb_branch.Enable(not busy)
        self.txt_base_folder.Enable(not busy)
        self.btn_apply_base.Enable(has_items and not busy)

        self.btn_add_files.Enable(not busy)
        self.btn_add_folder.Enable(not busy)
        self.btn_edit_path.Enable(has_selection and not busy)
        self.btn_remove_files.Enable(has_selection and not busy)
        self.btn_clear_files.Enable(has_items and not busy)

        self.txt_commit_msg.Enable(not busy)
        self.txt_commit_desc.Enable(not busy)
        self.btn_publish.Enable(connected and has_items and not busy)
        self.btn_cancel_upload.Enable(busy)

        self.mi_publish.Enable(connected and has_items and not busy)
        self.mi_refresh_repos.Enable(connected and not busy)
        self.mi_new_repo.Enable(connected and not busy)

    # ---- Conexión y gestión de cuenta ----

    def _startup_auto_connect(self) -> None:
        self._log("Buscando una cuenta existente de GitHub en el equipo...")
        self._set_status("Buscando cuenta existente de GitHub...", announce_sr=False)

        def worker() -> None:
            cred = auto_detect_existing_account()
            if not cred:
                wx.CallAfter(self._on_no_auto_account)
                return
            try:
                client = GitHubClient(cred.token)
                profile = client.get_user()
                repos = client.list_repositories()
                wx.CallAfter(
                    self._apply_connected_account,
                    cred.token,
                    profile,
                    cred.source,
                    repos,
                    True,
                )
            except (GitHubAPIError, ValueError) as exc:
                wx.CallAfter(self._on_auto_connect_failed, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_no_auto_account(self) -> None:
        if not self:
            return
        msg = (
            "No se detectó una sesión guardada. Pulsa Ctrl+L o 'Cambiar cuenta' "
            "para conectar tu cuenta existente de GitHub."
        )
        self._log(msg)
        self._set_status("Sin cuenta conectada.", announce_sr=True, important=False)
        self._update_controls_state()

    def _on_auto_connect_failed(self, err: str) -> None:
        if not self:
            return
        self._log(f"La credencial detectada no pudo validar la cuenta: {err}")
        self._set_status(
            "No se pudo validar la sesión detectada. Usa Ctrl+L para reconectar.",
            announce_sr=True,
            important=True,
        )
        self._update_controls_state()

    def _apply_connected_account(
        self,
        token: str,
        profile: UserProfile,
        source: str,
        repos: Optional[list[RepositoryInfo]] = None,
        announce_welcome: bool = True,
    ) -> None:
        self._token = token
        self._profile = profile
        self._source = source
        self._client = GitHubClient(token)

        name_part = f" — {profile.name}" if profile.name else ""
        self.txt_account.ChangeValue(f"@{profile.login}{name_part} ({source})")
        self._log(f"Cuenta conectada: @{profile.login} mediante {source}.")

        if repos is not None:
            self._populate_repositories(repos)
        else:
            self._load_repositories_async()

        self._update_controls_state()
        if announce_welcome:
            count_msg = (
                f" {len(repos)} repositorios cargados." if repos is not None else ""
            )
            self._set_status(
                f"Conectado como @{profile.login}.{count_msg}",
                announce_sr=True,
                important=False,
            )

    def _clear_account(self) -> None:
        self._token = ""
        self._profile = None
        self._source = ""
        self._client = None
        self._repos = []
        self._repo_map = {}
        self.txt_account.ChangeValue("Sin conectar")
        self.cmb_repo.Clear()
        self.cmb_repo.SetValue("")
        self.cmb_branch.Clear()
        self.cmb_branch.SetValue("main")
        self._log("Sesión de GitHub cerrada.")
        self._set_status("Sin cuenta conectada.", announce_sr=True)
        self._update_controls_state()

    def _on_open_account_dialog(self, _event: wx.Event) -> None:
        dlg = AccountDialog(
            self,
            current_profile=self._profile,
            current_source=self._source,
            current_token=self._token,
        )
        try:
            res = dlg.ShowModal()
            if dlg.session_cleared and not dlg.connected_profile:
                self._clear_account()
            elif res == wx.ID_OK and dlg.connected_profile and dlg.connected_token:
                self._apply_connected_account(
                    dlg.connected_token,
                    dlg.connected_profile,
                    dlg.connected_source,
                    repos=None,
                    announce_welcome=True,
                )
        finally:
            dlg.Destroy()

    def _on_auto_detect_account(self, _event: wx.CommandEvent) -> None:
        self._startup_auto_connect()

    # ---- Repositorios y ramas ----

    def _populate_repositories(
        self, repos: list[RepositoryInfo], select_full_name: str = ""
    ) -> None:
        previous = select_full_name or self.cmb_repo.GetValue().strip()
        self._repos = repos
        self._repo_map = {r.full_name: r for r in repos}

        self.cmb_repo.Freeze()
        try:
            self.cmb_repo.Clear()
            for r in repos:
                self.cmb_repo.Append(r.full_name)
        finally:
            self.cmb_repo.Thaw()

        if previous and previous in self._repo_map:
            self.cmb_repo.SetValue(previous)
            self._load_branches_for_selected_repo()
        elif repos:
            self.cmb_repo.SetSelection(0)
            self._load_branches_for_selected_repo()
        else:
            self.cmb_branch.Clear()
            self.cmb_branch.SetValue("main")

    def _load_repositories_async(self, select_full_name: str = "") -> None:
        if not self._client:
            return
        client = self._client
        self._set_status("Actualizando lista de repositorios...", announce_sr=False)

        def worker() -> None:
            try:
                repos = client.list_repositories()
                wx.CallAfter(
                    self._on_repos_loaded, repos, select_full_name
                )
            except GitHubAPIError as exc:
                wx.CallAfter(self._on_repo_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_repos_loaded(
        self, repos: list[RepositoryInfo], select_full_name: str
    ) -> None:
        if not self:
            return
        self._populate_repositories(repos, select_full_name=select_full_name)
        msg = f"Se cargaron {len(repos)} repositorios."
        self._log(msg)
        self._set_status(msg, announce_sr=True)

    def _on_repo_error(self, error_msg: str) -> None:
        if not self:
            return
        self._log(f"Error al consultar repositorios: {error_msg}")
        self._set_status(error_msg, announce_sr=True, important=True)

    def _on_refresh_repos(self, _event: wx.Event) -> None:
        self._load_repositories_async()

    def _on_repo_selected(self, _event: wx.CommandEvent) -> None:
        self._load_branches_for_selected_repo()

    def _load_branches_for_selected_repo(self) -> None:
        if not self._client:
            return
        raw_slug = self.cmb_repo.GetValue().strip()
        if not raw_slug:
            return
        try:
            owner, repo = parse_repo_slug(raw_slug)
        except ValueError:
            return

        client = self._client
        repo_info = self._repo_map.get(f"{owner}/{repo}")
        default_branch = repo_info.default_branch if repo_info else "main"

        def worker() -> None:
            try:
                branches = client.list_branches(owner, repo)
                wx.CallAfter(self._on_branches_loaded, branches, default_branch)
            except GitHubAPIError:
                wx.CallAfter(self._on_branches_loaded, [], default_branch)

        threading.Thread(target=worker, daemon=True).start()

    def _on_branches_loaded(self, branches: list[str], default_branch: str) -> None:
        if not self:
            return
        self.cmb_branch.Freeze()
        try:
            self.cmb_branch.Clear()
            if branches:
                for b in branches:
                    self.cmb_branch.Append(b)
                if default_branch in branches:
                    self.cmb_branch.SetValue(default_branch)
                else:
                    self.cmb_branch.SetSelection(0)
            else:
                self.cmb_branch.Append(default_branch or "main")
                self.cmb_branch.SetValue(default_branch or "main")
        finally:
            self.cmb_branch.Thaw()

    def _on_new_repo(self, _event: wx.Event) -> None:
        if not self._client:
            wx.MessageBox(
                "Primero conecta tu cuenta de GitHub.",
                "Cuenta requerida",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            return
        dlg = NewRepoDialog(self)
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            name, desc, private, auto_init = dlg.get_values()
        finally:
            dlg.Destroy()

        client = self._client
        self._set_status(f"Creando repositorio '{name}'...", announce_sr=True)

        def worker() -> None:
            try:
                repo = client.create_repository(
                    name=name,
                    description=desc,
                    private=private,
                    auto_init=auto_init,
                )
                repos = client.list_repositories()
                wx.CallAfter(self._on_repo_created, repo, repos)
            except (GitHubAPIError, ValueError) as exc:
                wx.CallAfter(self._on_repo_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_repo_created(
        self, created: RepositoryInfo, repos: list[RepositoryInfo]
    ) -> None:
        if not self:
            return
        self._populate_repositories(repos, select_full_name=created.full_name)
        msg = f"Repositorio '{created.full_name}' creado y seleccionado."
        self._log(msg)
        self._set_status(
            msg,
            announce_sr=True,
            important=True,
            kind=NOTIFICATION_KIND_ACTION_COMPLETED,
        )

    def _on_open_repo_in_browser(self, _event: wx.Event) -> None:
        raw_slug = self.cmb_repo.GetValue().strip()
        try:
            owner, repo = parse_repo_slug(raw_slug)
        except ValueError as exc:
            wx.MessageBox(
                str(exc), "Repositorio inválido", wx.OK | wx.ICON_WARNING, parent=self
            )
            return
        url = f"https://github.com/{owner}/{repo}"
        webbrowser.open(url)
        self._set_status(f"Abriendo {url} en el navegador.", announce_sr=True)

    # ---- Gestión de archivos en cola ----

    def _refresh_list_ctrl(self) -> None:
        self.list_files.Freeze()
        try:
            self.list_files.DeleteAllItems()
            for idx, item in enumerate(self._queue):
                row = self.list_files.InsertItem(idx, item.local_path)
                self.list_files.SetItem(row, 1, item.repo_path)
                self.list_files.SetItem(row, 2, format_file_size(item.size_bytes))
                self.list_files.SetItem(row, 3, item.status)
        finally:
            self.list_files.Thaw()
        self._update_queue_summary()
        self._update_controls_state()

    def _add_upload_items(self, new_items: list[UploadItem]) -> tuple[int, int]:
        existing_paths = {item.repo_path for item in self._queue}
        added = 0
        skipped = 0
        large_warnings: list[str] = []

        for item in new_items:
            if item.repo_path in existing_paths:
                skipped += 1
                continue
            existing_paths.add(item.repo_path)
            self._queue.append(item)
            added += 1
            if item.size_bytes > WARN_FILE_BYTES:
                large_warnings.append(
                    f"{os.path.basename(item.local_path)} ({format_file_size(item.size_bytes)})"
                )

        if added > 0:
            self._refresh_list_ctrl()
        if large_warnings:
            self._log(
                "Advertencia: archivos grandes (>50 MB, límite API 100 MB): "
                + ", ".join(large_warnings)
            )
        return added, skipped

    def add_paths(self, paths: list[str]) -> None:
        """Agrega archivos y carpetas (por diálogo o arrastrar y soltar) a la cola."""
        base_folder = self.txt_base_folder.GetValue().strip()
        collected: list[UploadItem] = []

        for path in paths:
            if os.path.isfile(path):
                try:
                    repo_path = join_repo_path(base_folder, os.path.basename(path))
                    collected.append(
                        UploadItem(
                            local_path=os.path.abspath(path),
                            repo_path=repo_path,
                            size_bytes=os.path.getsize(path),
                        )
                    )
                except ValueError as exc:
                    self._log(f"Omitido '{path}': {exc}")
            elif os.path.isdir(path):
                try:
                    collected.extend(
                        collect_directory_items(path, base_repo_folder=base_folder)
                    )
                except ValueError as exc:
                    self._log(f"Omitida carpeta '{path}': {exc}")

        added, skipped = self._add_upload_items(collected)
        if added == 0 and skipped == 0:
            self._set_status("No se encontraron archivos para agregar.", announce_sr=True)
            return

        parts = [f"Se agregaron {added} archivo(s) a la cola."]
        if skipped:
            parts.append(f"{skipped} omitido(s) por ruta duplicada en el repositorio.")
        msg = " ".join(parts)
        self._log(msg)
        self._set_status(msg, announce_sr=True)

    def _on_add_files(self, _event: wx.Event) -> None:
        with wx.FileDialog(
            self,
            message="Seleccionar archivos para publicar en GitHub",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE,
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.add_paths(dlg.GetPaths())

    def _on_add_folder(self, _event: wx.Event) -> None:
        with wx.DirDialog(
            self,
            message="Seleccionar carpeta para publicar (se conservará su estructura)",
            style=wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.add_paths([dlg.GetPath()])

    def _get_selected_indices(self) -> list[int]:
        indices: list[int] = []
        idx = self.list_files.GetFirstSelected()
        while idx != -1:
            indices.append(idx)
            idx = self.list_files.GetNextSelected(idx)
        return indices

    def _on_edit_selected_path(self, _event: wx.Event) -> None:
        indices = self._get_selected_indices()
        if not indices:
            return
        idx = indices[0]
        item = self._queue[idx]
        dlg = EditRepoPathDialog(self, item.local_path, item.repo_path)
        try:
            if dlg.ShowModal() == wx.ID_OK:
                new_path = dlg.get_repo_path()
                duplicate = any(
                    i != idx and other.repo_path == new_path
                    for i, other in enumerate(self._queue)
                )
                if duplicate:
                    wx.MessageBox(
                        f"Ya existe otro archivo con la ruta destino '{new_path}'.",
                        "Ruta duplicada",
                        wx.OK | wx.ICON_WARNING,
                        parent=self,
                    )
                    return
                item.repo_path = new_path
                item.status = "Pendiente"
                self.list_files.SetItem(idx, 1, new_path)
                self.list_files.SetItem(idx, 3, item.status)
                self._set_status(
                    f"Ruta destino actualizada a {new_path}.", announce_sr=True
                )
        finally:
            dlg.Destroy()

    def _on_apply_base_folder(self, _event: wx.Event) -> None:
        if not self._queue:
            return
        base_raw = self.txt_base_folder.GetValue().strip()
        try:
            base_norm = normalize_repo_path(base_raw) if base_raw else ""
        except ValueError as exc:
            wx.MessageBox(str(exc), "Carpeta inválida", wx.OK | wx.ICON_WARNING, parent=self)
            self.txt_base_folder.SetFocus()
            return

        new_paths: list[str] = []
        for item in self._queue:
            filename = item.repo_path.split("/")[-1]
            new_paths.append(f"{base_norm}/{filename}" if base_norm else filename)

        if len(set(new_paths)) != len(new_paths):
            wx.MessageBox(
                "Aplicar esta carpeta base produciría nombres de archivo duplicados en el mismo nivel.",
                "Conflicto de rutas",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            return

        for idx, (item, new_path) in enumerate(zip(self._queue, new_paths)):
            item.repo_path = new_path
            item.status = "Pendiente"
            self.list_files.SetItem(idx, 1, new_path)
            self.list_files.SetItem(idx, 3, item.status)

        msg = (
            f"Carpeta base '{base_norm}' aplicada a {len(self._queue)} archivo(s)."
            if base_norm
            else "Rutas restauradas a la raíz del repositorio."
        )
        self._log(msg)
        self._set_status(msg, announce_sr=True)

    def _on_remove_selected(self, _event: wx.Event) -> None:
        indices = self._get_selected_indices()
        if not indices:
            return
        for idx in sorted(indices, reverse=True):
            del self._queue[idx]
        self._refresh_list_ctrl()
        if self._queue:
            focus_idx = min(indices[0], len(self._queue) - 1)
            self.list_files.Select(focus_idx)
            self.list_files.Focus(focus_idx)
        msg = f"Se quitaron {len(indices)} archivo(s) de la lista."
        self._set_status(msg, announce_sr=True)

    def _on_clear_queue(self, _event: wx.Event) -> None:
        if not self._queue:
            return
        self._queue.clear()
        self._refresh_list_ctrl()
        self._set_status("Lista de archivos vaciada.", announce_sr=True)

    def _on_list_key_down(self, event: wx.KeyEvent) -> None:
        key = event.GetKeyCode()
        if key in (wx.WXK_DELETE, wx.WXK_NUMPAD_DELETE):
            self._on_remove_selected(event)
            return
        if key == wx.WXK_F2:
            self._on_edit_selected_path(event)
            return
        event.Skip()

    # ---- Publicación en GitHub ----

    def _on_publish(self, _event: wx.Event) -> None:
        if self._is_publishing:
            return
        if not self._client:
            wx.MessageBox(
                "Primero conecta una cuenta existente de GitHub (Ctrl+L).",
                "Cuenta no conectada",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            self.btn_account.SetFocus()
            return

        if not self._queue:
            wx.MessageBox(
                "Agrega al menos un archivo a la cola antes de publicar.",
                "Lista vacía",
                wx.OK | wx.ICON_WARNING,
                parent=self,
            )
            self.btn_add_files.SetFocus()
            return

        raw_repo = self.cmb_repo.GetValue().strip()
        try:
            owner, repo = parse_repo_slug(raw_repo)
        except ValueError as exc:
            announce(self, str(exc), important=True)
            wx.MessageBox(str(exc), "Repositorio inválido", wx.OK | wx.ICON_WARNING, parent=self)
            self.cmb_repo.SetFocus()
            return

        branch = self.cmb_branch.GetValue().strip()
        if not branch:
            msg = "Especifica una rama destino (por ejemplo, main)."
            announce(self, msg, important=True)
            wx.MessageBox(msg, "Falta la rama", wx.OK | wx.ICON_WARNING, parent=self)
            self.cmb_branch.SetFocus()
            return

        commit_title = self.txt_commit_msg.GetValue().strip()
        if not commit_title:
            msg = "Escribe un mensaje para el commit antes de publicar."
            announce(self, msg, important=True)
            wx.MessageBox(
                msg, "Mensaje de commit requerido", wx.OK | wx.ICON_WARNING, parent=self
            )
            self.txt_commit_msg.SetFocus()
            return

        commit_desc = self.txt_commit_desc.GetValue().strip()
        full_commit_msg = (
            f"{commit_title}\n\n{commit_desc}" if commit_desc else commit_title
        )

        # Preparar copia y validar antes de lanzar el hilo
        items_copy = [
            UploadItem(
                local_path=it.local_path,
                repo_path=it.repo_path,
                size_bytes=it.size_bytes,
                status="Pendiente",
            )
            for it in self._queue
        ]
        try:
            GitHubClient.validate_items(items_copy)
        except (ValueError, FileNotFoundError) as exc:
            announce(self, str(exc), important=True)
            wx.MessageBox(str(exc), "Error de validación", wx.OK | wx.ICON_ERROR, parent=self)
            return

        self._queue = items_copy
        self._refresh_list_ctrl()

        repo_info = self._repo_map.get(f"{owner}/{repo}")
        base_branch = repo_info.default_branch if repo_info else None

        self._is_publishing = True
        self._cancel_event = threading.Event()
        self.gauge.SetRange(len(items_copy) + 1)
        self.gauge.SetValue(0)
        self._update_controls_state()

        start_msg = (
            f"Publicando {len(items_copy)} archivo(s) en {owner}/{repo} (rama {branch})..."
        )
        self._log(start_msg)
        self._set_status(start_msg, announce_sr=True, important=True)

        client = self._client
        cancel_event = self._cancel_event

        def progress_cb(index: int, total: int, item: UploadItem, status: str) -> None:
            wx.CallAfter(self._on_publish_progress, index, total, item, status)

        def worker() -> None:
            try:
                result = client.publish_files(
                    owner=owner,
                    repo=repo,
                    branch=branch,
                    items=items_copy,
                    commit_message=full_commit_msg,
                    create_branch_from=base_branch,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                )
                wx.CallAfter(self._on_publish_success, owner, repo, result)
            except PublishCancelledError:
                wx.CallAfter(self._on_publish_cancelled)
            except (GitHubAPIError, ValueError, OSError) as exc:
                wx.CallAfter(self._on_publish_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_publish_progress(
        self, index: int, total: int, item: UploadItem, status: str
    ) -> None:
        if not self:
            return
        row_idx = index - 1
        if 0 <= row_idx < self.list_files.GetItemCount():
            self.list_files.SetItem(row_idx, 3, status)
        self.gauge.SetValue(index)
        msg = f"Archivo {index} de {total}: {os.path.basename(item.local_path)} — {status}"
        self.SetStatusText(msg, 0)
        if status.startswith("Subiendo"):
            announce(self, msg, important=False)

    def _on_publish_success(
        self, owner: str, repo: str, result: PublishResult
    ) -> None:
        if not self:
            return
        self._is_publishing = False
        self._cancel_event = None
        self.gauge.SetValue(self.gauge.GetRange())
        for idx, item in enumerate(self._queue):
            item.status = "Publicado"
            if idx < self.list_files.GetItemCount():
                self.list_files.SetItem(idx, 3, "Publicado")
        self._update_controls_state()

        short_sha = result.commit_sha[:7] if result.commit_sha else "N/A"
        branch_note = " (rama nueva creada)" if result.created_branch else ""
        msg = (
            f"Publicación completada: {result.files_published} archivo(s) en "
            f"{owner}/{repo}, rama {result.branch}{branch_note}. Commit {short_sha}."
        )
        self._log(msg)
        self._set_status(
            msg,
            announce_sr=True,
            important=True,
            kind=NOTIFICATION_KIND_ACTION_COMPLETED,
        )
        self._load_branches_for_selected_repo()

        dlg = wx.MessageDialog(
            self,
            f"{msg}\n\n¿Deseas abrir el repositorio en tu navegador web?",
            "Publicación completada",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_INFORMATION,
        )
        try:
            if dlg.ShowModal() == wx.ID_YES:
                target_url = (
                    result.commit_url
                    or f"https://github.com/{owner}/{repo}/tree/{result.branch}"
                )
                webbrowser.open(target_url)
        finally:
            dlg.Destroy()

    def _on_publish_cancelled(self) -> None:
        if not self:
            return
        self._is_publishing = False
        self._cancel_event = None
        self.gauge.SetValue(0)
        self._update_controls_state()
        msg = "Publicación cancelada por el usuario."
        self._log(msg)
        self._set_status(
            msg,
            announce_sr=True,
            important=True,
            kind=NOTIFICATION_KIND_ACTION_ABORTED,
        )

    def _on_publish_error(self, error_msg: str) -> None:
        if not self:
            return
        self._is_publishing = False
        self._cancel_event = None
        self.gauge.SetValue(0)
        self._update_controls_state()
        self._log(f"Error al publicar: {error_msg}")
        self._set_status(
            f"Error al publicar: {error_msg}",
            announce_sr=True,
            important=True,
            kind=NOTIFICATION_KIND_ACTION_ABORTED,
        )
        wx.MessageBox(
            error_msg,
            "Error al publicar en GitHub",
            wx.OK | wx.ICON_ERROR,
            parent=self,
        )

    def _on_cancel_upload(self, _event: wx.CommandEvent) -> None:
        if self._is_publishing and self._cancel_event is not None:
            self._cancel_event.set()
            self.btn_cancel_upload.Disable()
            self._set_status("Cancelando publicación...", announce_sr=True)

    def _on_show_shortcuts(self, _event: wx.Event) -> None:
        dlg = ShortcutsDialog(self)
        try:
            dlg.ShowModal()
        finally:
            dlg.Destroy()

    def _on_close(self, event: wx.CloseEvent) -> None:
        if self._is_publishing and event.CanVeto():
            res = wx.MessageBox(
                "Hay una publicación en curso. ¿Deseas cancelar y cerrar la aplicación?",
                "Publicación en progreso",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                parent=self,
            )
            if res != wx.YES:
                event.Veto()
                return
            if self._cancel_event is not None:
                self._cancel_event.set()
        event.Skip()

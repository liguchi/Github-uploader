"""Cliente de la API REST de GitHub para publicar archivos en repositorios."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import os
import threading
from typing import Callable, Iterable, Optional
from urllib.parse import quote

import requests

API_BASE_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
MAX_FILE_BYTES = 100 * 1024 * 1024  # Límite de 100 MB de la API REST de GitHub
WARN_FILE_BYTES = 50 * 1024 * 1024
DEFAULT_TIMEOUT = 30
UPLOAD_TIMEOUT = 120


class GitHubAPIError(Exception):
    """Error al comunicarse con la API de GitHub."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PublishCancelledError(Exception):
    """La publicación fue cancelada por el usuario."""


@dataclass
class UserProfile:
    login: str
    name: str = ""
    html_url: str = ""
    scopes: list[str] = field(default_factory=list)


@dataclass
class RepositoryInfo:
    full_name: str
    owner: str
    name: str
    private: bool
    default_branch: str
    description: str = ""
    html_url: str = ""
    can_push: bool = True


@dataclass
class UploadItem:
    local_path: str
    repo_path: str
    size_bytes: int
    status: str = "Pendiente"


@dataclass
class PublishResult:
    commit_sha: str
    commit_url: str
    branch: str
    files_published: int
    created_branch: bool = False


ProgressCallback = Callable[[int, int, UploadItem, str], None]


def normalize_repo_path(path: str) -> str:
    """Normaliza una ruta destino dentro del repositorio GitHub."""
    cleaned = path.replace("\\", "/").strip()
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts:
        raise ValueError("La ruta destino en el repositorio no puede estar vacía.")
    if any(part == ".." for part in parts):
        raise ValueError(f"Ruta destino inválida (contiene '..'): {path}")
    return "/".join(parts)


def join_repo_path(base_folder: str, relative_path: str) -> str:
    """Combina una carpeta base opcional con la ruta relativa del archivo."""
    rel = normalize_repo_path(relative_path)
    base_clean = base_folder.replace("\\", "/").strip().strip("/")
    if not base_clean:
        return rel
    base_norm = normalize_repo_path(base_clean)
    return f"{base_norm}/{rel}"


def parse_repo_slug(raw: str) -> tuple[str, str]:
    """Extrae (owner, repo) desde 'owner/repo' o una URL de GitHub."""
    text = raw.strip()
    if text.startswith(("https://", "http://")):
        for prefix in ("https://github.com/", "http://github.com/"):
            if text.lower().startswith(prefix):
                text = text[len(prefix) :]
                break
    text = text.strip("/")
    if text.endswith(".git"):
        text = text[:-4]
    parts = [p for p in text.split("/") if p]
    if len(parts) < 2:
        raise ValueError(
            "Formato de repositorio inválido. Usa 'usuario/repositorio' o una URL de GitHub."
        )
    return parts[0], parts[1]


def format_file_size(size_bytes: int) -> str:
    """Formatea un tamaño en bytes de manera legible."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


def collect_directory_items(
    directory: str,
    base_repo_folder: str = "",
    include_hidden: bool = False,
) -> list[UploadItem]:
    """Recorre recursivamente una carpeta y genera elementos listos para publicar."""
    abs_dir = os.path.abspath(directory)
    if not os.path.isdir(abs_dir):
        raise ValueError(f"La carpeta no existe: {directory}")

    items: list[UploadItem] = []
    for root, dirs, files in os.walk(abs_dir):
        dirs[:] = sorted(
            d
            for d in dirs
            if d != ".git" and (include_hidden or not d.startswith("."))
        )
        for filename in sorted(files):
            if not include_hidden and filename.startswith("."):
                continue
            full_path = os.path.join(root, filename)
            rel_path = os.path.relpath(full_path, abs_dir)
            repo_path = join_repo_path(base_repo_folder, rel_path)
            size_bytes = os.path.getsize(full_path)
            items.append(
                UploadItem(
                    local_path=full_path,
                    repo_path=repo_path,
                    size_bytes=size_bytes,
                )
            )
    return items


class GitHubClient:
    """Cliente HTTP para interactuar con la API REST de GitHub."""

    def __init__(
        self,
        token: str,
        base_url: str = API_BASE_URL,
        session: Optional[requests.Session] = None,
    ) -> None:
        if not token or not token.strip():
            raise ValueError("El token de acceso de GitHub no puede estar vacío.")
        self.token = token.strip()
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "GitHubUploader-wxPython/1.0",
            }
        )

    def _request(
        self,
        method: str,
        endpoint: str,
        timeout: int = DEFAULT_TIMEOUT,
        **kwargs,
    ) -> requests.Response:
        url = f"{self.base_url}{endpoint}"
        try:
            resp = self.session.request(method, url, timeout=timeout, **kwargs)
        except requests.Timeout as exc:
            raise GitHubAPIError(
                "Tiempo de espera agotado al conectar con GitHub. Verifica tu conexión."
            ) from exc
        except requests.RequestException as exc:
            raise GitHubAPIError(
                f"Error de red al conectar con GitHub: {exc}"
            ) from exc

        if resp.status_code >= 400:
            raise GitHubAPIError(
                self._format_error_message(resp),
                status_code=resp.status_code,
            )
        return resp

    @staticmethod
    def _format_error_message(resp: requests.Response) -> str:
        detail = ""
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                detail = payload.get("message", "")
                errors = payload.get("errors")
                if isinstance(errors, list) and errors:
                    extra = ", ".join(
                        str(e.get("message") or e.get("code") or e)
                        for e in errors
                        if isinstance(e, dict)
                    )
                    if extra:
                        detail = f"{detail} ({extra})" if detail else extra
        except ValueError:
            detail = (resp.text or "").strip()[:200]

        code = resp.status_code
        if code == 401:
            return (
                "Credenciales inválidas o expiradas (401). "
                "Vuelve a conectar tu cuenta existente de GitHub."
            )
        if code == 403:
            if "rate limit" in detail.lower():
                return "Límite de peticiones de la API de GitHub alcanzado (403)."
            return (
                f"Acceso denegado o permisos insuficientes (403): {detail or 'sin detalles'}. "
                "Asegúrate de que el token tenga el permiso 'repo'."
            )
        if code == 404:
            return (
                f"Recurso no encontrado en GitHub (404): {detail or 'verifica repositorio, rama o permisos'}."
            )
        if code == 409:
            return f"Conflicto en el repositorio (409): {detail or 'posible repositorio vacío o cambio concurrente'}."
        if code == 422:
            return f"Datos inválidos para GitHub (422): {detail or 'verifica los campos'}."
        return f"Error de GitHub ({code}): {detail or resp.reason}"

    @staticmethod
    def _encode_path(path: str) -> str:
        return "/".join(quote(part, safe="") for part in normalize_repo_path(path).split("/"))

    def get_user(self) -> UserProfile:
        """Obtiene el perfil del usuario autenticado."""
        resp = self._request("GET", "/user")
        data = resp.json()
        scopes_header = resp.headers.get("X-OAuth-Scopes", "")
        scopes = [s.strip() for s in scopes_header.split(",") if s.strip()]
        return UserProfile(
            login=data.get("login", ""),
            name=data.get("name") or "",
            html_url=data.get("html_url") or "",
            scopes=scopes,
        )

    def list_repositories(self, max_pages: int = 3) -> list[RepositoryInfo]:
        """Lista repositorios accesibles por la cuenta autenticada."""
        repos: list[RepositoryInfo] = []
        for page in range(1, max_pages + 1):
            resp = self._request(
                "GET",
                "/user/repos",
                params={
                    "per_page": 100,
                    "page": page,
                    "sort": "updated",
                    "direction": "desc",
                    "affiliation": "owner,collaborator,organization_member",
                },
            )
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            for item in batch:
                perms = item.get("permissions") or {}
                can_push = bool(perms.get("push", True))
                if not can_push:
                    continue
                owner_obj = item.get("owner") or {}
                repos.append(
                    RepositoryInfo(
                        full_name=item["full_name"],
                        owner=owner_obj.get("login", item["full_name"].split("/")[0]),
                        name=item["name"],
                        private=bool(item.get("private", False)),
                        default_branch=item.get("default_branch") or "main",
                        description=item.get("description") or "",
                        html_url=item.get("html_url") or "",
                        can_push=can_push,
                    )
                )
            if len(batch) < 100:
                break
        return repos

    def get_repository(self, owner: str, repo: str) -> RepositoryInfo:
        """Obtiene información detallada de un repositorio específico."""
        resp = self._request("GET", f"/repos/{quote(owner)}/{quote(repo)}")
        item = resp.json()
        perms = item.get("permissions") or {}
        owner_obj = item.get("owner") or {}
        return RepositoryInfo(
            full_name=item["full_name"],
            owner=owner_obj.get("login", owner),
            name=item["name"],
            private=bool(item.get("private", False)),
            default_branch=item.get("default_branch") or "main",
            description=item.get("description") or "",
            html_url=item.get("html_url") or "",
            can_push=bool(perms.get("push", True)),
        )

    def create_repository(
        self,
        name: str,
        description: str = "",
        private: bool = False,
        auto_init: bool = True,
    ) -> RepositoryInfo:
        """Crea un nuevo repositorio en la cuenta autenticada."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("El nombre del repositorio no puede estar vacío.")
        resp = self._request(
            "POST",
            "/user/repos",
            json={
                "name": clean_name,
                "description": description.strip(),
                "private": bool(private),
                "auto_init": bool(auto_init),
            },
        )
        item = resp.json()
        owner_obj = item.get("owner") or {}
        return RepositoryInfo(
            full_name=item["full_name"],
            owner=owner_obj.get("login", item["full_name"].split("/")[0]),
            name=item["name"],
            private=bool(item.get("private", False)),
            default_branch=item.get("default_branch") or "main",
            description=item.get("description") or "",
            html_url=item.get("html_url") or "",
            can_push=True,
        )

    def list_branches(self, owner: str, repo: str) -> list[str]:
        """Lista las ramas existentes en el repositorio."""
        branches: list[str] = []
        for page in range(1, 4):
            resp = self._request(
                "GET",
                f"/repos/{quote(owner)}/{quote(repo)}/branches",
                params={"per_page": 100, "page": page},
            )
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            branches.extend(b["name"] for b in batch if "name" in b)
            if len(batch) < 100:
                break
        return branches

    def _get_branch_head_sha(
        self, owner: str, repo: str, branch: str
    ) -> Optional[str]:
        encoded_branch = quote(branch, safe="/")
        url = f"{self.base_url}/repos/{quote(owner)}/{quote(repo)}/git/ref/heads/{encoded_branch}"
        try:
            resp = self.session.get(url, timeout=DEFAULT_TIMEOUT)
        except requests.RequestException as exc:
            raise GitHubAPIError(
                f"Error de red al consultar la rama '{branch}': {exc}"
            ) from exc
        if resp.status_code == 404 or resp.status_code == 409:
            return None
        if resp.status_code >= 400:
            raise GitHubAPIError(
                self._format_error_message(resp),
                status_code=resp.status_code,
            )
        data = resp.json()
        return (data.get("object") or {}).get("sha")

    def _get_commit_tree_sha(self, owner: str, repo: str, commit_sha: str) -> str:
        resp = self._request(
            "GET",
            f"/repos/{quote(owner)}/{quote(repo)}/git/commits/{quote(commit_sha)}",
        )
        return resp.json()["tree"]["sha"]

    def _create_blob_from_file(self, owner: str, repo: str, local_path: str) -> str:
        with open(local_path, "rb") as fh:
            raw = fh.read()
        encoded = base64.b64encode(raw).decode("ascii")
        resp = self._request(
            "POST",
            f"/repos/{quote(owner)}/{quote(repo)}/git/blobs",
            timeout=UPLOAD_TIMEOUT,
            json={"content": encoded, "encoding": "base64"},
        )
        return resp.json()["sha"]

    def _put_initial_file(
        self,
        owner: str,
        repo: str,
        branch: str,
        item: UploadItem,
        commit_message: str,
    ) -> tuple[str, str]:
        """Publica un primer archivo en un repositorio vacío usando Contents API."""
        with open(item.local_path, "rb") as fh:
            raw = fh.read()
        encoded = base64.b64encode(raw).decode("ascii")
        encoded_path = self._encode_path(item.repo_path)
        resp = self._request(
            "PUT",
            f"/repos/{quote(owner)}/{quote(repo)}/contents/{encoded_path}",
            timeout=UPLOAD_TIMEOUT,
            json={
                "message": commit_message,
                "content": encoded,
                "branch": branch,
            },
        )
        commit = resp.json().get("commit") or {}
        return commit.get("sha", ""), commit.get("html_url", "")

    @staticmethod
    def validate_items(items: Iterable[UploadItem]) -> list[UploadItem]:
        """Valida existencia, tamaño y unicidad de rutas destino antes de publicar."""
        validated = list(items)
        if not validated:
            raise ValueError("No hay archivos en la lista para publicar.")

        seen_paths: dict[str, str] = {}
        for item in validated:
            if not os.path.isfile(item.local_path):
                raise FileNotFoundError(
                    f"El archivo local no existe o no es accesible: {item.local_path}"
                )
            size = os.path.getsize(item.local_path)
            item.size_bytes = size
            if size > MAX_FILE_BYTES:
                raise ValueError(
                    f"El archivo '{os.path.basename(item.local_path)}' pesa "
                    f"{format_file_size(size)}, superando el límite de 100 MB de la API de GitHub."
                )
            norm = normalize_repo_path(item.repo_path)
            item.repo_path = norm
            if norm in seen_paths:
                raise ValueError(
                    f"Ruta destino duplicada en el repositorio: '{norm}'. "
                    "Edita o quita uno de los archivos repetidos."
                )
            seen_paths[norm] = item.local_path
        return validated

    def publish_files(
        self,
        owner: str,
        repo: str,
        branch: str,
        items: Iterable[UploadItem],
        commit_message: str,
        create_branch_from: Optional[str] = None,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> PublishResult:
        """Publica una lista de archivos en un repositorio y rama de GitHub."""
        clean_branch = branch.strip()
        if not clean_branch:
            raise ValueError("El nombre de la rama destino no puede estar vacío.")
        clean_msg = commit_message.strip()
        if not clean_msg:
            raise ValueError("El mensaje del commit no puede estar vacío.")

        queue = self.validate_items(items)
        total = len(queue)

        def check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise PublishCancelledError("Publicación cancelada por el usuario.")

        def notify(idx: int, item: UploadItem, status: str) -> None:
            item.status = status
            if progress_cb is not None:
                progress_cb(idx, total, item, status)

        check_cancelled()

        target_commit_sha = self._get_branch_head_sha(owner, repo, clean_branch)
        created_branch = False

        if target_commit_sha is None:
            # La rama destino no existe aún: buscar rama base o detectar repositorio vacío
            base_branch = create_branch_from
            base_commit_sha = (
                self._get_branch_head_sha(owner, repo, base_branch)
                if base_branch
                else None
            )
            if base_commit_sha is None:
                existing_branches = self.list_branches(owner, repo)
                if existing_branches:
                    base_branch = existing_branches[0]
                    base_commit_sha = self._get_branch_head_sha(
                        owner, repo, base_branch
                    )

            if base_commit_sha is None:
                # Repositorio vacío (sin commits todavía): inicializar con el primer archivo
                first_item = queue[0]
                check_cancelled()
                notify(1, first_item, "Subiendo archivo inicial...")
                init_msg = (
                    clean_msg
                    if total == 1
                    else f"{clean_msg} (archivo inicial)"
                )
                commit_sha, commit_url = self._put_initial_file(
                    owner, repo, clean_branch, first_item, init_msg
                )
                notify(1, first_item, "Publicado")
                created_branch = True
                if total == 1:
                    return PublishResult(
                        commit_sha=commit_sha,
                        commit_url=commit_url,
                        branch=clean_branch,
                        files_published=1,
                        created_branch=True,
                    )
                # Continuar con el resto en un solo commit atómico sobre la rama recién creada
                remaining = queue[1:]
                target_commit_sha = self._get_branch_head_sha(
                    owner, repo, clean_branch
                )
                if not target_commit_sha:
                    target_commit_sha = commit_sha
                start_index = 2
                need_create_ref = False
            else:
                target_commit_sha = base_commit_sha
                remaining = queue
                start_index = 1
                need_create_ref = True
                created_branch = True
        else:
            remaining = queue
            start_index = 1
            need_create_ref = False

        base_tree_sha = self._get_commit_tree_sha(owner, repo, target_commit_sha)
        tree_entries: list[dict[str, str]] = []

        for offset, item in enumerate(remaining):
            idx = start_index + offset
            check_cancelled()
            notify(idx, item, "Subiendo...")
            blob_sha = self._create_blob_from_file(owner, repo, item.local_path)
            tree_entries.append(
                {
                    "path": item.repo_path,
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_sha,
                }
            )
            notify(idx, item, "Listo para commit")

        check_cancelled()
        tree_resp = self._request(
            "POST",
            f"/repos/{quote(owner)}/{quote(repo)}/git/trees",
            json={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        new_tree_sha = tree_resp.json()["sha"]

        commit_resp = self._request(
            "POST",
            f"/repos/{quote(owner)}/{quote(repo)}/git/commits",
            json={
                "message": clean_msg,
                "tree": new_tree_sha,
                "parents": [target_commit_sha],
            },
        )
        commit_data = commit_resp.json()
        new_commit_sha = commit_data["sha"]
        commit_url = commit_data.get("html_url", "")

        if need_create_ref:
            self._request(
                "POST",
                f"/repos/{quote(owner)}/{quote(repo)}/git/refs",
                json={
                    "ref": f"refs/heads/{clean_branch}",
                    "sha": new_commit_sha,
                },
            )
        else:
            encoded_branch = quote(clean_branch, safe="/")
            self._request(
                "PATCH",
                f"/repos/{quote(owner)}/{quote(repo)}/git/refs/heads/{encoded_branch}",
                json={"sha": new_commit_sha},
            )

        for item in remaining:
            item.status = "Publicado"

        return PublishResult(
            commit_sha=new_commit_sha,
            commit_url=commit_url,
            branch=clean_branch,
            files_published=total,
            created_branch=created_branch,
        )

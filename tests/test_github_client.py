"""Pruebas unitarias para github_client.py."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from github_client import (
    MAX_FILE_BYTES,
    GitHubAPIError,
    GitHubClient,
    PublishCancelledError,
    UploadItem,
    collect_directory_items,
    join_repo_path,
    normalize_repo_path,
    parse_repo_slug,
)


def _mock_response(status_code: int = 200, json_data=None, headers=None, text: str = ""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.reason = "Error"
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


class PathUtilsTests(unittest.TestCase):
    def test_normalize_repo_path(self) -> None:
        self.assertEqual(normalize_repo_path(r"\docs\manual.md"), "docs/manual.md")
        self.assertEqual(normalize_repo_path("a//b/./c.txt"), "a/b/c.txt")
        with self.assertRaises(ValueError):
            normalize_repo_path("   ")
        with self.assertRaises(ValueError):
            normalize_repo_path("../secreto.txt")

    def test_join_repo_path(self) -> None:
        self.assertEqual(join_repo_path("", "readme.md"), "readme.md")
        self.assertEqual(join_repo_path("docs/v1/", r"guia\index.html"), "docs/v1/guia/index.html")

    def test_parse_repo_slug(self) -> None:
        self.assertEqual(parse_repo_slug("octocat/hello-world"), ("octocat", "hello-world"))
        self.assertEqual(
            parse_repo_slug("https://github.com/octocat/hello-world.git"),
            ("octocat", "hello-world"),
        )
        with self.assertRaises(ValueError):
            parse_repo_slug("solo-nombre")

    def test_collect_directory_items(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".git"))
            os.makedirs(os.path.join(tmp, "sub"))
            with open(os.path.join(tmp, ".git", "config"), "w", encoding="utf-8") as fh:
                fh.write("x")
            with open(os.path.join(tmp, ".hidden"), "w", encoding="utf-8") as fh:
                fh.write("x")
            with open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8") as fh:
                fh.write("hola")
            with open(os.path.join(tmp, "sub", "b.txt"), "w", encoding="utf-8") as fh:
                fh.write("mundo")

            items = collect_directory_items(tmp, base_repo_folder="entrega")
            repo_paths = [i.repo_path for i in items]
            self.assertEqual(repo_paths, ["entrega/a.txt", "entrega/sub/b.txt"])


class GitHubClientTests(unittest.TestCase):
    def test_validate_items_rejects_duplicates_and_oversize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "f1.txt")
            p2 = os.path.join(tmp, "f2.txt")
            with open(p1, "wb") as fh:
                fh.write(b"abc")
            with open(p2, "wb") as fh:
                fh.write(b"def")

            with self.assertRaises(ValueError):
                GitHubClient.validate_items(
                    [
                        UploadItem(p1, "docs/same.txt", 3),
                        UploadItem(p2, "docs/same.txt", 3),
                    ]
                )

            item_big = UploadItem(p1, "big.bin", 3)
            with unittest.mock.patch("os.path.getsize", return_value=MAX_FILE_BYTES + 1):
                with self.assertRaises(ValueError):
                    GitHubClient.validate_items([item_big])

    def test_publish_to_existing_branch_single_commit(self) -> None:
        session = MagicMock()
        session.headers = {}
        session.get.return_value = _mock_response(200, {"object": {"sha": "commit_0"}})

        def fake_request(method, url, **_kwargs):
            if method == "GET" and url.endswith("/git/commits/commit_0"):
                return _mock_response(200, {"tree": {"sha": "tree_0"}})
            if method == "POST" and url.endswith("/git/blobs"):
                return _mock_response(201, {"sha": "blob_sha"})
            if method == "POST" and url.endswith("/git/trees"):
                return _mock_response(201, {"sha": "tree_1"})
            if method == "POST" and url.endswith("/git/commits"):
                return _mock_response(
                    201,
                    {"sha": "commit_1", "html_url": "https://github.com/u/r/commit/commit_1"},
                )
            if method == "PATCH" and url.endswith("/git/refs/heads/main"):
                return _mock_response(200, {"object": {"sha": "commit_1"}})
            raise AssertionError(f"Llamada inesperada: {method} {url}")

        session.request.side_effect = fake_request
        client = GitHubClient("tok_test", session=session)

        with tempfile.TemporaryDirectory() as tmp:
            f1 = os.path.join(tmp, "a.txt")
            f2 = os.path.join(tmp, "b.txt")
            with open(f1, "wb") as fh:
                fh.write(b"uno")
            with open(f2, "wb") as fh:
                fh.write(b"dos")

            result = client.publish_files(
                owner="u",
                repo="r",
                branch="main",
                items=[
                    UploadItem(f1, "a.txt", 3),
                    UploadItem(f2, "dir/b.txt", 3),
                ],
                commit_message="Commit de prueba",
            )

        self.assertEqual(result.commit_sha, "commit_1")
        self.assertEqual(result.files_published, 2)
        self.assertFalse(result.created_branch)

    def test_publish_to_empty_repo_initializes_and_commits_rest(self) -> None:
        session = MagicMock()
        session.headers = {}
        # Primera consulta a heads/main: 409/404; tras crear primer archivo: 200
        session.get.side_effect = [
            _mock_response(409, {"message": "Git Repository is empty."}),
            _mock_response(200, {"object": {"sha": "commit_init"}}),
        ]

        def fake_request(method, url, **_kwargs):
            if method == "GET" and url.endswith("/branches"):
                return _mock_response(200, [])
            if method == "PUT" and "/contents/" in url:
                return _mock_response(
                    201,
                    {"commit": {"sha": "commit_init", "html_url": "https://github.com/u/r/commit/commit_init"}},
                )
            if method == "GET" and url.endswith("/git/commits/commit_init"):
                return _mock_response(200, {"tree": {"sha": "tree_init"}})
            if method == "POST" and url.endswith("/git/blobs"):
                return _mock_response(201, {"sha": "blob_2"})
            if method == "POST" and url.endswith("/git/trees"):
                return _mock_response(201, {"sha": "tree_2"})
            if method == "POST" and url.endswith("/git/commits"):
                return _mock_response(
                    201,
                    {"sha": "commit_2", "html_url": "https://github.com/u/r/commit/commit_2"},
                )
            if method == "PATCH" and url.endswith("/git/refs/heads/main"):
                return _mock_response(200, {"object": {"sha": "commit_2"}})
            raise AssertionError(f"Llamada inesperada: {method} {url}")

        session.request.side_effect = fake_request
        client = GitHubClient("tok_test", session=session)

        with tempfile.TemporaryDirectory() as tmp:
            f1 = os.path.join(tmp, "uno.txt")
            f2 = os.path.join(tmp, "dos.txt")
            with open(f1, "wb") as fh:
                fh.write(b"1")
            with open(f2, "wb") as fh:
                fh.write(b"2")

            result = client.publish_files(
                owner="u",
                repo="r",
                branch="main",
                items=[UploadItem(f1, "uno.txt", 1), UploadItem(f2, "dos.txt", 1)],
                commit_message="Inicial",
            )

        self.assertEqual(result.commit_sha, "commit_2")
        self.assertEqual(result.files_published, 2)
        self.assertTrue(result.created_branch)

    def test_publish_cancel_event(self) -> None:
        session = MagicMock()
        session.headers = {}
        client = GitHubClient("tok_test", session=session)
        cancel = threading.Event()
        cancel.set()

        with tempfile.TemporaryDirectory() as tmp:
            f1 = os.path.join(tmp, "a.txt")
            with open(f1, "wb") as fh:
                fh.write(b"x")
            with self.assertRaises(PublishCancelledError):
                client.publish_files(
                    owner="u",
                    repo="r",
                    branch="main",
                    items=[UploadItem(f1, "a.txt", 1)],
                    commit_message="Cancelado",
                    cancel_event=cancel,
                )

    def test_error_formatting_401(self) -> None:
        session = MagicMock()
        session.headers = {}
        session.request.return_value = _mock_response(401, {"message": "Bad credentials"})
        client = GitHubClient("bad", session=session)
        with self.assertRaises(GitHubAPIError) as ctx:
            client.get_user()
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("401", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

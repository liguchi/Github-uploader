"""Pruebas unitarias para auth.py, accesibilidad e interfaz wxPython."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import wx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth
from ui_dialogs import AccountDialog, EditRepoPathDialog, NewRepoDialog, ShortcutsDialog
from ui_main import MainFrame


class AuthTests(unittest.TestCase):
    def test_parse_git_credential_output(self) -> None:
        raw = "protocol=https\nhost=github.com\nusername=octocat\npassword=ghp_12345\n"
        user, token = auth.parse_git_credential_output(raw)
        self.assertEqual(user, "octocat")
        self.assertEqual(token, "ghp_12345")

    def test_detect_from_env(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_env_token"}, clear=False):
            res = auth.detect_from_env()
            self.assertIsNotNone(res)
            assert res is not None
            self.assertEqual(res.token, "ghp_env_token")

    @unittest.skipUnless(os.name == "nt", "Solo Windows")
    def test_windows_credential_vault_roundtrip(self) -> None:
        test_target = "GitHubUploader:unittest-temp"
        try:
            saved = auth.save_token_to_windows_vault(
                "ghp_unit_secret_123",
                username="tester",
                target_name=test_target,
            )
            self.assertTrue(saved)
            loaded = auth.load_token_from_windows_vault(target_name=test_target)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.token, "ghp_unit_secret_123")
            self.assertEqual(loaded.username_hint, "tester")
        finally:
            auth.delete_token_from_windows_vault(target_name=test_target)
            self.assertIsNone(auth.load_token_from_windows_vault(target_name=test_target))


class UISmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = wx.App(False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.app.Destroy()

    def test_main_frame_and_queue_operations(self) -> None:
        with patch("ui_main.auto_detect_existing_account", return_value=None):
            frame = MainFrame()
            try:
                # Verificar nombres accesibles en controles clave
                for ctrl in (
                    frame.txt_account,
                    frame.cmb_repo,
                    frame.cmb_branch,
                    frame.txt_base_folder,
                    frame.list_files,
                    frame.txt_commit_msg,
                    frame.txt_commit_desc,
                    frame.gauge,
                    frame.txt_log,
                ):
                    self.assertTrue(bool(ctrl.GetName().strip()))

                with tempfile.TemporaryDirectory() as tmp:
                    f1 = os.path.join(tmp, "ejemplo.txt")
                    with open(f1, "w", encoding="utf-8") as fh:
                        fh.write("contenido")

                    frame.add_paths([f1])
                    self.assertEqual(frame.list_files.GetItemCount(), 1)
                    self.assertEqual(frame.list_files.GetItemText(0, 1), "ejemplo.txt")

                    frame.txt_base_folder.SetValue("docs/guias")
                    frame._on_apply_base_folder(wx.CommandEvent())
                    self.assertEqual(
                        frame.list_files.GetItemText(0, 1), "docs/guias/ejemplo.txt"
                    )

                    frame._on_clear_queue(wx.CommandEvent())
                    self.assertEqual(frame.list_files.GetItemCount(), 0)
            finally:
                frame.Destroy()
                wx.YieldIfNeeded()

    def test_dialogs_construct_and_destroy(self) -> None:
        frame = wx.Frame(None)
        try:
            for dlg in (
                AccountDialog(frame),
                NewRepoDialog(frame),
                EditRepoPathDialog(frame, r"C:\tmp\a.txt", "a.txt"),
                ShortcutsDialog(frame),
            ):
                dlg.Destroy()
        finally:
            frame.Destroy()
            wx.YieldIfNeeded()


if __name__ == "__main__":
    unittest.main()

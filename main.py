"""Punto de entrada principal de GitHub Uploader."""

from __future__ import annotations

import wx

from ui_main import MainFrame


class GitHubUploaderApp(wx.App):
    """Aplicación wxPython accesible para publicar archivos en GitHub."""

    def OnInit(self) -> bool:
        self.SetAppName("GitHub Uploader")
        frame = MainFrame()
        frame.Show()
        self.SetTopWindow(frame)
        return True


def main() -> int:
    app = GitHubUploaderApp(False)
    app.MainLoop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

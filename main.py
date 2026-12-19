from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QDialog

from krakatau_gui import config
from krakatau_gui.main_window import MainWindow
from krakatau_gui.setup_dialog import SetupDialog


def apply_dark_style(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#1f2328"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#e6edf3"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#161b22"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#1c2128"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1f2328"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#e6edf3"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#e6edf3"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#2d333b"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#e6edf3"))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ff7b72"))
    palette.setColor(QPalette.ColorRole.Link, QColor("#58a6ff"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#1f6feb"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    app.setPalette(palette)

    app.setStyleSheet(
        """
        QWidget#tabToolbar {
            background-color: #22272e;
            border-bottom: 1px solid #30363d;
        }
        QTabBar::tab {
            padding: 6px 12px;
            background: #22272e;
            border-right: 1px solid #30363d;
            color: #adbac7;
        }
        QTabBar::tab:selected {
            background: #161b22;
            color: #e6edf3;
        }
        QTreeWidget {
            border: 1px solid #30363d;
        }
        """
    )


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Krakatau GUI")
    apply_dark_style(app)

    if not config.is_setup_complete():
        setup_dlg = SetupDialog()
        if setup_dlg.exec() != QDialog.DialogCode.Accepted:
            return 0

    win = MainWindow()
    for arg in sys.argv[1:]:
        p = Path(arg)
        if p.is_file():
            win.open_path(p)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

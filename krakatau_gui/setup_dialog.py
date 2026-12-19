from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from . import installer


class SetupWorker(QThread):
    progress = pyqtSignal(str, int)
    log = pyqtSignal(str)
    finished_ok = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, force_rebuild: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._force_rebuild = force_rebuild

    def run(self) -> None:
        try:
            installer.run_full_setup(
                on_log=self.log.emit,
                on_progress=self.progress.emit,
                force_rebuild=self._force_rebuild,
            )
            self.finished_ok.emit()
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class SetupDialog(QDialog):
    """Modal dialog that automatically downloads and compiles Krakatau."""

    def __init__(self, force_rebuild: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Setting up Krakatau")
        self.resize(620, 380)
        self._force_rebuild = force_rebuild
        self._started = False
        self._worker: SetupWorker | None = None

        layout = QVBoxLayout(self)

        self._status = QLabel("Preparing to download and compile Krakatau...")
        layout.addWidget(self._status)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        layout.addWidget(self._bar)

        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPointSize(9)
        self._log.setFont(font)
        layout.addWidget(self._log, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._retry_btn = QPushButton("Retry")
        self._retry_btn.setVisible(False)
        self._retry_btn.clicked.connect(self._start_setup)
        btn_row.addWidget(self._retry_btn)

        self._cancel_btn = QPushButton("Close")
        self._cancel_btn.clicked.connect(self.reject)
        self._cancel_btn.setEnabled(False)
        btn_row.addWidget(self._cancel_btn)
        layout.addLayout(btn_row)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._started:
            self._started = True
            self._start_setup()

    def _start_setup(self) -> None:
        self._retry_btn.setVisible(False)
        self._cancel_btn.setEnabled(False)
        self._bar.setValue(0)
        self._log.clear()

        self._worker = SetupWorker(force_rebuild=self._force_rebuild, parent=self)
        self._worker.progress.connect(self._on_progress)
        self._worker.log.connect(self._on_log)
        self._worker.finished_ok.connect(self._on_success)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_progress(self, stage: str, percent: int) -> None:
        self._status.setText(stage)
        self._bar.setValue(percent)

    def _on_log(self, line: str) -> None:
        self._log.appendPlainText(line)

    def _on_success(self) -> None:
        self._status.setText("Setup complete!")
        self._bar.setValue(100)
        self.accept()

    def _on_failed(self, err: str) -> None:
        self._status.setText(f"Setup failed: {err}")
        self._log.appendPlainText(f"\nERROR: {err}")
        self._retry_btn.setVisible(True)
        self._cancel_btn.setEnabled(True)

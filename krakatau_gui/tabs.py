from __future__ import annotations

from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import runner
from .highlighter import CodeEditor

VIEW_DIS = "Disassemble (krak2)"
VIEW_DIS_RT = "Disassemble Roundtrip (krak2 -r)"
VIEW_DECOMPILE = "Decompile (Krakatau v1)"
VIEW_J = "Assembly (.j)"
VIEW_RAW = "Raw Text"


class TaskWorker(QThread):
    result = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, fn: Callable[[], object], parent=None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.result.emit(self._fn())
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))


class FileTab(QWidget):
    """Single tab displaying a .class, JAR entry, .j assembly, or raw text file."""

    # Emitted when Assemble produces updated bytecode for a class/jar_entry tab
    class_modified = pyqtSignal(object, object, bytes)
    modified_changed = pyqtSignal(bool)

    def __init__(
        self,
        tab_id: str,
        display_name: str,
        source_kind: str,
        *,
        file_path: Path | None = None,
        jar_path: Path | None = None,
        entry_name: str | None = None,
        class_bytes: bytes | None = None,
        raw_bytes: bytes | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.tab_id = tab_id
        self.display_name = display_name
        self.source_kind = source_kind  # "class" | "jar_entry" | "j" | "raw"
        self.file_path = file_path
        self.jar_path = jar_path
        self.entry_name = entry_name
        self.class_bytes = class_bytes
        self._raw_bytes = raw_bytes
        self.modified = False

        self._cache: dict[str, str] = {}
        self._current_view: str = ""
        self._request_gen = 0
        self._workers: list[TaskWorker] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Slim top toolbar
        bar = QWidget()
        bar.setObjectName("tabToolbar")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(8, 5, 8, 5)
        bar_layout.setSpacing(8)

        bar_layout.addWidget(QLabel("View as:"))
        self._view_combo = QComboBox()
        self._populate_views()
        self._view_combo.currentTextChanged.connect(self._on_view_changed)
        bar_layout.addWidget(self._view_combo)

        self._assemble_btn = QPushButton("Assemble")
        self._assemble_btn.setToolTip("Assemble the current .j bytecode via krak2 asm")
        self._assemble_btn.clicked.connect(self.assemble_current)
        bar_layout.addWidget(self._assemble_btn)

        self._save_btn = QPushButton("Save...")
        self._save_btn.clicked.connect(self.save_as)
        bar_layout.addWidget(self._save_btn)

        bar_layout.addStretch(1)

        self._status = QLabel("Ready")
        self._status.setStyleSheet("color: #9da5b4;")
        bar_layout.addWidget(self._status)

        root.addWidget(bar)

        self.editor = CodeEditor()
        root.addWidget(self.editor, 1)

        self._load_initial_view()

    def _populate_views(self) -> None:
        if self.source_kind in ("class", "jar_entry"):
            items = [VIEW_DIS, VIEW_DIS_RT, VIEW_DECOMPILE]
        elif self.source_kind == "j":
            items = [VIEW_J, VIEW_DECOMPILE]
        else:
            items = [VIEW_RAW]
        self._view_combo.addItems(items)

    def _load_initial_view(self) -> None:
        if self.source_kind == "j" and self._raw_bytes is not None:
            text = self._raw_bytes.decode("utf-8", errors="replace")
            self._cache[VIEW_J] = text
        elif self.source_kind == "raw" and self._raw_bytes is not None:
            try:
                text = self._raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                text = f"<binary data: {len(self._raw_bytes)} bytes>"
            self._cache[VIEW_RAW] = text
        self._on_view_changed(self._view_combo.currentText())

    def current_view(self) -> str:
        return self._view_combo.currentText()

    def set_view(self, view_name: str) -> None:
        idx = self._view_combo.findText(view_name)
        if idx >= 0:
            self._view_combo.setCurrentIndex(idx)

    def _update_controls_for_view(self, view_name: str) -> None:
        is_asm_view = view_name in (VIEW_DIS, VIEW_DIS_RT, VIEW_J)
        self._assemble_btn.setVisible(is_asm_view)
        self.editor.setReadOnly(view_name == VIEW_DECOMPILE)
        if view_name == VIEW_DECOMPILE:
            self.editor.set_highlighter("java")
        elif is_asm_view:
            self.editor.set_highlighter("jasmin")
        else:
            self.editor.set_highlighter(None)

    def _on_view_changed(self, view_name: str) -> None:
        # Preserve edits when switching away from an editable assembly view
        if self._current_view in (VIEW_DIS, VIEW_DIS_RT, VIEW_J) and self.editor.document().isModified():
            self._cache[self._current_view] = self.editor.toPlainText()

        self._current_view = view_name
        self._update_controls_for_view(view_name)

        if view_name in self._cache:
            self._set_editor_text(self._cache[view_name])
            self._set_status("Ready")
            return

        if view_name == VIEW_DIS:
            assert self.class_bytes is not None
            data = self.class_bytes
            self._start_view_task(view_name, lambda: runner.disassemble_bytes(data, roundtrip=False))
        elif view_name == VIEW_DIS_RT:
            assert self.class_bytes is not None
            data = self.class_bytes
            self._start_view_task(view_name, lambda: runner.disassemble_bytes(data, roundtrip=True))
        elif view_name == VIEW_DECOMPILE:
            if self.class_bytes is None and self.source_kind == "j":
                self._set_status("Click Assemble first to decompile .j")
                self._set_editor_text("// Click Assemble first to compile this .j file into bytecode.\n")
                return
            assert self.class_bytes is not None
            data = self.class_bytes
            hint = self.entry_name or (self.file_path.name if self.file_path else None)
            extra = [self.jar_path] if self.jar_path else []
            self._start_view_task(
                view_name,
                lambda: runner.decompile_bytes(data, class_name_hint=hint, extra_classpaths=extra),
            )

    def _start_view_task(self, view_name: str, fn: Callable[[], str]) -> None:
        self._request_gen += 1
        gen = self._request_gen
        self._set_status(f"Loading ({view_name})...")
        self.editor.setReadOnly(True)
        self._assemble_btn.setEnabled(False)
        self._set_editor_text(f"// Loading {view_name}...\n")

        worker = TaskWorker(fn, self)
        self._workers.append(worker)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            worker.deleteLater()

        def _ok(text: object) -> None:
            if gen != self._request_gen or not isinstance(text, str):
                return
            self._cache[view_name] = text
            self._set_editor_text(text)
            self._update_controls_for_view(view_name)
            self._assemble_btn.setEnabled(True)
            self._set_status("Ready")

        def _err(msg: str) -> None:
            if gen != self._request_gen:
                return
            self._update_controls_for_view(view_name)
            self._assemble_btn.setEnabled(True)
            self._set_status("Error")
            self._set_editor_text(f"// {msg}")

        worker.result.connect(_ok)
        worker.error.connect(_err)
        worker.finished.connect(_cleanup)
        worker.start()

    def _set_editor_text(self, text: str) -> None:
        self.editor.setPlainText(text)
        self.editor.document().setModified(False)

    def _set_status(self, text: str) -> None:
        self._status.setText(text)

    def assemble_current(self) -> None:
        j_text = self.editor.toPlainText()
        if not j_text.strip():
            QMessageBox.warning(self, "Assemble", "Editor is empty.")
            return
        self._assemble_btn.setEnabled(False)
        self._set_status("Assembling...")

        worker = TaskWorker(lambda: runner.assemble_text(j_text), self)
        self._workers.append(worker)

        def _cleanup() -> None:
            self._assemble_btn.setEnabled(True)
            if worker in self._workers:
                self._workers.remove(worker)
            worker.deleteLater()

        def _ok(result: object) -> None:
            rel_name, new_bytes = result  # type: ignore[misc]
            self.class_bytes = new_bytes
            self.modified = True
            self.editor.document().setModified(False)
            current = self._view_combo.currentText()
            # Keep current assembly text, invalidate other cached views
            self._cache = {current: j_text}
            self._set_status(f"Assembled {rel_name} ({len(new_bytes)} bytes)")
            self.modified_changed.emit(True)
            self.class_modified.emit(self.jar_path, self.entry_name, new_bytes)

        def _err(msg: str) -> None:
            self._set_status("Assemble failed")
            QMessageBox.critical(self, "Assemble Error", msg)

        worker.result.connect(_ok)
        worker.error.connect(_err)
        worker.finished.connect(_cleanup)
        worker.start()

    def save_as(self) -> None:
        view = self._view_combo.currentText()
        stem = Path(self.display_name).stem
        if view == VIEW_DECOMPILE:
            default_name = f"{stem}.java"
            filt = "Java Source (*.java);;All Files (*)"
        elif self.class_bytes is not None:
            default_name = f"{stem}.j"
            filt = "Krakatau Assembly (*.j);;Compiled Class (*.class);;All Files (*)"
        else:
            default_name = self.display_name
            filt = "All Files (*)"

        path_str, selected_filter = QFileDialog.getSaveFileName(self, "Save File", default_name, filt)
        if not path_str:
            return
        dest = Path(path_str)
        try:
            if dest.suffix.lower() == ".class" or "(*.class)" in selected_filter:
                if self.class_bytes is None:
                    raise runner.KrakatauError("Click Assemble first before saving as .class.")
                dest.write_bytes(self.class_bytes)
            else:
                dest.write_text(self.editor.toPlainText(), encoding="utf-8")
            self._set_status(f"Saved {dest.name}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Save Error", str(exc))

    def wait_for_workers(self) -> None:
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(3000)

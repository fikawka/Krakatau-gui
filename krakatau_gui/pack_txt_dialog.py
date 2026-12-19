from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from . import runner
from .java_zip import JavaZipFile, sanitize_display_label

MODE_DIS = "Disassemble"
MODE_DIS_RT = "Disassemble Roundtrip"
MODE_DECOMPILE = "Decompile"
MODE_RAW = "Raw Text"
CLASS_MODES = (MODE_DIS, MODE_DIS_RT, MODE_DECOMPILE)

_BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tiff", ".psd",
    ".ogg", ".wav", ".mp3", ".mp4", ".flac", ".avi", ".mov", ".webm",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".dll", ".so", ".dylib", ".exe", ".bin", ".dat", ".obj", ".lib", ".a",
    ".jar", ".zip", ".gz", ".bz2", ".xz", ".7z", ".tar", ".rar",
    ".pdf", ".nbt", ".mca", ".mcr", ".rsa", ".dsa", ".ec", ".der", ".p12",
    ".jks", ".keystore", ".ser", ".db", ".sqlite",
}

_TEXT_EXTS = {
    ".j", ".java", ".txt", ".mf", ".sf", ".xml", ".json", ".properties",
    ".yml", ".yaml", ".cfg", ".conf", ".ini", ".toml", ".md", ".csv",
    ".html", ".htm", ".css", ".js", ".ts", ".sql", ".sh", ".bat", ".ps1",
    ".kt", ".scala", ".groovy", ".gradle", ".list", ".lang", ".mcmeta",
    ".fsh", ".vsh", ".glsl", ".svg", ".dtd", ".xsd", ".xsl", ".policy",
    ".security", ".version", ".tag", ".env",
}

_BANNER = "=" * 48


@dataclass
class PackEntry:
    rel_path: str
    is_class: bool
    jar_path: Path | None = None
    entry_name: str | None = None
    file_path: Path | None = None
    override_bytes: bytes | None = None


def is_binary_asset(name: str, sample_bytes: bytes | None = None) -> bool:
    """Return True if a non-.class entry should be treated as a binary asset and skipped."""
    norm = name.replace("\\", "/")
    lower = norm.lower()
    if lower.endswith(".class"):
        return False

    suffix = PurePosixPath(lower).suffix
    if suffix in _BINARY_EXTS:
        return True
    if suffix in _TEXT_EXTS:
        return False
    if lower.startswith("meta-inf/services/") and not lower.endswith("/"):
        return False

    if sample_bytes is not None:
        return b"\x00" in sample_bytes[:4096]
    return False


def _read_entry_bytes(entry: PackEntry) -> bytes:
    if entry.override_bytes is not None:
        return entry.override_bytes
    if entry.jar_path is not None and entry.entry_name is not None:
        with JavaZipFile(entry.jar_path) as zf:
            return zf.read(entry.entry_name)
    if entry.file_path is not None:
        return entry.file_path.read_bytes()
    raise ValueError(f"PackEntry has no source: {entry.rel_path}")


def build_directory_tree(paths: list[str]) -> str:
    """Build a gitingest-style Unicode directory tree from POSIX relative paths."""
    root: dict[str, dict] = {}
    for raw in paths:
        parts = [p for p in raw.replace("\\", "/").split("/") if p]
        node = root
        for part in parts:
            node = node.setdefault(part, {})

    lines: list[str] = ["Directory structure:"]

    def _walk(node: dict[str, dict], prefix: str) -> None:
        # Folders first, then files; case-insensitive alphabetical
        items = sorted(node.items(), key=lambda kv: (len(kv[1]) == 0, kv[0].lower()))
        for idx, (name, children) in enumerate(items):
            is_last = idx == len(items) - 1
            connector = "└── " if is_last else "├── "
            display = f"{name}/" if children else name
            lines.append(f"{prefix}{connector}{display}")
            if children:
                child_prefix = prefix + ("    " if is_last else "│   ")
                _walk(children, child_prefix)

    _walk(root, "")
    return "\n".join(lines)


def render_entry(entry: PackEntry, mode: str) -> tuple[str, str]:
    """Render a PackEntry in the requested mode, returning (actual_mode_label, text)."""
    try:
        data = _read_entry_bytes(entry)
    except Exception as exc:  # noqa: BLE001
        return "Error", f"// Failed to read {entry.rel_path}: {exc}\n"

    if not entry.is_class or mode == MODE_RAW:
        return MODE_RAW, data.decode("utf-8", errors="replace")

    if mode == MODE_DIS:
        try:
            return MODE_DIS, runner.disassemble_bytes(data, roundtrip=False)
        except Exception as exc:  # noqa: BLE001
            return "Error", f"// Failed to disassemble {entry.rel_path}: {exc}\n"

    if mode == MODE_DIS_RT:
        try:
            return MODE_DIS_RT, runner.disassemble_bytes(data, roundtrip=True)
        except Exception as exc:  # noqa: BLE001
            return "Error", f"// Failed to disassemble (roundtrip) {entry.rel_path}: {exc}\n"

    if mode == MODE_DECOMPILE:
        hint = entry.entry_name or entry.rel_path
        extra = [entry.jar_path] if entry.jar_path else []
        try:
            return MODE_DECOMPILE, runner.decompile_bytes(
                data, class_name_hint=hint, extra_classpaths=extra
            )
        except Exception as dec_exc:  # noqa: BLE001
            first_line = str(dec_exc).strip().splitlines()[0] if str(dec_exc).strip() else "unknown error"
            note = f"// [Decompile failed: {first_line}; fell back to Disassemble]\n\n"
            try:
                dis_text = runner.disassemble_bytes(data, roundtrip=False)
                return "Disassemble (fallback from Decompile)", note + dis_text
            except Exception as dis_exc:  # noqa: BLE001
                return "Error", f"{note}// Fallback disassembly also failed: {dis_exc}\n"

    return "Error", f"// Unknown mode '{mode}' for {entry.rel_path}\n"


_INVALID_SEG_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _sanitize_segment(part: str) -> str:
    cleaned = _INVALID_SEG_CHARS.sub("_", part).rstrip(" .")
    if not cleaned:
        return "_"
    stem = cleaned.split(".", 1)[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def _sanitize_rel_path(rel_path: str) -> PurePosixPath:
    parts: list[str] = []
    for raw in rel_path.replace("\\", "/").split("/"):
        if not raw or raw in (".", ".."):
            continue
        parts.append(_sanitize_segment(raw))
    if not parts:
        return PurePosixPath("_unnamed")
    return PurePosixPath(*parts)


def compute_per_file_rel_paths(entries: list[PackEntry]) -> list[Path]:
    """Map each entry to a unique, safe relative .txt path preserving folder structure."""
    sanitized: list[PurePosixPath] = [_sanitize_rel_path(e.rel_path) for e in entries]
    initial: list[PurePosixPath] = []
    counts: dict[str, int] = {}
    for p in sanitized:
        mapped = p.with_suffix(".txt") if p.suffix else PurePosixPath(f"{p.as_posix()}.txt")
        key = mapped.as_posix().lower()
        counts[key] = counts.get(key, 0) + 1
        initial.append(mapped)

    result: list[Path] = []
    used: set[str] = set()
    for entry, p, mapped in zip(entries, sanitized, initial):
        key = mapped.as_posix().lower()
        if counts[key] > 1 and not entry.is_class:
            candidate = PurePosixPath(f"{p.as_posix()}.txt")
        else:
            candidate = mapped

        cand_key = candidate.as_posix().lower()
        if cand_key in used:
            candidate = PurePosixPath(f"{p.as_posix()}.txt")
            cand_key = candidate.as_posix().lower()
            counter = 2
            while cand_key in used:
                candidate = PurePosixPath(f"{p.as_posix()}_{counter}.txt")
                cand_key = candidate.as_posix().lower()
                counter += 1

        used.add(cand_key)
        result.append(Path(*candidate.parts))
    return result


def pack_all_in_one(
    items: list[tuple[PackEntry, str]],
    out_file: Path,
    on_progress: Callable[[int, int, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """Pack selected entries into a single gitingest-style .txt file.

    Returns (written_count, fallback_count).
    """
    total = len(items)
    tree = build_directory_tree([entry.rel_path for entry, _ in items])
    header = f"Files packed: {total}\n\n{tree}\n\n"

    chunks: list[str] = [header]
    written = 0
    fallbacks = 0

    for idx, (entry, mode) in enumerate(items):
        if is_cancelled and is_cancelled():
            break
        if on_progress:
            on_progress(idx, total, entry.rel_path)

        actual_mode, text = render_entry(entry, mode)
        if actual_mode.startswith("Disassemble (fallback"):
            fallbacks += 1

        if text and not text.endswith("\n"):
            text += "\n"
        chunks.append(f"{_BANNER}\nFILE: {entry.rel_path} [{actual_mode}]\n{_BANNER}\n{text}\n")
        written += 1

    if not (is_cancelled and is_cancelled()):
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text("".join(chunks), encoding="utf-8")
        if on_progress:
            on_progress(total, total, "Done")

    return written, fallbacks


def pack_one_per_file(
    items: list[tuple[PackEntry, str]],
    out_dir: Path,
    on_progress: Callable[[int, int, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """Export each selected entry to its own .txt file preserving folder structure.

    Returns (written_count, fallback_count).
    """
    total = len(items)
    rel_paths = compute_per_file_rel_paths([entry for entry, _ in items])
    out_dir.mkdir(parents=True, exist_ok=True)
    out_root = out_dir.resolve()

    written = 0
    fallbacks = 0

    for idx, ((entry, mode), rel_out) in enumerate(zip(items, rel_paths)):
        if is_cancelled and is_cancelled():
            break
        if on_progress:
            on_progress(idx, total, entry.rel_path)

        actual_mode, text = render_entry(entry, mode)
        if actual_mode.startswith("Disassemble (fallback"):
            fallbacks += 1

        dest = (out_root / rel_out).resolve()
        if out_root not in dest.parents:
            raise ValueError(f"Refusing to write outside output folder: {entry.rel_path}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        written += 1

    if not (is_cancelled and is_cancelled()) and on_progress:
        on_progress(total, total, "Done")

    return written, fallbacks


class PackWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(int, int, str)
    cancelled = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(
        self,
        items: list[tuple[PackEntry, str]],
        target: Path,
        single_file: bool,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._items = items
        self._target = target
        self._single_file = single_file
        self._cancel_requested = False

    def request_cancel(self) -> None:
        self._cancel_requested = True

    def run(self) -> None:
        try:
            fn = pack_all_in_one if self._single_file else pack_one_per_file
            written, fallbacks = fn(
                self._items,
                self._target,
                on_progress=self.progress.emit,
                is_cancelled=lambda: self._cancel_requested,
            )
            if self._cancel_requested:
                self.cancelled.emit()
            else:
                self.finished_ok.emit(written, fallbacks, str(self._target))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class PackTxtDialog(QDialog):
    """Dialog to pack selected files into a single gitingest-style .txt or per-file .txt exports."""

    def __init__(
        self,
        entries: list[PackEntry],
        default_stem: str = "packed",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pack Files into .txt")
        self.resize(740, 540)

        self._entries = entries
        self._default_stem = default_stem or "packed"
        self._row_combos: list[QComboBox] = []
        self._worker: PackWorker | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # Row 1: bulk selection + global mode
        bulk_row = QHBoxLayout()
        btn_sel_classes = QPushButton("Select All Classes")
        btn_sel_classes.clicked.connect(self._select_all_classes)
        bulk_row.addWidget(btn_sel_classes)

        btn_sel_all = QPushButton("Select All")
        btn_sel_all.clicked.connect(lambda: self._set_all_checked(True))
        bulk_row.addWidget(btn_sel_all)

        btn_desel_all = QPushButton("Deselect All")
        btn_desel_all.clicked.connect(lambda: self._set_all_checked(False))
        bulk_row.addWidget(btn_desel_all)

        bulk_row.addStretch(1)
        bulk_row.addWidget(QLabel("All classes mode:"))
        self._bulk_mode = QComboBox()
        self._bulk_mode.addItems(list(CLASS_MODES))
        self._bulk_mode.currentTextChanged.connect(self._apply_bulk_mode)
        bulk_row.addWidget(self._bulk_mode)
        layout.addLayout(bulk_row)

        # Row 2: filter
        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText("Filter files...")
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.textChanged.connect(self._apply_filter)
        layout.addWidget(self._filter_edit)

        # Main table: File (checkbox) | Mode (dropdown)
        self._table = QTableWidget(len(entries), 2)
        self._table.setHorizontalHeaderLabels(["File", "Mode"])
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = self._table.horizontalHeader()
        assert header is not None
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(1, 185)

        for row, entry in enumerate(entries):
            item = QTableWidgetItem(sanitize_display_label(entry.rel_path))
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            item.setCheckState(
                Qt.CheckState.Checked if entry.is_class else Qt.CheckState.Unchecked
            )
            item.setToolTip(entry.rel_path)
            self._table.setItem(row, 0, item)

            combo = QComboBox()
            if entry.is_class:
                combo.addItems(list(CLASS_MODES))
            else:
                combo.addItems([MODE_RAW])
                combo.setEnabled(False)
            self._table.setCellWidget(row, 1, combo)
            self._row_combos.append(combo)

        self._table.itemChanged.connect(lambda _item: self._update_selection_count())
        layout.addWidget(self._table, 1)

        # Selection count
        self._count_label = QLabel()
        self._count_label.setStyleSheet("color: #9da5b4;")
        layout.addWidget(self._count_label)
        self._update_selection_count()

        # Output mode radios
        out_row = QHBoxLayout()
        self._radio_single = QRadioButton("All in one .txt file (gitingest style)")
        self._radio_multi = QRadioButton("One file → one .txt file (keep folder structure)")
        self._radio_single.setChecked(True)
        out_row.addWidget(self._radio_single)
        out_row.addWidget(self._radio_multi)
        out_row.addStretch(1)
        layout.addLayout(out_row)

        # Progress bar + status
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setVisible(False)
        layout.addWidget(self._progress)

        self._status = QLabel("")
        self._status.setStyleSheet("color: #9da5b4;")
        layout.addWidget(self._status)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self._cancel_btn)

        self._export_btn = QPushButton("Pack / Export...")
        self._export_btn.setDefault(True)
        self._export_btn.clicked.connect(self._on_export)
        btn_row.addWidget(self._export_btn)
        layout.addLayout(btn_row)

    def _select_all_classes(self) -> None:
        self._table.blockSignals(True)
        for row, entry in enumerate(self._entries):
            item = self._table.item(row, 0)
            if item is not None:
                item.setCheckState(
                    Qt.CheckState.Checked if entry.is_class else Qt.CheckState.Unchecked
                )
        self._table.blockSignals(False)
        self._update_selection_count()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._table.blockSignals(True)
        for row in range(len(self._entries)):
            item = self._table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
        self._table.blockSignals(False)
        self._update_selection_count()

    def _apply_bulk_mode(self, mode: str) -> None:
        for entry, combo in zip(self._entries, self._row_combos):
            if entry.is_class:
                combo.setCurrentText(mode)

    def _apply_filter(self, query: str) -> None:
        needle = query.strip().lower()
        for row, entry in enumerate(self._entries):
            hidden = bool(needle) and needle not in entry.rel_path.lower()
            self._table.setRowHidden(row, hidden)

    def _update_selection_count(self) -> None:
        selected = 0
        for row in range(len(self._entries)):
            item = self._table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                selected += 1
        self._count_label.setText(f"{selected} of {len(self._entries)} files selected")

    def selected_items(self) -> list[tuple[PackEntry, str]]:
        result: list[tuple[PackEntry, str]] = []
        for row, (entry, combo) in enumerate(zip(self._entries, self._row_combos)):
            item = self._table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                result.append((entry, combo.currentText()))
        return result

    def _set_busy(self, busy: bool) -> None:
        self._export_btn.setEnabled(not busy)
        self._bulk_mode.setEnabled(not busy)
        self._filter_edit.setEnabled(not busy)
        self._table.setEnabled(not busy)
        self._radio_single.setEnabled(not busy)
        self._radio_multi.setEnabled(not busy)
        self._progress.setVisible(busy)

    def _on_export(self) -> None:
        items = self.selected_items()
        if not items:
            QMessageBox.warning(self, "Pack Files into .txt", "Select at least one file to pack.")
            return

        single_file = self._radio_single.isChecked()
        if single_file:
            path_str, _ = QFileDialog.getSaveFileName(
                self,
                "Save Packed .txt File",
                f"{self._default_stem}-packed.txt",
                "Text Files (*.txt);;All Files (*)",
            )
            if not path_str:
                return
            target = Path(path_str)
        else:
            dir_str = QFileDialog.getExistingDirectory(
                self,
                "Select Output Folder",
                "",
            )
            if not dir_str:
                return
            target = Path(dir_str)

        self._set_busy(True)
        self._progress.setRange(0, len(items))
        self._progress.setValue(0)
        self._status.setText("Starting...")

        self._worker = PackWorker(items, target, single_file, self)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_progress(self, done: int, total: int, label: str) -> None:
        self._progress.setRange(0, max(1, total))
        self._progress.setValue(done)
        self._status.setText(f"[{done}/{total}] {label}")

    def _on_finished(self, written: int, fallbacks: int, target: str) -> None:
        self._set_busy(False)
        self._worker = None
        msg = f"Exported {written} file(s) to:\n{target}"
        if fallbacks:
            msg += f"\n\n{fallbacks} class(es) fell back to Disassemble after Decompile failed."
        self._status.setText(f"Done ({written} exported)")
        QMessageBox.information(self, "Pack Files into .txt", msg)
        self.accept()

    def _on_cancelled(self) -> None:
        self._set_busy(False)
        self._worker = None
        self._status.setText("Cancelled")

    def _on_failed(self, err: str) -> None:
        self._set_busy(False)
        self._worker = None
        self._status.setText("Failed")
        QMessageBox.critical(self, "Pack Error", err)

    def _on_cancel(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self._status.setText("Cancelling...")
        else:
            self.reject()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self._worker.wait(3000)
        super().closeEvent(event)

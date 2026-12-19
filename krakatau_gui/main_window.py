from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (
    QFileDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import config
from .java_zip import CLASS_MAGIC, JavaZipError, JavaZipFile, sanitize_display_label
from .pack_txt_dialog import PackEntry, PackTxtDialog, is_binary_asset
from .setup_dialog import SetupDialog
from .tabs import FileTab

_ROLE_META = Qt.ItemDataRole.UserRole


class MainWindow(QMainWindow):
    """Minimal, clean PyQt6 GUI for Krakatau."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Krakatau GUI")
        self.resize(1120, 720)
        self.setAcceptDrops(True)

        self._open_jars: dict[Path, QTreeWidgetItem] = {}
        self._jar_patches: dict[Path, dict[str, bytes]] = {}
        self._tabs_by_id: dict[str, FileTab] = {}
        self._standalone_root: QTreeWidgetItem | None = None

        self._build_menus()
        self._build_ui()
        self._refresh_status_bar()

    def _build_menus(self) -> None:
        menu_bar = self.menuBar()
        assert menu_bar is not None

        file_menu = menu_bar.addMenu("File")
        assert file_menu is not None

        open_act = QAction("Open File / JAR...", self)
        open_act.setShortcut(QKeySequence.StandardKey.Open)
        open_act.triggered.connect(self._open_file_dialog)
        file_menu.addAction(open_act)

        self._export_jar_act = QAction("Export Patched JAR...", self)
        self._export_jar_act.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self._export_jar_act.setEnabled(False)
        self._export_jar_act.triggered.connect(self._export_patched_jar)
        file_menu.addAction(self._export_jar_act)

        self._pack_txt_act = QAction("Pack Files into .txt...", self)
        self._pack_txt_act.triggered.connect(self._open_pack_txt_dialog)
        file_menu.addAction(self._pack_txt_act)

        file_menu.addSeparator()

        close_tab_act = QAction("Close Tab", self)
        close_tab_act.setShortcut(QKeySequence.StandardKey.Close)
        close_tab_act.triggered.connect(self._close_current_tab)
        file_menu.addAction(close_tab_act)

        quit_act = QAction("Quit", self)
        quit_act.setShortcut(QKeySequence.StandardKey.Quit)
        quit_act.triggered.connect(self.close)
        file_menu.addAction(quit_act)

        tools_menu = menu_bar.addMenu("Tools")
        assert tools_menu is not None

        rt_act = QAction("Set rt.jar Path...", self)
        rt_act.triggered.connect(self._set_rt_jar_path)
        tools_menu.addAction(rt_act)

        setup_act = QAction("Re-run Krakatau Setup...", self)
        setup_act.triggered.connect(self._rerun_setup)
        tools_menu.addAction(setup_act)

    def _build_ui(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left side: filter + file tree
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(6, 6, 4, 6)
        left_layout.setSpacing(6)

        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText("Filter files...")
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.textChanged.connect(self._apply_tree_filter)
        left_layout.addWidget(self._filter_edit)

        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.itemActivated.connect(self._on_tree_item_activated)
        left_layout.addWidget(self._tree, 1)

        splitter.addWidget(left_panel)

        # Right side: placeholder / movable tab bar
        self._right_stack = QStackedWidget()

        placeholder = QLabel("Open a .jar, .zip, .class, or .j file\n(Ctrl+O or drag & drop)")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        placeholder.setStyleSheet("color: #8b949e; font-size: 13px;")
        self._right_stack.addWidget(placeholder)

        self._tabs = QTabWidget()
        self._tabs.setMovable(True)
        self._tabs.setTabsClosable(True)
        self._tabs.setDocumentMode(True)
        self._tabs.tabCloseRequested.connect(self._close_tab_at)
        tab_bar = self._tabs.tabBar()
        assert tab_bar is not None
        tab_bar.installEventFilter(self)
        self._right_stack.addWidget(self._tabs)

        splitter.addWidget(self._right_stack)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([250, 870])

        self.setCentralWidget(splitter)

    def _refresh_status_bar(self) -> None:
        krak2_ok = "OK" if config.find_krak2_bin() else "MISSING"
        dec_ok = "OK" if (config.find_krak1_decompile() and config.find_pypy2_exe()) else "MISSING"
        rt = config.find_rt_jar()
        rt_text = str(rt) if rt else "not found (set in Tools)"
        bar = self.statusBar()
        assert bar is not None
        bar.showMessage(f"krak2: {krak2_ok}  |  decompiler: {dec_ok}  |  rt.jar: {rt_text}")

    def eventFilter(self, obj, event) -> bool:
        tab_bar = self._tabs.tabBar()
        if obj is tab_bar and event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.MiddleButton:
                idx = tab_bar.tabAt(event.position().toPoint())
                if idx >= 0:
                    self._close_tab_at(idx)
                    return True
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if mime and mime.hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        mime = event.mimeData()
        if not mime:
            return
        for url in mime.urls():
            path = Path(url.toLocalFile())
            if path.is_file():
                self.open_path(path)

    def _open_file_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Open File or JAR",
            "",
            "Java / Krakatau Files (*.jar *.zip *.class *.j);;All Files (*)",
        )
        for f in files:
            self.open_path(Path(f))

    def open_path(self, path: Path) -> None:
        if not path.is_file():
            return
        suffix = path.suffix.lower()
        if suffix in (".jar", ".zip"):
            self._open_jar(path)
        elif suffix == ".class":
            self._open_standalone_class(path)
        elif suffix == ".j":
            self._open_standalone_j(path)
        else:
            self._open_standalone_raw(path)

    def _ensure_standalone_root(self) -> QTreeWidgetItem:
        if self._standalone_root is None:
            self._standalone_root = QTreeWidgetItem(["Files"])
            self._standalone_root.setExpanded(True)
            self._tree.addTopLevelItem(self._standalone_root)
        return self._standalone_root

    def _open_jar(self, jar_path: Path) -> None:
        resolved = jar_path.resolve()
        if resolved in self._open_jars:
            self._tree.setCurrentItem(self._open_jars[resolved])
            return

        try:
            with JavaZipFile(resolved) as zf:
                entries = sorted(
                    [info.name for info in zf.infolist(include_dirs=False, deduplicate=True)]
                )
        except (JavaZipError, OSError) as exc:
            QMessageBox.critical(self, "Open Error", f"Failed to open {resolved.name}: {exc}")
            return

        jar_item = QTreeWidgetItem([resolved.name])
        jar_item.setToolTip(0, str(resolved))
        jar_item.setData(0, _ROLE_META, {"kind": "jar_root", "jar_path": resolved})
        self._tree.addTopLevelItem(jar_item)

        dir_nodes: dict[tuple[str, ...], QTreeWidgetItem] = {(): jar_item}
        for entry in entries:
            parts = [p for p in entry.split("/") if p]
            if not parts:
                parts = [entry]
            parent_key: tuple[str, ...] = ()
            for folder in parts[:-1]:
                next_key = parent_key + (folder,)
                if next_key not in dir_nodes:
                    node = QTreeWidgetItem([sanitize_display_label(folder)])
                    node.setToolTip(0, folder)
                    node.setData(0, _ROLE_META, {"kind": "dir"})
                    dir_nodes[parent_key].addChild(node)
                    dir_nodes[next_key] = node
                parent_key = next_key

            leaf = QTreeWidgetItem([sanitize_display_label(parts[-1])])
            leaf.setToolTip(0, entry)
            leaf.setData(
                0,
                _ROLE_META,
                {"kind": "jar_entry", "jar_path": resolved, "entry_name": entry},
            )
            dir_nodes[parent_key].addChild(leaf)

        jar_item.setExpanded(True)
        self._open_jars[resolved] = jar_item
        self._jar_patches.setdefault(resolved, {})
        self._export_jar_act.setEnabled(True)

    def _open_standalone_class(self, path: Path) -> None:
        resolved = path.resolve()
        data = resolved.read_bytes()
        tab_id = f"file:{resolved}"

        root = self._ensure_standalone_root()
        if not self._find_standalone_item(root, tab_id):
            item = QTreeWidgetItem([resolved.name])
            item.setToolTip(0, str(resolved))
            item.setData(0, _ROLE_META, {"kind": "file", "file_path": resolved, "tab_id": tab_id})
            root.addChild(item)

        self._open_or_focus_tab(
            tab_id,
            resolved.name,
            "class",
            file_path=resolved,
            class_bytes=data,
        )

    def _open_standalone_j(self, path: Path) -> None:
        resolved = path.resolve()
        data = resolved.read_bytes()
        tab_id = f"file:{resolved}"

        root = self._ensure_standalone_root()
        if not self._find_standalone_item(root, tab_id):
            item = QTreeWidgetItem([resolved.name])
            item.setToolTip(0, str(resolved))
            item.setData(0, _ROLE_META, {"kind": "file", "file_path": resolved, "tab_id": tab_id})
            root.addChild(item)

        self._open_or_focus_tab(
            tab_id,
            resolved.name,
            "j",
            file_path=resolved,
            raw_bytes=data,
        )

    def _open_standalone_raw(self, path: Path) -> None:
        resolved = path.resolve()
        data = resolved.read_bytes()
        tab_id = f"file:{resolved}"

        root = self._ensure_standalone_root()
        if not self._find_standalone_item(root, tab_id):
            item = QTreeWidgetItem([resolved.name])
            item.setToolTip(0, str(resolved))
            item.setData(0, _ROLE_META, {"kind": "file", "file_path": resolved, "tab_id": tab_id})
            root.addChild(item)

        self._open_or_focus_tab(
            tab_id,
            resolved.name,
            "raw",
            file_path=resolved,
            raw_bytes=data,
        )

    def _find_standalone_item(self, root: QTreeWidgetItem, tab_id: str) -> QTreeWidgetItem | None:
        for i in range(root.childCount()):
            child = root.child(i)
            meta = child.data(0, _ROLE_META) if child else None
            if isinstance(meta, dict) and meta.get("tab_id") == tab_id:
                return child
        return None

    def _on_tree_item_activated(self, item: QTreeWidgetItem, _column: int) -> None:
        meta: dict[str, Any] | None = item.data(0, _ROLE_META)
        if not isinstance(meta, dict):
            return
        kind = meta.get("kind")
        if kind == "file":
            self.open_path(meta["file_path"])
        elif kind == "jar_entry":
            self._open_jar_entry(meta["jar_path"], meta["entry_name"])

    def _open_jar_entry(self, jar_path: Path, entry_name: str) -> None:
        tab_id = f"jar:{jar_path}::{entry_name}"
        if tab_id in self._tabs_by_id:
            self._tabs.setCurrentWidget(self._tabs_by_id[tab_id])
            return

        patches = self._jar_patches.get(jar_path, {})
        if entry_name in patches:
            data = patches[entry_name]
        else:
            try:
                with JavaZipFile(jar_path) as zf:
                    data = zf.read(entry_name)
            except (KeyError, JavaZipError, OSError) as exc:
                QMessageBox.critical(self, "Read Error", f"Failed to read {entry_name}: {exc}")
                return

        clean_parts = [p for p in entry_name.split("/") if p]
        display = sanitize_display_label(clean_parts[-1] if clean_parts else entry_name)
        is_class = (
            entry_name.rstrip("/").lower().endswith(".class")
            or data[:4] == CLASS_MAGIC
        )
        if is_class:
            self._open_or_focus_tab(
                tab_id,
                display,
                "jar_entry",
                jar_path=jar_path,
                entry_name=entry_name,
                class_bytes=data,
            )
        elif entry_name.rstrip("/").lower().endswith(".j"):
            self._open_or_focus_tab(
                tab_id,
                display,
                "j",
                jar_path=jar_path,
                entry_name=entry_name,
                raw_bytes=data,
            )
        else:
            self._open_or_focus_tab(
                tab_id,
                display,
                "raw",
                jar_path=jar_path,
                entry_name=entry_name,
                raw_bytes=data,
            )

    def _open_or_focus_tab(
        self,
        tab_id: str,
        display_name: str,
        source_kind: str,
        **kwargs,
    ) -> FileTab:
        if tab_id in self._tabs_by_id:
            existing = self._tabs_by_id[tab_id]
            self._tabs.setCurrentWidget(existing)
            return existing

        tab = FileTab(tab_id, display_name, source_kind, parent=self._tabs, **kwargs)
        tab.class_modified.connect(self._on_class_modified)
        tab.modified_changed.connect(lambda _mod, t=tab: self._update_tab_title(t))

        idx = self._tabs.addTab(tab, display_name)
        self._tabs.setTabToolTip(idx, tab_id)
        self._tabs.setCurrentIndex(idx)
        self._tabs_by_id[tab_id] = tab
        self._right_stack.setCurrentWidget(self._tabs)
        return tab

    def _update_tab_title(self, tab: FileTab) -> None:
        idx = self._tabs.indexOf(tab)
        if idx >= 0:
            prefix = "*" if tab.modified else ""
            self._tabs.setTabText(idx, f"{prefix}{tab.display_name}")

    def _on_class_modified(self, jar_path: object, entry_name: object, new_bytes: bytes) -> None:
        if isinstance(jar_path, Path) and isinstance(entry_name, str):
            self._jar_patches.setdefault(jar_path, {})[entry_name] = new_bytes
            self._export_jar_act.setEnabled(True)

    def _close_current_tab(self) -> None:
        idx = self._tabs.currentIndex()
        if idx >= 0:
            self._close_tab_at(idx)

    def _close_tab_at(self, idx: int) -> None:
        widget = self._tabs.widget(idx)
        if isinstance(widget, FileTab):
            widget.wait_for_workers()
            self._tabs_by_id.pop(widget.tab_id, None)
        self._tabs.removeTab(idx)
        if widget is not None:
            widget.deleteLater()
        if self._tabs.count() == 0:
            self._right_stack.setCurrentIndex(0)

    def _apply_tree_filter(self, query: str) -> None:
        needle = query.strip().lower()

        def _filter(item: QTreeWidgetItem) -> bool:
            if item.childCount() == 0:
                match = (not needle) or (needle in item.text(0).lower())
                item.setHidden(not match)
                return match
            any_visible = False
            for i in range(item.childCount()):
                child = item.child(i)
                if child is not None and _filter(child):
                    any_visible = True
            visible = any_visible or (not needle)
            item.setHidden(not visible)
            if needle and any_visible:
                item.setExpanded(True)
            return visible

        for i in range(self._tree.topLevelItemCount()):
            top = self._tree.topLevelItem(i)
            if top is not None:
                _filter(top)

    def _export_patched_jar(self) -> None:
        if not self._open_jars:
            return
        jar_path = next(iter(self._open_jars))
        if len(self._open_jars) > 1:
            current = self._tabs.currentWidget()
            if isinstance(current, FileTab) and current.jar_path in self._open_jars:
                jar_path = current.jar_path

        default_out = jar_path.with_name(f"{jar_path.stem}-patched.jar")
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export Patched JAR",
            str(default_out),
            "JAR Archive (*.jar);;ZIP Archive (*.zip);;All Files (*)",
        )
        if not out_str:
            return
        self.export_jar_to(jar_path, Path(out_str))

    def export_jar_to(self, jar_path: Path, dest_path: Path) -> None:
        patches = self._jar_patches.get(jar_path, {})
        try:
            with JavaZipFile(jar_path) as zin, zipfile.ZipFile(
                dest_path, "w", compression=zipfile.ZIP_DEFLATED
            ) as zout:
                for entry in zin.infolist(include_dirs=False, deduplicate=True):
                    if entry.name in patches:
                        zout.writestr(entry.name, patches[entry.name])
                    else:
                        zout.writestr(entry.name, zin.read(entry))
            bar = self.statusBar()
            if bar:
                bar.showMessage(
                    f"Exported {dest_path.name} ({len(patches)} patched entries)", 5000
                )
        except (JavaZipError, zipfile.BadZipFile, OSError) as exc:
            QMessageBox.critical(self, "Export Error", f"Failed to export JAR: {exc}")

    def _collect_pack_entries(self) -> list[PackEntry]:
        entries: list[PackEntry] = []
        multi_jar = len(self._open_jars) > 1

        for jar_path in self._open_jars:
            patches = self._jar_patches.get(jar_path, {})
            prefix = f"{jar_path.stem}/" if multi_jar else ""
            try:
                with JavaZipFile(jar_path) as zf:
                    for info in sorted(
                        zf.infolist(include_dirs=False, deduplicate=True),
                        key=lambda i: i.name,
                    ):
                        name = info.name
                        patched = patches.get(name)
                        if patched is not None:
                            is_cls = (
                                info.looks_like_class_name
                                or patched[:4] == CLASS_MAGIC
                            )
                        else:
                            is_cls = zf.is_class_entry(info)
                        if not is_cls:
                            sample: bytes | None = None
                            if not is_binary_asset(name):
                                if patched is not None:
                                    sample = patched[:4096]
                                else:
                                    sample = zf.read_header(info, 4096)
                            if is_binary_asset(name, sample):
                                continue
                        entries.append(
                            PackEntry(
                                rel_path=f"{prefix}{name}",
                                is_class=is_cls,
                                jar_path=jar_path,
                                entry_name=name,
                                override_bytes=patched,
                            )
                        )
            except (JavaZipError, OSError):
                continue

        if self._standalone_root is not None:
            for i in range(self._standalone_root.childCount()):
                child = self._standalone_root.child(i)
                meta = child.data(0, _ROLE_META) if child else None
                if not isinstance(meta, dict):
                    continue
                fp = meta.get("file_path")
                tab_id = meta.get("tab_id")
                if not isinstance(fp, Path) or not fp.is_file():
                    continue
                is_cls = fp.suffix.lower() == ".class"
                if not is_cls:
                    sample = None
                    if not is_binary_asset(fp.name):
                        try:
                            with fp.open("rb") as fh:
                                sample = fh.read(4096)
                        except OSError:
                            continue
                    if is_binary_asset(fp.name, sample):
                        continue
                override: bytes | None = None
                if isinstance(tab_id, str) and tab_id in self._tabs_by_id:
                    tab = self._tabs_by_id[tab_id]
                    if tab.modified and tab.class_bytes is not None:
                        override = tab.class_bytes
                entries.append(
                    PackEntry(
                        rel_path=fp.name,
                        is_class=is_cls,
                        file_path=fp,
                        override_bytes=override,
                    )
                )

        return entries

    def _open_pack_txt_dialog(self) -> None:
        entries = self._collect_pack_entries()
        if not entries:
            QMessageBox.information(
                self,
                "Pack Files into .txt",
                "Open a .jar, .class, or .j file first.",
            )
            return
        if self._open_jars:
            default_stem = next(iter(self._open_jars)).stem
        else:
            default_stem = Path(entries[0].rel_path).stem
        dlg = PackTxtDialog(entries, default_stem=default_stem, parent=self)
        dlg.exec()

    def _set_rt_jar_path(self) -> None:
        current = config.find_rt_jar()
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Select Java rt.jar",
            str(current) if current else "",
            "JAR Files (*.jar);;All Files (*)",
        )
        if not path_str:
            return
        settings = config.load_settings()
        settings["rt_jar_path"] = path_str
        config.save_settings(settings)
        self._refresh_status_bar()

    def _rerun_setup(self) -> None:
        dlg = SetupDialog(force_rebuild=True, parent=self)
        dlg.exec()
        self._refresh_status_bar()

    def closeEvent(self, event) -> None:
        for tab in list(self._tabs_by_id.values()):
            tab.wait_for_workers()
        super().closeEvent(event)

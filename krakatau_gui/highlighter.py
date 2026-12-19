from __future__ import annotations

from PyQt6.QtCore import QRect, QRegularExpression, QSize, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QPainter,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextFormat,
)
from PyQt6.QtWidgets import QPlainTextEdit, QTextEdit, QWidget


def _fmt(color: str, bold: bool = False, italic: bool = False) -> QTextCharFormat:
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Weight.Bold)
    if italic:
        f.setFontItalic(True)
    return f


class JavaHighlighter(QSyntaxHighlighter):
    """Minimal Java syntax highlighter."""

    _KEYWORDS = [
        "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char",
        "class", "const", "continue", "default", "do", "double", "else", "enum",
        "extends", "final", "finally", "float", "for", "goto", "if", "implements",
        "import", "instanceof", "int", "interface", "long", "native", "new",
        "package", "private", "protected", "public", "return", "short", "static",
        "strictfp", "super", "switch", "synchronized", "this", "throw", "throws",
        "transient", "try", "void", "volatile", "while", "true", "false", "null",
        "var", "record", "sealed", "permits",
    ]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rules: list[tuple[QRegularExpression, QTextCharFormat]] = []

        kw_fmt = _fmt("#569cd6", bold=True)
        for kw in self._KEYWORDS:
            self._rules.append((QRegularExpression(rf"\b{kw}\b"), kw_fmt))

        self._rules.append((QRegularExpression(r"@[A-Za-z_][A-Za-z0-9_]*"), _fmt("#dcdcaa")))
        self._rules.append((QRegularExpression(r"\b[0-9]+(\.[0-9]+)?[fFdDlL]?\b"), _fmt("#b5cea8")))
        self._rules.append((QRegularExpression(r"\b0x[0-9a-fA-F]+[lL]?\b"), _fmt("#b5cea8")))
        self._rules.append((QRegularExpression(r'"([^"\\]|\\.)*"'), _fmt("#ce9178")))
        self._rules.append((QRegularExpression(r"'([^'\\]|\\.)*'"), _fmt("#ce9178")))
        self._rules.append((QRegularExpression(r"//[^\n]*"), _fmt("#6a9955", italic=True)))

        self._comment_fmt = _fmt("#6a9955", italic=True)
        self._comment_start = QRegularExpression(r"/\*")
        self._comment_end = QRegularExpression(r"\*/")

    def highlightBlock(self, text: str | None) -> None:
        if text is None:
            return
        for pattern, fmt in self._rules:
            it = pattern.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), fmt)

        self.setCurrentBlockState(0)
        start_idx = 0 if self.previousBlockState() == 1 else self._comment_start.match(text).capturedStart()
        while start_idx >= 0:
            end_match = self._comment_end.match(text, start_idx)
            end_idx = end_match.capturedStart()
            if end_idx == -1:
                self.setCurrentBlockState(1)
                comment_len = len(text) - start_idx
            else:
                comment_len = end_idx - start_idx + end_match.capturedLength()
            self.setFormat(start_idx, comment_len, self._comment_fmt)
            start_idx = self._comment_start.match(text, start_idx + comment_len).capturedStart()


class JasminHighlighter(QSyntaxHighlighter):
    """Minimal Krakatau/Jasmin bytecode assembly syntax highlighter."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rules: list[tuple[QRegularExpression, QTextCharFormat]] = [
            # Directives like .class, .method, .code, .end
            (QRegularExpression(r"^\s*\.[a-zA-Z0-9_]+"), _fmt("#569cd6", bold=True)),
            # Access flags / common modifiers
            (
                QRegularExpression(
                    r"\b(public|private|protected|static|final|abstract|synthetic|"
                    r"super|bridge|varargs|native|interface|enum|strict|volatile|"
                    r"transient|synchronized|annotation|module)\b"
                ),
                _fmt("#4ec9b0"),
            ),
            # Labels like L0: or L123:
            (QRegularExpression(r"^\s*[A-Za-z_][A-Za-z0-9_]*:"), _fmt("#dcdcaa", bold=True)),
            # Constant pool refs [0] or #12
            (QRegularExpression(r"\[\d+\]"), _fmt("#9cdcfe")),
            # Numbers
            (QRegularExpression(r"\b-?(0x[0-9a-fA-F]+|\d+(\.\d+)?[fFdDlL]?)\b"), _fmt("#b5cea8")),
            # Strings
            (QRegularExpression(r'"([^"\\]|\\.)*"'), _fmt("#ce9178")),
            (QRegularExpression(r"'([^'\\]|\\.)*'"), _fmt("#ce9178")),
            # Line comments
            (QRegularExpression(r";[^\n]*"), _fmt("#6a9955", italic=True)),
        ]

    def highlightBlock(self, text: str | None) -> None:
        if text is None:
            return
        for pattern, fmt in self._rules:
            it = pattern.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), fmt)


class _LineNumberArea(QWidget):
    def __init__(self, editor: "CodeEditor") -> None:
        super().__init__(editor)
        self._editor = editor

    def sizeHint(self) -> QSize:
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event) -> None:
        self._editor.line_number_area_paint_event(event)


class CodeEditor(QPlainTextEdit):
    """Lightweight monospace code editor with line numbers."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPointSize(10)
        self.setFont(font)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)

        self._line_number_area = _LineNumberArea(self)
        self._highlighter: QSyntaxHighlighter | None = None

        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._highlight_current_line)

        self._update_line_number_area_width(0)
        self._highlight_current_line()

    def set_highlighter(self, kind: str | None) -> None:
        if self._highlighter is not None:
            self._highlighter.setDocument(None)
            self._highlighter = None
        if kind == "java":
            self._highlighter = JavaHighlighter(self.document())
        elif kind == "jasmin":
            self._highlighter = JasminHighlighter(self.document())

    def line_number_area_width(self) -> int:
        digits = max(3, len(str(max(1, self.blockCount()))))
        return 12 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_line_number_area_width(self, _block_count: int) -> None:
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect: QRect, dy: int) -> None:
        if dy:
            self._line_number_area.scroll(0, dy)
        else:
            self._line_number_area.update(0, rect.y(), self._line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_line_number_area_width(0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height())
        )

    def _highlight_current_line(self) -> None:
        selections: list[QTextEdit.ExtraSelection] = []
        if not self.isReadOnly():
            sel = QTextEdit.ExtraSelection()
            sel.format.setBackground(QColor("#2a2d2e"))
            sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            sel.cursor = self.textCursor()
            sel.cursor.clearSelection()
            selections.append(sel)
        self.setExtraSelections(selections)

    def line_number_area_paint_event(self, event) -> None:
        painter = QPainter(self._line_number_area)
        painter.fillRect(event.rect(), QColor("#1e1e1e"))

        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())

        painter.setPen(QColor("#6e7681"))
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.drawText(
                    0,
                    top,
                    self._line_number_area.width() - 6,
                    self.fontMetrics().height(),
                    Qt.AlignmentFlag.AlignRight,
                    str(block_number + 1),
                )
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            block_number += 1

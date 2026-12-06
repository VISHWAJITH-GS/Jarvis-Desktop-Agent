"""Lazy-imported Pygments QSyntaxHighlighter for code blocks."""

from __future__ import annotations

from PyQt6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

from gui.theme import C


class PygmentsHighlighter(QSyntaxHighlighter):
    """Lightweight QSyntaxHighlighter backed by pygments."""

    def __init__(self, document, language: str = ""):
        super().__init__(document)
        self._lexer = None
        self._formats: dict[object, QTextCharFormat] = {}
        self._init_pygments(language)

    def _init_pygments(self, language: str) -> None:
        from pygments.lexers import TextLexer, get_lexer_by_name, guess_lexer
        from pygments.token import Comment, Error, Keyword, Name, Number, Operator, String, Token

        if language:
            try:
                self._lexer = get_lexer_by_name(language, stripall=False)
            except Exception:
                self._lexer = None
        if self._lexer is None:
            try:
                self._lexer = guess_lexer(self.document().toPlainText())
            except Exception:
                self._lexer = TextLexer()

        def _fmt(color: str, bold: bool = False, italic: bool = False) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.Weight.Bold)
            if italic:
                f.setFontItalic(True)
            return f

        self._formats = {
            Keyword: _fmt(C.PRI, bold=True),
            Name.Function: _fmt(C.GREEN, bold=True),
            Name.Class: _fmt(C.GREEN, bold=True),
            Name.Builtin: _fmt(C.TEXT_MED),
            String: _fmt("#ffd54f"),
            Number: _fmt("#80cbc4"),
            Comment: _fmt(C.TEXT_DIM, italic=True),
            Operator: _fmt(C.TEXT_MED),
            Error: _fmt(C.RED, bold=True),
            Token: _fmt(C.TEXT),
        }

    def _format_for_token(self, ttype) -> QTextCharFormat | None:
        while ttype is not None:
            if ttype in self._formats:
                return self._formats[ttype]
            ttype = getattr(ttype, "parent", None)
        return None

    def highlightBlock(self, text: str) -> None:
        if self._lexer is None or not text:
            return
        try:
            idx = 0
            for ttype, value in self._lexer.get_tokens(text):
                length = len(value)
                fmt = self._format_for_token(ttype)
                if fmt is not None and length > 0:
                    self.setFormat(idx, length, fmt)
                idx += length
        except Exception:
            pass

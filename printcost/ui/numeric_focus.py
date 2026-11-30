import re

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
from PyQt6.QtWidgets import QAbstractSpinBox, QComboBox, QDoubleSpinBox, QLineEdit

_NUMBER = re.compile(r"^\s*-?\d+(\.\d+)?\s*$")
_REASONS = (Qt.FocusReason.MouseFocusReason, Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason)


def _compact(number, point):
    if point in number:
        number = number.rstrip("0").rstrip(point)
    return number if number not in ("", "-") else "0"


class NumericFocus(QObject):
    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.FocusIn and event.reason() in _REASONS:
            if isinstance(obj, QAbstractSpinBox):
                QTimer.singleShot(0, lambda: self._spin(obj))
            elif isinstance(obj, QLineEdit) and not isinstance(obj.parent(), (QAbstractSpinBox, QComboBox)):
                QTimer.singleShot(0, lambda: self._line(obj))
        elif kind == QEvent.Type.FocusOut and isinstance(obj, QAbstractSpinBox):
            QTimer.singleShot(0, lambda: self._tidy(obj))
        return False

    def _spin(self, spin):
        if sip.isdeleted(spin):
            return
        le = spin.findChild(QLineEdit)
        if le is None or not spin.hasFocus() or spin.isReadOnly():
            return
        prefix, suffix, text = spin.prefix(), spin.suffix(), le.text()
        end = len(text) - len(suffix)
        if end < len(prefix) or not text.startswith(prefix) or not text.endswith(suffix):
            le.selectAll()
            return
        core = text[len(prefix):end]
        if isinstance(spin, QDoubleSpinBox):
            core = _compact(core, spin.locale().decimalPoint())
        if prefix + core + suffix != text:
            tracking = spin.keyboardTracking()
            spin.setKeyboardTracking(False)
            le.setText(prefix + core + suffix)
            spin.setKeyboardTracking(tracking)
        le.setSelection(len(prefix), len(core))

    def _tidy(self, spin):
        if sip.isdeleted(spin):
            return
        le = spin.findChild(QLineEdit)
        if le is None or spin.hasFocus():
            return
        spin.interpretText()
        spin.setValue(spin.value())

    def _line(self, le):
        if sip.isdeleted(le) or not le.hasFocus() or le.isReadOnly():
            return
        if le.echoMode() != QLineEdit.EchoMode.Normal or not _NUMBER.match(le.text()):
            return
        text = le.text().strip()
        if "." in text:
            compact = _compact(text, ".")
            if compact != text:
                le.setText(compact)
        le.selectAll()
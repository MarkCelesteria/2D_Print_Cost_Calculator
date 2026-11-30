from PyQt6.QtCore import QLocale, Qt
from PyQt6.QtGui import QDoubleValidator
from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from printcost.ui.modal import ModalDialog
from printcost.ui.style import MAGENTA_DARK, MUTED, TEXT

NEGATIVE = "#b91c1c"
POSITIVE = "#15803d"


class PaymentDialog(ModalDialog):
    fit_width = 440

    def __init__(self, apply_discount, discounts, current, parent=None):
        super().__init__(parent)
        self._apply = apply_discount
        self._discounts = discounts
        self.discount = current
        self.total = 0.0
        self.paid = 0.0
        self.change = 0.0
        self.setWindowTitle("Payment")

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        row = QHBoxLayout()
        row.addWidget(QLabel("Subtotal"))
        row.addStretch()
        self.subtotal_value = QLabel()
        row.addWidget(self.subtotal_value)
        layout.addLayout(row)

        self.discount_box = QComboBox()
        self.discount_value = QLabel()
        if discounts:
            self.discount_box.addItem("No discount")
            for d in discounts:
                self.discount_box.addItem(f"{d['name']} ({d['pct']:g}%)")
            names = [d["name"] for d in discounts]
            if current and current["name"] in names:
                self.discount_box.setCurrentIndex(names.index(current["name"]) + 1)
            row = QHBoxLayout()
            row.addWidget(QLabel("Discount"))
            row.addWidget(self.discount_box, 1)
            row.addWidget(self.discount_value)
            layout.addLayout(row)
            self.discount_box.currentIndexChanged.connect(self._discount_changed)

        row = QHBoxLayout()
        label = QLabel("Total")
        label.setStyleSheet("font-weight: 700; font-size: 15px;")
        row.addWidget(label)
        row.addStretch()
        self.total_value = QLabel()
        self.total_value.setStyleSheet(f"font-weight: 800; font-size: 26px; color: {MAGENTA_DARK};")
        row.addWidget(self.total_value)
        layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Amount paid"))
        row.addStretch()
        exact = QPushButton("Exact")
        exact.setObjectName("secondary")
        exact.clicked.connect(lambda: self.paid_input.setText(f"{self.total:.2f}"))
        row.addWidget(exact)
        self.paid_input = QLineEdit()
        self.paid_input.setPlaceholderText("0.00")
        validator = QDoubleValidator(0.0, 10_000_000.0, 2, self.paid_input)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        validator.setLocale(QLocale("C"))
        self.paid_input.setValidator(validator)
        self.paid_input.setMinimumWidth(150)
        self.paid_input.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.paid_input.setStyleSheet("font-size: 20px; font-weight: 700;")
        self.paid_input.textChanged.connect(self._update_change)
        row.addWidget(self.paid_input)
        layout.addLayout(row)

        row = QHBoxLayout()
        self.change_label = QLabel("Change")
        self.change_label.setStyleSheet("font-weight: 700; font-size: 15px;")
        row.addWidget(self.change_label)
        row.addStretch()
        self.change_value = QLabel()
        self.change_value.setStyleSheet("font-weight: 800; font-size: 22px;")
        row.addWidget(self.change_value)
        layout.addLayout(row)

        buttons = QHBoxLayout()
        cancel = QPushButton("Cancel")
        cancel.setObjectName("secondary")
        cancel.clicked.connect(self.reject)
        self.confirm = QPushButton("Confirm and show receipt")
        self.confirm.setObjectName("cta")
        self.confirm.setDefault(True)
        self.confirm.clicked.connect(self._confirm)
        buttons.addWidget(cancel)
        buttons.addStretch()
        buttons.addWidget(self.confirm)
        layout.addLayout(buttons)

        self._refresh()
        self.paid_input.setFocus()

    def _discount_changed(self, index):
        self.discount = dict(self._discounts[index - 1]) if index else None
        self._refresh()

    def _refresh(self):
        gross, discount, total = self._apply(self.discount)
        self.total = total
        self.subtotal_value.setText(f"{gross:,.2f}")
        self.discount_value.setText(f"-{discount:,.2f}" if discount else "0.00")
        self.total_value.setText(f"{total:,.2f}")
        self._update_change()

    def _paid(self):
        try:
            return float(self.paid_input.text().replace(",", "") or 0)
        except ValueError:
            return 0.0

    def _update_change(self, *_):
        diff = self._paid() - self.total
        if diff >= -0.005:
            self.change_label.setText("Change")
            self.change_value.setText(f"{max(diff, 0):,.2f}")
            self.change_value.setStyleSheet(f"font-weight: 800; font-size: 22px; color: {POSITIVE};")
            self.confirm.setEnabled(True)
        else:
            self.change_label.setText("Still to pay")
            self.change_value.setText(f"{-diff:,.2f}")
            self.change_value.setStyleSheet(f"font-weight: 800; font-size: 22px; color: {NEGATIVE};")
            self.confirm.setEnabled(False)

    def _confirm(self):
        self.paid = self._paid()
        self.change = round(max(self.paid - self.total, 0.0), 2)
        self.accept()
from PyQt6.QtCore import QLocale, Qt
from PyQt6.QtGui import QDoubleValidator
from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout

from printcost.ui.modal import ModalDialog
from printcost.ui.help import with_help
from printcost.ui.style import MAGENTA_DARK
from printcost.core import saleslog

NEGATIVE = "#b91c1c"
POSITIVE = "#15803d"
PROFIT_HELP = (
    "Estimated net profit is what remains after discounts, ink, paper, operating expenses and service costs. "
    "The Profit percentage sets the starting markup. A price cap or discount can reduce what you earn.\n\n"
    "These estimates stay off the customer receipt. You can still approve a sale below cost."
)


def profit_row(label):
    label.setWordWrap(True)
    row = with_help(label, PROFIT_HELP)
    row.setStretch(0, 1)
    return row


def show_profit(label, result):
    profit = result["estimated_profit"]
    losses = result.get("loss_count", 0)
    warning = f"   ·   {losses} item{'s' if losses != 1 else ''} below cost" if losses else ""
    color = NEGATIVE if profit < 0 else POSITIVE
    label.setStyleSheet(f"color: {color}; font-weight: 600;")
    label.setText(f"Estimated cost {result['estimated_cost']:,.2f}   ·   "
                  f"Estimated {'loss' if profit < 0 else 'net profit'} {abs(profit):,.2f}"
                  f"<span style='color:{NEGATIVE}'>{warning}</span>")
    label.setToolTip(PROFIT_HELP)


def take_payment(parent, receipt, calculate, discounts, current=None):
    dialog = PaymentDialog(calculate, discounts, current, parent)
    try:
        if not dialog.exec():
            return None
        data = dict(receipt, result=dialog.quote, paid=dialog.paid, change=dialog.change)
        try:
            saleslog.log_sale(data)
        except (OSError, ValueError) as error:
            QMessageBox.warning(parent, "Sale not saved", f"Check the sales log and retry checkout.\n{error}")
            return None
        return data
    finally:
        dialog.deleteLater()


class PaymentDialog(ModalDialog):
    fit_width = 520

    def __init__(self, apply_discount, discounts, current, parent=None):
        super().__init__(parent)
        self._apply = apply_discount
        self._discounts = discounts
        self.discount = current
        self.total = 0.0
        self.paid = 0.0
        self.change = 0.0
        self.setWindowTitle("Checkout")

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
            self.discount_box.addItem("No extra discount")
            for d in discounts:
                self.discount_box.addItem(f"{d['name']} ({d['pct']:g}%)")
            names = [d["name"] for d in discounts]
            if current and current["name"] in names:
                self.discount_box.setCurrentIndex(names.index(current["name"]) + 1)
            row = QHBoxLayout()
            row.addWidget(QLabel("Apply discount"))
            row.addWidget(self.discount_box, 1)
            layout.addLayout(row)
            self.discount_box.currentIndexChanged.connect(self._discount_changed)
        row = QHBoxLayout()
        row.addWidget(QLabel("Total discounts"))
        row.addStretch()
        row.addWidget(self.discount_value)
        layout.addLayout(row)

        self.profit = QLabel()
        self.profit.setMinimumHeight(38)
        layout.addLayout(profit_row(self.profit))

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
        exact = QPushButton("Exact amount")
        exact.setToolTip("Fill in the total when the customer pays the exact amount.")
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
        self.quote = self._apply(self.discount)
        gross, discount, total = (self.quote[k] for k in ("gross", "discount_amount", "total"))
        show_profit(self.profit, self.quote)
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
        if not self.confirm.isEnabled():
            return
        profit = self.quote["estimated_profit"]
        count = self.quote.get("loss_count", 0)
        if profit < 0 or count:
            message = (f"This sale has an estimated loss of {abs(profit):,.2f}." if profit < 0 else
                       "The order covers its costs, but some items are priced below cost.")
            losses = [i for i in self.quote.get("items", []) if i["estimated_profit"] < 0]
            for item in losses[:3]:
                message += f"\n{item['name'][:40]} is {abs(item['estimated_profit']):,.2f} below cost."
            if len(losses) > 3:
                message += f"\nPlus {len(losses) - 3} more."
            if QMessageBox.question(self, "Below cost", message + "\n\nComplete the sale anyway?",
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.paid = self._paid()
        self.change = round(max(self.paid - self.total, 0.0), 2)
        self.accept()

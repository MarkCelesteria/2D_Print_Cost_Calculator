import os
import shutil
import tempfile
from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QMessageBox, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from printcost.core import orders, pricing
from printcost.ui.modal import ModalDialog
from printcost.ui.payment_dialog import NEGATIVE, profit_row, show_profit, take_payment
from printcost.ui.print_helper import print_duplex, print_pdf
from printcost.ui.receipt import ReceiptDialog


@dataclass(eq=False)
class CartLine:
    item: dict
    options: dict = None
    folder: tempfile.TemporaryDirectory = None
    paid: dict = None

    @classmethod
    def snapshot(cls, item, pdf, options):
        if not pdf:
            item["detail"] += " · Estimate only"
            return cls(item)
        folder = tempfile.TemporaryDirectory(prefix="printcost_cart_")
        try:
            shutil.copyfile(pdf, os.path.join(folder.name, "job.pdf"))
        except OSError:
            folder.cleanup()
            raise
        return cls(item, options, folder)

    def print_job(self, parent):
        path = os.path.join(self.folder.name, "job.pdf")
        fn = print_duplex if "prefs" in self.options else print_pdf
        fn(path, parent=parent, **self.options)

    def release(self):
        if self.folder:
            self.folder.cleanup()
            self.folder = None


class Cart:
    def __init__(self):
        self.active = []
        self.held = {}

    def contains(self, line):
        return line in self.active or any(line in rows for rows in self.held.values())

    def clear(self):
        for rows in [self.active, *self.held.values()]:
            for line in rows:
                line.release()
        self.active.clear()
        self.held.clear()


def _button(text, slot, style="secondary"):
    b = QPushButton(text)
    b.setObjectName(style)
    b.clicked.connect(slot)
    return b


class ServiceDialog(ModalDialog):
    fit_width = 430

    def __init__(self, parent, settings, item=None):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("Edit service" if item else "Add service")
        form = QFormLayout(self)
        form.setSpacing(12)
        presets = settings.get("services", {})
        self.name = QComboBox()
        self.name.setEditable(True)
        self.name.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.name.lineEdit().setMaxLength(80)
        self.name.addItems(dict.fromkeys([*presets, "Scanning", "Lamination", "Binding", "Photo editing"]))
        self.name.setCurrentIndex(-1)
        self.name.lineEdit().setPlaceholderText("Choose or type a name")
        self.qty = QSpinBox()
        self.qty.setRange(1, 9999)
        self.price = QDoubleSpinBox()
        self.cost = QDoubleSpinBox()
        for spin in (self.price, self.cost):
            spin.setRange(0, 1_000_000)
            spin.setDecimals(2)
        self.remember = QCheckBox("Remember these rates on this PC")
        form.addRow("Service", self.name)
        form.addRow("Quantity", self.qty)
        form.addRow("Customer price per unit", self.price)
        form.addRow("Your cost per unit", self.cost)
        note = QLabel("Include supplies and labor for one unit. For example, enter the cost of laminating one sheet.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        form.addRow(self.summary)
        form.addRow(self.remember)
        buttons = QHBoxLayout()
        buttons.addWidget(_button("Cancel", self.reject))
        buttons.addWidget(_button("Save changes" if item else "Add to cart", self._save, "primary"))
        form.addRow(buttons)

        def load_rates(name):
            saved = presets.get(name, {})
            self.price.setValue(saved.get("price", 0))
            self.cost.setValue(saved.get("cost", 0))

        self.name.currentTextChanged.connect(load_rates)
        for spin in (self.qty, self.price, self.cost):
            spin.valueChanged.connect(self._summary)
        if item:
            self.name.setCurrentText(item["name"])
            self.qty.setValue(item["quantity"])
            self.price.setValue(item["price"])
            self.cost.setValue(item["unit_cost"])
        self._summary()

    def _summary(self):
        quantity = self.qty.value()
        price = orders.money(quantity * self.price.value())
        profit = orders.money(price - quantity * self.cost.value())
        self.summary.setText(f"Line total {price:,.2f}   ·   Estimated "
                             f"{'loss' if profit < 0 else 'profit'} {abs(profit):,.2f}")
        self.summary.setStyleSheet("font-weight: 700;" + (f"color: {NEGATIVE};" if profit < 0 else ""))

    def _save(self):
        try:
            self.item = orders.service(self.name.currentText(), self.qty.value(), self.price.value(), self.cost.value())
        except ValueError as error:
            QMessageBox.warning(self, "Check service", str(error))
            return
        if self.remember.isChecked():
            self.settings.setdefault("services", {})[self.item["name"]] = dict(
                price=self.price.value(), cost=self.cost.value())
            try:
                pricing.save_settings(self.settings)
            except OSError as error:
                QMessageBox.warning(self, "Could not save rates", str(error))
        self.accept()


class CartDialog(ModalDialog):
    def __init__(self, parent, cart, settings):
        super().__init__(parent)
        self.cart = cart
        self.settings = settings
        self.paid = None
        self.browse_requested = False
        self.setWindowTitle("Shopping cart")
        self.resize(810, 510)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        top = QHBoxLayout()
        self.add = _button("+ Add service", lambda: self._service(), "primary")
        self.browse = _button("+ Add print job", self._browse, "primary")
        self.browse.setToolTip("Choose a file, calculate its price, then click Add to cart.")
        self.hold = _button("Hold order", self._hold)
        self.hold.setToolTip("Set this order aside so you can serve another customer. Held orders clear on exit.")
        self.resume = _button("Resume", self._resume)
        self.held = QComboBox()
        self.held.setMaximumWidth(175)
        self.held.setToolTip("Choose a held order, then click Resume.")
        top.addWidget(self.browse)
        top.addWidget(self.add)
        top.addStretch()
        top.addWidget(self.hold)
        top.addWidget(self.held)
        top.addWidget(self.resume)
        layout.addLayout(top)
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet("background: white; border: 1px solid #dde3ec; border-radius: 12px; padding: 22px;")
        layout.addWidget(self.empty, 1)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Item", "Details", "Est. profit", "Amount"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setWordWrap(True)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header = self.table.horizontalHeader()
        for i in range(4):
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if i < 2
                                        else QHeaderView.ResizeMode.ResizeToContents)
        self.table.currentCellChanged.connect(self._selection)
        layout.addWidget(self.table, 1)
        edit = QHBoxLayout()
        self.print_btn = _button("Print selected job", self._print)
        self.edit = _button("Edit service", lambda: self._service(self.table.currentRow()))
        self.remove = _button("Remove item", self._remove)
        edit.addWidget(self.print_btn)
        edit.addWidget(self.edit)
        edit.addWidget(self.remove)
        edit.addStretch()
        self.total = QLabel()
        self.total.setObjectName("total")
        edit.addWidget(self.total)
        layout.addLayout(edit)
        self.profit = QLabel()
        self.profit_row = profit_row(self.profit)
        layout.addLayout(self.profit_row)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        self.back = _button("Back to calculator", self.reject)
        self.checkout = _button("Checkout", self._checkout, "cta")
        actions.addWidget(self.back)
        actions.addStretch()
        actions.addWidget(self.checkout)
        layout.addLayout(actions)
        self._refresh()

    def _refresh(self, index=0):
        self.held.clear()
        self.held.addItems(self.cart.held.keys())
        if not self.cart.held:
            self.held.addItem("No held orders")
        self.held.setVisible(bool(self.cart.held))
        self.resume.setVisible(bool(self.cart.held))
        active = self.cart.active
        self.resume.setEnabled(bool(self.cart.held) and not active)
        self.table.setVisible(bool(active))
        self.empty.setVisible(not active)
        for w in (self.hold, self.checkout, self.remove, self.total, self.profit_row.help):
            w.setVisible(bool(active))
        self.print_btn.setVisible(any(line.folder for line in active))
        self.edit.setVisible(any("quantity" in line.item for line in active))
        self.empty.setText(
            "<h2>Choose a held order and click Resume</h2>Or start a new order with a print job or service."
            if self.cart.held else
            "<h2>Your cart is empty</h2>"
            "Choose <b>Add print job</b> to open a file. Calculate the price, then click <b>Add to cart</b>."
            "<br><br>Choose <b>Add service</b> for scanning, binding, lamination or any custom charge."
        )
        notes = []
        if active:
            notes.append("Select a row to manage that item. Checkout creates one receipt for the whole order.")
            if self.settings.get("discounts") and any(line.item.get("discount") for line in active):
                notes.append("Items with their own named discount keep it when you discount the order.")
        else:
            notes.append("For ID photos and posters, use the tools on the Calculate screen.")
        if self.cart.held:
            notes.append("Hold or finish the current order to resume another." if active else
                         "Held orders clear when you exit the app.")
        self.note.setText(" ".join(notes))
        result = self.paid["result"] if self.paid else self._calculate(None)
        self.table.setRowCount(len(active))
        for i, item in enumerate(result["items"]):
            detail = (f"{item['quantity']} × {item['price']:,.2f}" if "quantity" in item else item["detail"])
            for label, value in item["discount_lines"]:
                detail += f" · {label} −{value:,.2f}"
            profit = item["estimated_profit"]
            for col, value in enumerate((item["name"], detail, f"{profit:,.2f}", f"{item['total']:,.2f}")):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if col >= 2:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if col == 2 and profit < 0:
                    cell.setForeground(QColor(NEGATIVE))
                self.table.setItem(i, col, cell)
        if active:
            self.table.setCurrentCell(min(index, len(active) - 1), 0)
        self.total.setText(f"{'Paid' if self.paid else 'Total'}   {result['total']:,.2f}")
        show_profit(self.profit, result)
        self.profit.setVisible(bool(active))
        if self.paid:
            for button in (self.add, self.browse, self.hold, self.held, self.resume, self.edit, self.remove):
                button.hide()
            self.checkout.setText("View receipt")
            self.back.setText("Done")
            self.note.setText("Sale saved. Print any remaining jobs before closing this order."
                              if any(line.folder for line in active) else "Sale saved. Reopen this receipt anytime in Sales.")
        self._selection()

    def _selection(self, *_):
        row = self.table.currentRow()
        line = self.cart.active[row] if 0 <= row < len(self.cart.active) else None
        self.edit.setEnabled(bool(line and "quantity" in line.item))
        self.remove.setEnabled(line is not None)
        self.print_btn.setEnabled(bool(line and line.folder))

    def _browse(self):
        self.browse_requested = True
        self.accept()

    def _service(self, row=None):
        active = self.cart.active
        dialog = ServiceDialog(self, self.settings, active[row].item if row is not None else None)
        if dialog.exec():
            if row is None:
                active.append(CartLine(dialog.item))
                row = len(active) - 1
            else:
                active[row].item = dialog.item
            self._refresh(row)
        dialog.deleteLater()

    def _print(self):
        try:
            self.cart.active[self.table.currentRow()].print_job(self)
        except Exception as error:
            QMessageBox.warning(self, "Couldn't print item", str(error))

    def _remove(self):
        row = self.table.currentRow()
        self.cart.active.pop(row).release()
        self._refresh(row)

    def _hold(self):
        name, ok = QInputDialog.getText(self, "Hold order",
                                        "Give the order a name so you can resume it before you exit the app.")
        if not ok:
            return
        name = name.strip()
        if not name or name in self.cart.held:
            QMessageBox.warning(self, "Hold order", "Choose a unique order name.")
            return
        self.cart.held[name] = self.cart.active
        self.cart.active = []
        self._refresh()

    def _resume(self):
        self.cart.active = self.cart.held.pop(self.held.currentText())
        self._refresh()

    def _calculate(self, discount):
        return orders.order_total([line.item for line in self.cart.active], discount)

    def _checkout(self):
        if not self.paid:
            data = dict(shop=self.settings.get("shop_name") or "Print Cost Calculator",
                        tin=self.settings.get("tin") if self.settings.get("has_permit") else None,
                        files=[line.item["name"] for line in self.cart.active])
            self.paid = take_payment(self, data, self._calculate, self.settings.get("discounts", []))
            if not self.paid:
                return
            for line, item in zip(self.cart.active, self.paid["result"]["items"]):
                line.item = item
                line.paid = self.paid
            self._refresh()
        receipt = ReceiptDialog(self.paid, self)
        receipt.exec()
        receipt.deleteLater()

    def done(self, code):
        if self.paid:
            for line in self.cart.active:
                line.release()
            self.cart.active.clear()
        super().done(code)

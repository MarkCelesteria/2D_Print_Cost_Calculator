from datetime import date, datetime

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton, QComboBox, QButtonGroup,
    QScrollArea, QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox,
    QDialog, QDialogButtonBox, QFormLayout, QDoubleSpinBox, QLineEdit,
)

from printcost.core import saleslog
from printcost.ui.charts import Donut, HBars, Sparkline, StackedBars
from printcost.ui.receipt import ReceiptDialog, receipt_number
from printcost.ui.style import BORDER, MUTED, PRIMARY, TEXT, YELLOW

MONTHS_SHOWN = 36
PERIODS = ["This month", "Last month", "Last 12 months", "All time"]
POSITIVE = "#15803d"
NEGATIVE = "#b91c1c"
BALANCE = "#0891b2"
SPENT = "#cbd5e1"
SERIES = {
    "paper": ("Paper", "#00aeef"),
    "ink": ("Ink", "#ec008c"),
    "markup": ("Expenses & profit", YELLOW),
    "services": ("Service costs", "#8559bc"),
    "fee": ("Flat fees", "#0e7490"),
    "other": ("Other", "#94a3b8"),
}
SEG_QSS = (
    f"QFrame#seg {{ background: white; border: 1px solid {BORDER}; border-radius: 10px; }}"
    f"QPushButton#segBtn {{ background: transparent; border: none; border-radius: 8px; padding: 6px 14px;"
    f" color: {MUTED}; font-weight: 600; }}"
    f"QPushButton#segBtn:hover {{ background: #f1f5f9; color: {TEXT}; }}"
    f"QPushButton#segBtn:checked {{ background: {PRIMARY}; color: white; }}"
)


def _shift(y, m, n):
    t = y * 12 + (m - 1) + n
    return t // 12, t % 12 + 1


def _key(y, m):
    return f"{y:04d}-{m:02d}"


def _card():
    frame = QFrame()
    frame.setObjectName("card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(8)
    return frame, lay


def _heading(title, sub=""):
    box = QVBoxLayout()
    box.setSpacing(1)
    t = QLabel(title)
    t.setObjectName("cardHeader")
    box.addWidget(t)
    if sub:
        s = QLabel(sub)
        s.setObjectName("muted")
        s.setWordWrap(True)
        box.addWidget(s)
    return box


def _clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().setParent(None)
        elif item.layout():
            _clear(item.layout())


def _table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return t


def _fit_height(t, max_rows):
    rows = max(1, min(t.rowCount(), max_rows))
    t.setFixedHeight(t.horizontalHeader().sizeHint().height()
                     + rows * t.verticalHeader().defaultSectionSize() + 2 * t.frameWidth() + 2)


def _cell(text, color=None, bold=False):
    item = QTableWidgetItem(text)
    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    if color:
        item.setForeground(QColor(color))
    if bold:
        f = item.font()
        f.setBold(True)
        item.setFont(f)
    return item


def _sum(rows):
    t = {"total": 0.0, "jobs": 0, "pages": 0, "ink": 0.0, "paper": 0.0, "fee": 0.0, "discount": 0.0, "cats": {}}
    t.update(services=0.0, tracked=0, profit=0.0)
    for v in rows:
        for k in ("total", "jobs", "pages", *saleslog.AMOUNTS):
            t[k] += v.get(k, 0)
        for c, a in (v.get("cats") or {}).items():
            t["cats"][c] = t["cats"].get(c, 0.0) + a
    return t


def _parts(t):
    parts = {k: t[k] for k in ("paper", "ink", "services", "fee")}
    parts["markup"] = max(0.0, sum(t["cats"].values()))
    # This chart shows only covered revenue. Full expense amounts stay in the banks.
    amount = sum(parts.values())
    if amount > t["total"] and amount:
        parts = {k: v * t["total"] / amount for k, v in parts.items()}
    parts["other"] = max(0, t["total"] - amount)
    return parts


def _delta(cur, prev, label, note=True):
    if prev is None:
        return "", MUTED
    if prev <= 0:
        return (f"No sales {label}" if cur > 0 and note else ""), MUTED
    pct = (cur - prev) / prev * 100
    if pct >= 0.5:
        return f"\u25b2 {pct:.0f}% vs {label}", POSITIVE
    if pct <= -0.5:
        return f"\u25bc {abs(pct):.0f}% vs {label}", NEGATIVE
    return f"No change vs {label}", MUTED


class KpiCard(QFrame):
    def __init__(self, title, color, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(4)
        self.title = QLabel(title)
        self.title.setObjectName("muted")
        self.value = QLabel("0")
        self.value.setStyleSheet(f"font-size: 26px; font-weight: 800; color: {TEXT};")
        self.delta = QLabel(" ")
        self.spark = Sparkline(color)
        mid = QHBoxLayout()
        mid.addWidget(self.value)
        mid.addStretch()
        mid.addWidget(self.spark, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addWidget(self.title)
        lay.addLayout(mid)
        lay.addWidget(self.delta)

    def set(self, value, delta, color, series):
        self.value.setText(value)
        self.delta.setText(delta or " ")
        self.delta.setStyleSheet(f"color: {color}; font-weight: 600; font-size: 12px;")
        self.spark.set_values(series)


class SpendDialog(QDialog):
    def __init__(self, banks, current_key, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Spend from bank")
        self.setMinimumWidth(380)
        form = QFormLayout(self)
        self.bank = QComboBox()
        for key, label, _earned, _spent, balance in banks:
            self.bank.addItem(f"{label}  (bank {balance:,.2f})", key)
        idx = self.bank.findData(current_key)
        if idx >= 0:
            self.bank.setCurrentIndex(idx)
        self.amount = QDoubleSpinBox()
        self.amount.setRange(0.0, 10_000_000)
        self.amount.setDecimals(2)
        self.note = QLineEdit()
        self.note.setPlaceholderText("e.g. A4 ream, 500 sheets")
        form.addRow("Bank", self.bank)
        form.addRow("Amount spent", self.amount)
        form.addRow("Note", self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _ok(self):
        if self.amount.value() > 0:
            self.accept()

    def values(self):
        return self.bank.currentData(), self.amount.value(), self.note.text().strip()


class SalesTab(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._recent = []
        self._spends = []
        self._banks = []
        self._months = {}
        self._period_index = 0
        self._bank_key = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(20, 18, 20, 20)
        root.setSpacing(14)

        root.addLayout(self._build_header())

        kpis = QHBoxLayout()
        kpis.setSpacing(12)
        self.kpi_revenue = KpiCard("Revenue", "#0891b2")
        self.kpi_jobs = KpiCard("Orders", "#ec008c")
        self.kpi_avg = KpiCard("Average per order", "#d4a300")
        self.kpi_discount = KpiCard("Discounts given", "#64748b")
        for card in (self.kpi_revenue, self.kpi_jobs, self.kpi_avg, self.kpi_discount):
            kpis.addWidget(card, 1)
        root.addLayout(kpis)
        self.profit = QLabel()
        self.profit.setWordWrap(True)
        root.addWidget(self.profit)

        chart_card, cl = _card()
        cl.addLayout(_heading("Revenue by month", "Last 12 months, by where the money comes from"))
        self.bars = StackedBars()
        cl.addWidget(self.bars)
        root.addWidget(chart_card)

        split = QHBoxLayout()
        split.setSpacing(12)
        mix_card, ml = _card()
        ml.addLayout(_heading("Where the money comes from", "Share of revenue in the selected period"))
        mix_row = QHBoxLayout()
        mix_row.setSpacing(14)
        self.donut = Donut()
        mix_row.addWidget(self.donut)
        self.legend = QVBoxLayout()
        self.legend.setSpacing(8)
        mix_row.addLayout(self.legend, 1)
        ml.addLayout(mix_row)
        ml.addStretch()
        split.addWidget(mix_card, 1)

        pct_card, pl = _card()
        head = QHBoxLayout()
        head.addLayout(_heading("Expenses & profit", "Operating costs and remaining profit"))
        head.addStretch()
        self.pct_total = QLabel("0.00")
        self.pct_total.setStyleSheet(f"font-size: 20px; font-weight: 800; color: {TEXT};")
        head.addWidget(self.pct_total, 0, Qt.AlignmentFlag.AlignTop)
        pl.addLayout(head)
        self.pct_bars = HBars(label_width=104, row_height=34)
        pl.addWidget(self.pct_bars)
        pl.addStretch()
        split.addWidget(pct_card, 1)
        root.addLayout(split)

        bank_card, bk = _card()
        bank_head = QHBoxLayout()
        self.bank_heading = _heading("Banks", "")
        bank_head.addLayout(self.bank_heading)
        bank_head.addStretch()
        spend_btn = QPushButton("Spend from bank")
        spend_btn.setObjectName("cta")
        spend_btn.clicked.connect(self._spend)
        bank_head.addWidget(spend_btn, 0, Qt.AlignmentFlag.AlignTop)
        bk.addLayout(bank_head)
        self.bank_sub = QLabel()
        self.bank_sub.setObjectName("muted")
        self.bank_sub.setWordWrap(True)
        bk.addWidget(self.bank_sub)
        self.bank_bars = HBars(label_width=210, row_height=46, selectable=True)
        self.bank_bars.clicked.connect(self._on_bank_clicked)
        bk.addWidget(self.bank_bars)
        root.addWidget(bank_card)

        spend_card, sk = _card()
        spend_head = QHBoxLayout()
        spend_head.addLayout(_heading("Spending history", "Remove one to put the money back"))
        spend_head.addStretch()
        self.remove_spend_btn = QPushButton("Remove selected")
        self.remove_spend_btn.setObjectName("cta")
        self.remove_spend_btn.setVisible(False)
        self.remove_spend_btn.clicked.connect(self._remove_spends)
        spend_head.addWidget(self.remove_spend_btn, 0, Qt.AlignmentFlag.AlignTop)
        edit_spend_btn = QPushButton("Edit")
        edit_spend_btn.setObjectName("secondary")
        edit_spend_btn.setCheckable(True)
        spend_head.addWidget(edit_spend_btn, 0, Qt.AlignmentFlag.AlignTop)
        sk.addLayout(spend_head)
        self.spend_table = _table(["Date", "Bank", "Note", "Amount"])
        sk.addWidget(self.spend_table)
        edit_spend_btn.toggled.connect(lambda on: self._set_edit(self.spend_table, self.remove_spend_btn, on))
        root.addWidget(spend_card)

        month_card, mc = _card()
        mc.addLayout(_heading("Monthly sales", "Kept for as long as you like"))
        self.month_table = _table(["Month", "Orders", "Pages", "Revenue", "Paper", "Ink", "Est. profit"])
        mc.addWidget(self.month_table)
        root.addWidget(month_card)

        recent_card, rl = _card()
        rl.addLayout(_heading("Recent receipts", f"The last {saleslog.MAX_RECENT} orders. "
                              "Double-click one to open its receipt, or press Edit to remove some."))
        self.recent_table = _table(["When", "Receipt no.", "Order", "Total", "Est. profit"])
        self.recent_table.cellDoubleClicked.connect(lambda row, _c: self._open(row))
        rl.addWidget(self.recent_table)
        row = QHBoxLayout()
        row.addStretch()
        self.remove_sale_btn = QPushButton("Remove selected")
        self.remove_sale_btn.setObjectName("cta")
        self.remove_sale_btn.setVisible(False)
        self.remove_sale_btn.clicked.connect(self._remove_sales)
        row.addWidget(self.remove_sale_btn)
        edit_sale_btn = QPushButton("Edit")
        edit_sale_btn.setObjectName("secondary")
        edit_sale_btn.setCheckable(True)
        edit_sale_btn.toggled.connect(lambda on: self._set_edit(self.recent_table, self.remove_sale_btn, on))
        row.addWidget(edit_sale_btn)
        open_btn = QPushButton("View Receipt")
        open_btn.setObjectName("secondary")
        open_btn.clicked.connect(lambda: self._open(self.recent_table.currentRow()))
        row.addWidget(open_btn)
        rl.addLayout(row)
        root.addWidget(recent_card)

        self.refresh()

    def _build_header(self):
        row = QHBoxLayout()
        left = QVBoxLayout()
        left.setSpacing(2)
        title = QLabel("Sales overview")
        title.setStyleSheet(f"font-size: 22px; font-weight: 800; color: {TEXT};")
        self.period_text = QLabel()
        self.period_text.setObjectName("muted")
        left.addWidget(title)
        left.addWidget(self.period_text)
        row.addLayout(left)
        row.addStretch()
        seg = QFrame()
        seg.setObjectName("seg")
        seg.setStyleSheet(SEG_QSS)
        sl = QHBoxLayout(seg)
        sl.setContentsMargins(3, 3, 3, 3)
        sl.setSpacing(2)
        self.seg_group = QButtonGroup(self)
        self.seg_group.setExclusive(True)
        for i, name in enumerate(PERIODS):
            b = QPushButton(name)
            b.setObjectName("segBtn")
            b.setCheckable(True)
            b.setChecked(i == 0)
            self.seg_group.addButton(b, i)
            sl.addWidget(b)
        self.seg_group.idClicked.connect(self._set_period)
        row.addWidget(seg, 0, Qt.AlignmentFlag.AlignTop)
        return row

    def _set_period(self, index):
        self._period_index = index
        self._fill_dashboard()

    def refresh(self):
        months = saleslog.months()
        self._months = dict(months)
        self._fill_dashboard()
        self._fill_banks()
        self._fill_spends()
        self._fill_tables(months)

    def _period(self):
        today = date.today()
        y, m = today.year, today.month
        i = self._period_index
        if i == 0:
            return [_key(y, m)], [_key(*_shift(y, m, -1))], today.strftime("%B %Y"), "last month"
        if i == 1:
            ly, lm = _shift(y, m, -1)
            return ([_key(ly, lm)], [_key(*_shift(ly, lm, -1))], date(ly, lm, 1).strftime("%B %Y"),
                    "the month before")
        if i == 2:
            return ([_key(*_shift(y, m, -n)) for n in range(12)],
                    [_key(*_shift(y, m, -n)) for n in range(12, 24)], "The last 12 months", "the 12 months before")
        return list(self._months), None, "Everything so far", ""

    def _series12(self):
        today = date.today()
        out = []
        for n in range(11, -1, -1):
            y, m = _shift(today.year, today.month, -n)
            out.append(((y, m), _sum([self._months[_key(y, m)]] if _key(y, m) in self._months else [])))
        return out

    def _fill_dashboard(self):
        keys, prev_keys, label, prev_label = self._period()
        cur = _sum(self._months[k] for k in keys if k in self._months)
        prev = _sum(self._months[k] for k in prev_keys if k in self._months) if prev_keys is not None else None
        self.period_text.setText(label + (f"  \u00b7  compared with {prev_label}" if prev_label else ""))
        series = self._series12()

        def avg(t):
            return t["total"] / t["jobs"] if t["jobs"] else 0.0

        cur_avg, prev_avg = avg(cur), (avg(prev) if prev else None)
        for card, value, note, cur_v, prev_v, values in (
            (self.kpi_revenue, f"{cur['total']:,.2f}", True, cur["total"], prev["total"] if prev else None,
             [t["total"] for _, t in series]),
            (self.kpi_jobs, f"{cur['jobs']:,}", False, cur["jobs"], prev["jobs"] if prev else None,
             [t["jobs"] for _, t in series]),
            (self.kpi_avg, f"{cur_avg:,.2f}", False, cur_avg, prev_avg, [avg(t) for _, t in series]),
        ):
            delta, color = _delta(cur_v, prev_v, prev_label, note)
            card.set(value, delta, color, values)
        self.kpi_discount.set(f"{cur['discount']:,.2f}", "Already taken off revenue", MUTED,
                              [t["discount"] for _, t in series])
        self.profit.setStyleSheet(f"font-weight: 700; color: {NEGATIVE if cur['profit'] < 0 else POSITIVE};")
        self.profit.setText(f"Estimated net profit   {cur['profit']:,.2f}   ·   "
                            f"{cur['tracked']} of {cur['jobs']} orders with recorded costs. "
                            "Earlier sales keep their original allocations.")

        bars = []
        used = set()
        for (y, m), t in series:
            parts = _parts(t)
            used |= {k for k, v in parts.items() if v > 0.004}
            bars.append({
                "label": date(y, m, 1).strftime("%b"),
                "sub": str(y) if m == 1 or (y, m) == series[0][0] else "",
                "title": date(y, m, 1).strftime("%B %Y"),
                "total": max(0.0, t["total"]),
                "parts": [(SERIES[k][0], SERIES[k][1], max(0.0, parts[k])) for k in SERIES],
            })
        self.bars.set_data(bars, [(SERIES[k][0], SERIES[k][1]) for k in SERIES if k in used])

        parts = _parts(cur)
        rev = cur["total"]
        slices = sorted(((SERIES[k][0], SERIES[k][1], v) for k, v in parts.items() if v > 0.004),
                        key=lambda s: -s[2])
        self.donut.set_data(slices, "Revenue", f"{rev:,.0f}" if rev >= 100000 else f"{rev:,.2f}")
        _clear(self.legend)
        for name, color, value in slices:
            row = QHBoxLayout()
            row.setSpacing(8)
            dot = QLabel()
            dot.setFixedSize(10, 10)
            dot.setStyleSheet(f"background: {color}; border-radius: 5px;")
            row.addWidget(dot)
            row.addWidget(QLabel(name), 1)
            amount = QLabel(f"{value:,.2f}")
            amount.setStyleSheet("font-weight: 700;")
            row.addWidget(amount)
            share = QLabel(f"{value / rev * 100:.0f}%" if rev > 0 else "")
            share.setObjectName("muted")
            share.setMinimumWidth(34)
            share.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(share)
            self.legend.addLayout(row)
        if not slices:
            empty = QLabel("No sales in this period")
            empty.setObjectName("muted")
            self.legend.addWidget(empty)
        self.legend.addStretch()

        cats = sorted(((label, cur["cats"].get(key, 0.0)) for key, label in saleslog.CATEGORIES
                       if abs(cur["cats"].get(key, 0.0)) >= 0.005), key=lambda c: -c[1])
        biggest = max((v for _, v in cats), default=0.0)
        self.pct_total.setText(f"{sum(cur['cats'].values()):,.2f}")
        self.pct_bars.set_rows([
            {"label": name, "segments": [(max(0, v) / biggest if biggest > 0 else 0, SERIES["markup"][1])],
             "value_color": NEGATIVE if v < 0 else None,
             "value": f"{v:,.2f}", "note": f"{v / rev * 100:.0f}%" if rev > 0 else ""}
            for name, v in cats
        ])

    def _fill_banks(self):
        self._banks = saleslog.banks()
        balance = sum(b[4] for b in self._banks)
        self.bank_sub.setText("All time. Each sale funds estimated costs, with the remainder added to profit, "
                              f"and buying supplies takes money out.  Total in banks: {balance:,.2f}.  "
                              "Click a bank, then Spend from bank.")
        rows = []
        for key, name, earned, spent, bal in self._banks:
            if bal < -0.004:
                segments, color = [(1.0, NEGATIVE)], NEGATIVE
            elif earned > 0:
                segments, color = [(bal / earned, BALANCE), (spent / earned, SPENT)], None
            else:
                segments, color = [], None
            rows.append({"label": name, "sub": f"Earned {earned:,.2f}  \u00b7  Spent {spent:,.2f}",
                         "segments": segments, "value": f"{bal:,.2f}", "value_color": color})
        selected = next((i for i, b in enumerate(self._banks) if b[0] == self._bank_key), -1)
        self.bank_bars.set_rows(rows, selected)

    def _on_bank_clicked(self, index):
        if 0 <= index < len(self._banks):
            self._bank_key = self._banks[index][0]

    def _fill_spends(self):
        self._spends = saleslog.spends()
        names = dict(saleslog.BANKS)
        self.spend_table.setRowCount(len(self._spends))
        for i, sp in enumerate(self._spends):
            try:
                when = datetime.fromisoformat(sp["ts"]).strftime("%b %d, %I:%M %p")
            except (KeyError, ValueError):
                when = sp.get("ts", "")
            note = sp.get("note", "")
            for col, text in enumerate((when, names.get(sp.get("bank"), sp.get("bank", "")), note,
                                        f"{sp.get('amount', 0):,.2f}")):
                item = _cell(text)
                if col == 2:
                    item.setToolTip(note)
                self.spend_table.setItem(i, col, item)
        _fit_height(self.spend_table, 8)

    def _fill_tables(self, months):
        shown = months[:MONTHS_SHOWN]
        self.month_table.setRowCount(len(shown))
        for i, (key, v) in enumerate(shown):
            label = datetime.strptime(key, "%Y-%m").strftime("%B %Y")
            values = (label, str(v["jobs"]), str(v["pages"]), f"{v['total']:,.2f}",
                      f"{v.get('paper', 0):,.2f}", f"{v.get('ink', 0):,.2f}",
                      f"{v['profit']:,.2f}" if v.get("tracked") else "—")
            for col, text in enumerate(values):
                self.month_table.setItem(i, col, _cell(text))
        _fit_height(self.month_table, 12)

        self._recent = saleslog.recent()
        self.recent_table.setRowCount(len(self._recent))
        for i, e in enumerate(self._recent):
            try:
                dt = datetime.fromisoformat(e["ts"])
                when, number = dt.strftime("%b %d, %I:%M %p"), receipt_number(dt)
            except (KeyError, ValueError):
                when, number = e.get("ts", ""), ""
            job = e.get("files") or e.get("kind", "")
            if e.get("kind") and e["kind"] != "Print":
                job = f"{e['kind']}: {job}" if e.get("files") else e["kind"]
            profit = (e.get("added") or {}).get("profit")
            for col, text in enumerate((when, number, job, f"{e.get('total', 0):,.2f}",
                                        f"{profit:,.2f}" if profit is not None else "—")):
                item = _cell(text)
                if col == 2:
                    item.setToolTip(job)
                self.recent_table.setItem(i, col, item)
        _fit_height(self.recent_table, 10)

    def _spend(self):
        dlg = SpendDialog(self._banks, self._bank_key, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        key, amount, note = dlg.values()
        label, balance = next((b[1], b[4]) for b in self._banks if b[0] == key)
        if amount > balance + 0.004:
            ask = QMessageBox.question(
                self, "Not enough in the bank",
                f"The {label} bank only has {balance:,.2f}. Spend {amount:,.2f} anyway?\n"
                "The bank will go below zero.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ask != QMessageBox.StandardButton.Yes:
                return
        saleslog.add_spend(key, amount, note)
        self.refresh()

    def _set_edit(self, table, remove_btn, on):
        table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection if on
                               else QTableWidget.SelectionMode.SingleSelection)
        remove_btn.setVisible(on)
        if not on:
            table.clearSelection()

    @staticmethod
    def _selected_rows(table):
        return sorted({i.row() for i in table.selectedIndexes()})

    def _remove_sales(self):
        ids = [self._recent[r]["id"] for r in self._selected_rows(self.recent_table) if 0 <= r < len(self._recent)]
        if not ids:
            return
        ask = QMessageBox.question(
            self, "Remove receipts",
            f"Remove {len(ids)} receipt(s) from the sales log?\n\n"
            "Monthly sales, revenue and the banks go down by their amounts. "
            "This doesn't cancel the receipt the customer already has.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ask == QMessageBox.StandardButton.Yes:
            saleslog.delete_sales(ids)
            self.refresh()

    def _remove_spends(self):
        ids = [self._spends[r]["id"] for r in self._selected_rows(self.spend_table) if 0 <= r < len(self._spends)]
        if not ids:
            return
        ask = QMessageBox.question(
            self, "Remove spending",
            f"Remove {len(ids)} spending record(s)? The money goes back into its bank.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ask == QMessageBox.StandardButton.Yes:
            saleslog.delete_spends(ids)
            self.refresh()

    def _open(self, row):
        if not 0 <= row < len(self._recent):
            return
        entry = self._recent[row]
        data = dict(entry["receipt"])
        try:
            data["when"] = datetime.fromisoformat(data.get("when") or entry["ts"])
            ReceiptDialog(data, self).exec()
        except Exception:
            QMessageBox.warning(self, "Receipt", "This receipt couldn't be opened.")

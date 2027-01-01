import os
import time

from PyQt6.QtWidgets import (
    QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout, QGridLayout,
    QFrame, QComboBox, QLineEdit, QFileDialog, QMessageBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QScrollArea, QInputDialog, QDoubleSpinBox, QApplication, QCheckBox
)
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QColor
from PyQt6.QtPrintSupport import QPrinterInfo

from printcost.core import pricing
from printcost.ui.icons import make_icon
from printcost.ui.preview_widget import PreviewWidget
from printcost.core.worker import AnalyzeWorker, LoadDocumentWorker, LayoutWorker
from printcost.core.analyzer import (render_pdf_page, apply_preview_mode, compute_cost, cleanup_temp_dirs,
                      parse_page_ranges, parse_page_plan, format_page_ranges, format_page_plan, group_copies, has_copies,
                      get_document_page_size, closest_paper,
                      get_pdf_page_inches, fit_page_to_paper, SUPPORTED_EXTS, IMAGE_EXTS, is_image,
                      get_pdf_page_count, inspect_pdf)
from printcost.ui.full_preview_dialog import FullPreviewDialog
from printcost.ui.print_helper import print_pdf, print_duplex
from printcost.ui.receipt import ReceiptDialog
from printcost.ui.payment_dialog import profit_row, take_payment, show_profit
from printcost.ui.cart_dialog import Cart, CartDialog, CartLine
from printcost.core import orders
from printcost.core import poster
from printcost.core import idphoto
from printcost.core import layout as page_layout
from printcost.ui.poster_dialog import PosterDialog
from printcost.ui.idphoto_dialog import IdPhotoDialog
from printcost.ui.docscan_dialog import DocScanDialog
from printcost.ui.layout_preview_dialog import SheetsPreviewDialog, BookPreviewDialog
from printcost.ui.help import HelpButton, with_help
from printcost.ui.notes import label_style, notice
from printcost.ui.style import MAGENTA_DARK, PRIMARY_DARK, ElidedLabel
from printcost.ui.drop_overlay import DropOverlay
from printcost.core import history
from printcost.ui.history_dialog import HistoryDialog

SEE_MORE = "See more sizes…"
RECENT_SECONDS = 3 * 24 * 60 * 60
PAGES_HELP = (
    "Choose which pages to print and how many copies of each. Leave it empty to print every page once.\n\n"
    "Pages: 1-3, 5 (pages 1 to 3 and page 5).\n"
    "Copies: type the number after the pages, inside (), [] or {}.\n\n"
    "1-2 [2], 3 (4), 4\n"
    "= pages 1-2 twice, page 3 four times, page 4 once.\n\n"
    "all (2), 3 (1)\n"
    "= every page twice, but page 3 only once. \"all\" has the lowest priority, so the pages you list win.\n\n"
    "Just (2) on its own is the same as all (2).\n\n"
    "Every copy is counted in the price. Keep the printer's own Copies at 1."
)

INK_TINTS = ["#e0f4fb", "#fde4f2", "#fff7c9", "#e9edf2"]

PCT_LABELS = [
    ("labor", "Labor %"),
    ("maintenance", "Maintenance %"),
    ("electricity", "Electricity %"),
    ("spoilage", "Spoilage %"),
    ("printer", "Printer %"),
    ("profit", "Profit %"),
]


QUALITY_LABELS = [("draft", "Draft"), ("standard", "Standard"), ("high", "High")]


def card(layout_cls=QVBoxLayout):
    frame = QFrame()
    frame.setObjectName("card")
    layout = layout_cls(frame)
    layout.setContentsMargins(14, 14, 14, 14)
    layout.setSpacing(6)
    return frame, layout


class CalculateTab(QWidget):
    _layout_token = 0
    _layout_busy = False
    _calc_after_layout = False

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.file_path = None
        self.sources = []
        self._load_id = 0
        self._analysis_cache = {}
        self._scan_source = None
        self._thumbnails = {}
        self._calc_load_id = 0
        self._loading = False
        self._workers = []
        self.worker = None
        self.load_worker = None

        self.resolved_pdf_path = None
        self.original_pdf_path = None 
        self.page_count = 1
        self.current_page = 0
        self.is_approx = False

        self.poster_job = None  # set while the loaded document is a tiled poster
        self._scan_session = None
        self.pct_inputs = {}
        self.quality_inputs = {}
        self.manual_discount = None
        self.cart = Cart()
        self._add_btn = None
        self._cart_line = self._paid_receipt = None
        QApplication.instance().aboutToQuit.connect(self.cart.clear)
        self._pending_options = None
        self._doc_edited = False
        self.setAcceptDrops(True)
        self._build()
        self.drop_overlay = DropOverlay(self)

    def _build(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(14)

        left_card, left_layout = card()
        root.addWidget(left_card, 0)

        self.preview = PreviewWidget()
        left_layout.addWidget(self.preview)

        nav_row = QHBoxLayout()
        self.prev_btn = QPushButton("< Prev")
        self.prev_btn.setObjectName("secondary")
        self.prev_btn.clicked.connect(self._go_prev)
        self.prev_btn.setEnabled(False)

        self.page_label = QLabel("No file selected")
        self.page_label.setObjectName("muted")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.next_btn = QPushButton("Next >")
        self.next_btn.setObjectName("secondary")
        self.next_btn.clicked.connect(self._go_next)
        self.next_btn.setEnabled(False)

        nav_row.addWidget(self.prev_btn)
        nav_row.addWidget(self.page_label, 1)
        nav_row.addWidget(self.next_btn)
        left_layout.addLayout(nav_row)

        self.pages_caption = QLabel("")
        self.pages_caption.setObjectName("muted")
        self.pages_caption.setWordWrap(True)
        self.pages_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_layout.addWidget(self.pages_caption)

        self.calc_btn = QPushButton("Calculate Cost")
        self.calc_btn.setObjectName("primary")
        self.calc_btn.clicked.connect(self._calculate)
        left_layout.addWidget(self.calc_btn)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("secondary")
        self.cancel_btn.clicked.connect(self._cancel_calculation)
        self.cancel_btn.setVisible(False)
        left_layout.addWidget(self.cancel_btn)

        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_layout.addWidget(self.status_label)

        self.full_preview_btn = QPushButton("⛶ Full Preview")
        self.full_preview_btn.setObjectName("secondary")
        self.full_preview_btn.clicked.connect(self._open_full_preview)
        self.full_preview_btn.setEnabled(False)
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.setObjectName("secondary")
        self.scan_btn.setIcon(make_icon("scan"))
        self.scan_btn.setIconSize(QSize(18, 18))
        self.scan_btn.setToolTip("Straighten, crop and clean up the pages of this document.")
        self.scan_btn.clicked.connect(self._open_scan)
        self.scan_btn.setEnabled(False)
        preview_row = QHBoxLayout()
        preview_row.addWidget(self.full_preview_btn, 1)
        preview_row.addWidget(self.scan_btn, 1)
        left_layout.addLayout(preview_row)

        tools_row = QHBoxLayout()
        self.poster_btn = QPushButton("Poster")
        self.poster_btn.setObjectName("secondary")
        self.poster_btn.setIcon(make_icon("poster"))
        self.poster_btn.setIconSize(QSize(18, 18))
        self.poster_btn.setToolTip("Slice one picture or PDF page into a grid of sheets.\n"
                                   "Uses the file already loaded, or asks you to pick one.")
        self.poster_btn.clicked.connect(self._open_poster)
        tools_row.addWidget(self.poster_btn, 1)
        self.id_btn = QPushButton("ID photos")
        self.id_btn.setObjectName("secondary")
        self.id_btn.setIcon(make_icon("id-photo"))
        self.id_btn.setIconSize(QSize(18, 18))
        self.id_btn.setToolTip("Print 1x1, 2x2, passport size and other ID photos, as many copies as you need.\n"
                               "Uses the picture already loaded, or asks you to pick one.")
        self.id_btn.clicked.connect(self._open_id)
        tools_row.addWidget(self.id_btn, 1)
        left_layout.addLayout(tools_row)

        browse_btn = QPushButton("Browse files")
        browse_btn.setObjectName("secondary")
        browse_btn.setToolTip("PDF, Word or images")
        browse_btn.clicked.connect(self._browse)
        history_btn = QPushButton("History")
        history_btn.setObjectName("secondary")
        history_btn.setToolTip("Reopen one of your last jobs, even if the original file is gone")
        history_btn.clicked.connect(self._open_history)
        browse_row = QHBoxLayout()
        browse_row.addWidget(browse_btn, 1)
        browse_row.addWidget(history_btn, 1)
        left_layout.addLayout(browse_row)

        drop_hint = QLabel("or drag & drop files here")
        drop_hint.setObjectName("muted")
        drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_layout.addWidget(drop_hint)

        self.file_label = ElidedLabel("No file selected")
        self.file_label.setObjectName("muted")
        self.file_label.setWordWrap(True)
        left_layout.addWidget(self.file_label)
        self._badges = []
        self.badge_row = QHBoxLayout()
        self.badge_row.setSpacing(6)
        self.badge_row.addStretch()
        left_layout.addLayout(self.badge_row)

        self.poster_box = QFrame()
        self.poster_box.setObjectName("posterBox")
        self.poster_box.setStyleSheet("QFrame#posterBox { background: transparent; border: none; }")
        pb = QVBoxLayout(self.poster_box)
        pb.setContentsMargins(0, 4, 0, 0)
        pb.setSpacing(6)
        self.poster_label = QLabel("")
        self.poster_label.setWordWrap(True)
        self.poster_label.setStyleSheet(label_style("info"))
        pb.addWidget(self.poster_label)
        tile_row = QHBoxLayout()
        tile_row.addWidget(QLabel("Print"))
        self.tile_combo = QComboBox()
        self.tile_combo.setToolTip("Choose one sheet to reprint a bad one")
        self.tile_combo.currentIndexChanged.connect(self._on_tile_chosen)
        tile_row.addWidget(self.tile_combo, 1)
        pb.addLayout(tile_row)
        poster_btns = QHBoxLayout()
        self.edit_poster_btn = edit_poster = QPushButton("Edit poster")
        edit_poster.setObjectName("secondary")
        edit_poster.clicked.connect(self._edit_job)
        remove_poster = QPushButton("Remove")
        remove_poster.setObjectName("secondary")
        remove_poster.setToolTip("Go back to the normal document")
        remove_poster.clicked.connect(self._remove_poster)
        poster_btns.addWidget(edit_poster, 1)
        poster_btns.addWidget(remove_poster, 1)
        pb.addLayout(poster_btns)
        self.poster_box.hide()
        left_layout.addWidget(self.poster_box)
        left_layout.addStretch()

        right_col = QVBoxLayout()
        root.addLayout(right_col, 1)

        self.refresh_btn = QPushButton("⟳ Refresh")
        self.refresh_btn.setObjectName("secondary")
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        self.cart_btn = QPushButton("Cart && services (0)")
        self.cart_btn.setObjectName("primary")
        self.cart_btn.setStyleSheet("padding: 7px 14px;")
        self.cart_btn.setToolTip("Review print jobs, add services or resume a held order")
        self.cart_btn.clicked.connect(self._open_cart)

        opts_card, opts_layout = card(QGridLayout)
        opts_layout.setHorizontalSpacing(10)
        opts_layout.setVerticalSpacing(8)
        opts_layout.setColumnMinimumWidth(0, 80)
        right_col.addWidget(opts_card)

        # top block: two equal columns (size / type, mode / quality, fit / per page)
        top = QGridLayout()
        top.setHorizontalSpacing(10)
        top.setVerticalSpacing(8)
        top.setColumnMinimumWidth(0, 80)
        top.setColumnStretch(1, 1)
        top.setColumnStretch(3, 1)
        opts_layout.addLayout(top, 0, 0, 4, 6)

        top.addWidget(QLabel("Paper size"), 0, 0)
        self.paper_combo = QComboBox()
        top.addWidget(self.paper_combo, 0, 1)
        top.addWidget(QLabel("Paper type"), 0, 2)
        self.type_combo = QComboBox()
        top.addWidget(self.type_combo, 0, 3)
        self.paper_note = QLabel("")
        self.paper_note.setWordWrap(True)
        self.paper_note.hide()
        top.addWidget(self.paper_note, 1, 0, 1, 4)
        self._refresh_paper_options()
        self._refresh_type_options()

        top.addWidget(QLabel("Print mode"), 2, 0)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Color", "Grayscale", "Black & White"])
        self.mode_combo.setCurrentText("Color")
        self.mode_combo.currentIndexChanged.connect(self._refresh_preview_mode)
        top.addWidget(self.mode_combo, 2, 1)

        top.addWidget(QLabel("Quality"), 2, 2)
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(["Draft", "Standard", "High"])
        self.quality_combo.setCurrentText("Standard")
        top.addWidget(self.quality_combo, 2, 3)

        self.fit_label = QLabel("Image fit")
        top.addWidget(self.fit_label, 3, 0)
        self.fit_combo = QComboBox()
        self.fit_combo.addItems(["Fit (with margins)", "Fill (edge to edge)"])
        top.addWidget(self.fit_combo, 3, 1)
        self.per_page_label = QLabel("Per page")
        top.addWidget(self.per_page_label, 3, 2)
        self.per_page_combo = QComboBox()
        self.per_page_combo.addItems(["1", "2", "4"])
        top.addWidget(self.per_page_combo, 3, 3)

        self.layout_label = QLabel("Print layout")
        top.addLayout(with_help(self.layout_label, "Normal prints every page on its own side. Back-to-back prints on both sides of each sheet. Booklet puts 2 pages on each side so the sheets can be folded and stapled into a small book."), 4, 0)
        self.layout_combo = QComboBox()
        self.layout_combo.addItems([page_layout.MODE_NAMES[m] for m in page_layout.MODES])
        top.addWidget(self.layout_combo, 4, 1)
        self.blank_covers_box = QCheckBox("Blank back on covers")
        self.blank_covers_box.setToolTip("Keeps the back of the first page empty. In a booklet, the inside of the last page too.")
        blank_row = with_help(self.blank_covers_box, "Keeps the back of the first page empty, so the front cover is printed on one side only. In a booklet, the inside of the back cover stays empty too.")
        self.blank_help = blank_row.help
        top.addLayout(blank_row, 4, 2, 1, 2)

        self.duplex_frame = QFrame()
        self.duplex_frame.setObjectName("sub")
        sub = QGridLayout(self.duplex_frame)
        sub.setContentsMargins(12, 10, 12, 10)
        sub.setHorizontalSpacing(12)
        sub.setVerticalSpacing(8)
        self.flip_combo = QComboBox()
        self.flip_combo.addItems(["Long edge", "Short edge"])
        self.flip_combo.setToolTip("How you turn the stack over. Pick the one where the backs come out the right "
                                   "way up. The alignment test finds it for you.")
        self.output_combo = QComboBox()
        self.output_combo.addItems(["Printed side up", "Printed side down"])
        self.output_combo.setToolTip("How your printer drops the sheets. most inkjets printers drop them "
                                     "printed side up. Most laser printers drop them printed side down.")
        self.back_combo = QComboBox()
        self.back_combo.addItems(["Automatic", "Reversed"])
        self.back_combo.setToolTip("Automatic is right when you follow the prompts. Pick Reversed only if the "
                                   "backs land on the wrong sheets.")
        self.test_btn = QPushButton("Alignment test")
        self.test_btn.setObjectName("secondary")
        self.test_btn.clicked.connect(self._print_alignment_test)
        sub.addLayout(with_help(QLabel("Flip stack on"), "How you turn the printed stack over before the backs print. printers with a rear tray use Long edge. If the backs come out upside down, switch it, or run the Alignment test."), 0, 0)
        sub.addWidget(self.flip_combo, 0, 1)
        sub.addLayout(with_help(QLabel("Paper comes out"), "Print one page and look at where it lands. If you can see the print, choose Printed side up (Most inkjets printers). If you see the blank back, choose Printed side down (most laser printers). This decides whether you flip the stack when reloading."), 0, 2)
        sub.addWidget(self.output_combo, 0, 3)
        sub.addLayout(with_help(QLabel("Back order"), "Automatic prints the backs in the right order for your printer. Pick Reversed only if the backs end up on the wrong sheets."), 1, 0)
        sub.addWidget(self.back_combo, 1, 1)
        test_row = with_help(self.test_btn, "Prints 2 test sheets so you can check the backs once. The app then fixes the settings above and remembers them for this printer.")
        sub.addLayout(test_row, 1, 2, 1, 2)
        self.fold_label = QLabel("Middle margin")
        self.fold_input = QDoubleSpinBox()
        self.fold_input.setRange(0.0, 2.0)
        self.fold_input.setDecimals(2)
        self.fold_input.setSingleStep(0.05)
        self.fold_input.setSuffix(" in")
        self.fold_input.setFixedWidth(90)
        self.fold_input.setKeyboardTracking(False)  # rebuild once you press Enter or leave the box
        self.fold_input.setToolTip("Booklet only. 0 = the two pages touch at the fold. Any number sets the space between the fold and each page.")
        self.fold_label.setVisible(False)
        self.fold_input.setVisible(False)
        connect_row = with_help(self.fold_input, "0 makes the two pages touch at the fold, so a picture can run across both. Type a number (in inches) to leave that much space between the fold and each page. Your pages need to be designed to reach the edge.")
        connect_row.insertWidget(0, self.fold_label)
        self.connect_help = connect_row.help
        self.connect_help.setVisible(False)
        sub.addLayout(connect_row, 2, 0, 1, 4)
        sub.setColumnStretch(1, 1)
        sub.setColumnStretch(3, 1)
        top.addWidget(self.duplex_frame, 5, 0, 1, 4)
        self._duplex_widgets = [self.blank_covers_box, self.blank_help, self.duplex_frame]
        for w in self._duplex_widgets:
            w.setVisible(False)
        self._duplex_touched = False
        self._duplex_printer = None
        self.layout_combo.currentIndexChanged.connect(self._on_layout_changed)
        self.blank_covers_box.toggled.connect(self._apply_layout)
        self.fold_input.valueChanged.connect(self._apply_layout)
        for box in (self.flip_combo, self.output_combo, self.back_combo):
            box.currentIndexChanged.connect(self._duplex_edited)

        self.paper_combo.currentIndexChanged.connect(self._on_paper_index_changed)
        self.paper_combo.activated.connect(self._on_paper_activated)
        self.fit_combo.currentIndexChanged.connect(self._reload_layout)
        self.per_page_combo.currentIndexChanged.connect(self._reload_layout)

        self.pages_label = QLabel("Pages (copies)")
        pages_row = QHBoxLayout()
        pages_row.setSpacing(6)
        pages_row.addWidget(self.pages_label)
        pages_row.addWidget(HelpButton(PAGES_HELP))
        opts_layout.addLayout(pages_row, 4, 0, Qt.AlignmentFlag.AlignLeft)
        self.pages_input = QLineEdit()
        self.pages_input.setPlaceholderText("All pages, or e.g. 1-2 (2), 4, 6-8 [3]")
        self.pages_input.textChanged.connect(self._on_pages_changed)
        opts_layout.addWidget(self.pages_input, 4, 1, 1, 5)

        self.pct_combo = QComboBox()
        self.pct_edit = QLineEdit()
        self.pct_edit.setFixedWidth(60)
        for key, label in PCT_LABELS:
            field = QLineEdit(str(self.settings["default_percentages"][key]), self)  # hidden: holds the value
            field.hide()
            self.pct_inputs[key] = field
            self.pct_combo.addItem(label)
        for field in self.pct_inputs.values():
            field.textChanged.connect(self._sync_pct)
        self.pct_combo.currentIndexChanged.connect(self._sync_pct)
        self.pct_edit.textChanged.connect(self._pct_edited)
        self._sync_pct()
        opts_layout.addWidget(QLabel("Percentages"), 5, 0)
        opts_layout.addWidget(self.pct_combo, 5, 1, 1, 3)
        opts_layout.addWidget(self.pct_edit, 5, 4)
        opts_layout.addWidget(QLabel("%"), 5, 5)

        self.results_scroll = QScrollArea()
        self.results_scroll.setWidgetResizable(True)
        self.results_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.results_container = QWidget()
        self.results_layout = QVBoxLayout(self.results_container)
        self.results_layout.setSpacing(10)
        self.results_scroll.setWidget(self.results_container)
        right_col.addWidget(self.results_scroll, 1)
        self._start_hint()
        self._update_input_states()

    def _start_hint(self):
        box, layout = card()
        title = QLabel("Start an order")
        title.setObjectName("cardHeader")
        layout.addWidget(title)
        for text in (
            "<b>Print a file</b> · Browse or drop a file, choose your settings and click <b>Calculate Cost</b>.",
            "<b>Combine jobs</b> · Choose <b>Add to cart</b> after each calculation. Open <b>Cart &amp; services</b> "
            "for one payment and receipt.",
            "<b>Charge for a service</b> · Choose <b>Add service</b> in the cart. You can sell a service on its own.",
        ):
            hint = QLabel(text)
            hint.setWordWrap(True)
            layout.addWidget(hint)
        self.results_layout.addWidget(box)
        self.results_layout.addStretch()

    def _sync_pct(self, *_):
        for i, (key, label) in enumerate(PCT_LABELS):
            self.pct_combo.setItemText(i, f"{label.replace(' %', '')}:  {self.pct_inputs[key].text()}%")
        key = PCT_LABELS[self.pct_combo.currentIndex()][0]
        if self.pct_edit.text() != self.pct_inputs[key].text():
            self.pct_edit.setText(self.pct_inputs[key].text())

    def _pct_edited(self, text):
        self.pct_inputs[PCT_LABELS[self.pct_combo.currentIndex()][0]].setText(text)

    def refresh_settings(self, settings):
        self.settings = settings
        self._refresh_paper_options()
        self._refresh_type_options()
        for key, field in self.pct_inputs.items():
            field.setText(str(self.settings["default_percentages"][key]))

    def _on_refresh_clicked(self):
        for key, field in self.pct_inputs.items():
            field.setText(str(self.settings["default_percentages"][key]))
        self._refresh_paper_options()
        self._refresh_type_options(reset=True)
        for combo, default in ((self.mode_combo, "Color"), (self.quality_combo, "Standard")):
            combo.blockSignals(True)
            combo.setCurrentText(default)
            combo.blockSignals(False)

        self.file_path = None
        self.poster_job = None
        self._update_poster_box()
        self.sources = []
        self.manual_discount = None
        self._reset_document_work()
        self.doc_size = None
        self.paper_note.hide()
        self.pages_input.clear()
        self.doc_size = None
        self.paper_note.hide()
        self._loading = False
        self.resolved_pdf_path = None
        self.original_pdf_path = None
        self._layout_base = None
        self.page_count = 1
        self.current_page = 0
        self.is_approx = False

        self.preview.show_placeholder("No file selected")
        self.file_label.setText("No file selected")
        self._set_badges()
        self.page_label.setText("No file selected")
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        self.full_preview_btn.setEnabled(False)
        self.scan_btn.setEnabled(False)
        self.status_label.setText("")
        self._clear_results()
        self._start_hint()

    def _set_badges(self, *names):
        """Small magenta tags next to the file name: Poster, Edited, Double-sided..."""
        self._badges = list(names)
        while self.badge_row.count():
            w = self.badge_row.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for n in self._badges:
            b = QLabel(n)
            b.setObjectName("badge")
            self.badge_row.addWidget(b)
        self.badge_row.addStretch()

    def _add_badge(self, name):
        if name not in self._badges:
            self._set_badges(*self._badges, name)

    def _refresh_type_options(self, reset=False):
        current = "" if reset else self.type_combo.currentText()
        self.type_combo.clear()
        self.type_combo.addItems([t["name"] for t in self.settings["paper_types"]])
        if current:
            self.type_combo.setCurrentText(current)

    _last_paper = ""
    _session_papers = frozenset()

    def _all_paper_names(self):
        return [p["name"] for p in self.settings["paper_sizes"]]

    def _shown_paper_names(self):
        """Common sizes + sizes picked from "See more" in the last 3 days + the current one, in list order."""
        names = self._all_paper_names()
        now = time.time()
        recent = {n: t for n, t in self.settings.get("recent_papers", {}).items()
                  if n in names and now - t < RECENT_SECONDS}
        self.settings["recent_papers"] = recent
        keep = set(self.settings.get("common_paper_sizes") or []) | set(recent) | set(self._session_papers)
        shown = [n for n in names if n in keep]
        return shown or names

    def _rebuild_paper_combo(self, select):
        """Rebuilds the list without firing signals, then selects `select` if it's there."""
        shown = self._shown_paper_names()
        self.paper_combo.blockSignals(True)
        self.paper_combo.clear()
        self.paper_combo.addItems(shown)
        if len(shown) < len(self._all_paper_names()):
            self.paper_combo.insertSeparator(self.paper_combo.count())
            self.paper_combo.addItem(SEE_MORE)
            more = self.paper_combo.findText(SEE_MORE)
            font = self.paper_combo.font()
            font.setBold(True)
            self.paper_combo.setItemData(more, font, Qt.ItemDataRole.FontRole)
            self.paper_combo.setItemData(more, QColor(PRIMARY_DARK), Qt.ItemDataRole.ForegroundRole)
        if select in shown:
            self.paper_combo.setCurrentText(select)
        self.paper_combo.blockSignals(False)

    def _select_paper(self, name):
        """Selects a size without firing signals, and keeps it visible even if it's an uncommon one."""
        if name not in self._all_paper_names():
            return
        self._session_papers = {name}
        self._rebuild_paper_combo(name)
        self._last_paper = name

    def _remember_paper(self, name):
        if name in (self.settings.get("common_paper_sizes") or []):
            return
        self.settings.setdefault("recent_papers", {})[name] = time.time()
        try:
            disk = pricing.load_settings()
            disk["recent_papers"] = dict(self.settings["recent_papers"])
            pricing.save_settings(disk)
        except Exception:
            pass

    def _on_paper_index_changed(self, _index=None):
        text = self.paper_combo.currentText()
        if text == SEE_MORE:
            return
        self._last_paper = text
        self._reload_layout()
        self._on_paper_changed()

    def _on_paper_activated(self, index):
        text = self.paper_combo.itemText(index)
        if text != SEE_MORE:
            self._remember_paper(text)
            return
        hidden = [n for n in self._all_paper_names() if self.paper_combo.findText(n) < 0]
        name, ok = QInputDialog.getItem(self, "More paper sizes",
                                        "Pick a size. It stays in the list for 3 days.", hidden, 0, False)
        if ok and name:
            self._remember_paper(name)
            self._session_papers = set()
            self._rebuild_paper_combo(self._last_paper)
            self.paper_combo.setCurrentText(name)
        else:
            self._rebuild_paper_combo(self._last_paper)

    def _refresh_paper_options(self):
        names = self._all_paper_names()
        default = next((n for n in names if n.startswith("Short")), None)
        current = self._last_paper if self._last_paper in names else default
        self._session_papers = {current} if current else set()
        self._rebuild_paper_combo(current)
        self._last_paper = self.paper_combo.currentText()
        self._update_paper_note()

    def load_file(self, path, auto_calculate=False):
        self.load_files([path], auto_calculate)

    def load_files(self, paths, auto_calculate=False):
        paths = [p for p in paths if p.lower().endswith(SUPPORTED_EXTS)]
        if not paths:
            return
        self._pending_options = None
        self._doc_edited = False
        self.poster_job = None
        self._update_poster_box()
        self.sources = paths
        self.file_path = paths[0]
        self._new_document = True
        if len(paths) == 1:
            self.file_label.setText(os.path.basename(paths[0]))
        else:
            self.file_label.setText(f"{len(paths)} files selected")
        self._start_load(auto_calculate)

    def _reload_layout(self):
        if self.poster_job:
            return
        if len(self.sources) > 1 or any(is_image(p) for p in self.sources):
            self._clear_results()
            self._start_load()

    def _detect_paper(self, sizes=None):
        """Read the document's page size, pre-select the closest paper and flag a mismatch."""
        is_new = getattr(self, "_new_document", False)
        self._new_document = False
        self.doc_size = None
        self._paper_auto_note = ""
        if sizes is not None:
            self.doc_size = sizes[0]
        elif self.resolved_pdf_path and (self.poster_job or not any(is_image(p) for p in self.sources)):
            try:
                self.doc_size = get_document_page_size(self.resolved_pdf_path)
            except Exception:
                self.doc_size = None
        if self.doc_size and is_new and not (self._pending_options or {}).get("paper"):
            idx = closest_paper(self.doc_size, self.settings["paper_sizes"])
            if idx is not None and self.settings["paper_sizes"][idx]["name"] != self.paper_combo.currentText():
                self._select_paper(self.settings["paper_sizes"][idx]["name"])
                self._paper_auto_note = f"Paper set to {self.paper_combo.currentText()} to match the document."
        self._update_paper_note()

    def _on_paper_changed(self):
        if self.poster_job:
            self._rebuild_poster()
        self._paper_auto_note = ""
        self._update_paper_note()
        if self.layout_mode == "booklet":
            self._apply_layout()
        elif self.resolved_pdf_path:
            self._show_current_page()

    def _update_paper_note(self):
        size = getattr(self, "doc_size", None)
        paper = self._current_paper() if self.paper_combo.count() else None
        if not size or paper is None:
            self.paper_note.hide()
            return
        ps = sorted((paper["width_in"], paper["height_in"]))
        label = f"{size[0]:g}×{size[1]:g} in"
        if max(abs(ps[0] - size[0]), abs(ps[1] - size[1])) <= 0.15:
            text, level = getattr(self, "_paper_auto_note", ""), "info"
        else:
            scale = min(ps[0] / size[0], ps[1] / size[1])
            if scale < 0.98:
                text = f"{label} document: shrinks to {scale * 100:.0f}% on this paper."
            elif scale > 1.02:
                text = f"{label} document: enlarged to {scale * 100:.0f}% on this paper."
            else:
                text = f"{label} document: blank space on this paper."
            if closest_paper(size, self.settings["paper_sizes"]) is None:
                text += " No matching paper in Settings."
            level = "warn"
        self.paper_note.setStyleSheet(label_style(level))
        self.paper_note.setText(text)
        self.paper_note.setVisible(bool(text))

    def _fit_paper(self):
        """The selected paper when the document doesn't match it (previews then show how it prints on it)."""
        if self.layout_mode != "normal":
            return None
        size = getattr(self, "doc_size", None)
        paper = self._current_paper() if self.paper_combo.count() else None
        if not size or paper is None:
            return None
        ps = sorted((paper["width_in"], paper["height_in"]))
        return None if max(abs(ps[0] - size[0]), abs(ps[1] - size[1])) <= 0.15 else paper

    def _prepare_preview(self, img, page_index, inches=None):
        img = apply_preview_mode(img, self._current_mode())
        paper = self._fit_paper()
        if paper is not None and img is not None:
            size = inches or get_pdf_page_inches(self.resolved_pdf_path, page_index)
            if size:
                img = fit_page_to_paper(img, size, paper["width_in"], paper["height_in"], max_size=(256, 336))
        return img

    def _current_paper(self):
        name = self.paper_combo.currentText()
        return next((p for p in self.settings["paper_sizes"] if p["name"] == name), None)

    def _reset_document_work(self):
        self._load_id += 1
        self._layout_token += 1
        self._layout_busy = self._calc_after_layout = False
        self._analysis_cache.clear()
        self._scan_source = None
        self._thumbnails.clear()
        if self.load_worker is not None:
            self.load_worker.requestInterruption()
        if self.worker is not None:
            self.worker.cancel()
            self.worker = None
        self._set_calculating(False)

    def _start_load(self, auto_calculate=False):
        paper = self._current_paper()
        if paper is None:
            QMessageBox.warning(self, "No paper size", "Please add a paper size in Settings first.")
            return
        self._reset_document_work()
        load_id = self._load_id
        self._clear_results()
        self._set_badges()
        self._loading = True
        self._calc_after_load = auto_calculate
        self.status_label.setText("Opening files…")
        self.preview.show_placeholder("Loading preview...")
        self.page_label.setText("Loading...")
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        self.full_preview_btn.setEnabled(False)
        self.scan_btn.setEnabled(False)
        self.resolved_pdf_path = None
        self._layout_base = None
        self.page_count = 1
        self.current_page = 0

        worker = LoadDocumentWorker(
            self.sources, paper,
            fill=self.fit_combo.currentIndex() == 1,
            per_page=int(self.per_page_combo.currentText()),
        )
        worker.ready.connect(lambda *args: self._on_document_loaded(*args, auto_calculate=self._calc_after_load,
                                                                    load_id=load_id))
        worker.warning.connect(lambda msg: load_id == self._load_id and QMessageBox.warning(self, "Heads up", msg))
        worker.progress.connect(self._on_import_progress)
        worker.finished.connect(lambda: self._workers.remove(worker))
        self._workers.append(worker)
        self.load_worker = worker
        worker.start()

    def _on_import_progress(self, index, total):
        if self.sender() is self.load_worker and self._loading:
            self.page_label.setText(f"Opening file {index} of {total}…")

    def _on_document_loaded(self, pdf_path, page_count, first_page_img, is_approx, sizes=None,
                            auto_calculate=False, load_id=None):
        if load_id != self._load_id:
            return
        self._loading = False
        self.status_label.setText("")
        self.resolved_pdf_path = pdf_path
        self.original_pdf_path = pdf_path
        self._layout_base = pdf_path
        if not any(w.isRunning() and w is not self.sender() for w in self._workers):
            cleanup_temp_dirs(keep_path=pdf_path)
        self._detect_paper(sizes)
        self.page_count = page_count
        self.current_page = 0
        self.is_approx = is_approx

        if first_page_img is not None:
            inches = sizes[1] if sizes else None
            self._thumbnails[0] = (first_page_img, inches)
            self.preview.show_image(self._prepare_preview(first_page_img, 0, inches))
        else:
            self.preview.show_placeholder(
                "No preview available\n(install LibreOffice for .docx previews)"
            )

        self._update_page_label()
        can_navigate = pdf_path is not None and page_count > 1
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(can_navigate)
        self.full_preview_btn.setEnabled(pdf_path is not None)
        self.scan_btn.setEnabled(pdf_path is not None)
        self._update_input_states()
        if pdf_path is not None and self.layout_mode != "normal" and not self.poster_job:
            self._apply_layout()

        if self._pending_options is not None:
            self._finish_restore()
        elif auto_calculate and (pdf_path or self.file_path.lower().endswith(".docx")):
            self._calculate()

    def _update_input_states(self):
        """Gray out the boxes that can't change anything for the current file."""
        loaded = bool(self.sources) and not self.poster_job
        images = sum(1 for p in self.sources if is_image(p))
        pages_on = self.resolved_pdf_path is not None and self.layout_mode == "normal"
        can_layout = not self.poster_job and (not self.sources or getattr(self, "_layout_base", None) is not None)
        for box, label, on, tip in (
            (self.layout_combo, self.layout_label, can_layout,
             "Not available for posters, or when the file can't be turned into a PDF."),
            (self.fit_combo, self.fit_label, loaded and images > 0,
             "Only used for pictures. PDF and Word pages keep their own layout."),
            (self.per_page_combo, self.per_page_label, loaded and images > 1,
             "Only used when you add more than one picture."),
            (self.pages_input, self.pages_label, pages_on,
             "Only used for normal printing, not Back-to-back or Booklet."),
        ):
            box.setEnabled(on)
            label.setEnabled(on)
            box.setToolTip("" if on else tip)
        if not pages_on and self.pages_input.text():
            self.pages_input.clear()

    def _current_mode(self):
        return {"Color": "color", "Grayscale": "grayscale", "Black & White": "bw"}[self.mode_combo.currentText()]

    def _refresh_preview_mode(self):
        if self.resolved_pdf_path:
            self._show_current_page()

    def _update_page_label(self):
        if self.resolved_pdf_path is None:
            self.page_label.setText("No page preview")
        else:
            self.page_label.setText(f"Page {self.current_page + 1} of {self.page_count}")

    def _selected_pages(self):
        """1-based pages from the Print pages field, or None for all (also while the text is incomplete)."""
        if not self.resolved_pdf_path:
            return None
        try:
            return parse_page_ranges(self.pages_input.text(), self.page_count)
        except ValueError:
            return None

    def _selected_plan(self):
        """Every page to print in print order, repeated once per copy. None for all pages, one copy each."""
        if not self.resolved_pdf_path:
            return None
        try:
            return parse_page_plan(self.pages_input.text(), self.page_count)
        except ValueError:
            return None

    def _included_indexes(self):
        sel = self._selected_pages()
        return [n - 1 for n in sel] if sel else list(range(self.page_count))

    def _update_nav_buttons(self):
        inc = self._included_indexes()
        self.prev_btn.setEnabled(any(i < self.current_page for i in inc))
        self.next_btn.setEnabled(any(i > self.current_page for i in inc))

    def _update_pages_caption(self):
        text = self.pages_input.text().strip()
        if not text or not self.resolved_pdf_path:
            self.pages_caption.setText("")
            return
        try:
            pages = parse_page_plan(text, self.page_count) or list(range(1, self.page_count + 1))
        except ValueError:
            self.pages_caption.setText("Can't read the page list")
            return
        if has_copies(pages):
            self.pages_caption.setText(f"Printing {format_page_plan(pages)} ({len(pages)} pages in total)")
        else:
            self.pages_caption.setText(f"Printing pages {format_page_ranges(pages)} ({len(pages)} of {self.page_count})")

    def _on_pages_changed(self):
        if not self.resolved_pdf_path:
            return
        self._update_pages_caption()
        included = self._included_indexes()
        if self.current_page not in included:
            later = [i for i in included if i >= self.current_page]
            self.current_page = later[0] if later else included[-1]
            self._show_current_page()
        else:
            self._update_nav_buttons()

    def _go_prev(self):
        prev = [i for i in self._included_indexes() if i < self.current_page]
        if prev:
            self.current_page = prev[-1]
            self._show_current_page()

    def _go_next(self):
        nxt = [i for i in self._included_indexes() if i > self.current_page]
        if nxt:
            self.current_page = nxt[0]
            self._show_current_page()

    def _show_current_page(self):
        if self.current_page not in self._thumbnails:
            img = render_pdf_page(self.resolved_pdf_path, self.current_page)
            if len(self._thumbnails) >= 8:
                self._thumbnails.pop(next(iter(self._thumbnails)))
            self._thumbnails[self.current_page] = (img, None)
        img, inches = self._thumbnails[self.current_page]
        self.preview.show_image(self._prepare_preview(img, self.current_page, inches))
        self._update_page_label()
        self._update_nav_buttons()

    def _browse(self):
        exts = " ".join(f"*{e}" for e in SUPPORTED_EXTS)
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose files", "", f"Documents and images ({exts})")
        if paths:
            self.load_files(paths)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(
            u.toLocalFile().lower().endswith(SUPPORTED_EXTS) for u in event.mimeData().urls()
        ):
            event.acceptProposedAction()
            self.drop_overlay.show_over()

    def dragLeaveEvent(self, event):
        self.drop_overlay.hide()

    def dropEvent(self, event):
        self.drop_overlay.hide()
        self.load_files([u.toLocalFile() for u in event.mimeData().urls()])

    def _open_full_preview(self):
        if not self.resolved_pdf_path:
            QMessageBox.information(self, "No preview", "Load a PDF (or a .docx with LibreOffice) first.")
            return
        if self.layout_mode != "normal":
            self._open_layout_preview()
            return
        dialog = FullPreviewDialog(self.resolved_pdf_path, self.page_count, parent=self,
                                   mode=self._current_mode(), included=self._selected_pages(),
                                   fit_paper=self._fit_paper(),
                                   original_path=self.original_pdf_path, doc_name=self._doc_name(),
                                   paper_sizes=self.settings["paper_sizes"])
        dialog.exec()
        edited = dialog.edited_path()
        pages, included = dialog.page_count, dialog.included
        dialog.deleteLater()
        if edited:
            self._adopt_edited_pdf(edited, pages, included)

    def _open_layout_preview(self):
        count = get_pdf_page_count(self._layout_base)
        blank = self.blank_covers_box.isChecked()
        if self.layout_mode == "duplex":
            dialog = SheetsPreviewDialog(self.resolved_pdf_path, page_layout.duplex_order(count, blank),
                                         self._current_mode(), self._duplex_values()["flip"], self,
                                         paper=self._current_paper())
        else:
            dialog = BookPreviewDialog(self._layout_base, page_layout.arrange(count, 4, blank),
                                       self._current_mode(), self, sheets_cb=self._open_booklet_sheets)
        dialog.exec()
        dialog.deleteLater()

    def _open_booklet_sheets(self):
        """Booklet as printed: every sheet's front and back on bond paper."""
        count = get_pdf_page_count(self._layout_base)
        sides = page_layout.booklet_sides(count, self.blank_covers_box.isChecked())
        dialog = SheetsPreviewDialog(self.resolved_pdf_path, sides, self._current_mode(),
                                     self._duplex_values()["flip"], self, booklet=True)
        dialog.exec()
        dialog.deleteLater()

    def _doc_name(self):
        return os.path.splitext(os.path.basename(self.sources[0]))[0] if self.sources else "document"

    def _adopt_edited_pdf(self, path, page_count, included):
        """Use the PDF edited in Full Preview for the preview, the price and printing."""
        if not os.path.exists(path):
            QMessageBox.warning(self, "Edits not applied",
                                "The edited file is no longer available, so your changes could not be applied. "
                                "The document is unchanged.")
            return
        try:
            before = get_document_page_size(self.resolved_pdf_path)
            after = get_document_page_size(path)
        except Exception:
            before = after = None
        self.resolved_pdf_path = path
        self._layout_base = path
        self._reset_document_work()
        self.page_count = page_count
        self.current_page = min(self.current_page, page_count - 1)
        self.pages_input.setText(format_page_ranges(included) if included else "")
        self._update_input_states()
        if before and after and max(abs(a - b) for a, b in zip(before, after)) > 0.05:
            idx = closest_paper(after, self.settings["paper_sizes"])
            if idx is not None and self.settings["paper_sizes"][idx]["name"] != self.paper_combo.currentText():
                self._select_paper(self.settings["paper_sizes"][idx]["name"])
        self._new_document = False
        self._doc_edited = True
        self._detect_paper()
        self._clear_results()
        self._add_badge("Edited")
        self.status_label.setText("Document edited. Press Calculate to update the price.")
        self._show_current_page()

    # ---------------- print layout ----------------

    @property
    def layout_mode(self):
        return page_layout.MODES[self.layout_combo.currentIndex()]

    def _set_layout_mode(self, mode):
        self.layout_combo.blockSignals(True)
        self.layout_combo.setCurrentIndex(page_layout.MODES.index(mode))
        self.layout_combo.blockSignals(False)
        for w in self._duplex_widgets:
            w.setVisible(mode != "normal")
        self.fold_label.setVisible(mode == "booklet")
        self.fold_input.setVisible(mode == "booklet")
        self.connect_help.setVisible(mode == "booklet")

    def _on_layout_changed(self):
        mode = self.layout_mode
        self._set_layout_mode(mode)
        if mode != "normal":
            self._load_duplex_prefs()
        self._apply_layout()

    def _load_duplex_prefs(self):
        name = self._duplex_printer or QPrinterInfo.defaultPrinterName()
        prefs = page_layout.printer_prefs(self.settings, name, self.layout_mode)
        for box, index in ((self.flip_combo, 0 if prefs["flip"] == "long" else 1),
                           (self.output_combo, 0 if prefs["output"] == "up" else 1),
                           (self.back_combo, 1 if prefs["reverse"] else 0)):
            box.blockSignals(True)
            box.setCurrentIndex(index)
            box.blockSignals(False)
        self._duplex_touched = False

    def _duplex_edited(self):
        self._duplex_touched = True

    def _duplex_values(self):
        return {"flip": "long" if self.flip_combo.currentIndex() == 0 else "short",
                "output": "up" if self.output_combo.currentIndex() == 0 else "down",
                "reverse": self.back_combo.currentIndex() == 1}

    def _prefs_for_printer(self, name):
        if self._duplex_touched:
            return None
        return page_layout.printer_prefs(self.settings, name, self.layout_mode, saved_only=True)

    def _remember_duplex(self, result):
        self._duplex_printer = result["printer"]
        page_layout.save_printer_prefs(self.settings, result["printer"], self.layout_mode, result["prefs"])
        pricing.save_settings(self.settings)
        self._load_duplex_prefs()

    def _sheet_count(self):
        return page_layout.sheet_count(self.page_count) if self.layout_mode != "normal" else None

    def _sheet_price(self, price):
        if self.layout_mode == "normal":
            return price
        duplex = self.settings["duplex"]
        return price * (1 - duplex["discount_pct"] / 100) + duplex["extra_per_sheet"]

    def _apply_layout(self):
        base = getattr(self, "_layout_base", None)
        if base is None or self.poster_job:
            return
        mode = self.layout_mode
        if mode == "normal":
            self._layout_token += 1  # a build still running is now out of date
            self._layout_busy = False
            self.preview.stop_scan()
            self._finish_layout(mode, base, get_pdf_page_count(base))
            return
        paper = self._current_paper()
        if paper is None:
            return
        self._layout_token += 1
        token = self._layout_token
        self._layout_busy = True
        worker = LayoutWorker(base, mode, paper, self.blank_covers_box.isChecked(),
                              self.settings["duplex"]["margin_in"], self.fold_input.value(), self)
        worker.done.connect(lambda path, count: self._on_layout_built(token, mode, path, count))
        worker.failed.connect(lambda msg: self._on_layout_failed(token, msg))
        worker.finished.connect(worker.deleteLater)
        self.preview.start_scan()
        self.status_label.setText("Arranging pages...")
        worker.start()

    def _on_layout_built(self, token, mode, path, count):
        if token != self._layout_token:  # the layout changed again while this one was building
            return
        self._layout_busy = False
        self.preview.stop_scan()
        self._finish_layout(mode, path, count)
        if self._calc_after_layout:
            self._calc_after_layout = False
            self._calculate()

    def _on_layout_failed(self, token, msg):
        if token != self._layout_token:
            return
        self._layout_busy = False
        self._calc_after_layout = False
        self.preview.stop_scan()
        QMessageBox.warning(self, "Couldn't arrange the pages", msg)
        self._set_layout_mode("normal")
        self._apply_layout()

    def _finish_layout(self, mode, path, count):
        self.resolved_pdf_path = path
        self.page_count = count
        self.current_page = 0
        self._analysis_cache.clear()
        self._thumbnails.clear()
        self.manual_discount = None
        self._clear_results()
        self._update_input_states()
        badges = [b for b in self._badges if b not in page_layout.BADGES.values()]
        self._set_badges(*badges, *([page_layout.BADGES[mode]] if mode != "normal" else []))
        self._show_current_page()
        if mode != "normal":
            self.status_label.setText(
                f"{count} sides on {page_layout.sheet_count(count)} sheets. Press Calculate for the price.")

    def _print_alignment_test(self):
        paper = self._current_paper()
        if paper is None:
            QMessageBox.warning(self, "No paper size", "Please add a paper size in Settings first.")
            return
        try:
            pdf = page_layout.build_test_pdf(paper, landscape=self.layout_mode == "booklet")
        except Exception as e:
            QMessageBox.warning(self, "Couldn't make the test sheets", str(e))
            return
        result = print_duplex(pdf, parent=self, paper=paper, color_mode="bw", job_name="Alignment test",
                              prefs=self._duplex_values())
        if not result:
            return
        box = QMessageBox(self)
        box.setWindowTitle("How did the back sides come out?")
        box.setText("Sheet 1 should read FRONT on one side and BACK on the other, both the right way up, "
                    "and sheet 2 should be the next sheet.")
        right = box.addButton("They look right", QMessageBox.ButtonRole.AcceptRole)
        upside = box.addButton("The back is upside down", QMessageBox.ButtonRole.ActionRole)
        order = box.addButton("The backs are on the wrong sheets", QMessageBox.ButtonRole.ActionRole)
        both = box.addButton("Both are wrong", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (right, upside, order, both):
            return
        prefs = dict(result["prefs"])
        if clicked in (upside, both):
            prefs["flip"] = "short" if prefs["flip"] == "long" else "long"
        if clicked in (order, both):
            prefs["reverse"] = not prefs["reverse"]
        self._remember_duplex(dict(result, prefs=prefs))
        if clicked is not right:
            notice(self, "info", "Settings changed", "Saved for this printer. Run the test again to check it.")

    # ---------------- poster ----------------

    def _open_poster(self):
        job = self.poster_job
        if job and job.get("kind") == "id":  # an ID sheet is loaded: start a poster from the same picture
            path, job = job["source"], None
        else:
            path = job["source"] if job else None
        if path is None and len(self.sources) == 1 and not self.sources[0].lower().endswith(".docx"):
            path = self.sources[0]
        if path is None:
            exts = " ".join(f"*{e}" for e in IMAGE_EXTS + (".pdf",))
            path, _ = QFileDialog.getOpenFileName(self, "Choose a picture or PDF for the poster", "",
                                                  f"Pictures and PDFs ({exts})")
            if not path:
                return
        if self.paper_combo.count() == 0:
            QMessageBox.warning(self, "No paper size", "Please add a paper size in Settings first.")
            return
        dialog = PosterDialog(self, path, self.settings, self._current_paper(), job=job)
        if dialog.src is None:  # the file couldn't be opened (the dialog already said why)
            dialog.deleteLater()
            return
        accepted = dialog.exec() == dialog.DialogCode.Accepted
        result = dialog.result_data
        dialog.deleteLater()
        if accepted and result:
            self._adopt_poster(result["pdf"], result["job"], result["tile"])

    def _edit_job(self):
        """The Edit button: reopen whichever dialog made the current sheets."""
        if self.poster_job and self.poster_job.get("kind") == "id":
            self._open_id()
        else:
            self._open_poster()

    def _open_scan(self):
        if not self.resolved_pdf_path:
            QMessageBox.information(self, "Nothing to scan", "Load a PDF or pictures first.")
            return
        if self.poster_job or self.layout_mode != "normal":
            QMessageBox.information(self, "Scan", "Set Print layout to Normal, and remove the poster or ID sheets, to scan.")
            return
        session = self._scan_session
        if session and (session["pdf"] != self.resolved_pdf_path or not all(
                os.path.exists(p["item"][1] if isinstance(p["item"], tuple) else p["item"])
                for p in session["state"]["pages"])):
            session = None
        items = None
        if not session:
            untouched = self.resolved_pdf_path == self.original_pdf_path
            if untouched and self.sources and all(is_image(p) for p in self.sources) \
                    and self.per_page_combo.currentText() == "1":
                items = list(self.sources)
            else:
                items = [("pdf", self.resolved_pdf_path, i) for i in self._included_indexes()]
            if len(items) > 60:
                QMessageBox.information(self, "Too many pages",
                                        "Scan works on up to 60 pages at a time. Pick pages in \"Print pages\" first.")
                return
        dialog = DocScanDialog(self, items, self._current_paper(), session=session["state"] if session else None)
        accepted = dialog.exec() == dialog.DialogCode.Accepted
        path, count, state = dialog.result_path, len(dialog.pages), dialog.result_state
        dialog.deleteLater()
        if accepted and path:
            self._adopt_edited_pdf(path, count, None)
            self._scan_session = {"pdf": self.resolved_pdf_path, "state": state}
            self._add_badge("Scanned")
            self.status_label.setText("Scan applied. Press Calculate to update the price.")

    def _open_id(self):
        job = self.poster_job if self.poster_job and self.poster_job.get("kind") == "id" else None
        path = job["source"] if job else None
        if path is None and self.poster_job and is_image(self.poster_job["source"]):
            path = self.poster_job["source"]
        if path is None and len(self.sources) == 1 and is_image(self.sources[0]):
            path = self.sources[0]
        if path is None:
            exts = " ".join(f"*{e}" for e in IMAGE_EXTS)
            path, _ = QFileDialog.getOpenFileName(self, "Choose a photo for the ID sheets", "", f"Pictures ({exts})")
            if not path:
                return
        if self.paper_combo.count() == 0:
            QMessageBox.warning(self, "No paper size", "Please add a paper size in Settings first.")
            return
        dialog = IdPhotoDialog(self, path, self.settings, self._current_paper(), job=job)
        if dialog.src is None:  # the file couldn't be opened (the dialog already said why)
            dialog.deleteLater()
            return
        accepted = dialog.exec() == dialog.DialogCode.Accepted
        result = dialog.result_data
        dialog.deleteLater()
        if accepted and result:
            self._adopt_poster(result["pdf"], result["job"], result["tile"])

    def _adopt_poster(self, pdf_path, job, tile=0):
        """Use the tiled PDF like any loaded document: preview, price, print and receipt all work on it."""
        try:
            count, first, sizes = inspect_pdf(pdf_path)
        except Exception as e:
            QMessageBox.warning(self, "Couldn't open the poster", str(e))
            return
        self._set_layout_mode("normal")
        self.poster_job = job
        self.sources = [job["source"]]
        self.file_path = job["source"]
        self.manual_discount = None
        self._clear_results()
        self._reset_document_work()
        if job["spec"]["paper"]["name"] != self.paper_combo.currentText():
            self._select_paper(job["spec"]["paper"]["name"])
        self._new_document = False
        self._on_document_loaded(pdf_path, count, first, False, sizes, load_id=self._load_id)
        self.pages_input.clear()
        self.file_label.setText(os.path.basename(job["source"]))
        self._set_badges("ID photos" if job.get("kind") == "id" else "Poster")
        self._update_poster_box()
        if tile:
            self.current_page = min(tile, count - 1)
            self._show_current_page()
        self.status_label.setText(("ID sheets" if job.get("kind") == "id" else "Poster")
                                  + " ready. Press Calculate for the price.")

    def _rebuild_poster(self):
        job = self.poster_job
        paper = self._current_paper()
        if job is None or paper is None:
            return
        spec = dict(job["spec"], paper={"name": paper["name"], "width_in": paper["width_in"],
                                        "height_in": paper["height_in"]})
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        extra = {}
        try:
            if job.get("kind") == "id":
                pdf, info = idphoto.build_pdf(job["source"], spec)
                extra = {"photos": info["photos"], "sheet_counts": info["counts"]}
            else:
                pdf = poster.build_poster_pdf(job["source"], spec, job["page"])
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Couldn't rebuild the sheets", str(e))
            return
        QApplication.restoreOverrideCursor()
        self._adopt_poster(pdf, dict(job, spec=spec, **extra), tile=self.current_page)

    def _remove_poster(self):
        sources = list(self.sources)
        self.poster_job = None
        self._update_poster_box()
        self.load_files(sources)

    def _update_poster_box(self):
        job = self.poster_job
        self.poster_box.setVisible(job is not None)
        if job is None:
            return
        is_id = job.get("kind") == "id"
        self.edit_poster_btn.setText("Edit ID photos" if is_id else "Edit poster")
        self.tile_combo.blockSignals(True)
        self.tile_combo.clear()
        self.tile_combo.addItem("All sheets")
        if is_id:
            d = idphoto.describe(job["spec"])
            self.poster_label.setText(f"ID photos · {d['summary']} · {d['sheets']} sheet(s) of {d['paper']}")
            for i, n in enumerate(job["sheet_counts"]):
                self.tile_combo.addItem(f"Sheet {i + 1}  ({n} photos)")
        else:
            d = poster.describe(job["spec"])
            self.poster_label.setText(f"Poster {d['grid']} of {d['paper']} · {d['sheets']} sheets · {d['size']}")
            cols = job["spec"]["cols"]
            for i in range(d["sheets"]):
                self.tile_combo.addItem(f"{poster.tile_label(i, cols)}  (sheet {i + 1})")
        self.tile_combo.blockSignals(False)

    def _on_tile_chosen(self, index):
        """One sheet = a one-page selection, so price, print and receipt follow the normal page logic."""
        self.pages_input.setText("" if index <= 0 else str(index))

    def _id_receipt(self):
        job = self.poster_job
        if not job or job.get("kind") != "id":
            return None
        return idphoto.receipt_info(job["spec"])

    def _poster_receipt(self):
        if not self.poster_job or self.poster_job.get("kind") == "id":
            return None
        d = poster.describe(self.poster_job["spec"])
        return {"grid": d["grid"], "sheets": d["sheets"], "size": d["size"]}

    def _layout_receipt(self, result):
        mode = getattr(self, "print_layout", "normal")
        if mode == "normal" or self._layout_base is None:
            return None
        count = get_pdf_page_count(self._layout_base)
        return {"name": page_layout.BADGES[mode], "sheets": result["sheets"], "pages": count,
                "sheet_pages": page_layout.sheet_pages(count, mode, self.blank_covers_box.isChecked())}

    def _calculate(self):
        if self._layout_busy:
            self._calc_after_layout = True
            return
        if not self.file_path:
            QMessageBox.warning(self, "No file", "Please select a file first.")
            return
        if self._loading:
            self._calc_after_load = True
            self.status_label.setText("The price will be calculated as soon as the files open.")
            return
        single_docx = len(self.sources) == 1 and self.file_path.lower().endswith(".docx")
        if not self.resolved_pdf_path and not single_docx:
            QMessageBox.warning(self, "Can't read files", "The selected files couldn't be prepared.")
            return
        if self.paper_combo.count() == 0:
            QMessageBox.warning(self, "No paper size", "Please add a paper size in Settings first.")
            return

        try:
            percentages = {key: float(field.text()) for key, field in self.pct_inputs.items()}
        except ValueError:
            QMessageBox.critical(self, "Invalid input", "Percentages must be numbers.")
            return

        try:
            page_text = self.pages_input.text() if self.resolved_pdf_path else ""
            selected_pages = parse_page_plan(page_text, self.page_count)
        except ValueError as e:
            QMessageBox.critical(self, "Invalid pages", str(e))
            return
        self.print_pages = selected_pages

        paper_name = self.paper_combo.currentText()
        size = next(p for p in self.settings["paper_sizes"] if p["name"] == paper_name)
        ptype = next((t for t in self.settings["paper_types"] if t["name"] == self.type_combo.currentText()),
                     {"name": "Plain paper", "price_factor": 1.0, "ink_factor": 1.0, "driver": ""})
        self.paper = dict(size, price=size["price"] * ptype["price_factor"])  # sheet price = size x type factor
        self.print_paper_type = ptype["name"]
        self.print_media = ptype.get("driver", "")
        self.print_layout = self.layout_mode
        sheets, sheet_price = self._sheet_count(), self._sheet_price(self.paper["price"])

        self.manual_discount = None
        self._clear_results()
        self._set_calculating(True)
        self.status_label.setText("Analyzing document...")

        mode_map = {"Color": "color", "Grayscale": "grayscale", "Black & White": "bw"}
        mode = mode_map[self.mode_combo.currentText()]
        quality = self.quality_combo.currentText().lower()
        area_factor = size["width_in"] * size["height_in"] / self.settings["ink_reference_in2"]
        ink_multiplier = self.settings["quality_multipliers"].get(quality, 1.0) * ptype["ink_factor"] * area_factor
        black_mix = self.settings.get("high_black_mix", 0.0) / 100 if quality == "high" else 0.0
        self.print_mode = mode
        self.print_quality = quality
        self._calc_load_id = self._load_id
        self._calc_options = self._current_options()

        min_bw = pricing.size_rule(size, "min_bw", self.settings.get("min_price_per_page"))
        min_color = pricing.size_rule(size, "min_color", self.settings.get("min_price_color"))
        max_price = pricing.size_rule(size, "max", self.settings.get("max_price_per_page"))

        # A PDF can be replaced in place while the order is open. Never combine
        # cached pages from an older revision with a newly scanned page.
        source = self.resolved_pdf_path or self.file_path
        try:
            stat = os.stat(source)
            revision = (source, stat.st_size, stat.st_mtime_ns)
        except OSError:
            revision = None
        if revision is None or (self._scan_source is not None and revision != self._scan_source):
            self._analysis_cache.clear()
            self._thumbnails.clear()
        self._scan_source = revision
        cached = self._analysis_cache.get(mode)
        coverage = cached[0] if cached is not None else None
        if coverage is not None and all(n <= len(coverage) and coverage[n - 1] is not None
                                        for n in (selected_pages or range(1, len(coverage) + 1))):
            self._set_calculating(False)
            coverage, cached_approx = cached
            chosen = coverage if not selected_pages else [coverage[n - 1] for n in selected_pages]
            result = compute_cost(
                chosen, self.settings["ink_prices"], sheet_price, percentages,
                page_numbers=selected_pages,
                min_price_per_page=min_bw,
                min_price_color=min_color,
                color_threshold_pct=self.settings.get("color_threshold_pct", 0.5),
                black_mix=black_mix, ink_multiplier=ink_multiplier,
                max_price_per_page=max_price, sheets=sheets,
            )
            self.status_label.setText("Done (reused the earlier scan)." + (" (approximate estimate)" if cached_approx else ""))
            self._render_results(result, self.paper, cached_approx)
            self._save_history(result)
            return

        self.worker = AnalyzeWorker(
            self.resolved_pdf_path, self.file_path,
            self.settings["ink_prices"], sheet_price, percentages, self.is_approx, mode,
            min_price=min_bw,
            ink_multiplier=ink_multiplier,
            min_price_color=min_color,
            color_threshold_pct=self.settings.get("color_threshold_pct", 0.5),
            pages=selected_pages, black_mix=black_mix,
            max_price=max_price, sheets=sheets, cached=coverage,
        )
        self._workers.append(self.worker)
        self.worker.finished.connect(lambda w=self.worker: self._workers.remove(w))
        self.worker.progress.connect(self._on_progress)
        self.worker.succeeded.connect(self._on_success)
        self.worker.failed.connect(self._on_failure)
        self.worker.cancelled.connect(self._on_cancelled)
        from PyQt6.QtCore import QThread
        self.worker.start(QThread.Priority.LowPriority)

    def _set_calculating(self, on):
        self.calc_btn.setVisible(not on)
        self.cancel_btn.setVisible(on)
        self.cancel_btn.setEnabled(True)
        if on:
            self.preview.start_scan()
        else:
            self.preview.stop_scan()

    def _cancel_calculation(self):
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("Cancelling...")

    def _on_cancelled(self):
        if self.sender() is not self.worker:
            return
        self._set_calculating(False)
        self.status_label.setText("Cancelled.")

    def _on_progress(self, cur, total):
        if self.sender() is self.worker:
            self.status_label.setText(f"Analyzed {cur} of {total} new pages…")

    def _on_failure(self, msg):
        if self.sender() is not self.worker:
            return
        self._set_calculating(False)
        self.status_label.setText("")
        QMessageBox.critical(self, "Error", msg)

    def _save_history(self, result):
        if not self.settings.get("history_enabled", True) or self.poster_job or self._doc_edited or not self.sources:
            return
        defaults = self.settings["default_percentages"]
        pct = {}
        for key, field in self.pct_inputs.items():
            try:
                value = float(field.text())
            except ValueError:
                continue
            if value != float(defaults.get(key, value)):
                pct[key] = value
        options = {
            "paper": self.paper_combo.currentText(),
            "type": self.type_combo.currentText(),
            "mode": self.mode_combo.currentText(),
            "quality": self.quality_combo.currentText(),
            "fit": self.fit_combo.currentIndex(),
            "per_page": self.per_page_combo.currentText(),
            "pages": self.pages_input.text().strip(),
            "layout": self.layout_mode,
            "blank_covers": self.blank_covers_box.isChecked(),
            "fold": self.fold_input.value(),
            "pct": pct,
        }
        history.add(self.sources, options, float(result.get("total", 0) or 0), int(result.get("num_pages", 0) or 0))

    def _open_history(self):
        dialog = HistoryDialog(self.settings, self)
        if dialog.exec() and dialog.chosen:
            self._restore_job(dialog.chosen)

    def _restore_job(self, entry):
        paths = history.stored_paths(entry)
        if not all(os.path.isfile(p) for p in paths):
            QMessageBox.warning(self, "History", "The saved copy of this job is no longer available.")
            return
        o = dict(entry.get("options", {}))
        if o.get("paper") not in self._all_paper_names():
            o["paper"] = None
        if o["paper"]:
            self._select_paper(o["paper"])
        for combo, value in ((self.type_combo, o.get("type")), (self.mode_combo, o.get("mode")),
                             (self.quality_combo, o.get("quality"))):
            if value:
                combo.setCurrentText(value)
        self.fit_combo.blockSignals(True)
        self.fit_combo.setCurrentIndex(int(o.get("fit", 0)))
        self.fit_combo.blockSignals(False)
        self.per_page_combo.blockSignals(True)
        self.per_page_combo.setCurrentText(str(o.get("per_page", "1")))
        self.per_page_combo.blockSignals(False)
        for key, field in self.pct_inputs.items():
            field.setText(str(o.get("pct", {}).get(key, self.settings["default_percentages"][key])))
        self.load_files(paths)
        self._pending_options = o if self._loading else None

    def _finish_restore(self):
        o, self._pending_options = self._pending_options, None
        self._update_paper_note()
        self.pages_input.setText(o.get("pages", ""))
        mode = o.get("layout", "normal")
        if mode in page_layout.MODES and mode != self.layout_mode:
            self.blank_covers_box.blockSignals(True)
            self.blank_covers_box.setChecked(bool(o.get("blank_covers")))
            self.blank_covers_box.blockSignals(False)
            self.fold_input.blockSignals(True)
            self.fold_input.setValue(float(o.get("fold", 0.0)))
            self.fold_input.blockSignals(False)
            self.layout_combo.setCurrentIndex(page_layout.MODES.index(mode))
        self._calculate()

    def _on_success(self, result, is_approx):
        if self.sender() is not self.worker:
            return
        self._set_calculating(False)
        if self._calc_load_id != self._load_id or self._calc_options != self._current_options():
            self.status_label.setText("Document or options changed. Please calculate again.")
            return
        self._analysis_cache[self.print_mode] = (result.pop("all_coverage"), is_approx)
        self.status_label.setText("Done." + (" (approximate estimate)" if is_approx else ""))
        self._render_results(result, self.paper, is_approx)
        self._save_history(result)

    def _clear_results(self):
        self._add_btn = None
        while self.results_layout.count():
            item = self.results_layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.deleteLater()

    def _row(self, layout, label, value, muted=False):
        r = QHBoxLayout()
        lbl = QLabel(label)
        val = QLabel(value)
        if muted:
            lbl.setObjectName("muted")
            val.setObjectName("muted")
        r.addWidget(lbl)
        r.addStretch()
        r.addWidget(val)
        layout.addLayout(r)

    def _render_results(self, result, paper, is_approx, notify=True):
        self._result, self._result_paper, self._result_approx = result, paper, is_approx
        if notify:
            self._cart_line = self._paid_receipt = None
            self._bulk = pricing.bulk_pct(self.settings.get("bulk_discounts"), result["num_pages"])
        poster.apply_pricing(result, self.poster_job, self.page_count)
        result.update(self._quote(self.manual_discount))
        cb = getattr(self, "on_calculated", None)
        if cb and notify:
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(800, cb)
        summary_card, summary_layout = card()
        header_row = QHBoxLayout()
        if self.poster_job and self.poster_job.get("kind") == "id":
            header = QLabel(f"ID photos · {result['num_pages']} sheet(s) — {paper['name']}")
        elif self.poster_job:
            d = poster.describe(self.poster_job["spec"])
            header = QLabel(f"Poster {d['grid']} · {result['num_pages']} sheet(s) — {paper['name']}")
        elif self.print_layout != "normal":
            header = QLabel(f"{result['sheets']} sheet(s) · {self._layout_receipt(result)['pages']} pages — {paper['name']}")
        else:
            header = QLabel(f"{result['num_pages']} page(s) — {paper['name']}")
        header.setObjectName("cardHeader")
        header_total = QLabel(f"{result['total']:.2f}")
        header_total.setObjectName("total")
        header_row.addWidget(header)
        header_row.addStretch()
        header_row.addWidget(header_total)
        summary_layout.addLayout(header_row)
        shown = [p["page"] for p in result["per_page"]]
        prefix = "" if len(shown) == self.page_count == len(set(shown)) else f"Pages {format_page_plan(shown)} · "
        counts = QLabel(prefix + f"{result['color_pages']} color, {result['num_pages'] - result['color_pages']} black & white")
        counts.setWordWrap(True)
        counts.setObjectName("muted")
        summary_layout.addWidget(counts)
        if self.poster_job:
            if self.poster_job.get("kind") == "id":
                d = idphoto.describe(self.poster_job["spec"])
                text = f"{d['photos']} photos: {d['summary']}"
            else:
                d = poster.describe(self.poster_job["spec"])
                text = f"Final poster size: {d['size']}"
            pr = self.poster_job["pricing"]
            if pr["mode"] == "flat" and pr["fee"] > 0 and result.get("poster_fee") is None:
                text += ". The flat fee applies when all sheets are printed; this is the calculated price."
            size_note = QLabel(text)
            size_note.setObjectName("muted")
            size_note.setWordWrap(True)
            summary_layout.addWidget(size_note)

        if result.get("poster_fee") is not None:
            self._row(summary_layout, result["poster_fee_label"], f"{result['poster_fee']:.2f}")
            self._row(summary_layout, "Ink, paper and handling are included", "", muted=True)
        else:
            ink_label = "Ink cost"
            if result.get("black_mix"):
                ink_label += " (rich black)"
            if result["ink_multiplier"] != 1:
                ink_label += f" (×{result['ink_multiplier']:g})"
            self._row(summary_layout, ink_label, f"{result['ink_total']:.2f}")
            paper_label = "Paper cost" if self.print_layout == "normal" else f"Paper cost ({result['sheets']} sheets)"
            self._row(summary_layout, paper_label, f"{result['paper_total']:.2f}")
            self._row(summary_layout, "Subtotal", f"{result['subtotal']:.2f}")

            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            summary_layout.addWidget(line)

            for key, label in PCT_LABELS:
                pct = result["percentages"].get(key, 0)
                amt = result["category_amounts"].get(key, 0)
                label = "Profit markup" if key == "profit" else label.replace(" %", "")
                self._row(summary_layout, f"{label} ({pct:g}%)", f"{amt:.2f}", muted=True)

            if result["min_topup"] > 0:
                self._row(summary_layout, "Minimum price top-up", f"{result['min_topup']:.2f}", muted=True)

            if result.get("max_cut", 0) > 0:
                self._row(summary_layout, "Max price cap", f"-{result['max_cut']:.2f}", muted=True)

        for label, amount in result["discount_lines"]:
            self._row(summary_layout, label, f"-{amount:.2f}", muted=True)

        line2 = QFrame()
        line2.setFrameShape(QFrame.Shape.HLine)
        summary_layout.addWidget(line2)

        total_row = QHBoxLayout()
        total_label = QLabel("TOTAL")
        total_label.setObjectName("total")
        total_value = QLabel(f"{result['total']:.2f}")
        total_value.setObjectName("total")
        total_row.addWidget(total_label)
        total_row.addStretch()
        total_row.addWidget(total_value)
        summary_layout.addLayout(total_row)
        profit = QLabel()
        show_profit(profit, result)
        summary_layout.addLayout(profit_row(profit))

        if is_approx:
            note = QLabel("Approximate: .docx text coverage is estimated (install LibreOffice for exact results).")
            note.setObjectName("muted")
            note.setWordWrap(True)
            summary_layout.addWidget(note)

        summary_layout.addSpacing(4)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._disc_btn = None
        if self.settings.get("discounts"):
            md = self.manual_discount
            name = md["name"] if md and len(md["name"]) <= 14 else (md["name"][:13] + "…" if md else "")
            disc_btn = self._action_button(name or "Apply Discount", "tag", self._choose_discount)
            disc_btn.setToolTip("Choose a discount")
            self._disc_btn = disc_btn
            actions.addWidget(disc_btn, 1)
        actions.addWidget(self._action_button("Print", "printer", self._on_print_clicked, cta=True), 1)
        receipt_data = self._receipt_data(result, paper)
        self._receipt = receipt_data
        self._receipt_btn = self._action_button("Checkout", "receipt", self._view_receipt)
        actions.addWidget(self._receipt_btn, 1)
        summary_layout.addLayout(actions)
        self._add_btn = QPushButton("+ Add to cart")
        self._add_btn.setToolTip("Save this job with its print settings and add another job or service.")
        self._add_btn.setObjectName("primary")
        self._add_btn.clicked.connect(self._add_to_cart)
        summary_layout.addWidget(self._add_btn)
        self._sync_cart()

        self.results_layout.addWidget(summary_card)

        table_card, table_layout = card()
        table_header = QLabel("Color use per page")
        table_header.setObjectName("cardHeader")
        table_layout.addWidget(table_header)

        note2 = QLabel("White space is automatically excluded — it converts to 0% on every channel.")
        note2.setObjectName("muted")
        note2.setWordWrap(True)
        table_layout.addWidget(note2)

        grouped = group_copies(result["per_page"])
        table = QTableWidget(len(grouped), 7)
        table.setHorizontalHeaderLabels(["Page", "Cyan %", "Magenta %", "Yellow %", "Black %", "Ink cost", "Price"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        for i, p in enumerate(grouped):
            cov = p["coverage"]
            values = [
                f"{p['page']} x{p['copies']}" if p["copies"] > 1 else str(p["page"]),
                f"{cov['C']*100:.1f}%",
                f"{cov['M']*100:.1f}%",
                f"{cov['Y']*100:.1f}%",
                f"{cov['K']*100:.1f}%",
                f"{p['ink_cost']:.2f}",
                f"{p['page_cost']:.2f}",
            ]
            for col, val in enumerate(values):
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if 1 <= col <= 4:
                    item.setBackground(QColor(INK_TINTS[col - 1]))
                if col == 6:
                    item.setToolTip(f"Color area {cov['color_frac']*100:.2f}% ({'Color' if p['is_color'] else 'B&W'})")
                table.setItem(i, col, item)

        rows = min(table.rowCount(), 8)
        table.setFixedHeight(table.horizontalHeader().sizeHint().height()
                             + sum(table.rowHeight(i) for i in range(rows)) + 2 * table.frameWidth())
        table_layout.addWidget(table)

        self.results_layout.addWidget(table_card)
        self.results_layout.addStretch()

    def _action_button(self, text, icon, slot, cta=False):
        btn = QPushButton(text)
        btn.setObjectName("cta" if cta else "secondary")
        btn.setIcon(make_icon(icon, "white", MAGENTA_DARK) if cta else make_icon(icon))
        btn.setIconSize(QSize(18, 18))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda: slot())
        return btn

    def _current_options(self):
        return (self.resolved_pdf_path, self.paper_combo.currentText(), self.type_combo.currentText(),
                self.mode_combo.currentText(), self.quality_combo.currentText(), self.pages_input.text(),
                self.layout_mode, tuple(f.text() for f in self.pct_inputs.values()))

    def _ready_for_sale(self):
        if self._loading or self._layout_busy or self._calc_options != self._current_options():
            notice(self, "warn", "Options changed", "Press Calculate again to update this job.")
            return False
        return True

    def _quote(self, discount):
        result = self._result
        costs = orders.print_costs(result, self._result_paper["price"])
        return orders.quote(result["gross"], costs, self._bulk, discount)

    def _choose_discount(self):
        if not self._ready_for_sale():
            return
        discounts = self.settings.get("discounts", [])
        items = ["No discount"] + [f"{d['name']} ({d['pct']:g}%)" for d in discounts]
        names = [d["name"] for d in discounts]
        current = names.index(self.manual_discount["name"]) + 1 if self.manual_discount and \
            self.manual_discount["name"] in names else 0
        item, ok = QInputDialog.getItem(self, "Apply discount", "Choose a discount:", items, current, False)
        if not ok:
            return
        i = items.index(item)
        self.manual_discount = dict(discounts[i - 1]) if i else None
        self._clear_results()
        self._render_results(self._result, self._result_paper, self._result_approx, notify=False)

    def _receipt_data(self, result, paper):
        return {
            "shop": self.settings.get("shop_name") or "Print Cost Calculator",
            "files": [os.path.basename(p) for p in self.sources],
            "paper": paper["name"],
            "paper_type": getattr(self, "print_paper_type", "Plain paper"),
            "mode": getattr(self, "print_mode", "color"),
            "quality": getattr(self, "print_quality", "standard"),
            "pages": getattr(self, "print_pages", None),
            "page_count": self.page_count,
            "tin": (self.settings.get("tin") or None) if self.settings.get("has_permit") else None,
            "poster": self._poster_receipt(),
            "idphoto": self._id_receipt(),
            "layout": self._layout_receipt(result),
            "result": result,
        }

    def _sync_cart(self):
        held = len(self.cart.held)
        self.cart_btn.setText(f"Cart && services ({len(self.cart.active)})" + (f" · {held} held" if held else ""))
        if self._add_btn is None:
            return
        queued = self.cart.contains(self._cart_line)
        if self._cart_line and self._cart_line.paid:
            self._paid_receipt = self._cart_line.paid
        paid = self._paid_receipt is not None
        self._add_btn.setText("Paid" if paid else "In cart" if queued else "+ Add to cart")
        self._add_btn.setEnabled(not queued and not paid)
        self._receipt_btn.setText("Open cart" if queued else "View receipt" if paid else "Checkout this job")
        self._receipt_btn.setToolTip("Review this order in the cart." if queued else
                                     "Open the saved receipt." if paid else
                                     "Take payment for just this job. Use Add to cart to combine it with other items.")
        if self._disc_btn:
            self._disc_btn.setEnabled(not queued and not paid)

    def _open_cart(self):
        dialog = CartDialog(self, self.cart, self.settings)
        dialog.exec()
        dialog.deleteLater()
        if self._add_btn is not None and self._cart_line and self._cart_line.paid and not self._paid_receipt:
            self.manual_discount = self._cart_line.item["selected_discount"]
            self._clear_results()
            self._render_results(self._result, self._result_paper, self._result_approx, notify=False)
            self.status_label.setText("Paid in cart. View receipt shows the complete order.")
        self._sync_cart()
        if dialog.browse_requested:
            self._browse()

    def _add_to_cart(self):
        if self._paid_receipt or self.cart.contains(self._cart_line) or not self._ready_for_sale():
            return
        item = orders.print_item(self._receipt, self._bulk, self.manual_discount)
        try:
            self._cart_line = CartLine.snapshot(item, self.resolved_pdf_path, self._print_options())
        except OSError as error:
            QMessageBox.warning(self, "Couldn't add item", str(error))
            return
        self.cart.active.append(self._cart_line)
        self._sync_cart()
        self.status_label.setText("Added to cart. Load another job or open Cart & services to check out.")

    def _view_receipt(self):
        if self.cart.contains(self._cart_line):
            self._open_cart()
            return
        if not self._paid_receipt:
            if not self._ready_for_sale():
                return
            def calculate(discount):
                return dict(self._result, selected_discount=discount, **self._quote(discount))

            data = take_payment(self, self._receipt, calculate, self.settings.get("discounts", []),
                                self.manual_discount)
            if not data:
                return
            self._paid_receipt = data
            self.manual_discount = data["result"]["selected_discount"]
            self._clear_results()
            self._render_results(self._result, self._result_paper, self._result_approx, notify=False)
        receipt = ReceiptDialog(self._paid_receipt, self)
        receipt.exec()
        receipt.deleteLater()

    def _print_options(self):
        names = [os.path.basename(p) for p in self.sources]
        options = dict(paper=dict(self.paper), color_mode=self.print_mode, quality=self.print_quality,
                       job_name=names[0] if len(names) == 1 else f"{len(names)} files", media=self.print_media)
        if self.print_layout == "normal":
            options.update(pages=self.print_pages, actual_size=self.poster_job is not None)
        else:
            options.update(prefs=self._duplex_values(),
                           finish_note="Fold the stack in half and staple the middle."
                           if self.print_layout == "booklet" else "")
        return options

    def _on_print_clicked(self):
        if not self.resolved_pdf_path:
            notice(self, "warn", "Can't print", "No PDF to print. Install LibreOffice for .docx.")
            return
        if not self._ready_for_sale():
            return
        options = self._print_options()
        if self.print_layout == "normal":
            print_pdf(self.resolved_pdf_path, parent=self, **options)
        else:
            result = print_duplex(self.resolved_pdf_path, parent=self, prefs_for=self._prefs_for_printer, **options)
            if result:
                self._remember_duplex(result)

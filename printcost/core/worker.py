from PyQt6.QtCore import QThread, pyqtSignal

from printcost.core.analyzer import (
    resolve_to_pdf, inspect_pdf, build_batch_pdf, is_image,
    analyze_pdf, analyze_docx_fallback, compute_cost, AnalysisError,
)
from printcost.core.layout import build_layout_pdf


class LoadDocumentWorker(QThread):
    ready = pyqtSignal(object, int, object, bool, object)
    progress = pyqtSignal(int, int)
    warning = pyqtSignal(str)

    def __init__(self, paths, paper, fill=False, per_page=1, parent=None):
        super().__init__(parent)
        self.paths = paths
        self.paper = paper
        self.fill = fill
        self.per_page = per_page

    def run(self):
        def importing(index, count):
            if self.isInterruptionRequested():
                raise _Cancelled()
            if count > 1:
                self.progress.emit(index, count)

        try:
            if len(self.paths) == 1 and not is_image(self.paths[0]):
                pdf_path, is_approx = resolve_to_pdf(self.paths[0])
            else:
                pdf_path, skipped = build_batch_pdf(
                    self.paths, self.paper["width_in"], self.paper["height_in"],
                    fill=self.fill, per_page=self.per_page, progress_cb=importing,
                )
                is_approx = False
                if skipped:
                    self.warning.emit("Skipped (unreadable or no converter): " + ", ".join(skipped))
            if self.isInterruptionRequested():
                return
            if pdf_path is None:
                self.ready.emit(None, 1, None, True, None)
                return
            page_count, first_page, sizes = inspect_pdf(pdf_path, detect_size=not any(map(is_image, self.paths)))
            self.ready.emit(pdf_path, page_count, first_page, is_approx, sizes)
        except _Cancelled:
            return
        except Exception as e:
            self.warning.emit(str(e))  # no more silent failures
            self.ready.emit(None, 1, None, True, None)


class _Cancelled(Exception):
    pass


class AnalyzeWorker(QThread):
    progress = pyqtSignal(int, int)
    succeeded = pyqtSignal(dict, bool)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, pdf_path, original_path, ink_prices, paper_price, percentages, is_approx, mode="color",
                 min_price=None, discount_pct=0.0, ink_multiplier=1.0, min_price_color=None,
                 color_threshold_pct=0.5, pages=None, black_mix=0.0, max_price=None, sheets=None, parent=None,
                 cached=None):
        super().__init__(parent)
        self.pdf_path = pdf_path
        self.original_path = original_path
        self.ink_prices = ink_prices
        self.paper_price = paper_price
        self.percentages = percentages
        self.is_approx = is_approx
        self.mode = mode
        self._abort = False
        self.min_price = min_price
        self.discount_pct = discount_pct
        self.ink_multiplier = ink_multiplier
        self.min_price_color = min_price_color
        self.color_threshold_pct = color_threshold_pct
        self.pages = pages
        self.cached = cached
        self.black_mix = black_mix
        self.max_price = max_price
        self.sheets = sheets

    def cancel(self):
        self._abort = True

    def run(self):
        try:
            def progress_cb(cur, total):
                if self._abort:
                    raise _Cancelled()
                self.progress.emit(cur, total)

            if self.pdf_path:
                pages_coverage = analyze_pdf(self.pdf_path, progress_cb=progress_cb, mode=self.mode,
                                             pages=self.pages, cached=self.cached)
            else:
                pages_coverage, _ = analyze_docx_fallback(self.original_path, mode=self.mode)

            selected, numbers = pages_coverage, None
            if self.pages:
                numbers = [n for n in self.pages if n <= len(pages_coverage)]
                selected = [pages_coverage[n - 1] for n in numbers]
            result = compute_cost(selected, self.ink_prices, self.paper_price, self.percentages,
                                  page_numbers=numbers,
                                  min_price_per_page=self.min_price, discount_pct=self.discount_pct,
                                  ink_multiplier=self.ink_multiplier,
                                  min_price_color=self.min_price_color,
                                  color_threshold_pct=self.color_threshold_pct,
                                  black_mix=self.black_mix, max_price_per_page=self.max_price,
                                  sheets=self.sheets)
            result["all_coverage"] = pages_coverage
            if self._abort:
                raise _Cancelled()
            self.succeeded.emit(result, self.is_approx)
        except _Cancelled:
            self.cancelled.emit()
        except AnalysisError as e:
            self.failed.emit(str(e))
        except Exception as e:
            self.failed.emit(f"Unexpected error: {e}")


class LayoutWorker(QThread):
    done = pyqtSignal(str, int)
    failed = pyqtSignal(str)

    def __init__(self, base, mode, paper, blank_covers, margin_in, fold_in, parent=None):
        super().__init__(parent)
        self.args = (base, mode, paper, blank_covers, margin_in, fold_in)

    def run(self):
        try:
            path, count = build_layout_pdf(*self.args)
            self.done.emit(path, count)
        except Exception as e:
            self.failed.emit(str(e))

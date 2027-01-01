import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image
from PyQt6.QtWidgets import QApplication

from printcost.core import analyzer as a, idphoto, pricing
from printcost.ui.calculate_tab import CalculateTab
from printcost.ui.full_preview_dialog import FullPreviewDialog, RenderAllPagesWorker


class ImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(a, "_TEMP_DIRS", set()))
        self.addCleanup(a.cleanup_temp_dirs)
        self.settings = pricing.load_default_settings()
        self.settings["history_enabled"] = False
        self.pdf = os.path.join(tmp.name, "example.pdf")
        self.photo = os.path.join(tmp.name, "example.png")
        with a.fitz.open() as doc:
            for color in [(1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0)]:
                page = doc.new_page(width=144, height=216)
                page.draw_rect(page.rect, fill=color, color=None)
            doc.save(self.pdf)
        Image.new("RGB", (100, 150), "orange").save(self.photo)

    def wait(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.app.processEvents()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.005)

    def test_strips_match_original_pixel_formulas(self):
        pixels = np.random.default_rng(8).integers(256, size=(257, 510, 3), dtype=np.uint8)
        pixels[0, :5] = [(0, 0, 0), (255, 255, 255), (1, 0, 0), (30, 0, 0), (31, 0, 0)]
        for values in (pixels, np.repeat(pixels[:, :, :1], 3, axis=2)):
            rgb = values.astype(np.float64) / 255
            k = 1 - rgb.max(axis=2)
            gray = sum(w * rgb[:, :, i] for i, w in enumerate((.299, .587, .114)))
            expected = {"K": k.mean(), "color_frac": (np.ptp(rgb, axis=2) > .12).mean()}
            for i, c in enumerate("CMY"):
                expected[c] = ((1 - rgb[:, :, i] - k) / np.where(k < 1, 1 - k, 1)).mean()
            actual = a.rgb_array_to_cmyk_coverage(values)
            for c, value in expected.items():
                self.assertAlmostEqual(actual[c], value, places=13)
            for mode, black in (("grayscale", 1 - gray), ("bw", gray < .5)):
                self.assertAlmostEqual(a.rgb_array_to_cmyk_coverage(values, mode)["K"], black.mean(), places=13)

    def test_selected_pages_are_scanned_once_and_cache_is_extended(self):
        progress = []
        def record(i, total):
            progress.append((i, total))
        first = a.analyze_pdf(self.pdf, record, pages=[3, 1, 3])
        self.assertEqual(progress, [(1, 2), (2, 2)])
        self.assertIsNone(first[1])
        second = a.analyze_pdf(self.pdf, record, pages=[1, 2], cached=first)
        self.assertEqual(progress[2:], [(1, 1)])
        self.assertIsNone(first[1])
        self.assertEqual(a.analyze_pdf(self.pdf, cached=second), a.analyze_pdf(self.pdf))
        with self.assertRaises(a.AnalysisError):
            a.analyze_pdf(self.pdf, pages=[5])

    def test_preview_opens_once_and_keeps_size_and_order(self):
        with patch.object(a.fitz, "open", wraps=a.fitz.open) as opened:
            count, first, sizes = a.inspect_pdf(self.pdf)
            self.assertEqual(opened.call_count, 1)
            self.assertEqual((count, sizes), (4, ((2, 3), (2, 3))))
            self.assertGreater(first.getpixel((10, 10))[0], 240)
            worker = RenderAllPagesWorker(self.pdf, count, order=[2, 1, 3, 0])
            ready = []
            worker.page_ready.connect(lambda n, img, zoom: ready.append((n, img.size)))
            worker.run()
            self.assertEqual(opened.call_count, 2)
            self.assertEqual([n for n, _ in ready], worker.order)

    def test_first_preview_appears_before_editing_is_ready(self):
        with patch.object(FullPreviewDialog, "_start_worker"), patch.object(FullPreviewDialog, "showFullScreen"):
            dialog = FullPreviewDialog(self.pdf, 4)
            self.addCleanup(dialog.close)
            dialog._on_page_ready(0, a.render_pdf_page(self.pdf, 0), 1)
            self.assertEqual(dialog.stack.currentIndex(), 1)
            self.assertFalse(dialog.page_labels[0].pixmap().isNull())
            self.assertFalse(dialog.edit_btn.isEnabled())
            for n in range(1, 4):
                dialog._on_page_ready(n, a.render_pdf_page(self.pdf, n), 1)
            self.assertTrue(dialog.edit_btn.isEnabled())

    def test_superseded_batch_stops_before_the_next_photo(self):
        tab = CalculateTab(self.settings)
        started, resume = threading.Event(), threading.Event()
        read = a.load_image_rgb

        def slow_first(*args, **kwargs):
            started.set()
            resume.wait(10)
            return read(*args, **kwargs)

        with patch.object(a, "load_image_rgb", side_effect=slow_first) as load:
            tab.load_files([self.photo] * 4, auto_calculate=True)
            try:
                self.wait(started.is_set)
                tab.load_file(self.pdf)
            finally:
                resume.set()
            self.wait(lambda: not tab._workers)
            self.assertEqual(load.call_count, 1)
        self.assertEqual(tab.resolved_pdf_path, self.pdf)
        self.assertEqual(tab.page_count, 4)
        self.assertEqual(tab._analysis_cache, {})

    def test_replacing_pdf_at_same_path_discards_partial_scan(self):
        tab = CalculateTab(self.settings)
        tab.load_file(self.pdf)
        self.wait(lambda: not tab._workers)
        tab.pages_input.setText("1")
        tab._calculate()
        self.wait(lambda: not tab._workers)
        self.assertGreater(tab._analysis_cache["color"][0][0]["M"], .99)
        with a.fitz.open() as doc:
            for _ in range(4):
                doc.new_page(width=144, height=216)
            doc.save(self.pdf)
        tab.pages_input.setText("1-2")
        tab._calculate()
        self.wait(lambda: not tab._workers)
        self.assertEqual(tab._analysis_cache["color"][0][0]["M"], 0)

    def test_calculate_while_opening_reprice_copies_and_change_file(self):
        tab = CalculateTab(self.settings)
        tab.load_file(self.pdf)
        tab.pages_input.setText("1 (2), 3")
        tab._calculate()
        self.wait(lambda: not tab._workers)
        self.assertEqual([p["page"] for p in tab._result["per_page"]], [1, 1, 3])
        self.assertIsNone(tab._analysis_cache["color"][0][1])
        with patch("printcost.ui.calculate_tab.render_pdf_page", wraps=a.render_pdf_page) as render:
            tab._go_next()
            tab._go_prev()
            tab._show_current_page()
            self.assertEqual(render.call_count, 1)
        with patch.object(a, "rgb_array_to_cmyk_coverage", wraps=a.rgb_array_to_cmyk_coverage) as scan:
            tab.pages_input.setText("1-3")
            tab._calculate()
            self.wait(lambda: not tab._workers)
            self.assertEqual(scan.call_count, 1)
            tab.pages_input.setText("2 (3)")
            tab._calculate()
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(tab._result["num_pages"], 3)
        tab.pages_input.clear()
        tab.load_file(self.photo)
        self.wait(lambda: not tab._workers)
        self.assertEqual(tab._analysis_cache, {})
        self.assertEqual(list(tab._thumbnails), [0])
        self.assertEqual(tab.page_count, 1)

    def test_mixed_batch_positions_skips_and_progress(self):
        paths = [self.photo, self.photo + ".png", self.photo, self.pdf, self.photo]
        seen = []
        path, skipped = a.build_batch_pdf(paths, 8.5, 11, per_page=2,
                                          progress_cb=lambda n, total: seen.append(n))
        self.assertEqual(seen, [1, 2, 3, 4, 5])
        self.assertEqual(skipped, ["example.png.png"])
        with a.fitz.open(path) as doc:
            self.assertEqual(len(doc), 7)
            self.assertEqual([len(doc[n].get_image_info()) for n in (0, 1, 6)], [1, 1, 1])
            self.assertEqual(doc[2].rect.width, 144)

    def test_photo_orientation_alpha_and_sheet_reuse(self):
        image = Image.new("RGBA", (150, 100), (12, 34, 56, 0))
        exif = Image.Exif()
        exif[274] = 6
        image.save(self.photo, exif=exif)
        im = a.load_image_rgb(self.photo, keep_alpha=True)
        self.assertEqual((im.mode, im.size), ("RGBA", (100, 150)))
        self.assertEqual(a.load_image_rgb(self.photo).getpixel((0, 0)), (255, 255, 255))
        spec = dict(idphoto.DEFAULTS, paper=self.settings["paper_sizes"][0])
        with patch.object(idphoto, "load_image_rgb", side_effect=AssertionError("reopened the photo")):
            path, info = idphoto.build_pdf(self.photo, spec, source_image=im)
        with a.fitz.open(path) as doc:
            self.assertEqual(sum(len(page.get_image_info()) for page in doc), info["photos"])

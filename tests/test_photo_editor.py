import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image, ImageFilter
from PyQt6.QtCore import QCoreApplication, QEvent, QThreadPool
from PyQt6.QtWidgets import QApplication

from printcost.core import matting, photofx, pricing
from printcost.ui.idphoto_dialog import IdPhotoDialog
from printcost.ui.photo_edit_dialog import PhotoEditDialog, _orphans


class PhotoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.rgb = np.random.default_rng(0).integers(0, 256, (360, 280, 3), dtype=np.uint8)
        self.photo = Image.fromarray(self.rgb)
        self.alpha = np.zeros(self.rgb.shape[:2], np.uint8)
        self.alpha[40:340, 20:250] = 255
        self.errors = []
        self.enterContext(patch.object(PhotoEditDialog, "_report_error",
                                       lambda dlg, error, where: self.errors.append(error)))

    def tearDown(self):
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        self.assertEqual(self.errors, [])

    def wait(self, ready):
        limit = time.monotonic() + 6
        while not ready():
            self.app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            if self.errors:
                raise self.errors[0]
            if time.monotonic() > limit:
                self.fail("Timed out waiting for photo editor")
            time.sleep(.002)

    def settle(self, dlg):
        self.wait(lambda: not dlg._timer.isActive() and not dlg._running and dlg._worker is None)

    def test_slider_coalescing_and_full_export(self):
        d = PhotoEditDialog(None, self.photo)
        d._set_light("shadows", 18)
        d._set_light("even", 45)
        self.wait(lambda: bool(d._running))
        for n in range(40):
            d.light_sliders["exposure"].setValue(n)
        self.assertLessEqual(len(d._running), 2)
        self.settle(d)
        ref = photofx.apply_lighting(self.rgb, d.light, photofx.make_even_map(self.rgb))
        np.testing.assert_array_equal(d.canvas.array, ref)
        d._set_light("exposure", -10)
        d._accept()
        self.wait(lambda: d._closed)
        self.assertEqual(d.result_image.size, self.photo.size)
        expected = photofx.light_full(self.rgb, d.light, photofx.make_even_map(self.rgb))
        np.testing.assert_array_equal(np.asarray(d.result_image), expected)

    def test_strokes_undo_and_transparency(self):
        d = PhotoEditDialog(None, self.photo)
        d.alpha = self.alpha.copy()
        d._set_bg(photofx.TRANSPARENT)
        self.settle(d)
        original = d.canvas.array.copy()
        for mode in ("erase", "lighten", "smooth"):
            d._set_mode(mode)
            d._press(20, 60)
            d._drag(40, 110)
            d._flush_brush()
            d._release()
            self.settle(d)
            d._undo_stroke()
            self.settle(d)
            np.testing.assert_array_equal(d.canvas.array, original)
        d._accept()
        self.wait(lambda: d._closed)
        self.assertEqual(d.result_image.mode, "RGBA")
        self.assertEqual(d.result_image.getpixel((0, 0))[3], 0)

    def test_matte_reuse_and_detail(self):
        d = PhotoEditDialog(None, self.photo)
        with patch.object(matting, "_fast_matte", return_value=self.alpha) as fast, \
                patch.object(matting, "_hq_matte", return_value=self.alpha) as hq, \
                patch.object(matting, "merge_parts", wraps=matting.merge_parts) as merge:
            d._run_matte()
            self.assertFalse(d.ok.isEnabled())
            d._set_light("warmth", 25)
            self.settle(d)
            d._run_matte(True)
            self.settle(d)
            self.assertEqual(merge.call_count, 1)
            d.detail_slider.setValue(85)
            self.wait(lambda: not d._detail_timer.isActive())
            self.settle(d)
            self.assertEqual(merge.call_count, 2)
            self.assertEqual(fast.call_count, 1)
            self.assertEqual(hq.call_count, 1)
            self.assertTrue(d.ok.isEnabled())
            self.assertEqual(d.light["warmth"], 25)
            self.assertIsNotNone(d._hq_shape)
            d._accept()
            self.wait(lambda: d._closed)
            reopened = PhotoEditDialog(None, self.photo, d.result_state)
            self.settle(reopened)
            self.assertTrue(reopened.detail_slider.isEnabled())
            self.assertEqual(reopened.detail_slider.value(), 85)
            reopened._run_matte(True)
            self.settle(reopened)
            self.assertEqual(hq.call_count, 1)
            reopened.reject()

    def test_cancel_drops_late_results(self):
        d = PhotoEditDialog(None, self.photo)
        with patch.object(matting, "_fast_matte", side_effect=lambda *_: time.sleep(.08) or self.alpha):
            d._run_matte()
            d._cancel_matte()
            self.wait(lambda: not _orphans)
            self.assertTrue(d.ok.isEnabled())
            self.assertIsNone(d.alpha)
        d.reject()

    def test_sheet_edit_save_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(pricing, "user_data_dir", return_value=folder), \
                patch.object(IdPhotoDialog, "_position", lambda self: None):
            src = os.path.join(folder, "sample.png")
            self.photo.save(src)
            s = pricing.load_default_settings()
            dialog = IdPhotoDialog(None, src, s, s["paper_sizes"][0])
            def edit(d):
                d._set_light("exposure", 12)
                d._accept()
                self.wait(lambda: d._closed)
                return d.result()
            with patch.object(PhotoEditDialog, "exec", edit):
                dialog._edit_photo()
                self.assertNotEqual(dialog.path, src)
                self.assertTrue(os.path.exists(dialog.path))
                self.assertEqual(dialog.edit_state["light"]["exposure"], 12)
                edited = np.asarray(dialog.src)
                dialog._edit_photo()
                np.testing.assert_array_equal(dialog.src, edited)
            dialog.reject()

    def test_binary_filter_equivalence(self):
        mask = self.rgb[..., 0] > 100
        pil = Image.fromarray(mask.astype(np.uint8) * 255)
        for radius in (1, 3, 6):
            expected = np.asarray(pil.filter(ImageFilter.MaxFilter(radius * 2 + 1))) > 0
            np.testing.assert_array_equal(matting._dilate(mask, radius), expected)

import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
from PIL import Image
from PyQt6.QtWidgets import QApplication, QMessageBox

from printcost.core import analyzer, idphoto, orders, poster, pricing, saleslog
from printcost.core.analyzer import compute_cost
from printcost.ui import branding
from printcost.ui.calculate_tab import CalculateTab
from printcost.ui.cart_dialog import CartDialog, CartLine, ServiceDialog
from printcost.ui.payment_dialog import PaymentDialog
from printcost.ui.receipt import build_receipt_pdf
from printcost.ui.sales_tab import SalesTab


class OrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.enterContext(patch.object(saleslog, "_PATH", os.path.join(tmp.name, "sales.json")))
        self.enterContext(patch.object(pricing, "SETTINGS_PATH", os.path.join(tmp.name, "settings.json")))
        self.enterContext(patch.object(branding, "_logo", b""))
        self.settings = pricing.load_default_settings()
        self.settings["history_enabled"] = False
        self.discount = {"name": "Student", "pct": 10.0}
        self.settings["discounts"] = [self.discount]

    def test_quote_and_loss_warning(self):
        q = orders.quote(110, {"paper": 100}, discount=self.discount)
        self.assertEqual(q["estimated_profit"], -1)
        self.assertEqual(orders.quote(1.15, {}, 98, self.discount)["total"], 0)
        dialog = PaymentDialog(lambda _: q, [], None)
        self.assertFalse(dialog.confirm.isEnabled())
        dialog.paid_input.setText("100")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            dialog._confirm()
        self.assertFalse(dialog.result())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog._confirm()
        self.assertTrue(dialog.result())
        self.assertEqual(dialog.change, 1)

    def test_mixed_order(self):
        job = dict(name="x", gross=100, costs={"paper": 60, "ink": 20, "labor": 10},
                   num_pages=5, bulk=10, discount={"name": "Member", "pct": 15})
        item = orders.service("Binding", 2, 10, 3)
        total = orders.order_total([job, item], self.discount)
        self.assertEqual(total["total"], 93)
        self.assertEqual(total["loss_count"], 1)
        self.assertEqual(total["estimated_profit"], -3)
        self.assertEqual(total["num_pages"], 5)
        saleslog.log_sale(dict(result=total))
        banks = {key: earned for key, _, earned, _, _ in saleslog.banks()}
        self.assertEqual(banks["paper"], 60)
        self.assertEqual(banks["services"], 6)
        self.assertEqual(banks["profit"], -3)
        self.assertEqual(sum(banks.values()), 93)
        saleslog.delete_sales([saleslog.recent()[0]["id"]])
        self.assertEqual(saleslog.months(), [])

    def _job(self):
        tab = CalculateTab(self.settings)
        self.addCleanup(tab.cart.clear)
        path = os.path.join(self.folder, "fixture.pdf")
        with fitz.open() as doc:
            doc.new_page()
            doc.save(path)
        tab.sources = [path]
        tab.file_path = tab.resolved_pdf_path = path
        tab._analysis_cache["color"] = ([dict(C=0, M=0, Y=0, K=.5, color_frac=0)], False)
        tab._calculate()
        return tab

    def test_cart_checkout_receipt_and_print_snapshot(self):
        tab = self._job()
        tab._add_to_cart()
        tab._add_to_cart()
        self.assertEqual(len(tab.cart.active), 1)
        os.remove(tab.file_path)
        dialog = CartDialog(tab, tab.cart, self.settings)
        with patch("printcost.ui.cart_dialog.print_pdf") as printer:
            dialog._print()
            self.assertTrue(os.path.exists(printer.call_args.args[0]))
            self.assertEqual(printer.call_args.kwargs["color_mode"], "color")
        with patch("printcost.ui.cart_dialog.QInputDialog.getText", return_value=("First", True)):
            dialog._hold()
        self.assertTrue(dialog.resume.isEnabled())
        dialog._resume()
        svc = ServiceDialog(dialog, self.settings)
        svc.name.setCurrentText("Lamination")
        svc.qty.setValue(2)
        svc.price.setValue(15)
        svc.cost.setValue(4)
        svc._save()
        tab.cart.active.append(CartLine(svc.item))
        dialog._refresh()
        with patch.object(PaymentDialog, "exec", return_value=0):
            dialog._checkout()
        self.assertEqual(saleslog.recent(), [])
        self.assertEqual(len(tab.cart.active), 2)

        def pay(d):
            d.discount_box.setCurrentIndex(1)
            d.paid_input.setText("100")
            d._confirm()
            return d.result()

        with patch.object(PaymentDialog, "exec", pay), patch("printcost.ui.receipt.ReceiptDialog.exec"), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog._checkout()
            dialog._checkout()
            dialog.accept()
            tab._sync_cart()
            tab._view_receipt()
        self.assertEqual(len(saleslog.recent()), 1)
        self.assertEqual(tab.cart.active, [])
        sale = saleslog.recent()[0]["receipt"]
        sale["when"] = datetime.fromisoformat(sale["when"])
        self.assertEqual(sale["result"]["num_pages"], 1)
        self.assertEqual(sale["result"]["items"][1]["total"], 27)
        self.assertAlmostEqual(sale["change"] + sale["result"]["total"], 100)
        with fitz.open("pdf", build_receipt_pdf(sale)) as doc:
            text = doc[0].get_text()
            self.assertIn("Lamination", text)
            self.assertIn("fixture.pdf", text)
            self.assertNotIn("profit", text.lower())
        sales = SalesTab()
        self.assertEqual(sales.recent_table.rowCount(), 1)

    def test_combined_document_id_sheets_poster_and_service(self):
        self.enterContext(patch.object(analyzer, "_TEMP_DIRS", set()))
        self.addCleanup(analyzer.cleanup_temp_dirs)
        tab = self._job()
        tab._add_to_cart()
        source = os.path.join(self.folder, "sample.png")
        Image.new("RGB", (400, 500), "#446688").save(source)
        paper = tab._current_paper()
        spec = dict(idphoto.DEFAULTS, paper=paper)
        path, info = idphoto.build_pdf(source, spec)
        tab._adopt_poster(path, dict(kind="id", source=source, spec=spec, sheet_counts=info["counts"],
                                     pricing=dict(mode="per_photo", fee=10)))
        tab._analysis_cache["color"] = (analyzer.analyze_pdf(path), False)
        tab._calculate()
        tab._add_to_cart()
        spec = dict(poster.DEFAULTS, paper=paper, cols=2, rows=2)
        path = poster.build_poster_pdf(source, spec)
        tab._adopt_poster(path, dict(source=source, spec=spec, pricing=dict(mode="flat", fee=100)))
        tab._analysis_cache["color"] = (analyzer.analyze_pdf(path), False)
        tab._calculate()
        tab._add_to_cart()
        analyzer.cleanup_temp_dirs()
        for line, pages in zip(tab.cart.active, (1, info["sheets"], 4), strict=True):
            with fitz.open(os.path.join(line.folder.name, "job.pdf")) as pdf:
                self.assertEqual(len(pdf), pages)
        tab.cart.active.append(CartLine(orders.service("Lamination", 2, 15, 4)))
        cart = CartDialog(tab, tab.cart, self.settings)
        result = cart._calculate(self.discount)
        self.assertEqual([item["total"] for item in result["items"]], [9.18, 54, 90, 27])
        self.assertEqual(result["total"], 180.18)
        data = dict(shop="Test", files=[i["name"] for i in result["items"]], result=result,
                    when=datetime.now(), paid=200, change=19.82)
        saleslog.log_sale(data)
        self.assertEqual(len(saleslog.recent()), 1)
        with fitz.open("pdf", build_receipt_pdf(data)) as receipt:
            text = receipt[0].get_text()
            for field in ("fixture.pdf", "ID photos", "Poster", "Lamination", "180.18", "19.82"):
                self.assertIn(field, text)
            self.assertNotIn("profit", text.lower())

    def test_single_receipt_and_cap(self):
        tab = self._job()
        with fitz.open("pdf", build_receipt_pdf(dict(tab._receipt, when=datetime.now()))) as doc:
            self.assertIn("Color use per page", doc[0].get_text())
        r = compute_cost([dict(C=0, M=0, Y=0, K=1)], {"K": 10}, 1, {"labor": 10, "profit": 20},
                         max_price_per_page=8)
        q = orders.quote(r["gross"], orders.print_costs(r, 1))
        self.assertEqual(q["estimated_profit"], -4.1)

    def test_flat_photo_fee_and_duplex_paper_cost(self):
        cov = dict(C=0, M=0, Y=0, K=1)
        r = compute_cost([cov], {"K": 10}, 3, {"labor": 10, "profit": 20})
        poster.apply_pricing(r, {"kind": "id", "pricing": {"mode": "flat", "fee": 12}}, 1)
        q = orders.quote(r["gross"], orders.print_costs(r, 3))
        self.assertEqual(q["estimated_profit"], -2.30)
        r = compute_cost([cov, cov], {"K": 10}, 2, {"profit": 10}, sheets=1)
        self.assertEqual(orders.print_costs(r, 3)["paper"], 3)

    def test_service_only_and_legacy_sales(self):
        key = datetime.now().strftime("%Y-%m")
        old = dict(total=50, jobs=1, pages=2, paper=3, ink=6, cats={"profit": 4})
        saleslog._save({"months": {key: dict(old)}, "recent": [], "spends": []})
        result = orders.order_total([orders.service("Scan", 3, 5, 2)], self.discount)
        saleslog.log_sale({"result": result, "files": ["Scan"], "shop": "Test"})
        entry = saleslog.recent()[0]
        self.assertEqual(entry["kind"], "Services")
        self.assertEqual(entry["added"]["profit"], 7.50)
        month = dict(saleslog.months())[key]
        self.assertEqual((month["jobs"], month["tracked"], month["pages"]), (2, 1, 2))
        self.assertEqual(month["profit"], 7.50)
        sale = entry["receipt"]
        sale["when"] = datetime.fromisoformat(sale["when"])
        with fitz.open("pdf", build_receipt_pdf(sale)) as doc:
            self.assertIn("Scan", doc[0].get_text())
        saleslog.delete_sales([entry["id"]])
        month = dict(saleslog.months())[key]
        self.assertEqual((month["total"], month["jobs"], month["tracked"]), (50, 1, 0))
        self.assertEqual(month["cats"]["profit"], 4)

    def test_failed_checkout_keeps_order(self):
        tab = self._job()
        tab._add_to_cart()
        dialog = CartDialog(tab, tab.cart, self.settings)
        with patch.object(PaymentDialog, "exec", return_value=1), \
                patch.object(saleslog, "_save", side_effect=OSError("disk error")), \
                patch.object(QMessageBox, "warning") as warning:
            dialog._checkout()
        warning.assert_called_once()
        self.assertFalse(dialog.paid)
        self.assertEqual(len(tab.cart.active), 1)
        self.assertEqual(saleslog.recent(), [])

    def test_single_payment_only_logged_once(self):
        tab = self._job()

        def pay(d):
            d.paid_input.setText("100")
            d._confirm()
            return d.result()
        with patch.object(PaymentDialog, "exec", pay), patch("printcost.ui.receipt.ReceiptDialog.exec"):
            tab._view_receipt()
            tab._view_receipt()
            tab._add_to_cart()
        self.assertEqual(len(saleslog.recent()), 1)
        self.assertFalse(tab.cart.active)

    def test_empty_cart_and_saved_service_rate(self):
        tab = CalculateTab(self.settings)
        cart = CartDialog(tab, tab.cart, self.settings)
        self.assertFalse(cart.empty.isHidden())
        self.assertTrue(cart.checkout.isHidden())
        d = ServiceDialog(cart, self.settings)
        d.name.setCurrentText("Book repair")
        d.price.setValue(25)
        d.cost.setValue(14)
        d.remember.setChecked(True)
        d._save()
        saved = ServiceDialog(cart, pricing.load_settings())
        saved.name.setCurrentText("Book repair")
        self.assertEqual(saved.price.value(), 25)
        self.assertEqual(saved.cost.value(), 14)
        self.assertIn("11.00", saved.summary.text())
        self.assertFalse(saleslog.recent())

    def test_cart_payment_updates_last_job(self):
        tab = self._job()
        tab._add_to_cart()
        original = tab._result["total"]

        def pay_cart(cart):
            def pay(payment):
                payment.discount_box.setCurrentIndex(1)
                payment.paid_input.setText("100")
                payment._confirm()
                return payment.result()

            with patch.object(PaymentDialog, "exec", pay), patch("printcost.ui.receipt.ReceiptDialog.exec"), \
                    patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                cart._checkout()
                cart.accept()
            return cart.result()

        with patch.object(CartDialog, "exec", pay_cart):
            tab._open_cart()
        self.assertLess(tab._result["total"], original)
        self.assertEqual(tab._result["total"], saleslog.recent()[0]["total"])
        self.assertFalse(tab._add_btn.isEnabled())
        self.assertEqual(tab._receipt_btn.text(), "View receipt")

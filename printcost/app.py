import os
import sys
import time

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QTabWidget, QSystemTrayIcon, QMenu, QMessageBox,
    QWidget, QVBoxLayout, QHBoxLayout, QSplashScreen
)
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor, QAction, QDesktopServices, QPen, QPainterPath, QFont
from PyQt6.QtCore import Qt, QThread, QTimer, QUrl, QRectF

from printcost.ui.style import QSS, TEXT, MUTED, BORDER, CMYK_COLORS, CmykBar
from printcost.ui.download_dialog import DownloadDialog
from printcost.ui import popups
from printcost.ui.numeric_focus import NumericFocus
from printcost.ui import branding

popups.install()


def make_app_icon():
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(TEXT))
    painter.drawRoundedRect(2, 2, 60, 60, 14, 14)
    dots = [(12, 12, "#00aeef"), (34, 12, "#ec008c"), (12, 34, "#fff200"), (34, 34, "#ffffff")]
    for x, y, color in dots:
        painter.setBrush(QColor(color))
        painter.drawEllipse(x, y, 18, 18)
    painter.end()
    return QIcon(pix)


def make_splash():
    w, h, ratio = 420, 230, 2
    pix = QPixmap(w * ratio, h * ratio)
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    card = QPainterPath()
    card.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 14, 14)
    p.fillPath(card, QColor("white"))
    p.setClipPath(card)
    seg = w / len(CMYK_COLORS)
    for i, color in enumerate(CMYK_COLORS):
        p.fillRect(QRectF(i * seg, 0, seg + 1, 6), QColor(color))
    p.setClipping(False)
    p.setPen(QPen(QColor(BORDER), 1))
    p.drawPath(card)
    p.drawPixmap(int((w - 64) / 2), 36, make_app_icon().pixmap(64, 64))
    p.setPen(QColor(TEXT))
    title = QFont("Segoe UI", 16)
    title.setBold(True)
    p.setFont(title)
    p.drawText(QRectF(0, 110, w, 30), Qt.AlignmentFlag.AlignCenter, "Print Cost Calculator")
    p.end()
    splash = QSplashScreen(pix, Qt.WindowType.WindowStaysOnTopHint)
    splash.setEnabled(False)
    return splash


class MainWindow(QMainWindow):
    def __init__(self, initial_file=None, auto_calculate=False):
        super().__init__()
        self.setWindowTitle(f"Print Cost Calculator v{updater.APP_VERSION}"
                            + ("" if getattr(sys, "frozen", False) else "  [DEV]"))
        self.setMinimumSize(900, 920)
        self.resize(940, 920)

        self.settings = pricing.load_settings()

        tabs = QTabWidget()
        self.calc_tab = CalculateTab(self.settings)
        self.settings_tab = SettingsTab(
            self.settings, on_save=self._on_settings_saved,
            on_check_update=lambda: self._start_update_check(manual=True),
        )
        self.sales_tab = SalesTab()
        tabs.addTab(self.calc_tab, "Calculate")
        tabs.addTab(self.sales_tab, "Sales")
        tabs.addTab(self.settings_tab, "Settings")
        tabs.currentChanged.connect(lambda i: self.sales_tab.refresh() if tabs.widget(i) is self.sales_tab else None)

        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 4, 14, 4)
        corner_layout.addWidget(self.calc_tab.cart_btn)
        corner_layout.addWidget(self.calc_tab.refresh_btn)
        tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        tabs.currentChanged.connect(lambda i: corner.setVisible(i == 0))
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(CmykBar())
        central_layout.addWidget(tabs)
        self.setCentralWidget(central)

        self.app_icon = make_app_icon()
        self.setWindowIcon(self.app_icon)

        self._setup_tray()
        self._setup_updates()
        QTimer.singleShot(500, self._maybe_ask_autostart)

        if initial_file:
            QTimer.singleShot(200, lambda: self.calc_tab.load_file(initial_file, auto_calculate=auto_calculate))
        QTimer.singleShot(400, self._check_libreoffice)

    def _on_settings_saved(self):
        self.calc_tab.refresh_settings(self.settings)
        branding.apply(self.settings)

    def _maybe_ask_autostart(self):
        if self.settings.get("asked_about_autostart") or autostart.is_autostart_enabled():
            return
        self.settings["asked_about_autostart"] = True
        pricing.save_settings(self.settings)

        if sys.platform.startswith("win"):
            reply = QMessageBox.question(
                self, "Start automatically?",
                "Start Print Cost Calculator automatically when your PC turns on?\n\n"
                "It'll open quietly in the system tray — click the tray icon "
                "anytime to open it. You can change this later.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                autostart.enable_autostart()

    def _check_libreoffice(self):
        if not is_libreoffice_available():
            QMessageBox.information(
                self,
                "LibreOffice not found",
                "LibreOffice isn't installed on this computer.\n\n"
                "PDF files will still work perfectly. For accurate .docx "
                "results (and a preview), install LibreOffice (free):\n"
                "https://www.libreoffice.org/download/"
            )

    # ---------------- updates ----------------

    def _setup_updates(self):
        self.pending_update = None
        self._check_worker = None
        self._download_worker = None
        self._progress = None
        updater.cleanup_leftovers()
        self.calc_tab.on_calculated = self._maybe_show_update
        QTimer.singleShot(4000, self._start_update_check)
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self._start_update_check)
        self._update_timer.start(24 * 60 * 60 * 1000)

    def _start_update_check(self, manual=False):
        if self._check_worker is not None and self._check_worker.isRunning():
            return
        worker = updater.CheckWorker(self)
        worker.found.connect(lambda info: self._on_update_found(info, manual))
        worker.up_to_date.connect(lambda: self._on_up_to_date(manual))
        worker.failed.connect(lambda msg: self._on_update_check_failed(manual))
        self._check_worker = worker
        worker.start()

    def _on_update_found(self, info, manual):
        self.pending_update = info
        if manual:
            self._show_from_tray()
            self._show_update_dialog()

    def _on_up_to_date(self, manual):
        self.pending_update = None
        if manual:
            self._show_from_tray()
            QMessageBox.information(self, "Up to date", f"You have the latest version ({updater.APP_VERSION}).")

    def _on_update_check_failed(self, manual):
        if manual:  # background checks stay silent
            self._show_from_tray()
            QMessageBox.warning(self, "Couldn't check for updates", "Check your internet connection and try again.")

    def _maybe_show_update(self):
        """Called after a calculation finishes, so the notice never interrupts the middle of a task."""
        if self.pending_update is None or time.time() < self.settings.get("update_remind_after", 0):
            return
        self._show_update_dialog()

    def _remind_later(self):
        self.settings["update_remind_after"] = time.time() + 24 * 60 * 60
        pricing.save_settings(self.settings)

    def _show_update_dialog(self):
        info = self.pending_update
        if not info:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Update available")
        box.setText(f"Version {info['version']} is available. You have {updater.APP_VERSION}.")
        if info.get("name"):
            box.setInformativeText(info["name"])
        if info.get("notes"):
            box.setDetailedText(info["notes"])
        update_btn = None
        if updater.can_self_update(info):
            update_btn = box.addButton("Update now", QMessageBox.ButtonRole.AcceptRole)
        page_btn = box.addButton("Open download page", QMessageBox.ButtonRole.ActionRole)
        later_btn = box.addButton("Remind me later", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(update_btn or page_btn)
        box.setEscapeButton(later_btn)
        box.exec()

        clicked = box.clickedButton()
        if update_btn is not None and clicked is update_btn:
            self._start_update(info)
        elif clicked is page_btn:
            QDesktopServices.openUrl(QUrl(info["page"]))
            self._remind_later()
        else:  # Remind me later, or the window was closed
            self._remind_later()

    def _start_update(self, info):
        self._progress = DownloadDialog(self, "Updating", "Downloading the update...")

        worker = updater.DownloadWorker(info, self)
        worker.progress.connect(self._on_download_progress)
        worker.done.connect(self._on_download_done)
        worker.failed.connect(lambda msg: self._on_download_failed(msg, info))
        self._progress.canceled.connect(worker.cancel)
        self._download_worker = worker
        worker.start()

    def _on_download_progress(self, done, total):
        self._progress.update_progress(done, total)

    def _on_download_done(self, path):
        self._progress.close()
        QMessageBox.information(self, "Update ready", "The update is downloaded. The installer will run and the app will restart.")
        try:
            updater.apply_update(path)
        except Exception as e:
            QMessageBox.warning(self, "Update failed", f"{e}\n\nPlease download it from the release page instead.")
            return
        self._exit_app()

    def _on_download_failed(self, msg, info):
        self._progress.close()
        if msg == "Cancelled":
            return
        QMessageBox.warning(self, "Update failed", f"{msg}\n\nOpening the download page instead.")
        QDesktopServices.openUrl(QUrl(info["page"]))

    # ---------------- system tray ----------------

    def _setup_tray(self):
        self.tray_icon = QSystemTrayIcon(self.app_icon, self)
        self.tray_icon.setToolTip("Print Cost Calculator"
                                  + ("" if getattr(sys, "frozen", False) else " [DEV]"))

        menu = QMenu()
        open_action = QAction("Open", self)
        open_action.triggered.connect(self._show_from_tray)
        update_action = QAction("Check for updates", self)
        update_action.triggered.connect(lambda checked=False: self._start_update_check(manual=True))
        exit_action = QAction("Exit", self)
        exit_action.triggered.connect(self._exit_app)
        menu.addAction(open_action)
        menu.addAction(update_action)
        menu.addAction(exit_action)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_from_tray()

    def _show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _exit_app(self):
        self.tray_icon.hide()
        QApplication.instance().exit(0)

    def stop_workers(self):
        """Keep Qt objects and temporary PDFs alive until their workers are done."""
        self._update_timer.stop()
        if self._download_worker is not None:
            self._download_worker.cancel()
        self.calc_tab._reset_document_work()
        for worker in list(self.calc_tab._workers) + self.findChildren(QThread):
            if worker.isRunning():
                worker.wait()

    def handle_second_launch(self, path):
        self._show_from_tray()
        if path:
            self.calc_tab.load_file(path, auto_calculate=True)

    def closeEvent(self, event):
        event.ignore()
        self.hide()


def _apply_auto_scale():
    try:
        from printcost.core import pricing
        choice = str(pricing.load_settings().get("ui_scale", "auto"))
    except Exception:
        choice = "auto"
    if choice != "auto":
        try:
            os.environ["QT_SCALE_FACTOR"] = f"{float(choice):.2f}"
            return
        except ValueError:
            pass
    if os.environ.get("QT_SCALE_FACTOR") or not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        old = None
        try:
            user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            old = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass
        rect = wintypes.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        try:
            user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            user32.MonitorFromPoint.restype = ctypes.c_void_p
            hmon = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
            dx, dy = ctypes.c_uint(), ctypes.c_uint()
            ctypes.windll.shcore.GetDpiForMonitor(ctypes.c_void_p(hmon), 0, ctypes.byref(dx), ctypes.byref(dy))
            dpi = dx.value or 96
        except Exception:
            dpi = 96
        if old:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
        k = dpi / 96
        avail_w = (rect.right - rect.left) / k
        avail_h = (rect.bottom - rect.top) / k
        f = min(1.0, avail_w / 960, avail_h / 970)
        if f < 0.98:
            os.environ["QT_SCALE_FACTOR"] = f"{max(f, 0.55):.2f}"
    except Exception:
        import traceback
        traceback.print_exc()


def main():
    global pricing, autostart, updater, is_libreoffice_available, cleanup_temp_dirs, cleanup_old_temp_dirs, CalculateTab, SettingsTab, SalesTab
    _apply_auto_scale()
    app = QApplication(sys.argv)
    app.setApplicationName("Print Cost Calculator")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    focus = NumericFocus(app)
    app.installEventFilter(focus)

    args = sys.argv[1:]
    start_minimized = "--minimized" in args
    if start_minimized:
        args.remove("--minimized")
    quit_running = "--quit" in args
    if quit_running:
        args.remove("--quit")
    initial_file = os.path.abspath(args[0]) if args else None

    from printcost.core import single_instance
    if quit_running:
        single_instance.request_quit()
        return
    if single_instance.hand_over(initial_file, quiet=start_minimized):
        return

    splash = None
    if not start_minimized:
        splash = make_splash()
        splash.show()
    try:
        import pyi_splash
        pyi_splash.close()
    except ImportError:
        pass

    def step(text):
        if splash:
            splash.showMessage(text, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, QColor(MUTED))
        app.processEvents()

    step("Loading libraries...")
    from printcost.core import pricing
    from printcost.core import autostart
    from printcost.core import updater
    from printcost.core.analyzer import is_libreoffice_available, cleanup_temp_dirs, cleanup_old_temp_dirs
    step("Loading interface...")
    from printcost.ui.calculate_tab import CalculateTab
    from printcost.ui.settings_tab import SettingsTab
    from printcost.ui.sales_tab import SalesTab

    cleanup_old_temp_dirs()
    import threading
    from printcost.core import history
    threading.Thread(target=history.cleanup, daemon=True).start()
    step("Starting...")
    window = MainWindow(initial_file=initial_file, auto_calculate=bool(initial_file))
    instance = single_instance.InstanceServer(app)
    if instance.listen():
        instance.activate.connect(window.handle_second_launch)
        instance.quit_requested.connect(window._exit_app)

    def shutdown():
        # Drain workers and dispose of the window while Qt can still process
        # deferred deletions, before Python starts tearing down signal handlers.
        app.removeEventFilter(focus)
        window.stop_workers()
        instance.close()
        window.deleteLater()
        cleanup_temp_dirs()

    app.aboutToQuit.connect(shutdown)
    if not start_minimized:
        window.show()
        splash.finish(window)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()

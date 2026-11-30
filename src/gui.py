# pyright: reportAttributeAccessIssue=false
import copy
import os
import platform
import subprocess
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Any, ClassVar

from PyQt6.QtCore import (
    QByteArray,
    QEvent,
    QFileInfo,
    QObject,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QFontDatabase,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPixmap,
    QTextCharFormat,
)
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtSvgWidgets import QSvgWidget
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileIconProvider,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QSystemTrayIcon,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .activation import (
    activate_from_url,
    activate_with_key,
    apply_remote_validation,
    deactivate_license,
    license_needs_recovery,
    register_url_scheme,
    validate_license_remote,
)
from .app_version import check_for_updates, download_update
from .autostart import set_launch_at_login
from .cache_cleanup import cleanup_cache, local_storage_usage
from .generic_editing import _debug_log, get_generic_editor, normalize_selection_text
from .licensing import (
    ensure_trial_started,
    get_access_status,
    get_license_info,
    get_trial_status,
    is_licensed,
    record_proofread_usage,
)
from .live_overlay import apply_nonactivating_panel
from .live_preview import (
    DEFAULT_MAX_CHARS,
    MAX_MAX_CHARS,
    MIN_MAX_CHARS,
)
from .local_model import (
    MODEL_CATALOG,
    DownloadCancelledError,
    detect_hardware,
    ensure_local_model,
    get_model,
    is_model_installed,
    local_server_info,
    recommend_model,
    remove_model,
    resolve_model_id,
    start_local_server,
    stop_local_server,
)
from .logic import (
    COMMENT_BOX_SKIPPED_STATUS,
    COMMENT_SKIPPED_STATUS,
    STORY_SKIPPED_STATUS,
    TABLE_SKIPPED_STATUS,
    TaskCancelledError,
    _find_protected_spans,
    apply_corrections_with_diff,
    polish_selection_once,
    proofread_selection_once,
    test_provider_connection,
)
from .settings import (
    APP_NAME,
    APP_VERSION,
    COMPANY_NAME,
    LOCAL_MODEL_PROVIDER,
    PRODUCT_URL,
    PROVIDERS,
    PURCHASE_URL,
    SUPPORT_EMAIL,
    get_app_support_dir,
    note_launch_version,
    reset_user_settings,
    resource_path,
    save_runtime_settings,
)
from .sound import play_start_sound
from .ui_theme import (
    SHELL_BORDER_LIGHT,
    SHELL_PRIMARY,
    SHELL_PRIMARY_FG,
    SHELL_TEXT_MUTED,
    settings_stylesheet,
)
from .word_integration import get_word_integration

# The Live Check tab lists installed apps with their real icons. Scanning the
# Applications folders and asking macOS for icons costs a few hundred
# milliseconds (measured 2026-10-08) and both answers are stable while the app
# runs, so they are cached here instead of being paid on every Settings open.
_APP_LIST_CACHE: tuple[float, list[dict[str, Any]]] | None = None
APP_LIST_CACHE_S = 300.0
_APP_ICON_CACHE: dict[str, QIcon] = {}
APP_ICON_CACHE_MAX = 256


def _ui_font(size: int, weight: QFont.Weight | None = None) -> QFont:
    """Return the platform default font at the requested size/weight."""
    font = QFont()
    font.setPointSize(size)
    if weight is not None:
        font.setWeight(weight)
    return font


def _mono_font(size: int = 12) -> QFont:
    """Return the platform's fixed-width font."""
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setPointSize(size)
    return font


# How long a background worker may hold up the exit. Quitting must be visible:
# waiting a minute for a stalled model download looked like the app ignoring
# the Quit, and the user pressed it again.
WORKER_QUIT_GRACE_MS = 1500

# Clicking one of the floating helpers (the suggestion card, the pill, the
# Undo button) activates ByteProof on macOS even though the helper never takes
# focus. For this long after such a touch the activation is treated as ours:
# the hidden main window stays in the menu bar instead of popping up over the
# document. Long enough to cover a click, the preview, the apply and the
# result pill; short enough that a Dock click a moment later still opens the
# window.
HELPER_ACTIVATION_GRACE_S = 8.0


class AppNameLineEdit(QLineEdit):
    """A line edit that accepts an application dropped from Finder/Dock."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: Any) -> None:  # pyright: ignore[reportAny]
        try:
            if event.mimeData().hasUrls():
                event.acceptProposedAction()
            else:
                super().dragEnterEvent(event)

        except Exception as exc:  # see the note above
            print(f"ByteProof: dragEnterEvent failed: {exc}")
    def dropEvent(self, event: Any) -> None:  # pyright: ignore[reportAny]
        try:
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                if not path:
                    continue
                base = os.path.basename(path)
                base = base.removesuffix(".app")
                if base:
                    self.setText(base)
                    return
            super().dropEvent(event)


        except Exception as exc:  # see the note above
            print(f"ByteProof: dropEvent failed: {exc}")
# The Automation list shows whole trigger cards: room for three rows before it
# starts scrolling, and never taller than four so the card (and its action
# footer) always fits the settings page without the page itself scrolling.
AUTOMATION_LIST_MIN_HEIGHT = 204
AUTOMATION_LIST_MAX_ROWS = 4


class AutomationRuleCard(QWidget):
    """A compact trigger card used in the Automation settings page."""

    def __init__(
        self,
        source: str,
        context: str,
        icon: QIcon,
        value_label: str,
        type_label: str,
        select_callback: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.source = source
        self._select_callback = select_callback
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("AutomationRuleCard")
        self._apply_selected_style(False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(13)

        icon_label = QLabel()
        icon_label.setFixedSize(34, 34)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if not icon.isNull():
            icon_label.setPixmap(
                icon.pixmap(QSize(32, 32), QIcon.Mode.Normal, QIcon.State.On)
            )
        else:
            icon_label.setText("·")
            icon_label.setObjectName("SettingsHint")
        layout.addWidget(icon_label)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        value_lbl = QLabel(value_label)
        value_lbl.setObjectName("SettingsRowTitle")
        type_lbl = QLabel(type_label)
        type_lbl.setObjectName("SettingsHint")
        text_col.addWidget(value_lbl)
        text_col.addWidget(type_lbl)
        layout.addLayout(text_col, 1)

        self.context_combo = QComboBox()
        contexts = [
            "Email Editing",
            "General Editing",
            "PhD Thesis Chapter",
            "Academic Journal (Top-Tier)",
        ]
        self.context_combo.addItems(contexts)
        index = self.context_combo.findText(context)
        if index < 0:
            self.context_combo.addItem(context)
            index = self.context_combo.count() - 1
        self.context_combo.setCurrentIndex(index)
        self.context_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(self.context_combo)

        self.installEventFilter(self)
        for child in self.findChildren(QWidget):
            child.installEventFilter(self)

    def _apply_selected_style(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        restyle(self)

    def eventFilter(self, obj: Any, event: Any) -> bool:  # pyright: ignore[reportAny]
        try:
            if (
                event.type() == QEvent.Type.MouseButtonPress
                and self._select_callback is not None
            ):
                self._select_callback()
            return super().eventFilter(obj, event)


        except Exception as exc:  # see the note above
            print(f"ByteProof: eventFilter failed: {exc}")
            return False
def model_size_label(model: dict[str, Any]) -> str:
    return f"{model['size_bytes'] / (1024 ** 3):.1f} GB"


def _format_bytes(size: int) -> str:
    """Format a byte count as a human-readable size (e.g. 1.24 GB)."""
    size = max(0, int(size))
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024
        if value < 1024 or unit == "TB":
            return f"{value:.2f} {unit}"
    return f"{value:.2f} TB"


def open_purchase_url(parent: QWidget | None = None) -> None:
    """Open the ByteProof purchase page (Stripe checkout)."""
    purchase_url = PURCHASE_URL
    if "REPLACE_WITH" in purchase_url:
        QMessageBox.information(
            parent,
            "Purchases Coming Soon",
            "ByteProof payments are being set up.\n\n"
            "Until then, please contact ByteMind Ltd at bytemind.nz@gmail.com "
            "if you would like to purchase a license.",
        )
    else:
        webbrowser.open(purchase_url)


def already_paid_label() -> str:
    """Button label for activating a purchased license key."""
    return "Already Paid? Activate with License Key"


def activation_prompt() -> tuple[str, str]:
    """Dialog title/prompt for activating a license key."""
    return (
        "Activate with License Key",
        (
            "Paste the license key from your purchase receipt email.\n\n"
            "The key starts with \"BYTP-\" and looks like "
            "BYTP-XXXX-XXXX-XXXX-XXXX.\n"
            "Your email address is not the key — enter the key itself."
        ),
    )


def evaluate_apply_verification(
    original: str,
    corrected: str,
    after: str,
) -> tuple[bool, str]:
    """Decide whether a pasted result should be treated as applied.

    Apps like Outlook and Mail often reformat text on paste (smart quotes,
    spacing, etc.), so a perfect read-back match is not required. Only an
    unchanged original selection counts as a failed paste.
    """
    normalized_after = normalize_selection_text(after)
    normalized_corrected = normalize_selection_text(corrected)
    normalized_original = normalize_selection_text(original)
    if normalized_after == normalized_corrected:
        return True, ""
    if normalized_after == normalized_original:
        return False, "ORIGINAL_STILL_SELECTED"
    return True, ""


def is_update_dismissed(remote_version: str, settings: dict[str, Any]) -> bool:
    """True when the user already dismissed this exact update version."""
    return bool(remote_version) and settings.get("general", {}).get("skipped_update_version") == remote_version


def live_check_platform_supported() -> bool:
    """Whether this platform has a way to read another app's selection.

    macOS reads every app through Accessibility and AppleScript; Windows
    reads Microsoft Word through COM automation. Everywhere else Live Check
    has no reader, so its settings page stays disabled.
    """
    return platform.system() in ("Darwin", "Windows")


def installed_app_bundle_path(app_name: str = APP_NAME) -> str:
    """The ByteProof bundle an update should replace.

    Prefer the running bundle when it lives somewhere stable. A bundle
    running straight from a mounted DMG, or from App Translocation's
    read-only copy, is skipped: replacing those either fails or leaves the
    real install untouched.
    """
    running = ""
    try:
        from AppKit import NSBundle

        candidate = str(NSBundle.mainBundle().bundlePath())
        if candidate.endswith(".app"):
            running = candidate
    except Exception:
        running = ""
    if running and not running.startswith("/Volumes/") and "AppTranslocation" not in running:
        return running
    for path in (
        os.path.join("/Applications", f"{app_name}.app"),
        os.path.join(os.path.expanduser("~"), "Applications", f"{app_name}.app"),
    ):
        if os.path.isdir(path):
            return path
    return os.path.join("/Applications", f"{app_name}.app")


class LiveAppsList(QListWidget):
    """The Live Check app list: one full-width widget per row.

    Rows are real widgets (checkbox, icon, name, delete), and the item holds
    only data. The size hint has to follow the viewport, otherwise Qt lays the
    row widget out inside the item's decoration area - which is what drew the
    item's own text and checkbox *underneath* the row widget and turned the
    list into overlapping text.
    """

    ROW_HEIGHT = 40

    def refresh_row_widths(self) -> None:
        width = self.viewport().width()
        for index in range(self.count()):
            item = self.item(index)
            if item is not None and item.sizeHint().width() != width:
                item.setSizeHint(QSize(width, self.ROW_HEIGHT))

    def resizeEvent(self, event: Any) -> None:  # pyright: ignore[reportAny]
        try:
            super().resizeEvent(event)
            self.refresh_row_widths()


        except Exception as exc:  # see the note above
            print(f"ByteProof: resizeEvent failed: {exc}")
class BlankRowDelegate(QStyledItemDelegate):
    """Paint nothing for an item: its row widget is the whole visual."""

    def paint(self, painter: Any, option: Any, index: Any) -> None:  # pyright: ignore[reportAny]
        return


class WaveformBars(QWidget):
    """Animated recorder-style equalizer bars (like a mini voice recorder)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 18)
        self._phase = 0
        self._color = QColor("#F59E0B")
        self._timer = QTimer(self)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._phase = 0
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def _tick(self) -> None:
        self._phase += 1
        self.update()

    def paintEvent(self, a0: Any) -> None:  # pyright: ignore[reportAny]
        import math

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        count = 5
        gap = 3
        bar_w = (self.width() - gap * (count - 1)) / count
        for i in range(count):
            phase = (self._phase * 0.9 + i * 0.9) % (math.pi * 2)
            height = 5 + int(abs(math.sin(phase)) * (self.height() - 5))
            x = i * (bar_w + gap)
            y = (self.height() - height) / 2
            painter.drawRoundedRect(QRectF(x, y, bar_w, height), 1.5, 1.5)


class ToastNotification(QFrame):
    """VoiceInk-style dynamic-island pill shown while proofreading.

    While a task runs it is a black capsule near the bottom-centre of the
    screen with animated equalizer bars, live status text, and a running
    timer. When the task finishes it switches to a green/red/amber result
    state and fades away automatically.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ToastNotification")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet(
            "#ToastNotification { background: transparent; border: none; }"
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(10)

        self.waveform = WaveformBars()
        layout.addWidget(self.waveform)

        self.dot = QLabel()
        self.dot.setFixedSize(12, 12)
        self.dot.setStyleSheet("border-radius: 6px; background-color: #F59E0B;")
        layout.addWidget(self.dot)
        self.dot.hide()

        self.label = QLabel()
        self.label.setStyleSheet(
            "color: #FFFFFF; font-size: 14px; font-weight: 600; background: transparent;"
        )
        layout.addWidget(self.label)

        self.time_label = QLabel("0:00")
        self.time_label.setStyleSheet(
            "color: rgba(255, 255, 255, 200); font-size: 13px; "
            "font-family: Menlo, Consolas, monospace; background: transparent;"
        )
        layout.addWidget(self.time_label)
        self.time_label.hide()

        self.setWindowOpacity(0.0)
        self._fade_animation: QPropertyAnimation | None = None
        self._elapsed = 0
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)
        self._processing = False
        # Same as the suggestion card: a click on the pill must not activate
        # ByteProof and drag the hidden main window out of the menu bar.
        apply_nonactivating_panel(self)

    def paintEvent(self, a0: Any) -> None:  # pyright: ignore[reportAny]
        """Paint a fully opaque black capsule (dynamic-island style).

        The custom paint guarantees the black backdrop renders even on macOS,
        where the stylesheet background on a translucent top-level window can
        be dropped. Child labels stay transparent so only the capsule shows.
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2.0

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 238))
        painter.drawRoundedRect(rect, radius, radius)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QColor(255, 255, 255, 46))
        painter.drawRoundedRect(
            rect.adjusted(0.5, 0.5, -0.5, -0.5),
            radius,
            radius,
        )

    def is_processing(self) -> bool:
        return self._processing

    def update_message(self, message: str) -> None:
        """Update the pill text while a task is running."""
        self.label.setText(message)
        self.adjustSize()
        self._position_on_screen()

    def show_processing(self, message: str, pulse_color: str = "#F59E0B") -> None:
        """Show the recorder-style pill; stays visible until complete()."""
        self._processing = True
        self._elapsed = 0
        self.label.setText(message)
        self.dot.hide()
        self.time_label.setText("0:00")
        self.time_label.show()
        self.waveform.set_color(pulse_color)
        self.waveform.show()
        self.waveform.start()
        self._elapsed_timer.start()
        self._show_pill()

    def _tick_elapsed(self) -> None:
        self._elapsed += 1
        minutes, seconds = divmod(self._elapsed, 60)
        self.time_label.setText(f"{minutes}:{seconds:02d}")

    def complete(
        self,
        message: str,
        kind: str = "success",
        duration_ms: int = 3000,
    ) -> None:
        """Switch to a finished state (green/amber/red dot) and auto-hide."""
        self._processing = False
        self.waveform.stop()
        self.waveform.hide()
        self._elapsed_timer.stop()
        self.time_label.hide()
        self.dot.show()
        if kind == "error":
            self.dot.setStyleSheet("border-radius: 6px; background-color: #F87171;")
        elif kind == "warning":
            self.dot.setStyleSheet("border-radius: 6px; background-color: #F59E0B;")
        else:
            self.dot.setStyleSheet("border-radius: 6px; background-color: #4ADE80;")
        self.label.setText(message)
        self.adjustSize()
        self._position_on_screen()
        self.setWindowOpacity(1.0)
        self.show()
        self._raise_native()
        self._hide_timer.start(duration_ms)

    def show_message(
        self,
        message: str,
        kind: str = "success",
        duration_ms: int = 3000,
    ) -> None:
        self.complete(message, kind=kind, duration_ms=duration_ms)

    def _show_pill(self) -> None:
        self.adjustSize()
        self._position_on_screen()
        self.setWindowOpacity(0.0)
        self.show()
        self._raise_native()
        self._fade_in()
        # Safety net: if the fade animation is interrupted or unsupported,
        # force the pill fully visible shortly after it appears.
        QTimer.singleShot(250, self._ensure_opaque)

    def _ensure_opaque(self) -> None:
        if self.isVisible() and self.windowOpacity() < 0.5:
            self.setWindowOpacity(1.0)

    def _raise_native(self) -> None:
        """Raise the pill above other windows without stealing focus (macOS)."""
        if platform.system() != "Darwin":
            return
        app = QApplication.instance()
        if app is not None and "offscreen" in app.platformName():
            # No window server to talk to: winId()/orderFrontRegardless() block
            # or fail there, which hung the test suite on a headless runner.
            return
        try:
            import ctypes

            from AppKit import NSFloatingWindowLevel
            from objc import objc_object

            win_id = int(self.winId())
            if not win_id:
                return
            ns_view = objc_object(ctypes.c_void_p(win_id))
            ns_window = ns_view.window()
            if ns_window is None:
                return
            ns_window.setLevel_(NSFloatingWindowLevel)
            ns_window.orderFrontRegardless()
        except Exception:
            # Fallback: Qt's normal raise (may briefly activate, but the pill
            # still appears instead of being invisible).
            try:
                self.raise_()
            except Exception:
                pass

    def _position_on_screen(self) -> None:
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if screen is None:
            self.move(100, 80)
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        # Bottom-centre placement, just above the Dock / screen edge.
        y = geo.bottom() - self.height() - 36
        # Keep the banner fully on screen for unusual display setups.
        x = max(geo.x() + 8, min(x, geo.x() + geo.width() - self.width() - 8))
        y = max(geo.y() + 8, min(y, geo.bottom() - self.height() - 8))
        self.move(x, y)

    def _stop_animation(self) -> None:
        if self._fade_animation is not None:
            self._fade_animation.stop()
            self._fade_animation = None

    def _fade_in(self) -> None:
        self._stop_animation()
        self._fade_animation = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_animation.setDuration(180)
        self._fade_animation.setStartValue(0.0)
        self._fade_animation.setEndValue(1.0)
        self._fade_animation.start()

    def _fade_out(self) -> None:
        self._stop_animation()
        self._fade_animation = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_animation.setDuration(350)
        self._fade_animation.setStartValue(self.windowOpacity())
        self._fade_animation.setEndValue(0.0)
        self._fade_animation.finished.connect(self.hide)
        self._fade_animation.start()


class WorkerSignals(QObject):
    status: pyqtSignal = pyqtSignal(str) # pyright: ignore[reportAny]
    result: pyqtSignal = pyqtSignal(str, str, str, str, int) # pyright: ignore[reportAny]
    finished: pyqtSignal = pyqtSignal() # pyright: ignore[reportAny]
    error: pyqtSignal = pyqtSignal(str) # pyright: ignore[reportAny]
    cancelled: pyqtSignal = pyqtSignal(str) # pyright: ignore[reportAny]

class SingleProofreadWorker(QThread):
    max_tokens: int
    settings: dict[str, Any]
    mode: str
    generic_target: dict[str, Any]
    signals: WorkerSignals

    def __init__(
        self,
        max_tokens: int,
        settings: dict[str, Any],
        mode: str = "word",
        generic_target: dict[str, Any] | None = None,
        activate_target: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> None:
        super().__init__()
        self.max_tokens = max_tokens
        self.settings = settings
        self.mode = mode
        self.generic_target = generic_target or {}
        self.activate_target = activate_target
        self.cancel_event = cancel_event or threading.Event()
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            if self.mode == "generic":
                # No status is emitted before reading: the pill must never
                # appear before the selection is captured, or it can steal
                # focus from Mail/Outlook and break the copy. polish_selection_once
                # emits "Polishing N characters from X…" only after reading.
                status, original, corrected, comment, review_start = polish_selection_once(
                    self.max_tokens,
                    self.settings,
                    self.generic_target,
                    status_callback=self.signals.status.emit,
                    activate_target=self.activate_target,
                    cancel_event=self.cancel_event,
                )
            else:
                provider_name = self.settings.get("active_provider", "")
                provider_info = PROVIDERS.get(provider_name, {})
                if provider_info.get("is_local"):
                    self.signals.status.emit("Preparing local AI…")
                else:
                    self.signals.status.emit("Proofreading…")
                status, original, corrected, comment, review_start = proofread_selection_once(
                    self.max_tokens,
                    self.settings,
                    cancel_event=self.cancel_event,
                )
            self.signals.result.emit(
                status,
                original if original else "",
                corrected if corrected else "",
                comment if comment else "",
                review_start if review_start else 0,
            )
        except TaskCancelledError:
            self.signals.cancelled.emit("Task cancelled.")
        except Exception as e:
            self.signals.error.emit(str(e))
        finally:
            self.signals.finished.emit()

    @staticmethod
    def _is_self_target(target: dict[str, Any]) -> bool:
        """True when the frontmost app is ByteProof itself (e.g., button click)."""
        if target.get("pid") and target.get("pid") == os.getpid():
            return True
        name = str(target.get("name", "")).lower()
        bundle = str(target.get("bundle_id", "")).lower()
        exe = str(target.get("exe", "")).lower()
        return "byteproof" in name or "bytemind" in bundle or "byteproof" in exe


class UpdateCheckWorker(QThread):
    found = pyqtSignal(bool, object)  # pyright: ignore[reportAny]

    def __init__(self, current_version: str) -> None:
        super().__init__()
        self.current_version = current_version

    def run(self) -> None:
        try:
            update_available, version_info = check_for_updates(self.current_version)
            self.found.emit(bool(update_available), version_info)
        except Exception:
            self.found.emit(False, None)


class UpdateDownloadWorker(QThread):
    finished_download = pyqtSignal(str)  # pyright: ignore[reportAny]
    progress = pyqtSignal(int, int)  # pyright: ignore[reportAny]

    def __init__(self, version_info: dict[str, Any], downloads_dir: str) -> None:
        super().__init__()
        self.version_info = version_info
        self.downloads_dir = downloads_dir

    def run(self) -> None:
        try:
            path = download_update(
                self.version_info,
                self.downloads_dir,
                progress_callback=lambda done, total: self.progress.emit(done, total),
            )
            self.finished_download.emit(path or "")
        except Exception:
            self.finished_download.emit("")


class ConnectionTestWorker(QThread):
    result = pyqtSignal(bool, str)  # pyright: ignore[reportAny]

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        provider_name: str,
    ) -> None:
        super().__init__()
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.provider_name = provider_name

    def run(self) -> None:
        ok, message = test_provider_connection(
            self.api_key,
            self.base_url,
            self.model,
            self.provider_name,
        )
        self.result.emit(ok, message)


class LocalModelDownloadWorker(QThread):
    progress = pyqtSignal(int, int, str)  # pyright: ignore[reportAny]
    done = pyqtSignal(str)  # pyright: ignore[reportAny]
    failed = pyqtSignal(str)  # pyright: ignore[reportAny]
    cancelled = pyqtSignal()  # pyright: ignore[reportAny]

    def __init__(self, model_id: str) -> None:
        super().__init__()
        self.model_id = model_id
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            ensure_local_model(
                self.model_id,
                progress_callback=lambda done, total, stage: self.progress.emit(
                    done, total, stage
                ),
                cancel_event=self.cancel_event,
            )
            self.done.emit(self.model_id)
        except DownloadCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class LocalServerWorker(QThread):
    progress = pyqtSignal(int, int, str)  # pyright: ignore[reportAny]
    result = pyqtSignal(bool, str)  # pyright: ignore[reportAny]
    cancelled = pyqtSignal()  # pyright: ignore[reportAny]

    def __init__(self, model_id: str | None, action: str) -> None:
        super().__init__()
        self.model_id = model_id
        self.action = action
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            if self.action == "start":
                start_local_server(
                    self.model_id,
                    progress_callback=lambda done, total, stage: self.progress.emit(
                        done, total, stage
                    ),
                    cancel_event=self.cancel_event,
                )
                info = local_server_info()
                self.result.emit(
                    True,
                    f"Local model server is running at {info.get('base_url')}.",
                )
            else:
                stop_local_server()
                self.result.emit(True, "Local model server stopped.")
        except DownloadCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.result.emit(False, str(exc))


class GenericApplyWorker(QThread):
    done = pyqtSignal(bool, str)  # pyright: ignore[reportAny]

    def __init__(
        self,
        original: str,
        corrected: str,
        target: dict[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> None:
        super().__init__()
        self.original = original
        self.corrected = corrected
        self.target = target
        self.cancel_event = cancel_event or threading.Event()

    def run(self) -> None:
        app_name = self.target.get("name") or "the app"
        try:
            editor = get_generic_editor()
            editor.activate(self.target)
            time.sleep(0.25)
            if self.cancel_event.is_set():
                self.done.emit(False, "Task cancelled.")
                return
            # Verify with at most one keystroke so a failed copy cannot produce
            # repeated system beeps.
            current = editor.get_selection_light(self.target)
            if normalize_selection_text(current) != normalize_selection_text(self.original):
                self.done.emit(
                    False,
                    "The selection changed while proofreading, so ByteProof did "
                    "not apply the text.",
                )
                return

            ok, message = editor.replace_selection(self.target, self.corrected)
            proved_by_copy = False
            if not ok:
                # "Could not confirm the paste" is not proof the paste failed:
                # Mail and the new Outlook expose no trustworthy Accessibility
                # text for their composers, so a landed write can read back as
                # stale or unrelated text (owner log, 2026-09-29). A real copy
                # of the selection is the trustworthy evidence - the same rule
                # the live apply uses - and it never pastes again.
                from .generic_editing import _debug_log, copy_verified_paste

                proved_by_copy = copy_verified_paste(self.target, self.corrected)
                if proved_by_copy:
                    _debug_log(
                        "APPLY: Accessibility could not confirm the paste; a "
                        "copy of the selection proves it landed"
                    )
                    ok = True
            if not ok:
                self.done.emit(False, message or "Could not apply the text.")
                return

            # Verify the paste read-only (no keystrokes), so the system never
            # plays error beeps after editing. A copy already proved the write
            # for the surfaces whose Accessibility reads cannot (above), and
            # that proof outranks this weaker read.
            time.sleep(0.4)
            if self.cancel_event.is_set():
                self.done.emit(False, "Task cancelled.")
                return
            if proved_by_copy:
                ok_verify = True
            else:
                after = editor.get_selection_ax_only(self.target)
                ok_verify, _ = evaluate_apply_verification(
                    self.original,
                    self.corrected,
                    after,
                )
            if ok_verify:
                self.done.emit(
                    True,
                    f"Applied to {app_name}. Press Cmd/Ctrl+Z to undo.",
                )
            else:
                self.done.emit(
                    False,
                    f"Could not apply to {app_name}. The original selection is "
                    "still in place — please try again.",
                )
        except Exception as e:
            self.done.emit(False, str(e))


class ActivationWorker(QThread):
    done = pyqtSignal(bool, str)  # pyright: ignore[reportAny]

    def __init__(self, kind: str, value: str) -> None:
        super().__init__()
        self.kind = kind
        self.value = value

    def run(self) -> None:
        try:
            if self.kind == "url":
                result = activate_from_url(self.value)
            elif self.kind in ("email", "key"):
                result = activate_with_key(self.value)
            elif self.kind == "deactivate":
                result = deactivate_license()
            else:
                result = {"ok": False, "error": "Unknown activation type."}
            if result.get("ok"):
                self.done.emit(
                    True,
                    result.get("email")
                    or result.get("key_display")
                    or "License activated.",
                )
            else:
                self.done.emit(False, result.get("error") or "Activation failed.")
        except Exception as e:
            self.done.emit(False, str(e))


class LicenseValidationWorker(QThread):
    done = pyqtSignal(dict)  # pyright: ignore[reportAny]

    def run(self) -> None:
        try:
            result = validate_license_remote()
        except Exception as e:
            result = {"ok": False, "error": str(e)}
        self.done.emit(result)


class PortalLinkWorker(QThread):
    """Ask the license service to email a portal (magic) link."""

    done = pyqtSignal(bool, str)  # pyright: ignore[reportAny]

    def __init__(self, email: str) -> None:
        super().__init__()
        self.email = email

    def run(self) -> None:
        from .license_api import request_portal_link

        try:
            result = request_portal_link(self.email)
            self.done.emit(
                True,
                str(
                    result.get("message")
                    or "Check your email for the license portal link."
                ),
            )
        except Exception as exc:
            self.done.emit(False, str(exc))


class CacheCleanupWorker(QThread):
    done = pyqtSignal(dict)  # pyright: ignore[reportAny]

    def __init__(self, active_model_id: str | None = None) -> None:
        super().__init__()
        self.active_model_id = active_model_id

    def run(self) -> None:
        try:
            result = cleanup_cache(self.active_model_id)
        except Exception as e:
            result = {"error": str(e)}
        self.done.emit(result)


class UpdateDialog(QDialog):
    """Polished, properly sized update prompt with branded buttons."""

    def __init__(
        self,
        current_version: str,
        new_version: str,
        release_date: str,
        release_notes: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Update Available")
        self.setModal(True)
        self.setMinimumWidth(440)
        self.result_action = "remind"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 24, 26, 22)
        layout.setSpacing(12)

        title = QLabel(f"{APP_NAME} {new_version} is available")
        title.setStyleSheet("font-size: 19px; font-weight: 700; color: #1A3A2A;")
        layout.addWidget(title)

        subtitle = QLabel(
            f"You're using {APP_NAME} {current_version}."
            + (f" Released {release_date}." if release_date else "")
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #57534E; font-size: 13px;")
        layout.addWidget(subtitle)

        if release_notes:
            notes = QTextEdit()
            notes.setReadOnly(True)
            notes.setPlainText(release_notes)
            notes.setFixedHeight(130)
            notes.setStyleSheet(
                "QTextEdit { background-color: #FFFFFF; border: 1px solid #E8E4E0; "
                "border-radius: 12px; padding: 12px; color: #44403C; "
                "font-size: 13px; selection-background-color: #D6E4DB; }"
            )
            layout.addWidget(notes)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.setContentsMargins(0, 8, 0, 0)

        remind_btn = QPushButton("Remind Me Later")
        remind_btn.setMinimumSize(150, 40)
        remind_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remind_btn.clicked.connect(lambda: self._finish("remind"))
        buttons.addWidget(remind_btn)

        buttons.addStretch()

        download_btn = QPushButton("Download and Install")
        download_btn.setMinimumSize(170, 40)
        download_btn.setDefault(True)
        download_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        download_btn.clicked.connect(lambda: self._finish("download"))
        buttons.addWidget(download_btn)

        layout.addLayout(buttons)

        self.adjustSize()

    def _finish(self, action: str) -> None:
        self.result_action = action
        self.accept()


def restyle(widget: QWidget) -> None:
    """Re-run the sheet after a role or state change on a live widget."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def tone(widget: QWidget, kind: str) -> None:
    """Colour a label by state, from the single set of state colours."""
    widget.setProperty("kind", kind)
    restyle(widget)


def settings_icon(name: str, size: int = 16) -> QIcon:
    """A sidebar glyph rendered twice, so it reads on the selected green pill.

    Qt draws the selected-mode pixmap itself when the row is current, which is
    why both colours are baked in here instead of swapped by hand on every
    selection change.
    """
    icon = QIcon()
    for mode, colour in (
        (QIcon.Mode.Normal, SHELL_TEXT_MUTED),
        (QIcon.Mode.Selected, SHELL_PRIMARY_FG),
    ):
        pixmap = fitted_mark(name, colour, size, fill=0.88)
        if pixmap is not None:
            icon.addPixmap(pixmap, mode, QIcon.State.Off)
    return icon


def _screen_ratio() -> float:
    """The screen's device pixel ratio, so small marks stay sharp."""
    app = QApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    if screen is None:
        return 1.0
    try:
        return float(screen.devicePixelRatio())
    except Exception:
        return 1.0


def _tinted_pixmap(
    name: str,
    colour: str,
    size: int,
    ratio: float | None = None,
    folder: str = "assets",
) -> QPixmap | None:
    """Render one monochrome asset in a colour, or None when it is missing.

    Each glyph carries a single dark-green stroke, so recolouring the source
    string keeps one file per icon instead of one per icon per state.
    """
    path = resource_path(os.path.join(folder, name))
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
    except OSError:
        return None
    source = source.replace("#1A3A2A", colour).replace("#1a3a2a", colour)
    renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
    if not renderer.isValid():
        return None
    # Every glyph is drawn into a square box, so the box itself must not
    # reshape a mark that is not square: the renderer stretches its viewBox
    # to the painter by default, which turns the 40x24 toggles into blobs.
    renderer.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
    # Render at device resolution and declare the ratio: a 16px pixmap on a
    # Retina screen is a 16px pixmap stretched over 32 pixels, which is the
    # softness this used to have.
    scale = ratio if ratio else _screen_ratio()
    pixels = max(1, round(size * scale))
    pixmap = QPixmap(pixels, pixels)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(scale)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter)
    painter.end()
    return pixmap


def _ink_bounds(image: QImage) -> tuple[int, int, int, int] | None:
    """The rectangle the mark actually paints in, or None when it is empty."""
    left, top, right, bottom = image.width(), image.height(), -1, -1
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).alpha() > 8:
                left = min(left, x)
                right = max(right, x)
                top = min(top, y)
                bottom = max(bottom, y)
    if right < left or bottom < top:
        return None
    return left, top, right, bottom


def fitted_mark(
    name: str,
    colour: str,
    size: int,
    fill: float = 0.9,
    ratio: float | None = None,
    folder: str = "assets",
) -> QPixmap | None:
    """A drawn mark on a square canvas: cropped to ink, one optical size.

    Glyphs drawn on a shared grid still differ in how much of it they use - the
    rail had marks from 10px to 16px of ink in the same 16px box, two of them
    running off the canvas edge - which reads as uneven sizes down a list. Each
    mark is cropped to its own ink, scaled so its longest side matches the
    others, and centred, at the screen's resolution.
    """
    scale = ratio if ratio else _screen_ratio()
    pixels = max(1, round(size * scale))
    rendered = _tinted_pixmap(
        name, colour, max(64, pixels * 4), ratio=1.0, folder=folder
    )
    if rendered is None:
        return None
    image = rendered.toImage()
    bounds = _ink_bounds(image)
    if bounds is None:
        return None
    left, top, right, bottom = bounds
    source_width = right - left + 1
    source_height = bottom - top + 1

    canvas = QPixmap(pixels, pixels)
    canvas.fill(Qt.GlobalColor.transparent)
    canvas.setDevicePixelRatio(scale)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    # The painter works in points once the canvas carries a device pixel
    # ratio, so every number below is the logical size. Laying the mark out
    # in device pixels drew it at twice its box on a Retina screen, and the
    # canvas kept the top-left quarter of it: the rail, the identity mark and
    # the menu bar symbol all showed up as fragments.
    box = size * fill
    factor = box / max(source_width, source_height)
    target_width = source_width * factor
    target_height = source_height * factor
    painter.drawImage(
        QRectF(
            (size - target_width) / 2.0,
            (size - target_height) / 2.0,
            target_width,
            target_height,
        ),
        image,
        QRectF(left, top, source_width, source_height),
    )
    painter.end()
    return canvas


def menu_bar_icon(size: int = 18) -> QIcon:
    """The menu bar mark: square, sharp, and tinted by macOS.

    Handing macOS the 1024px app icon to shrink to 18px is what made the menu
    bar symbol read as a smudge; a 12x18 rectangle is what makes it look
    stretched. Menu bar items are template images the system tints itself, so
    the mark is drawn square at screen resolution and marked as a mask.
    """
    pixmap = fitted_mark("menubar.svg", "#000000", size, fill=0.82)
    if pixmap is None:
        return QIcon()
    icon = QIcon(pixmap)
    icon.setIsMask(True)
    return icon


def settings_page_header(title: str, blurb: str = "") -> QWidget:
    """One thing per screen: the title, and the reason the screen exists."""
    block = QWidget()
    layout = QVBoxLayout(block)
    layout.setContentsMargins(0, 0, 0, 4)
    layout.setSpacing(3)
    heading = QLabel(title)
    heading.setObjectName("SettingsTitle")
    layout.addWidget(heading)
    if blurb:
        subtitle = QLabel(blurb)
        subtitle.setObjectName("SettingsSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
    return block


def settings_section(title: str, first: bool = False) -> tuple[QWidget, QVBoxLayout]:
    """A flat section: a quiet micro heading over its rows, no card chrome.

    The group boxes this replaces drew a border inside a card inside a page,
    which is what made a long page read as nested boxes; a heading and the
    space above it separate sections well enough on their own.
    """
    block = QWidget()
    layout = QVBoxLayout(block)
    layout.setContentsMargins(0, 0 if first else 22, 0, 0)
    layout.setSpacing(0)
    heading = QLabel(title)
    heading.setObjectName("SettingsSectionLabel")
    layout.addWidget(heading)
    rows = QVBoxLayout()
    rows.setContentsMargins(0, 6, 0, 0)
    rows.setSpacing(0)
    layout.addLayout(rows)
    return block, rows


def settings_row(
    title: str,
    detail: str = "",
    control: QWidget | None = None,
    divider: bool = False,
    note: str = "",
    note_widget: QWidget | None = None,
) -> QWidget:
    """The row every setting shares: what it is on the left, control right.

    Why a setting behaves as it does belongs in the ⓘ tooltip beside its name,
    not in a second grey line under it. Two-line rows turned a page of settings
    into a wall of prose, and the reader who wants the reason can hover for it.
    A row that has state to report (a countdown, a download) passes note.
    """
    row = QWidget()
    row.setObjectName("SettingsRow")
    layout = QVBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    line = QWidget()
    line_layout = QHBoxLayout(line)
    line_layout.setContentsMargins(0, 10, 0, 10)
    line_layout.setSpacing(16)
    text = QVBoxLayout()
    text.setContentsMargins(0, 0, 0, 0)
    text.setSpacing(2)
    heading = QLabel(title)
    heading.setObjectName("SettingsRowTitle")
    heading.setWordWrap(True)
    text.addWidget(heading)
    if detail:
        row.setToolTip(detail)
    if note_widget is not None:
        text.addWidget(note_widget)
    elif note:
        note_label = QLabel(note)
        note_label.setObjectName("SettingsRowHelper")
        note_label.setWordWrap(True)
        text.addWidget(note_label)
    line_layout.addLayout(text, 1)
    if control is not None:
        line_layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
    layout.addWidget(line)
    if divider:
        rule = QFrame()
        rule.setObjectName("SettingsRowDivider")
        rule.setFixedHeight(1)
        layout.addWidget(rule)
    return row


def settings_toggle(
    title: str, detail: str = "", checked: bool = False
) -> tuple[QWidget, QCheckBox]:
    """A switch row: the checkbox holds the state, the row holds the words."""
    box = QCheckBox()
    box.setChecked(checked)
    row = settings_row(title, detail, box)
    row.setCursor(Qt.CursorShape.PointingHandCursor)
    row.mousePressEvent = lambda _event, target=box: target.toggle()
    return row, box





class SettingsDialog(QDialog):
    settings: dict[str, Any]
    sidebar: QListWidget
    pages: QStackedWidget
    button_box: QDialogButtonBox
    chk_launch_login: QCheckBox
    chk_keep_top: QCheckBox
    chk_keep_running: QCheckBox
    chk_menu_bar_only: QCheckBox
    btn_restore_defaults: QPushButton
    status_bar: QFrame
    status_glyph: QLabel
    status_text: QLabel
    chk_auto_apply: QCheckBox
    chk_live_preview: QCheckBox
    chk_live_local: QCheckBox
    chk_sound: QCheckBox
    open_hotkey_edit: QKeySequenceEdit
    proofread_hotkey_edit: QKeySequenceEdit
    version_label: QLabel
    update_check_btn: QPushButton
    temp_label: QLabel
    temp_slider: QSlider
    combo_spelling: QComboBox
    combo_style: QComboBox
    combo_comment: QComboBox
    comment_row: QWidget
    combo_context: QComboBox
    live_delay_slider: QSlider
    live_delay_label: QLabel
    live_max_chars_spin: QSpinBox
    chk_live_pointer_near: QCheckBox
    automation_enabled_check: QCheckBox
    automation_list: QListWidget
    automation_add_btn: QPushButton
    automation_remove_btn: QPushButton
    automation_reset_btn: QPushButton
    provider_buttons: dict[str, QPushButton]
    provider_status_labels: dict[str, QLabel]
    connect_page: QWidget | None
    local_page: QWidget | None
    general_page: QWidget | None
    automation_page: QWidget | None
    license_page: QWidget | None
    updates_page: QWidget | None
    local_model_cards: dict[str, dict[str, Any]]
    local_progress: QProgressBar
    local_status_label: QLabel
    local_engine_status: QLabel
    status_frame: QFrame
    lbl_status: QLabel
    lbl_msg: QLabel
    btn_buy: QPushButton
    btn_auto_activate: QPushButton

    def __init__(self, settings: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} Settings")
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.resize(
                min(760, max(560, geo.width() - 80)),
                min(560, max(420, geo.height() - 100)),
            )
        else:
            self.resize(720, 520)
        self.setMinimumSize(520, 360)
        self.setSizeGripEnabled(True)
        
        self.settings = copy.deepcopy(settings)
        # Apps the user removed from the Live Check list. They stay installed
        # and selectable through "Add App", so a delete is reversible without
        # losing the app's name or icon.
        hidden = self.settings.get("live_preview", {}).get("hidden_apps", [])
        self._live_hidden_apps: set[str] = set()
        for raw_marker in hidden:
            marker = str(raw_marker).strip()
            # "*" is the "allow other apps" switch, never a row: a stray entry
            # would otherwise overwrite that switch when the dialog saves.
            # Aliases are normalised so an app deleted by an older build stays
            # deleted after the identifier fix.
            if not marker or marker == "*":
                continue
            self._live_hidden_apps.add(
                self.APP_ID_ALIASES.get(marker.lower(), marker)
            )
        # The on/off state each hidden app had when it was removed, seeded from
        # the saved rules so it survives a restart. Without this the state would
        # be read from the saved settings, which only change on Save.
        saved_rules = self.settings.get("live_preview", {}).get("app_rules")
        if not isinstance(saved_rules, dict):
            saved_rules = {}
        self._live_hidden_states: dict[str, bool] = {
            marker: bool(saved_rules.get(marker, True))
            for marker in self._live_hidden_apps
        }
        # Icons live in the row widget, not on the item; kept here so the tests
        # and the picker can ask what an app's row shows.
        self._live_app_icons: dict[str, QIcon] = {}

        self.provider_buttons = {}
        self.provider_status_labels = {}
        self.connect_page = None
        self.local_page = None
        self.local_model_cards = {}
        self.local_progress = QProgressBar()
        self.local_status_label = QLabel()
        self.local_engine_status = QLabel()
        self.combo_comment = QComboBox()
        self.combo_context = QComboBox()
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        side_container = QWidget()
        side_container.setFixedWidth(186)
        side_container.setObjectName("SettingsSidebarContainer")
        side_layout = QVBoxLayout(side_container)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(0)

        side_layout.addWidget(self._sidebar_identity())

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("SettingsSidebar")
        # One row per page, and the row carries the icon: the duplicate
        # icon-only shortcuts that used to sit under the list gave the same
        # destination two entry points and made the pages harder to find.
        for label, page_attr, icon_name in (
            ("General", "general_page", "settings-general.svg"),
            ("Live Check", "live_page", "settings-live.svg"),
            ("Automation", "automation_page", "settings-automation.svg"),
            ("Connect", "connect_page", "settings-connect.svg"),
            ("Local AI", "local_page", "settings-local.svg"),
            ("License", "license_page", "license.svg"),
            ("Updates", "updates_page", "update.svg"),
        ):
            item = QListWidgetItem(label)
            # The label may gain a status suffix later ("License  ✓"), so the
            # page is stored on the row rather than parsed back out of it.
            item.setData(Qt.ItemDataRole.UserRole, page_attr)
            icon = settings_icon(icon_name)
            if not icon.isNull():
                item.setIcon(icon)
            self.sidebar.addItem(item)
        self.sidebar.currentRowChanged.connect(self.change_page)
        self.sidebar.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        # A long status suffix ("License  (5d left)") must never introduce a
        # horizontal scrollbar.
        self.sidebar.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.sidebar.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        # Stretch 1 and nothing below it: every page must be reachable without
        # scrolling, which is what the previous trailing stretch broke.
        side_layout.addWidget(self.sidebar, 1)
        self._add_sidebar_status()

        main_layout.addWidget(side_container)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"background-color: {SHELL_BORDER_LIGHT}; border: none; max-width: 1px;")
        divider.setFixedWidth(1)
        main_layout.addWidget(divider)

        content_container = QWidget()
        content_layout = QVBoxLayout(content_container)
        content_layout.setContentsMargins(24, 24, 24, 24)
        
        self.pages = QStackedWidget()
        content_layout.addWidget(self.pages)

        # Feedback lives in one place. It used to be page-level labels that
        # were only on screen while their own page was, so the answer to a
        # click could land somewhere the user was not looking.
        self.status_bar = QFrame()
        self.status_bar.setObjectName("SettingsStatusBar")
        status_layout = QHBoxLayout(self.status_bar)
        status_layout.setContentsMargins(2, 10, 0, 0)
        status_layout.setSpacing(8)
        self.status_glyph = QLabel("")
        self.status_glyph.setObjectName("SettingsStatusGlyph")
        self.status_glyph.setFixedWidth(12)
        self.status_text = QLabel("")
        self.status_text.setObjectName("SettingsStatusText")
        status_layout.addWidget(self.status_glyph)
        status_layout.addWidget(self.status_text, 1)
        
        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        status_layout.addWidget(self.button_box)
        content_layout.addWidget(self.status_bar)
        
        main_layout.addWidget(content_container)

        self.init_general_tab()
        self.init_live_check_tab()
        self.init_automation_tab()
        self.init_connect_tab()
        self.init_local_tab()
        self.init_license_tab()
        self.init_updates_tab()

        # Hotkey conflict checks are only worth a prompt when the user has
        # actually changed a shortcut; saving an unchanged form should not nag
        # about an app that happens to use the same key.
        self._original_hotkeys = self._hotkey_snapshot()
        
        self.setStyleSheet(settings_stylesheet(resource_path("assets")))
        self.sidebar.setCurrentRow(0)

    def _sidebar_identity(self) -> QWidget:
        """Who this window belongs to, above the list of its pages."""
        block = QWidget()
        layout = QHBoxLayout(block)
        layout.setContentsMargins(18, 18, 14, 14)
        layout.setSpacing(10)
        mark = QLabel()
        mark.setFixedSize(24, 24)
        # The brand mark, not the menu bar's document glyph: the header says
        # whose window this is, and it is the same brain the window, the About
        # panel and the Dock icon carry.
        mark_pixmap = fitted_mark(
            "logo.svg", SHELL_PRIMARY, 24, fill=0.92, folder="logo"
        )
        if mark_pixmap is not None:
            mark.setPixmap(mark_pixmap)
        layout.addWidget(mark)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(0)
        title = QLabel(APP_NAME)
        title.setObjectName("SettingsIdentityTitle")
        meta = QLabel("Settings")
        meta.setObjectName("SettingsIdentityMeta")
        text.addWidget(title)
        text.addWidget(meta)
        layout.addLayout(text, 1)
        return block

    def _set_status(self, text: str, kind: str = "info") -> None:
        """Say what just happened, in the one line every page reports to.

        A saved key, a restored default and a failed update check each used to
        announce themselves on their own page, so the message was invisible
        from anywhere else in the dialog.
        """
        glyphs = {"info": "", "success": "✓", "error": "!"}
        self.status_glyph.setText(glyphs.get(kind, ""))
        self.status_text.setText(text or "")
        tone(self.status_glyph, kind)
        tone(self.status_text, kind)

    def _row_for_page(self, page_attr: str) -> int:
        """Sidebar row that opens a page, by the page it stores (-1 if none)."""
        for index in range(self.sidebar.count()):
            item = self.sidebar.item(index)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == page_attr:
                return index
        return -1

    def _add_sidebar_status(self) -> None:
        """Give the License/Updates rows their icon and live status.

        The status is what the removed icon buttons were really for: at a
        glance the user can see whether the license is active and whether an
        update is waiting, without a second set of controls.
        """
        tooltips = {
            "license_page": "License Status",
            "updates_page": "Updates",
        }
        parent = self.parent()
        self._pending_update_label = str(
            getattr(parent, "pending_update_version", "") or ""
        )
        for page_attr, tooltip in tooltips.items():
            row = self._row_for_page(page_attr)
            item = self.sidebar.item(row) if row >= 0 else None
            if item is None:
                continue
            item.setToolTip(tooltip)
        self.refresh_sidebar_status()

    def refresh_sidebar_status(self) -> None:
        """Show license state and pending updates on the sidebar rows."""
        license_item = self.sidebar.item(self._row_for_page("license_page"))
        updates_item = self.sidebar.item(self._row_for_page("updates_page"))
        if license_item is not None:
            license_item.setText(f"License{self._license_badge()}")
            license_item.setToolTip(self._license_tooltip())
        if updates_item is not None:
            pending = str(getattr(self, "_pending_update_label", "") or "")
            updates_item.setText("Updates •" if pending else "Updates")
            updates_item.setToolTip(
                f"Version {pending} is available — open this page to install it."
                if pending
                else "Check for a newer version of ByteProof."
            )

    def _license_badge(self) -> str:
        try:
            status = get_access_status()
        except Exception:
            return ""
        tier = status.get("tier")
        if tier == "licensed":
            return "  ✓"
        if tier == "trial":
            return f"  ({status.get('days_left', 0)}d left)"
        return "  (free)"

    def _license_tooltip(self) -> str:
        try:
            status = get_access_status()
        except Exception:
            return "License Status"
        tier = status.get("tier")
        if tier == "licensed":
            provider = ""
            try:
                provider = get_license_info().get("provider") or ""
            except Exception:
                provider = ""
            return f"Licensed{(' via ' + provider) if provider else ''}."
        if tier == "trial":
            return f"Trial — {status.get('days_left', 0)} days left."
        return (
            f"Free mode — {status.get('daily_count', 0)} of "
            f"{status.get('daily_limit', 0)} proofreads used today."
        )

    def note_update_available(self, version: str) -> None:
        """Called when the update check finds a newer version."""
        self._pending_update_label = version or ""
        self.refresh_sidebar_status()

    def change_page(self, index: int) -> None:
        item = self.sidebar.item(index)
        if item is None:
            return
        page_attr = item.data(Qt.ItemDataRole.UserRole) or {
            "General": "general_page",
            "Live Check": "live_page",
            "Automation": "automation_page",
            "Connect": "connect_page",
            "Local AI": "local_page",
            "License": "license_page",
            "Updates": "updates_page",
        }.get(item.text().split("  ")[0])
        page = getattr(self, page_attr, None) if page_attr else None
        if page is not None:
            self.pages.setCurrentWidget(page)

    def _start_update_check(self) -> None:
        parent = self.parent()
        checker = getattr(parent, "_check_for_app_updates", None)
        if checker is None:
            return
        self.update_check_btn.setEnabled(False)
        self.update_check_btn.setText("Checking…")
        self._set_status("Checking for updates…")
        checker(
            force=True,
            done_callback=self._finish_update_check,
            parent_widget=self,
        )

    def _finish_update_check(self, message: str = "") -> None:
        try:
            self.update_check_btn.setEnabled(True)
            self.update_check_btn.setText("Check for Updates")
            self._set_status(message if message else "Check complete.")
        except RuntimeError:
            # The settings dialog was closed while the check was running.
            pass

    def init_general_tab(self) -> None:
        page = QWidget()
        self.general_page = page
        outer_layout = QVBoxLayout(page)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(18)
        
        title = settings_page_header("General")
        layout.addWidget(title)

        subtitle = QLabel("How ByteProof behaves while you write.")
        subtitle.setWordWrap(True)
        subtitle.setObjectName("SettingsSubtitle")
        layout.addWidget(subtitle)


        app_group, prefs_layout = settings_section("App & Window")

        
        self.chk_launch_login = QCheckBox()
        self.chk_launch_login.setChecked(self.settings.get("general", {}).get("launch_at_login", False))
        prefs_layout.addWidget(
            settings_row(
                "Launch at login",
                "Start ByteProof automatically when you sign in.",
                self.chk_launch_login,
            )
        )

        
        self.chk_keep_top = QCheckBox()
        self.chk_keep_top.setChecked(self.settings.get("general", {}).get("keep_on_top", True))
        prefs_layout.addWidget(
            settings_row(
                "Keep window on top",
                "The window stays above the document you are reading.",
                self.chk_keep_top,
            )
        )

        
        self.chk_keep_running = QCheckBox()
        self.chk_keep_running.setChecked(
            self.settings.get("general", {}).get(
                "keep_running_in_menu_bar", True
            )
        )
        self.chk_keep_running.setToolTip(
            "On (default): closing the window hides it and Live Check keeps "
            "running from the menu bar icon. Quit from the menu bar icon or "
            "with Cmd+Q to exit completely.\n\n"
            "Off: closing the window quits ByteProof."
        )
        prefs_layout.addWidget(
            settings_row(
                "Keep ByteProof running",
                "Closing the window leaves it in the menu bar.",
                self.chk_keep_running,
            )
        )

        
        self.chk_menu_bar_only = QCheckBox()
        self.chk_menu_bar_only.setChecked(
            self.settings.get("general", {}).get("menu_bar_only", True)
        )
        self.chk_menu_bar_only.setToolTip(
            "On (recommended): ByteProof behaves like a background utility. "
            "It appears only as a menu bar icon, stays out of the app "
            "switcher, and never pops its window open when you Cmd-Tab.\n\n"
            "Off: ByteProof appears in the Dock and Cmd-Tab like a normal app."
        )
        self.chk_menu_bar_only.toggled.connect(self._on_menu_bar_only_toggled)
        prefs_layout.addWidget(
            settings_row(
                "Menu bar only",
                "No Dock icon and hidden from Cmd-Tab.",
                self.chk_menu_bar_only,
            )
        )

        if platform.system() != "Darwin":
            # The menu-bar-only mode is a macOS activation-policy feature.
            self.chk_menu_bar_only.setVisible(False)

        
        self.chk_sound = QCheckBox()
        self.chk_sound.setChecked(
            self.settings.get("general", {}).get("play_sound_on_proofread", True)
        )
        prefs_layout.addWidget(
            settings_row(
                "Play a sound when proofreading starts",
                "A short cue as the check begins.",
                self.chk_sound,
            )
        )

        word_group, word_layout = settings_section("Microsoft Word")

        
        self.chk_auto_apply = QCheckBox()
        self.chk_auto_apply.setChecked(self.settings.get("general", {}).get("auto_apply", True))
        self.chk_auto_apply.setToolTip("When enabled, proofreading changes are applied directly to the Word document. When disabled, suggestions appear as comments instead.")
        word_layout.addWidget(
            settings_row(
                "Auto-apply corrections to Word",
                "Edits go straight in rather than arriving as comments.",
                self.chk_auto_apply,
            )
        )

        
        self.chk_track_changes = QCheckBox()
        self.chk_track_changes.setChecked(self.settings.get("general", {}).get("track_changes", True))
        self.chk_track_changes.setToolTip(
            "When enabled, ByteProof turns on Track Changes in Word so edits appear as "
            "tracked revisions you can accept or reject. When disabled, ByteProof turns "
            "Track Changes off during proofreading and applies edits directly."
        )
        word_layout.addWidget(
            settings_row(
                "Turn on Track Changes in Word",
                "Edits arrive as tracked revisions you can accept.",
                self.chk_track_changes,
            )
        )
        self.chk_track_changes.setToolTip(
            "Track Changes keeps every edit reviewable in Word, so you can "
            "accept or reject each one. Turn it off to have ByteProof apply "
            "corrections directly instead."
        )


        # Live Check has its own page now; General only keeps the app, Word
        # and proofreading options.
        layout.addWidget(app_group)
        layout.addWidget(word_group)

        hotkey_group, hotkey_rows = settings_section("Hotkeys")
        
        self.open_hotkey_edit = QKeySequenceEdit()
        try:
            self.open_hotkey_edit.setClearButtonEnabled(True)
        except AttributeError:
            pass
        open_seq_str = self.pynput_to_qt(self.settings.get("general", {}).get("open_hotkey", "<cmd>+<shift>+;"))
        self.open_hotkey_edit.setKeySequence(QKeySequence(open_seq_str))
        hotkey_rows.addWidget(
            settings_row(
                "Open Window",
                "Brings ByteProof forward from anywhere.",
                self.open_hotkey_edit,
            )
        )
        
        self.proofread_hotkey_edit = QKeySequenceEdit()
        try:
            self.proofread_hotkey_edit.setClearButtonEnabled(True)
        except AttributeError:
            pass
        proofread_seq_str = self.pynput_to_qt(self.settings.get("general", {}).get("proofread_hotkey", "<cmd>+<shift>+'"))
        self.proofread_hotkey_edit.setKeySequence(QKeySequence(proofread_seq_str))
        hotkey_rows.addWidget(
            settings_row(
                "Proofread Selection",
                "Checks the selected text in one pass.",
                self.proofread_hotkey_edit,
            )
        )

        layout.addWidget(hotkey_group)
        
        temp_group, temp_layout = settings_section("Editing freedom (temperature)")
        
        slider_grid = QGridLayout()
        slider_grid.setContentsMargins(0, 5, 0, 0)
        slider_grid.setVerticalSpacing(2)
        
        lbl_precise = QLabel("More conservative")
        lbl_precise.setObjectName("SettingsHint")
        lbl_precise.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        
        lbl_creative = QLabel("More rewriting")
        lbl_creative.setObjectName("SettingsHint")
        lbl_creative.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        
        self.temp_label = QLabel()
        self.temp_label.setFixedWidth(40)
        self.temp_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.temp_label.setObjectName("SettingsHero")
        tone(self.temp_label, "primary")
        
        self.temp_slider = QSlider(Qt.Orientation.Horizontal)
        self.temp_slider.setRange(0, 20)
        self.temp_slider.setTickInterval(2)
        self.temp_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.temp_slider.setCursor(Qt.CursorShape.PointingHandCursor)
        
        current_temp = self.settings.get("general", {}).get("temperature", 0.3)
        current_temp = max(0.0, min(2.0, current_temp))
        self.temp_slider.setValue(int(current_temp * 10))
        
        slider_grid.addWidget(lbl_precise, 0, 0)
        slider_grid.addWidget(self.temp_slider, 0, 1)
        slider_grid.addWidget(lbl_creative, 0, 2)
        slider_grid.addWidget(self.temp_label, 0, 3)
        
        slider_grid.setColumnStretch(1, 1)
        
        temp_layout.addLayout(slider_grid)
        self.temp_slider.setToolTip(
            "Lower values keep the edits minimal and conservative; higher "
            "values let ByteProof rewrite more freely. The Editing Style "
            "setting decides the prompt as well: Creative (Rewrite) always "
            "uses at least 0.5, however far left this slider is set."
        )
        
        self.temp_slider.valueChanged.connect(self.update_temp_label)
        self.update_temp_label(self.temp_slider.value())
        
        layout.addWidget(temp_group)
        
        spelling_group, spelling_layout = settings_section("Proofreading Settings")

        def make_setting_row(title: str, hint: str, combo: QComboBox) -> QWidget:
            combo.setMinimumWidth(220)
            combo.setMaximumWidth(250)
            combo.setCursor(Qt.CursorShape.PointingHandCursor)
            return settings_row(title, hint, combo)

        self.combo_spelling = QComboBox()
        self.combo_spelling.addItems(["UK/AU/NZ", "US English"])
        current_spelling = self.settings.get("general", {}).get("spelling", "UK/AU/NZ")
        index = self.combo_spelling.findText(current_spelling)
        if index >= 0:
            self.combo_spelling.setCurrentIndex(index)
        else:
            self.combo_spelling.setCurrentIndex(0)
        spelling_layout.addWidget(
            make_setting_row(
                "Preferred Spelling",
                "UK/AU/NZ or US English.",
                self.combo_spelling,
            )
        )

        self.combo_style = QComboBox()
        self.combo_style.addItems(["Precise (Minimal Changes)", "Creative (Rewrite)"])
        current_style = self.settings.get("general", {}).get(
            "style", "Precise (Minimal Changes)"
        )
        style_index = self.combo_style.findText(current_style)
        if style_index >= 0:
            self.combo_style.setCurrentIndex(style_index)
        else:
            self.combo_style.setCurrentIndex(0)
        spelling_layout.addWidget(
            make_setting_row(
                "Editing Style",
                "Precise keeps your wording intact; Creative rewrites more "
                "freely and always uses at least 0.5.",
                self.combo_style,
            )
        )

        self.combo_comment = QComboBox()
        self.combo_comment.addItems(["None", "Language", "Technical (Reviewer)"])
        self.comment_row = make_setting_row(
            "Add Reviewer Comment", "", self.combo_comment
        )
        self._apply_comment_row_state()
        spelling_layout.addWidget(self.comment_row)

        self.combo_context = QComboBox()
        self.combo_context.addItems(
            [
                "General Editing",
                "Email Editing",
                "PhD Thesis Chapter",
                "Academic Journal (Top-Tier)",
            ]
        )
        current_context = self.settings.get("general", {}).get(
            "context", "General Editing"
        )
        context_index = self.combo_context.findText(current_context)
        if context_index >= 0:
            self.combo_context.setCurrentIndex(context_index)
        else:
            self.combo_context.setCurrentIndex(0)
        spelling_layout.addWidget(
            make_setting_row(
                "Document Context",
                "Tailors tone and terminology to your document type.",
                self.combo_context,
            )
        )

        note = QLabel("Changes apply to your next proofread.")
        note.setObjectName("SettingsHint")
        spelling_layout.addWidget(note)
        layout.addWidget(spelling_group)

        reset_group, reset_layout = settings_section("Start Fresh")
        self.btn_restore_defaults = QPushButton("Restore default settings")
        self.btn_restore_defaults.setObjectName("SmallBtn")
        self.btn_restore_defaults.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restore_defaults.clicked.connect(self.restore_default_settings)
        reset_layout.addWidget(
            settings_row(
                "Restore default settings",
                "Puts every preference back to its recommended default. Your "
                "API keys, license, local model and update state are kept.",
                self.btn_restore_defaults,
            )
        )
        layout.addWidget(reset_group)

        scroll.setWidget(content)
        outer_layout.addWidget(scroll)
        self.pages.addWidget(page)

    def update_temp_label(self, value: int) -> None:
        temp = value / 10.0
        self.temp_label.setText(f"{temp:.1f}")

    def _comment_row_hint(self, locked: bool) -> str:
        if locked:
            return "Reviewer comments require a ByteProof license."
        return (
            "Adds a Word reviewer comment. Proofreading quality is "
            "the same with or without a comment."
        )

    def _apply_comment_row_state(self) -> None:
        """Show the comment row as the current licence tier allows."""
        locked = get_access_status().get("tier") == "free"
        self.combo_comment.setEnabled(not locked)
        if locked:
            self.combo_comment.setCurrentIndex(0)
        else:
            current_comment = self.settings.get("general", {}).get(
                "comment_type", "None"
            )
            index = self.combo_comment.findText(current_comment)
            self.combo_comment.setCurrentIndex(max(index, 0))
        hint = self._comment_row_hint(locked)
        self.combo_comment.setToolTip(hint if locked else "")
        self.comment_row.setToolTip(hint)

    def refresh_license_gated_rows(self) -> None:
        """Bring licence-gated controls up to date after an activate/deactivate.

        The comment dropdown and the cloud provider buttons are built from the
        tier the dialog opened with. Activating from the License page in this
        same dialog used to leave the comment row locked, still saying a
        licence was required, until Settings was closed and reopened - which is
        exactly when a new customer goes looking for reviewer comments. Only
        the gated state is rewritten, so unsaved edits on other rows survive.
        """
        self._apply_comment_row_state()
        self._refresh_connect_tab()
        self.refresh_sidebar_status()

    def _on_menu_bar_only_toggled(self, checked: bool) -> None:
        """Menu-bar-only mode only works when closing keeps the app alive."""
        if checked:
            self.chk_keep_running.setChecked(True)

    def _replace_settings_page(self, attr_name: str, init_method: Any) -> None:
        """Rebuild a settings page in place, keeping the sidebar order."""
        old_page = getattr(self, attr_name, None)
        index = self.pages.indexOf(old_page) if old_page is not None else -1
        if old_page is not None:
            self.pages.removeWidget(old_page)
            old_page.deleteLater()
        init_method()
        new_page = getattr(self, attr_name, None)
        if new_page is None:
            return
        self.pages.removeWidget(new_page)
        if index >= 0:
            self.pages.insertWidget(index, new_page)
        else:
            self.pages.addWidget(new_page)

    def restore_default_settings(self) -> None:
        """Put the user-facing preferences back without touching license/keys."""
        answer = QMessageBox.question(
            self,
            "Restore default settings?",
            "Reset every preference on the General, Live Check and Automation "
            "pages to its recommended default?\n\n"
            "Your API keys, license, local model and update state are kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.settings = reset_user_settings(self.settings)
        self._live_hidden_apps = set()
        # The button that was clicked lives on the page being replaced; do the
        # rebuild after this slot returns so Qt is not deleting it mid-signal.
        QTimer.singleShot(0, self._apply_restored_defaults)

    def _apply_restored_defaults(self) -> None:
        self._replace_settings_page("general_page", self.init_general_tab)
        self._replace_settings_page("live_page", self.init_live_check_tab)
        self._replace_settings_page("automation_page", self.init_automation_tab)
        try:
            self.sidebar.setCurrentRow(0)
        except Exception:
            pass
        self._set_status("Defaults restored — click Save to apply.")

    # Apps offered as one-click rows on the Live Check page. Anything else can
    # be added from the running apps.
    LIVE_CHECK_KNOWN_APPS = (
        ("com.microsoft.Word", "Microsoft Word"),
        ("com.apple.mail", "Mail"),
        ("com.microsoft.Outlook", "Microsoft Outlook"),
        # Pages' real identifier is camel-cased; "com.apple.pages" resolves to
        # nothing, which is why its icon was missing.
        ("com.apple.iWork.Pages", "Pages"),
        ("com.apple.TextEdit", "TextEdit"),
        ("com.apple.Notes", "Notes"),
        ("com.google.Chrome", "Google Chrome"),
        ("com.apple.Safari", "Safari"),
        ("com.microsoft.edgemac", "Microsoft Edge"),
        ("com.openai.chat", "ChatGPT"),
    )

    # Identifiers written by earlier builds, mapped to the real bundle ids.
    # Live Check app rows keep their data on the list item and their visuals
    # in a row widget, so the item itself never paints.
    LIVE_APP_MARKER_ROLE = Qt.ItemDataRole.UserRole
    LIVE_APP_NAME_ROLE = Qt.ItemDataRole.UserRole + 1
    LIVE_APP_CHECKED_ROLE = Qt.ItemDataRole.UserRole + 2

    APP_ID_ALIASES: ClassVar[dict[str, str]] = {
        "com.apple.pages": "com.apple.iWork.Pages",
        "com.apple.iwork.pages": "com.apple.iWork.Pages",
        "com.microsoft.word": "com.microsoft.Word",
        "com.microsoft.outlook": "com.microsoft.Outlook",
    }

    def init_live_check_tab(self) -> None:
        """Live Check: everything about automatic suggestions in one place."""
        page = QWidget()
        self.live_page = page
        self.pages.addWidget(page)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(16)

        title = settings_page_header(
            "Live Check",
            "Suggestions appear next to your text while you write. "
        )
        layout.addWidget(title)

        # --- the master switch -------------------------------------------
        main_group, main_layout = settings_section("Live Check")

        
        self.chk_live_preview = QCheckBox()
        self.chk_live_preview.setChecked(
            self.settings.get("live_preview", {}).get("enabled", True)
        )
        main_layout.addWidget(
            settings_row(
                "Suggest changes as I select text",
                "Select text anywhere and ByteProof offers edits.",
                self.chk_live_preview,
            )
        )

        self.live_apps_toggle_btn = QPushButton("Show Apps")
        self.live_apps_toggle_btn.setObjectName("SmallBtn")
        self.live_apps_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.live_apps_toggle_btn.clicked.connect(self._toggle_live_apps)
        main_layout.addWidget(
            settings_row(
                "Apps that trigger it",
                "Suggestions never run inside ByteProof. Turn an app off to "
                "write in it without the panel; the cross removes it from the "
                "list and Add App brings it back.",
                self.live_apps_toggle_btn,
            )
        )

        self.live_apps_list = LiveAppsList()
        self.live_apps_list.setItemDelegate(BlankRowDelegate(self.live_apps_list))
        self.live_apps_list.setSpacing(0)
        self.live_apps_list.setMinimumHeight(220)
        self.live_apps_list.setVisible(False)
        self.live_apps_list.setFrameShape(QFrame.Shape.NoFrame)
        self.live_apps_list.setObjectName("SettingsAppList")
        main_layout.addWidget(self.live_apps_list)

        self.live_add_app_btn = QPushButton("Add App…")
        self.live_add_app_btn.setObjectName("SmallBtn")
        self.live_add_app_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.live_add_app_btn.clicked.connect(self._add_live_app)

        # The add button belongs to the list it adds to, so it appears and
        # disappears with it.
        self.live_apps_buttons = QWidget()
        apps_buttons = QVBoxLayout(self.live_apps_buttons)
        apps_buttons.setContentsMargins(0, 0, 0, 0)
        apps_buttons.setSpacing(0)
        apps_buttons.addWidget(
            settings_row(
                "Add an app",
                "For an app that is not running right now.",
                self.live_add_app_btn,
            )
        )
        self.live_apps_buttons.setVisible(False)
        main_layout.addWidget(self.live_apps_buttons)

        main_layout.addWidget(
            settings_row(
                "Allow other apps",
                "Apps outside this list still get suggestions.",
                self.live_other_apps_check(),
            )
        )

        layout.addWidget(main_group)

        # --- how the suggestions behave -----------------------------------
        style_group, style_layout = settings_section("Suggestions")

        self.live_style_combo = QComboBox()
        self.live_style_combo.addItem("Corrections only", "strict")
        self.live_style_combo.addItem("Polish language (keep meaning)", "polish")
        style_value = self.settings.get("live_preview", {}).get("style", "strict")
        index = self.live_style_combo.findData(style_value)
        self.live_style_combo.setCurrentIndex(max(0, index))
        style_layout.addWidget(
            settings_row(
                "Style",
                "Corrections only fixes grammar, spelling and obvious errors. "
                "Polish language also improves flow and word choice while "
                "keeping your meaning and tone.",
                self.live_style_combo,
            )
        )

        self.live_min_words_spin = QSpinBox()
        self.live_min_words_spin.setRange(1, 10)
        self.live_min_words_spin.setValue(
            int(self.settings.get("live_preview", {}).get("min_words", 3))
        )
        words_control = QWidget()
        words_control_layout = QHBoxLayout(words_control)
        words_control_layout.setContentsMargins(0, 0, 0, 0)
        words_control_layout.setSpacing(8)
        words_control_layout.addWidget(self.live_min_words_spin)
        words_suffix = QLabel("words")
        words_suffix.setObjectName("SettingsHint")
        words_control_layout.addWidget(words_suffix)
        style_layout.addWidget(
            settings_row(
                "Only suggest for longer selections",
                "Shorter selections are ignored, so a stray word or two never "
                "triggers a suggestion.",
                words_control,
            )
        )

        self.live_delay_slider = QSlider(Qt.Orientation.Horizontal)
        self.live_delay_slider.setRange(400, 2000)
        self.live_delay_slider.setSingleStep(100)
        self.live_delay_slider.setFixedWidth(220)
        self.live_delay_slider.setValue(
            int(self.settings.get("live_preview", {}).get("delay_ms", 600))
        )
        self.live_delay_label = QLabel(f"{self.live_delay_slider.value()} ms")
        self.live_delay_label.setObjectName("SettingsValue")
        self.live_delay_label.setFixedWidth(56)
        self.live_delay_slider.valueChanged.connect(
            lambda v: self.live_delay_label.setText(f"{v} ms")
        )
        delay_control = QWidget()
        delay_control_layout = QHBoxLayout(delay_control)
        delay_control_layout.setContentsMargins(0, 0, 0, 0)
        delay_control_layout.setSpacing(10)
        delay_control_layout.addWidget(self.live_delay_slider)
        delay_control_layout.addWidget(self.live_delay_label)
        style_layout.addWidget(
            settings_row(
                "Wait after selecting",
                "How long the selection must stay unchanged before suggestions "
                "are requested. Lower feels faster; higher avoids firing while "
                "you are still selecting.",
                delay_control,
            )
        )

        self.live_max_chars_spin = QSpinBox()
        self.live_max_chars_spin.setRange(MIN_MAX_CHARS, MAX_MAX_CHARS)
        self.live_max_chars_spin.setSingleStep(500)
        self.live_max_chars_spin.setValue(
            int(
                self.settings.get("live_preview", {}).get(
                    "max_chars", DEFAULT_MAX_CHARS
                )
            )
        )
        length_control = QWidget()
        length_control_layout = QHBoxLayout(length_control)
        length_control_layout.setContentsMargins(0, 0, 0, 0)
        length_control_layout.setSpacing(8)
        length_control_layout.addWidget(self.live_max_chars_spin)
        length_suffix = QLabel("characters")
        length_suffix.setObjectName("SettingsHint")
        length_control_layout.addWidget(length_suffix)
        style_layout.addWidget(
            settings_row(
                "Check selections up to",
                "Longer selections are left alone, because a whole section in "
                "one panel is rarely what you want. About 4,000 characters is "
                "six to eight paragraphs.",
                length_control,
            )
        )

        
        self.chk_live_pointer_near = QCheckBox()
        self.chk_live_pointer_near.setChecked(
            bool(
                self.settings.get("live_preview", {}).get(
                    "require_pointer_near", True
                )
            )
        )
        style_layout.addWidget(
            settings_row(
                "Only when the pointer stays at the selection",
                "Move the pointer away and the suggestion waits.",
                self.chk_live_pointer_near,
            )
        )

        
        self.chk_live_local = QCheckBox()
        self.chk_live_local.setChecked(
            self.settings.get("live_preview", {}).get("use_local_model", True)
        )
        style_layout.addWidget(
            settings_row(
                "Prefer the local AI for suggestions",
                "Runs on this Mac and spends no cloud tokens.",
                self.chk_live_local,
            )
        )

        layout.addWidget(style_group)

        # --- hotkeys -------------------------------------------------------
        hotkey_group, hotkey_rows = settings_section("Hotkeys")

        self.live_toggle_hotkey_edit = QKeySequenceEdit()
        try:
            self.live_toggle_hotkey_edit.setClearButtonEnabled(True)
        except AttributeError:
            pass
        self.live_toggle_hotkey_edit.setKeySequence(
            QKeySequence(
                self.pynput_to_qt(
                    self.settings.get("general", {}).get(
                        "live_toggle_hotkey", "<cmd>+<shift>+l"
                    )
                )
            )
        )
        self.live_toggle_hotkey_edit.setToolTip(
            "Turns Live Check on or off from any app."
        )
        hotkey_rows.addWidget(
            settings_row(
                "Turn Live Check on/off",
                "From any app.",
                self.live_toggle_hotkey_edit,
            )
        )

        self.apply_all_hotkey_edit = QKeySequenceEdit()
        try:
            self.apply_all_hotkey_edit.setClearButtonEnabled(True)
        except AttributeError:
            pass
        self.apply_all_hotkey_edit.setKeySequence(
            QKeySequence(
                self.pynput_to_qt(
                    self.settings.get("general", {}).get(
                        "apply_all_hotkey", "<cmd>+<shift>+<return>"
                    )
                )
            )
        )
        self.apply_all_hotkey_edit.setToolTip(
            "While the suggestion panel is on screen, applies every suggestion "
            "at once."
        )
        hotkey_rows.addWidget(
            settings_row(
                "Apply all suggestions",
                "While the suggestion panel is on screen, applies every "
                "suggestion at once.",
                self.apply_all_hotkey_edit,
            )
        )
        layout.addWidget(hotkey_group)

        if platform.system() == "Windows":
            # Windows Live Check watches Word through COM automation; the
            # Accessibility path that covers other apps is macOS-only, so the
            # rest of the platforms keep the manual proofread hotkey.
            note = QLabel(
                "On Windows, Live Check watches Microsoft Word. In other "
                "apps, select text and press the proofread hotkey instead."
            )
            note.setWordWrap(True)
            note.setObjectName("SettingsValue")
            layout.addWidget(note)
        elif not live_check_platform_supported():
            # The engine reads selections through the macOS Accessibility API.
            note = QLabel(
                "Live Check is available on macOS and Windows (Word only) "
                "for now. Select text and press the proofread hotkey instead."
            )
            note.setWordWrap(True)
            note.setObjectName("SettingsValue")
            layout.addWidget(note)
            for widget in (
                self.chk_live_preview,
                self.live_apps_toggle_btn,
                self.chk_live_local,
                self.live_style_combo,
                self.live_delay_slider,
                self.live_min_words_spin,
                self.live_max_chars_spin,
                self.chk_live_pointer_near,
                self.live_toggle_hotkey_edit,
                self.apply_all_hotkey_edit,
            ):
                widget.setEnabled(False)

        outer.addWidget(scroll)
        scroll.setWidget(content)
        self._populate_live_apps()

    def live_other_apps_check(self) -> QCheckBox:
        """The 'any other app' fallback toggle for the app list."""
        self.chk_live_other_apps = QCheckBox()
        rules = self.settings.get("live_preview", {}).get("app_rules", {})
        self.chk_live_other_apps.setChecked(
            bool(rules.get("*", True)) if isinstance(rules, dict) else True
        )
        self.chk_live_other_apps.setToolTip(
            "Apps not listed above (a new editor, a browser, a chat window) "
            "still get suggestions."
        )
        return self.chk_live_other_apps

    def _toggle_live_apps(self) -> None:
        """Fold or unfold the per-app list, like the Automation triggers.

        The state is tracked explicitly: ``isVisible()`` is always False while
        the page itself is not the one on screen, which would invert the
        toggle.
        """
        self._live_apps_shown = not getattr(self, "_live_apps_shown", False)
        showing = self._live_apps_shown
        self.live_apps_list.setVisible(showing)
        self.live_apps_buttons.setVisible(showing)
        self.live_apps_toggle_btn.setText("Hide Apps" if showing else "Show Apps")

    def live_app_marker(self, item: QListWidgetItem) -> str:
        return str(item.data(self.LIVE_APP_MARKER_ROLE) or "")

    def live_app_name(self, item: QListWidgetItem) -> str:
        return str(item.data(self.LIVE_APP_NAME_ROLE) or "")

    def live_app_checked(self, item: QListWidgetItem) -> bool:
        return bool(item.data(self.LIVE_APP_CHECKED_ROLE))

    def live_app_row(self, marker: str) -> QWidget | None:
        """The row widget for an app, by marker (used by the tests)."""
        for index in range(self.live_apps_list.count()):
            item = self.live_apps_list.item(index)
            if self.live_app_marker(item) == marker:
                return self.live_apps_list.itemWidget(item)
        return None

    def live_app_icon(self, marker: str) -> QIcon:
        return self._live_app_icons.get(marker, QIcon())

    def _live_app_row(
        self, item: QListWidgetItem, name: str, icon: QIcon
    ) -> QWidget:
        """One app row: checkbox, icon, name, and a delete button.

        The item carries only data (marker, name, on/off); the widget is the
        whole visual, so nothing is drawn twice and nothing can drift out of
        sync.
        """
        row = QWidget()
        row.setObjectName("LiveAppRow")
        # The hover cue needs both: WA_Hover enables the pseudo-state and
        # WA_StyledBackground lets a plain QWidget actually paint it.
        row.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(8, 0, 6, 0)
        row_layout.setSpacing(10)

        check = QCheckBox()
        check.setChecked(self.live_app_checked(item))
        check.setToolTip(
            f"Suggest changes in {name}. Turn it off to write there without "
            "the panel appearing."
        )
        check.toggled.connect(
            lambda checked, target=item: target.setData(
                self.LIVE_APP_CHECKED_ROLE, bool(checked)
            )
        )
        row_layout.addWidget(check)

        if not icon.isNull():
            icon_label = QLabel()
            icon_label.setPixmap(icon.pixmap(QSize(22, 22)))
            row_layout.addWidget(icon_label)

        # A very long name must not push the delete button off the row: the
        # label yields space and the full name stays in the tooltip.
        display = name if len(name) <= 48 else name[:47] + "…"
        name_label = QLabel(display)
        name_label.setToolTip(name)
        name_label.setObjectName("SettingsRowTitle")
        name_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        row_layout.addWidget(name_label, stretch=1)

        remove = QToolButton()
        remove.setText("✕")
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setToolTip(f"Remove {name} from this list")
        remove.setObjectName("LiveAppRemove")
        remove.clicked.connect(
            lambda _checked=False, target=item: self._remove_live_app(target)
        )
        row_layout.addWidget(remove)
        return row

    def _attach_live_app_row(
        self, item: QListWidgetItem, name: str, icon: QIcon
    ) -> None:
        row = self._live_app_row(item, name, icon)
        # Full width: the row widget must cover the whole item, otherwise Qt
        # lays it out inside the item's decoration area and the row appears
        # indented and clipped.
        item.setSizeHint(
            QSize(
                self.live_apps_list.viewport().width(),
                LiveAppsList.ROW_HEIGHT,
            )
        )
        self.live_apps_list.setItemWidget(item, row)

    def _remembered_app_state(self, marker: str, fallback: bool) -> bool:
        """The switch an app had when it was last in the list."""
        if marker in self._live_hidden_states:
            return bool(self._live_hidden_states[marker])
        rules = self.settings.get("live_preview", {}).get("app_rules")
        if isinstance(rules, dict):
            canonical = self.APP_ID_ALIASES.get(marker.lower(), marker)
            for key in (marker, canonical):
                if key in rules:
                    return bool(rules[key])
        return fallback

    def _hidden_app_rules(self) -> dict[str, bool]:
        """Rules for apps that were deleted, so saving keeps their state."""
        return {
            marker: bool(self._live_hidden_states.get(marker, True))
            for marker in self._live_hidden_apps
        }

    def _remove_live_app(self, item: QListWidgetItem) -> None:
        """Take an app out of the list; Add App can bring it back."""
        marker = self.live_app_marker(item).strip()
        enabled = self.live_app_checked(item)
        row = self.live_apps_list.row(item)
        if row >= 0:
            # The button that emitted this click lives in the row widget, so the
            # widget is detached and deleted later rather than destroyed inside
            # its own signal handler.
            widget = self.live_apps_list.itemWidget(item)
            self.live_apps_list.removeItemWidget(item)
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            self.live_apps_list.takeItem(row)
        if marker:
            # Hidden, not unconfigured: the app keeps its on/off rule so that
            # tidying the list cannot silently change whether Live Check runs
            # there (a deleted app used to fall through to "allow other apps"),
            # and so Add App can bring it back the way it was.
            self._live_hidden_apps.add(marker)
            self._live_hidden_states[marker] = enabled
        from .generic_editing import _debug_log

        _debug_log(f"LIVE CHECK: removed app {marker!r} from the list")

    def _populate_live_apps(self) -> None:
        """Fill the app list from the saved rules plus the known apps."""
        rules = self.settings.get("live_preview", {}).get("app_rules", {})
        if not isinstance(rules, dict):
            rules = {}
        # Carry the state of identifiers written by earlier builds over to the
        # real bundle id, so no stale row is left behind.
        normalised: dict[str, bool] = {}
        for key, value in rules.items():
            marker = str(key)
            canonical = self.APP_ID_ALIASES.get(marker.lower(), marker)
            if canonical != marker and marker not in normalised:
                normalised.setdefault(canonical, bool(value))
            elif canonical == marker:
                normalised[marker] = bool(value)
        rules = normalised
        entries: list[tuple[str, str]] = [
            (marker, name)
            for marker, name in self.LIVE_CHECK_KNOWN_APPS
            if self.APP_ID_ALIASES.get(marker.lower(), marker)
            not in self._live_hidden_apps
        ]
        if platform.system() == "Windows":
            # Windows Live Check reads Word through COM. Listing the macOS
            # apps here would offer switches for apps the poll never reads.
            entries = [
                (marker, name)
                for marker, name in entries
                if "word" in marker.lower() or "word" in name.lower()
            ]
        for key in rules:
            marker = str(key).strip()
            canonical = self.APP_ID_ALIASES.get(marker.lower(), marker)
            if not marker or marker == "*" or canonical in self._live_hidden_apps:
                continue
            if any(marker == b for b, _ in entries):
                continue
            entries.append((marker, marker))
        self.live_apps_list.clear()
        self._live_app_icons = {}
        for marker, name in entries:
            item = QListWidgetItem()
            item.setData(self.LIVE_APP_MARKER_ROLE, marker)
            item.setData(self.LIVE_APP_NAME_ROLE, name)
            item.setData(
                self.LIVE_APP_CHECKED_ROLE, bool(rules.get(marker, True))
            )
            icon = self._app_icon({"bundle_id": marker, "name": name})
            if not icon.isNull():
                self._live_app_icons[marker] = icon
            self.live_apps_list.addItem(item)
            self._attach_live_app_row(item, name, icon)
        self.live_apps_list.refresh_row_widths()

    def _add_live_app(self) -> None:
        """Add an installed app to the list (same picker as Automation)."""
        existing = {
            self.live_app_marker(self.live_apps_list.item(i))
            for i in range(self.live_apps_list.count())
        }
        existing |= {
            self.live_app_name(self.live_apps_list.item(i))
            for i in range(self.live_apps_list.count())
        }
        app = self.choose_installed_app(existing)
        if not app:
            return
        marker = str(app.get("bundle_id") or app.get("name") or "").strip()
        if not marker:
            return
        name = str(app.get("name") or marker)
        item = QListWidgetItem()
        item.setData(self.LIVE_APP_MARKER_ROLE, marker)
        item.setData(self.LIVE_APP_NAME_ROLE, name)
        # An app that was switched off, deleted and added back returns the way
        # it was rather than silently switching itself on.
        item.setData(
            self.LIVE_APP_CHECKED_ROLE,
            self._remembered_app_state(marker, True),
        )
        icon = self._app_icon(app)
        if not icon.isNull():
            self._live_app_icons[marker] = icon
        self.live_apps_list.addItem(item)
        # Adding an app that was removed earlier puts it back in the list.
        self._live_hidden_apps.discard(marker)
        self._attach_live_app_row(item, name, icon)
        self.live_apps_list.refresh_row_widths()
        if not getattr(self, "_live_apps_shown", False):
            self._toggle_live_apps()  # reveal the list so the new app is seen

    def _live_app_rules(self) -> dict[str, bool]:
        """Read the app list back into the settings format."""
        rules: dict[str, bool] = {}
        for index in range(self.live_apps_list.count()):
            item = self.live_apps_list.item(index)
            marker = self.live_app_marker(item)
            if not marker:
                continue
            rules[marker] = self.live_app_checked(item)
        if hasattr(self, "chk_live_other_apps"):
            rules["*"] = self.chk_live_other_apps.isChecked()
        return rules

    def init_automation_tab(self) -> None:
        page = QWidget()
        self.automation_page = page
        # A rebuilt page (Restore Defaults) starts with the triggers hidden;
        # the flag must not survive the old widgets.
        self._automation_rules_shown = False
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(14)

        title = settings_page_header(
            "Automation",
            "Email Editing is chosen for you when the text comes from Mail, "
            "Outlook or webmail such as Gmail.",
        )
        layout.addWidget(title)

        group, group_layout = settings_section("Automatic Context Triggers")
        group.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )

        
        self.automation_enabled_check = QCheckBox()
        self.automation_enabled_check.setChecked(
            self.settings.get("automation", {}).get("enabled", True)
        )
        group_layout.addWidget(
            settings_row(
                "Enable automatic context detection",
                "The triggers below add context to every prompt.",
                self.automation_enabled_check,
            )
        )

        self.automation_summary_label = QLabel()
        self.automation_summary_label.setObjectName("SettingsValue")

        self.automation_toggle_btn = QPushButton("Show Triggers")
        self.automation_toggle_btn.setObjectName("SmallBtn")
        self.automation_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.automation_toggle_btn.clicked.connect(self._toggle_automation_rules)
        group_layout.addWidget(
            settings_row(
                "Triggers",
                "A trigger matches an app name, a macOS or Windows app, or a "
                "website. The matching context is used on your next proofread.",
                self.automation_toggle_btn,
                note_widget=self.automation_summary_label,
            )
        )

        group_layout.addSpacing(10)
        # One card holds the list and its actions. The buttons used to sit on
        # the page background under a clipped list, which read as if they were
        # floating over the trigger rows; a card with the actions in its own
        # footer makes the list and its controls one object.
        self.automation_card = QFrame()
        self.automation_card.setObjectName("AutomationCard")
        card_layout = QVBoxLayout(self.automation_card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        self.automation_list = QListWidget()
        self.automation_list.setObjectName("AutomationList")
        self.automation_list.setFrameShape(QFrame.Shape.NoFrame)
        self.automation_list.setSelectionMode(
            QListWidget.SelectionMode.SingleSelection
        )
        self.automation_list.setSpacing(6)
        # Fit whole trigger cards: three rows at minimum, six before the list
        # starts scrolling, so a card is never sliced in half by the viewport.
        self.automation_list.setMinimumHeight(AUTOMATION_LIST_MIN_HEIGHT)
        self.automation_list.setSizeAdjustPolicy(
            QListWidget.SizeAdjustPolicy.AdjustToContents
        )
        self.automation_list.itemSelectionChanged.connect(
            self._update_automation_card_selection
        )
        card_layout.addWidget(self.automation_list, 1)

        self.automation_actions_widget = QFrame()
        self.automation_actions_widget.setObjectName("AutomationFooter")
        self.automation_actions_widget.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        button_row = QHBoxLayout(self.automation_actions_widget)
        button_row.setContentsMargins(12, 10, 12, 10)
        button_row.setSpacing(8)
        self.automation_add_btn = QPushButton("Add Trigger")
        self.automation_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.automation_add_btn.setObjectName("PrimaryBtn")
        self.automation_add_btn.clicked.connect(self._add_automation_rule)
        self.automation_remove_btn = QPushButton("Remove Selected")
        self.automation_remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.automation_remove_btn.setObjectName("DangerBtn")
        self.automation_remove_btn.setEnabled(False)
        self.automation_remove_btn.setToolTip(
            "Select a trigger in the list to remove it."
        )
        self.automation_remove_btn.clicked.connect(self._remove_automation_rule)
        self.automation_reset_btn = QPushButton("Reset Defaults")
        self.automation_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.automation_reset_btn.clicked.connect(self._reset_automation_rules)
        button_row.addStretch()
        button_row.addWidget(self.automation_reset_btn)
        button_row.addWidget(self.automation_remove_btn)
        button_row.addWidget(self.automation_add_btn)
        card_layout.addWidget(self.automation_actions_widget)

        group_layout.addWidget(self.automation_card)

        layout.addWidget(group)

        self._populate_automation_rules(
            self._automation_rules_from_settings(),
        )
        self.automation_card.setVisible(False)
        self.automation_list.setVisible(False)
        self.automation_actions_widget.setVisible(False)
        # Extra room goes under the card, not inside its footer.
        layout.addStretch(1)
        scroll.setWidget(content)
        self._automation_scroll_content = content
        outer.addWidget(scroll)
        self.pages.addWidget(page)

    def _automation_rules_from_settings(self) -> list[dict[str, str]]:
        from .automation import default_automation_rules

        rules = self.settings.get("automation", {}).get("rules")
        if not isinstance(rules, list) or not rules:
            return default_automation_rules()
        cleaned: list[dict[str, str]] = []
        for rule in rules:
            source = str(rule.get("source") or rule.get("app") or "").strip()
            context = str(rule.get("context") or "Email Editing").strip()
            if source and context:
                cleaned.append({"source": source, "context": context})
        return cleaned or default_automation_rules()

    def _populate_automation_rules(self, rules: list[dict[str, str]]) -> None:
        from .automation import source_display_label, source_type_label

        self.automation_list.clear()
        for rule in rules:
            source = rule.get("source", "")
            context = rule.get("context", "Email Editing")
            item = QListWidgetItem()
            card = AutomationRuleCard(
                source,
                context,
                self._icon_for_trigger_source(source),
                source_display_label(source),
                source_type_label(source),
                select_callback=lambda item=item: self.automation_list.setCurrentItem(
                    item
                ),
            )
            item.setSizeHint(card.sizeHint())
            self.automation_list.addItem(item)
            self.automation_list.setItemWidget(item, card)
        self._update_automation_summary()
        self._update_automation_card_selection()

    def _update_automation_summary(self) -> None:
        count = self.automation_list.count()
        if count == 1:
            self.automation_summary_label.setText("1 trigger configured")
        else:
            self.automation_summary_label.setText(f"{count} triggers configured")
        self._update_automation_list_height()

    def _update_automation_list_height(self) -> None:
        """Size the list to whole trigger cards, within the 3-6 row window.

        ``AdjustToContents`` reports a single card's height, so the viewport
        used to stop wherever the settings page ran out of room - mid-card.
        Asking for the exact height of N whole rows keeps every visible card
        intact and hands the rest to the list's own scrollbar.
        """
        count = self.automation_list.count()
        first = self.automation_list.item(0)
        row = first.sizeHint().height() if first is not None else 0
        row = max(row, self.automation_list.sizeHintForRow(0))
        footer = self.automation_actions_widget.sizeHint().height() or 52
        if count <= 0 or row <= 0:
            self.automation_list.setFixedHeight(AUTOMATION_LIST_MIN_HEIGHT)
            self.automation_card.setFixedHeight(
                AUTOMATION_LIST_MIN_HEIGHT + footer + 2
            )
            return
        spacing = max(0, self.automation_list.spacing())
        # Whole rows only: card rows, the spacing QListView puts around each
        # one, the list's own 8px padding, and slack so the last card - border
        # included - is never clipped by the viewport.
        rows = min(count, AUTOMATION_LIST_MAX_ROWS)
        wanted = rows * row + (2 * rows) * spacing + 16
        wanted = max(AUTOMATION_LIST_MIN_HEIGHT, wanted)
        self.automation_list.setFixedHeight(wanted)
        # Pin the card to its content: otherwise the page's leftover height
        # stretches the card and pads the footer with dead space.
        self.automation_card.setFixedHeight(wanted + footer + 2)
        # A scroll area grows its widget with the content but does not shrink
        # it again; without this the page keeps the old, taller height (and
        # the empty space lands inside the card) until the dialog is reopened.
        content = getattr(self, "_automation_scroll_content", None)
        if content is not None:
            content.adjustSize()
    def _update_automation_card_selection(self) -> None:
        selected_items = [
            self.automation_list.item(index)
            for index in range(self.automation_list.count())
            if self.automation_list.item(index).isSelected()
        ]
        self.automation_remove_btn.setEnabled(bool(selected_items))
        for index in range(self.automation_list.count()):
            item = self.automation_list.item(index)
            widget = self.automation_list.itemWidget(item)
            if isinstance(widget, AutomationRuleCard):
                widget._apply_selected_style(item in selected_items)

    def _toggle_automation_rules(self) -> None:
        # Track the state explicitly: isVisible() is false whenever an
        # ancestor is hidden (tests, or a settings dialog that has not been
        # shown yet), which would make a second toggle a no-op.
        visible = not getattr(self, "_automation_rules_shown", False)
        self._automation_rules_shown = visible
        self.automation_card.setVisible(visible)
        self.automation_list.setVisible(visible)
        self.automation_actions_widget.setVisible(visible)
        self.automation_toggle_btn.setText(
            "Hide Triggers" if visible else "Show Triggers"
        )

    def _read_automation_rules_from_list(self) -> list[dict[str, str]]:
        rules: list[dict[str, str]] = []
        for index in range(self.automation_list.count()):
            item = self.automation_list.item(index)
            widget = self.automation_list.itemWidget(item) if item else None
            if isinstance(widget, AutomationRuleCard):
                rules.append(
                    {
                        "source": widget.source,
                        "context": widget.context_combo.currentText().strip(),
                    }
                )
        return rules

    @staticmethod
    def _triggered_app_identifiers(
        rules: list[dict[str, str]],
    ) -> tuple[set[str], set[str]]:
        """Return app names and bundle IDs already covered by trigger rules."""
        names: set[str] = set()
        bundles: set[str] = set()
        for rule in rules:
            source = str(rule.get("source", "")).strip()
            if ":" not in source:
                continue
            kind, _, value = source.partition(":")
            value = value.strip().lower()
            if not value:
                continue
            if kind == "name":
                names.add(value)
            elif kind == "bundle":
                bundles.add(value)
        return names, bundles

    def _icon_for_trigger_source(self, source: str) -> QIcon:
        lower = source.lower()

        def load_asset(name: str) -> QIcon:
            path = resource_path(os.path.join("assets", name))
            if os.path.exists(path):
                return QIcon(path)
            return QIcon()

        # Prefer the real macOS application icon when the rule points at an
        # installed app. This keeps Mail and Outlook looking like themselves.
        if source.startswith("bundle:"):
            icon = self._app_icon({"bundle_id": source.split(":", 1)[1]})
            if not icon.isNull():
                return icon
        if source.startswith("name:"):
            icon = self._app_icon({"name": source.split(":", 1)[1]})
            if not icon.isNull():
                return icon
        if source.startswith("exe:"):
            icon = self._app_icon({"exe": source.split(":", 1)[1]})
            if not icon.isNull():
                return icon

        # Website and app-name rules need stable brand icons. These also act
        # as fallbacks for Outlook and Gmail when no matching app is installed.
        if "gmail" in lower or "mail.google.com" in lower:
            return load_asset("gmail.svg")
        if (
            "outlook" in lower
            or "outlook.exe" in lower
            or "outlook.live.com" in lower
            or "outlook.office.com" in lower
        ):
            return load_asset("outlook.svg")
        if "yahoo" in lower or "mail.yahoo.com" in lower:
            return load_asset("yahoo.svg")

        if source.startswith(("bundle:", "name:", "exe:")):
            return load_asset("mail.svg")
        try:
            return self.style().standardIcon(
                QStyle.StandardPixmap.SP_DriveNetIcon
            )
        except Exception:
            return load_asset("mail.svg")

    def _add_automation_rule(self) -> None:
        from .automation import source_display_label, source_type_label

        dialog = QDialog(self)
        dialog.setWindowTitle("Add Automatic Context Trigger")
        dialog.setModal(True)
        dialog.setMinimumWidth(500)
        dialog.setStyleSheet(settings_stylesheet(resource_path("assets")))

        shell = QVBoxLayout(dialog)
        shell.setContentsMargins(24, 22, 24, 22)
        shell.setSpacing(16)

        header = QLabel("Add Automatic Context Trigger")
        header.setObjectName("SettingsTitle")
        shell.addWidget(header)

        type_combo = QComboBox()
        type_combo.addItems(
            [
                "App name",
                "Website / URL",
                "macOS bundle ID",
                "Windows app",
            ]
        )
        source_edit = AppNameLineEdit()
        source_edit.setPlaceholderText("Microsoft Outlook")

        value_row = QHBoxLayout()
        value_row.setContentsMargins(0, 0, 0, 0)
        value_row.setSpacing(8)
        value_row.addWidget(source_edit, 1)
        choose_app_btn = QPushButton("Choose App…")
        choose_app_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        value_row.addWidget(choose_app_btn)

        value_hint = (
            "Examples: Mail, Microsoft Outlook, com.apple.mail, "
            "mail.google.com"
        )

        def update_placeholder() -> None:
            kind = type_combo.currentText()
            placeholders = {
                "App name": "Microsoft Outlook or Mail",
                "Website / URL": "mail.google.com or outlook.office.com",
                "macOS bundle ID": "com.apple.mail or com.microsoft.Outlook",
                "Windows app": "OUTLOOK.EXE or Microsoft Outlook",
            }
            source_edit.setPlaceholderText(placeholders[kind])
            choose_app_btn.setVisible(kind in ("App name", "macOS bundle ID"))

        type_combo.currentTextChanged.connect(lambda _text: update_placeholder())
        update_placeholder()

        def choose_app() -> None:
            app = self._choose_app_for_trigger()
            if not app:
                return
            if type_combo.currentText() == "macOS bundle ID":
                source_edit.setText(app.get("bundle_id") or "")
            else:
                source_edit.setText(app.get("name") or "")

        choose_app_btn.clicked.connect(choose_app)

        context_combo = QComboBox()
        context_combo.addItems(
            [
                "Email Editing",
                "General Editing",
                "PhD Thesis Chapter",
                "Academic Journal (Top-Tier)",
            ]
        )
        value_control = QWidget()
        value_control.setLayout(value_row)

        shell.addWidget(
            settings_row(
                "Match type",
                "An app name, a website, a macOS bundle id or a Windows app.",
                type_combo,
            )
        )
        shell.addWidget(settings_row("Value", value_hint, value_control))
        shell.addWidget(
            settings_row(
                "Context",
                "The editing context applied automatically on your next "
                "proofread.",
                context_combo,
            )
        )

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 6, 0, 0)
        footer.addStretch(1)
        footer.addWidget(buttons)
        shell.addLayout(footer)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        raw_value = source_edit.text().strip()
        if not raw_value:
            return

        prefixes = {
            "App name": "name:",
            "Website / URL": "url:",
            "macOS bundle ID": "bundle:",
            "Windows app": "exe:",
        }
        source = prefixes[type_combo.currentText()] + raw_value
        context = context_combo.currentText().strip()
        item = QListWidgetItem()
        card = AutomationRuleCard(
            source,
            context,
            self._icon_for_trigger_source(source),
            source_display_label(source),
            source_type_label(source),
            select_callback=lambda item=item: self.automation_list.setCurrentItem(
                item
            ),
        )
        item.setSizeHint(card.sizeHint())
        self.automation_list.addItem(item)
        self.automation_list.setItemWidget(item, card)
        self.automation_list.setCurrentItem(item)
        self._update_automation_summary()

    def _installed_apps_for_trigger(
        self, force: bool = False
    ) -> list[dict[str, Any]]:
        cached = getattr(self, "_installed_apps_cache", None)
        if cached is not None and not force:
            return cached
        result = self._scan_installed_apps(force=force)
        self._installed_apps_cache = result
        return result

    def _scan_installed_apps(self, force: bool = False) -> list[dict[str, Any]]:
        if platform.system() == "Darwin":
            return self._mac_installed_apps(force=force)
        try:
            editor = get_generic_editor()
            apps = editor.running_apps()
        except Exception:
            apps = []
        return apps or []

    @staticmethod
    def _mac_installed_apps(force: bool = False) -> list[dict[str, Any]]:
        # The scan reads and parses every app's Info.plist (~77 ms on this
        # machine, 2026-10-08) and the answer only changes when something is
        # installed, so it is kept for a few minutes instead of being redone
        # every time Settings opens.
        global _APP_LIST_CACHE
        now = time.monotonic()
        if (
            not force
            and _APP_LIST_CACHE is not None
            and now - _APP_LIST_CACHE[0] < APP_LIST_CACHE_S
        ):
            return [dict(app) for app in _APP_LIST_CACHE[1]]
        apps: dict[str, dict[str, Any]] = {}
        roots = [
            os.path.expanduser("~/Applications"),
            "/Applications",
            "/System/Applications",
        ]
        for root in roots:
            if not os.path.isdir(root):
                continue
            try:
                entries = os.listdir(root)
            except OSError:
                continue
            for entry in sorted(entries):
                if not entry.endswith(".app"):
                    continue
                path = os.path.join(root, entry)
                name = entry.removesuffix(".app")
                info_path = os.path.join(path, "Contents", "Info.plist")
                bundle_id = ""
                try:
                    import plistlib

                    with open(info_path, "rb") as f:
                        info = plistlib.load(f)
                    bundle_id = str(info.get("CFBundleIdentifier") or "")
                    display_name = str(
                        info.get("CFBundleDisplayName")
                        or info.get("CFBundleName")
                        or name
                    )
                    name = display_name
                except Exception:
                    pass
                if "bytemind" in bundle_id.lower() or "byteproof" in name.lower():
                    continue
                key = bundle_id.lower() or name.lower()
                apps.setdefault(
                    key,
                    {
                        "name": name,
                        "bundle_id": bundle_id,
                        "path": path,
                    },
                )
        result = sorted(apps.values(), key=lambda app: app["name"].lower())
        _APP_LIST_CACHE = (now, result)
        return result

    def _app_icon(self, app: dict[str, Any]) -> QIcon:
        # Asking macOS for an app's icon costs about 10 ms each, and the Live
        # Check tab asks for sixteen of them every time Settings opens
        # (measured 2026-10-08: ~310 ms to build the dialog, ~200 ms of it in
        # this tab). An app's icon does not change while ByteProof runs.
        cache_key = str(
            app.get("path")
            or app.get("bundle_id")
            or app.get("name")
            or app.get("exe")
            or ""
        )
        cached_icon = _APP_ICON_CACHE.get(cache_key)
        if cached_icon is not None:
            return cached_icon
        icon = self._lookup_app_icon(app)
        if cache_key and len(_APP_ICON_CACHE) < APP_ICON_CACHE_MAX:
            _APP_ICON_CACHE[cache_key] = icon
        return icon

    def _lookup_app_icon(self, app: dict[str, Any]) -> QIcon:
        """One real lookup of an app's icon (see _app_icon for the cache)."""
        path = ""
        try:
            if app.get("path") and os.path.exists(app["path"]):
                return QFileIconProvider().icon(QFileInfo(app["path"]))
            # A known app may be listed with a different identifier spelling
            # than the installed bundle (that is how Pages lost its icon), so
            # match against what is actually installed first.
            wanted_id = str(app.get("bundle_id") or "").strip().lower()
            wanted_name = str(app.get("name") or "").strip().lower()
            if platform.system() == "Darwin" and (wanted_id or wanted_name):
                for installed in self._installed_apps_for_trigger():
                    found_id = str(installed.get("bundle_id") or "").lower()
                    found_name = str(installed.get("name") or "").lower()
                    if (wanted_id and found_id == wanted_id) or (
                        wanted_name and found_name == wanted_name
                    ):
                        found_path = str(installed.get("path") or "")
                        if found_path and os.path.exists(found_path):
                            return QFileIconProvider().icon(QFileInfo(found_path))
            if platform.system() == "Darwin":
                bundle_id = app.get("bundle_id") or ""
                if bundle_id:
                    from AppKit import NSWorkspace

                    path = NSWorkspace.sharedWorkspace().absolutePathForAppBundleWithIdentifier_(
                        bundle_id
                    )
                if not path and app.get("name"):
                    from AppKit import NSWorkspace

                    path = NSWorkspace.sharedWorkspace().fullPathForApplication_(
                        app.get("name")
                    )
            else:
                path = app.get("exe") or ""
            if path and os.path.exists(path):
                return QFileIconProvider().icon(QFileInfo(path))
        except Exception:
            pass
        return QIcon()

    def choose_installed_app(
        self, existing: set[str] | None = None
    ) -> dict[str, Any] | None:
        """Let the user pick an installed application, with its real icon.

        Shared by Automation ("Choose App…") and Live Check ("Add App…"), so
        both offer the same searchable list of what is actually installed
        rather than whatever happens to be running.
        """
        skip = {str(value).lower() for value in (existing or set()) if value}
        dialog = QDialog(self)
        dialog.setWindowTitle("Choose App")
        dialog.setModal(True)
        dialog.setMinimumSize(420, 460)
        dialog.setStyleSheet(settings_stylesheet(resource_path("assets")))

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("Select an installed application")
        title.setObjectName("SettingsRowTitle")
        layout.addWidget(title)

        search_edit = QLineEdit()
        search_edit.setPlaceholderText("Search apps")
        search_edit.setClearButtonEnabled(True)
        layout.addWidget(search_edit)

        app_list = QListWidget()
        app_list.setIconSize(QSize(28, 28))
        layout.addWidget(app_list, 1)

        # The picker is a deliberate "show me what is installed" moment, so it
        # always rescans (the Live Check tab reads the cached list).
        apps = self._installed_apps_for_trigger(force=True)
        if not apps:
            layout.addWidget(QLabel("No installed applications found."))

        def repopulate(filter_text: str) -> None:
            app_list.clear()
            needle = filter_text.strip().lower()
            for app in apps:
                name = app.get("name") or "Unknown"
                bundle = app.get("bundle_id") or ""
                if skip and (
                    (bundle and bundle.lower() in skip) or name.lower() in skip
                ):
                    continue
                haystack = f"{name} {bundle}".lower()
                if needle and needle not in haystack:
                    continue
                label = f"{name}" + (f"  ·  {bundle}" if bundle else "")
                item = QListWidgetItem(label)
                icon = self._app_icon(app)
                if not icon.isNull():
                    item.setIcon(icon)
                item.setData(Qt.ItemDataRole.UserRole, app)
                app_list.addItem(item)

        search_edit.textChanged.connect(repopulate)
        repopulate("")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def on_double_clicked(_item: Any) -> None:
            dialog.accept()

        app_list.itemDoubleClicked.connect(on_double_clicked)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        item = app_list.currentItem()
        if item is None:
            return None
        app = item.data(Qt.ItemDataRole.UserRole)
        return app if isinstance(app, dict) else None

    def _choose_app_for_trigger(self) -> dict[str, Any] | None:
        """Automation's 'Choose App…': skip rules that already exist."""
        existing_names, existing_bundles = self._triggered_app_identifiers(
            self._read_automation_rules_from_list(),
        )
        return self.choose_installed_app(existing_names | existing_bundles)

    def _reset_automation_rules(self) -> None:
        from .automation import default_automation_rules

        self.settings.setdefault("automation", {})
        self.settings["automation"]["rules"] = default_automation_rules()
        self._populate_automation_rules(self.settings["automation"]["rules"])

    def _remove_automation_rule(self) -> None:
        row = self.automation_list.currentRow()
        if row >= 0:
            self.automation_list.takeItem(row)
            self._update_automation_summary()
            self._update_automation_card_selection()

    def pynput_to_qt(self, pynput_str: str) -> str:
        if not pynput_str:
            return ""
        parts = pynput_str.split('+')
        qt_parts = []
        is_macos = platform.system() == "Darwin"
        for p in parts:
            # Qt quirk: on macOS the Command key is reported as "Ctrl" and the
            # physical Control key is reported as "Meta". Mapping the other
            # way around silently changes Cmd shortcuts into Ctrl shortcuts
            # whenever settings are saved.
            if p == '<cmd>': qt_parts.append('Ctrl')
            elif p == '<ctrl>': qt_parts.append('Meta' if is_macos else 'Ctrl')
            elif p == '<shift>': qt_parts.append('Shift')
            elif p == '<alt>': qt_parts.append('Alt')
            elif p == '<return>': qt_parts.append('Return')
            elif p == '<esc>': qt_parts.append('Esc')
            else: qt_parts.append(p.upper() if len(p)==1 else p.capitalize())
        return '+'.join(qt_parts)

    def qt_to_pynput(self, qt_str: str) -> str:
        if not qt_str:
            return ""
        parts = qt_str.split('+')
        pynput_parts = []
        is_macos = platform.system() == "Darwin"
        for p in parts:
            if p == 'Ctrl': pynput_parts.append('<cmd>' if is_macos else '<ctrl>')
            elif p == 'Meta': pynput_parts.append('<ctrl>')
            elif p == 'Shift': pynput_parts.append('<shift>')
            elif p == 'Alt': pynput_parts.append('<alt>')
            elif p.lower() in ('return', 'enter'): pynput_parts.append('<return>')
            elif p.lower() in ('esc', 'escape'): pynput_parts.append('<esc>')
            else: pynput_parts.append(p.lower())
        return '+'.join(pynput_parts)

    @staticmethod
    def display_hotkey(hk: str) -> str:
        """Render a stored hotkey for humans: Cmd+Shift+L, Cmd+Shift+↩."""
        is_mac = platform.system() == "Darwin"
        text = hk
        for token, label in (
            ('<cmd>', 'Cmd' if is_mac else 'Ctrl'),
            ('<shift>', 'Shift'),
            ('<ctrl>', 'Ctrl'),
            ('<alt>', 'Option' if is_mac else 'Alt'),
            ('<return>', '↩'),
            ('<enter>', '↩'),
            ('<esc>', 'Esc'),
        ):
            text = text.replace(token, label)
        parts = [part.upper() if len(part) == 1 else part for part in text.split('+')]
        return '+'.join(parts)

    def init_connect_tab(self) -> None:
        page = QWidget()
        if self.connect_page is not None:
            self.pages.removeWidget(self.connect_page)
            self.connect_page.deleteLater()
        self.connect_page = page
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        
        title = settings_page_header("Connect")
        layout.addWidget(title)
        
        subtitle = QLabel("Select an AI provider. Free options are marked with a green badge.")
        subtitle.setObjectName("SettingsSubtitle")
        layout.addWidget(subtitle)
        
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setSpacing(8)
        content_layout.setContentsMargins(0, 0, 0, 0)
        
        active_provider = self.settings.get("active_provider", LOCAL_MODEL_PROVIDER)
        
        self.provider_buttons = {}
        self.provider_status_labels = {}
        
        for provider_name, provider_info in PROVIDERS.items():
            frame = QFrame()
            frame.setObjectName("ProviderCard")
            row = QHBoxLayout(frame)
            row.setContentsMargins(16, 14, 16, 14)
            
            info_layout = QVBoxLayout()
            info_layout.setSpacing(2)
            
            name_layout = QHBoxLayout()
            name_layout.setSpacing(8)
            
            lbl_name = QLabel(provider_name)
            lbl_name.setObjectName("SettingsRowTitle")
            name_layout.addWidget(lbl_name)
            
            if provider_info.get("is_local"):
                badge_text = "LOCAL"
            elif provider_info.get("is_free"):
                badge_text = "FREE"
            else:
                badge_text = ""
            if badge_text:
                free_badge = QLabel(badge_text)
                free_badge.setObjectName("SettingsBadge")
                name_layout.addWidget(free_badge)
            
            name_layout.addStretch()
            info_layout.addLayout(name_layout)
            
            keys = self.settings.get("providers", {}).get(provider_name, {}).get("api_keys", [])
            has_keys = len(keys) > 0
            is_ollama = provider_name == "Ollama (Local)"
            
            if provider_info.get("is_local"):
                status_text = "Private, offline · no API key needed"
                status_kind = "success"
            elif is_ollama:
                status_text = "Runs locally — no API key needed"
                status_kind = "success"
            elif has_keys:
                status_text = "API key configured"
                status_kind = "success"
            else:
                status_text = "No API key set"
                status_kind = "faint"
            
            if provider_name == active_provider:
                status_text += " · Active"
            
            lbl_status = QLabel(status_text)
            lbl_status.setObjectName("SettingsStatus")
            tone(lbl_status, status_kind)
            self.provider_status_labels[provider_name] = lbl_status

            info_layout.addWidget(lbl_status)

            if not provider_info.get("is_local") and not is_ollama:
                privacy_note = QLabel(
                    "Selected text is sent to this provider — Local AI keeps "
                    "everything on your computer."
                )
                privacy_note.setObjectName("SettingsHint")
                privacy_note.setWordWrap(True)
                info_layout.addWidget(privacy_note)

            row.addLayout(info_layout, stretch=1)
            
            btn_activate = QPushButton("Use")
            btn_activate.setCheckable(True)
            btn_activate.setChecked(provider_name == active_provider)
            btn_activate.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_activate.clicked.connect(lambda checked, n=provider_name: self.set_active_provider(n))
            self.provider_buttons[provider_name] = btn_activate

            btn_set = QPushButton("Configure")
            btn_set.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_set.clicked.connect(lambda checked, n=provider_name: self.open_provider_settings(n))
            
            row.addWidget(btn_activate)
            row.addWidget(btn_set)
            
            content_layout.addWidget(frame)
        
        scroll.setWidget(content)
        layout.addWidget(scroll)
        self.pages.addWidget(self.connect_page)
        self._refresh_connect_tab()

    def _refresh_connect_tab(self) -> None:
        """Update provider cards in place without rebuilding the page."""
        active_provider = self.settings.get("active_provider", LOCAL_MODEL_PROVIDER)
        access = get_access_status()
        free_mode = access.get("tier") == "free"
        for provider_name, btn in self.provider_buttons.items():
            btn.setChecked(provider_name == active_provider)
            provider_info = PROVIDERS.get(provider_name, {})
            is_local = bool(
                provider_info.get("is_local") or provider_name == "Ollama (Local)"
            )
            if free_mode and not is_local:
                btn.setEnabled(False)
                btn.setToolTip("Requires a ByteProof license")
            else:
                btn.setEnabled(True)
                btn.setToolTip("")
            if provider_name == active_provider:
                btn.setText("Active")
                btn.setObjectName("PrimaryBtn")
            else:
                btn.setText("Use")
                btn.setObjectName("")
            restyle(btn)

        for provider_name, lbl in self.provider_status_labels.items():
            keys = self.settings.get("providers", {}).get(provider_name, {}).get("api_keys", [])
            has_keys = len(keys) > 0
            is_ollama = provider_name == "Ollama (Local)"
            provider_info = PROVIDERS.get(provider_name, {})

            if provider_info.get("is_local"):
                status_text = "Private, offline · no API key needed"
                status_kind = "success"
            elif is_ollama:
                status_text = "Runs locally — no API key needed"
                status_kind = "success"
            elif has_keys:
                status_text = "API key configured"
                status_kind = "success"
            else:
                status_text = "No API key set"
                status_kind = "faint"

            if provider_name == active_provider:
                status_text += " · Active"
            if free_mode and not (
                provider_info.get("is_local") or provider_name == "Ollama (Local)"
            ):
                status_text += " · License required"
            lbl.setText(status_text)
            lbl.setObjectName("SettingsStatus")
            tone(lbl, status_kind)

    def init_local_tab(self) -> None:
        page = QWidget()
        if self.local_page is not None:
            self.pages.removeWidget(self.local_page)
            self.local_page.deleteLater()
        self.local_page = page

        outer_layout = QVBoxLayout(page)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(16)

        title = settings_page_header("Local AI")
        layout.addWidget(title)

        subtitle = QLabel(
            "Private, offline proofreading on your computer. Download once and "
            "run it locally — no account, no API key, no internet needed. "
            "The $49 license unlocks unlimited use."
        )
        subtitle.setWordWrap(True)
        subtitle.setObjectName("SettingsRowHelper")
        layout.addWidget(subtitle)

        storage_row = QHBoxLayout()
        self.storage_label = QLabel()
        self.storage_label.setObjectName("SettingsRowHelper")
        storage_row.addWidget(self.storage_label)
        storage_row.addStretch()
        self.btn_cleanup = QPushButton("Clean Up Unused Files")
        self.btn_cleanup.setObjectName("LinkBtn")
        self.btn_cleanup.setFlat(True)
        self.btn_cleanup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cleanup.clicked.connect(self._clean_up_cache_now)
        storage_row.addWidget(self.btn_cleanup)
        layout.addLayout(storage_row)
        self._update_storage_label()

        hw = detect_hardware()
        recommended = recommend_model(hw)
        hw_card = QFrame()
        hw_card.setObjectName("ProviderCard")
        hw_layout = QVBoxLayout(hw_card)
        hw_layout.setContentsMargins(16, 14, 16, 14)
        hw_layout.setSpacing(4)
        hw_title = QLabel("Your computer")
        hw_title.setObjectName("SettingsCardTitle")
        hw_layout.addWidget(hw_title)
        hw_line1 = QLabel(f"{hw['display_ram']} RAM · {hw['chip']}")
        hw_line1.setObjectName("SettingsValue")
        hw_layout.addWidget(hw_line1)
        self.local_recommend_label = QLabel()
        self.local_recommend_label.setObjectName("SettingsValue")
        tone(self.local_recommend_label, "primary")
        self.local_recommend_label.setText(
            f"Recommended: {recommended['name']} ({recommended['params']}) · "
            f"{model_size_label(recommended)}"
        )
        hw_layout.addWidget(self.local_recommend_label)
        layout.addWidget(hw_card)

        self.local_progress = QProgressBar()
        self.local_progress.setVisible(False)
        self.local_progress.setTextVisible(True)
        layout.addWidget(self.local_progress)

        self.local_status_label = QLabel("")
        self.local_status_label.setWordWrap(True)
        self.local_status_label.setObjectName("SettingsValue")
        layout.addWidget(self.local_status_label)

        models_title = QLabel("Models")
        models_title.setObjectName("SectionLabel")
        layout.addWidget(models_title)

        self.local_model_cards = {}
        for model in MODEL_CATALOG:
            card = QFrame()
            card.setObjectName("ProviderCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 14, 16, 14)
            row.setSpacing(10)

            info_col = QVBoxLayout()
            info_col.setSpacing(3)
            name_row = QHBoxLayout()
            name_row.setSpacing(8)
            name_lbl = QLabel(model["name"])
            name_lbl.setObjectName("SettingsRowTitle")
            name_row.addWidget(name_lbl)
            tag_lbl = QLabel(model["tag"])
            tag_lbl.setObjectName("SettingsBadge")
            name_row.addWidget(tag_lbl)
            name_row.addStretch()
            info_col.addLayout(name_row)

            meta_lbl = QLabel(
                f"{model_size_label(model)} · needs {model['min_ram_gb']}+ GB RAM · "
                f"License: {model['license']}"
            )
            meta_lbl.setObjectName("SettingsHint")
            info_col.addWidget(meta_lbl)

            status_lbl = QLabel("")
            status_lbl.setObjectName("SettingsStatus")
            tone(status_lbl, "success")
            info_col.addWidget(status_lbl)

            desc_lbl = QLabel(model.get("description", ""))
            desc_lbl.setWordWrap(True)
            desc_lbl.setObjectName("SettingsHint")
            info_col.addWidget(desc_lbl)

            row.addLayout(info_col, stretch=1)

            btn_use = QPushButton("Use")
            btn_use.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn_use.clicked.connect(lambda checked=False, mid=model["id"]: self._use_local_model(mid))

            btn_download = QPushButton("Download")
            btn_download.setObjectName("PrimaryBtn")
            btn_download.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn_download.clicked.connect(lambda checked=False, mid=model["id"]: self._download_local_model(mid))

            btn_remove = QPushButton("Remove")
            btn_remove.setObjectName("DangerBtn")
            btn_remove.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            btn_remove.clicked.connect(lambda checked=False, mid=model["id"]: self._remove_local_model(mid))

            row.addWidget(btn_use)
            row.addWidget(btn_download)
            row.addWidget(btn_remove)
            layout.addWidget(card)

            self.local_model_cards[model["id"]] = {
                "status": status_lbl,
                "download": btn_download,
                "remove": btn_remove,
                "use": btn_use,
            }

        engine_card = QFrame()
        engine_card.setObjectName("ProviderCard")
        engine_layout = QVBoxLayout(engine_card)
        engine_layout.setContentsMargins(16, 14, 16, 14)
        engine_layout.setSpacing(6)
        engine_title = QLabel("Local engine")
        engine_title.setObjectName("SettingsCardTitle")
        engine_layout.addWidget(engine_title)
        self.local_engine_status = QLabel()
        self.local_engine_status.setWordWrap(True)
        self.local_engine_status.setObjectName("SettingsValue")
        engine_layout.addWidget(self.local_engine_status)
        engine_buttons = QHBoxLayout()
        self.btn_start_server = QPushButton("Start Server")
        self.btn_start_server.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_start_server.clicked.connect(self._start_local_server)
        self.btn_stop_server = QPushButton("Stop Server")
        self.btn_stop_server.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.btn_stop_server.clicked.connect(self._stop_local_server)
        engine_buttons.addWidget(self.btn_start_server)
        engine_buttons.addWidget(self.btn_stop_server)
        engine_buttons.addStretch()
        engine_layout.addLayout(engine_buttons)
        layout.addWidget(engine_card)

        layout.addStretch()
        scroll.setWidget(content)
        outer_layout.addWidget(scroll)
        self.pages.addWidget(self.local_page)
        self._refresh_local_tab()

    def _use_local_model(self, model_id: str) -> None:
        self.settings["active_provider"] = LOCAL_MODEL_PROVIDER
        self.settings["local_model"]["active_model"] = model_id
        self.settings["providers"][LOCAL_MODEL_PROVIDER]["model"] = model_id
        parent = _find_owner_window(self)
        if parent is not None:
            parent._apply_local_model_selection(model_id)
        self._refresh_connect_tab()
        self._refresh_local_tab()

    def _update_storage_label(self) -> None:
        try:
            usage = local_storage_usage()
            total_gb = usage["total"] / (1024 ** 3)
            self.storage_label.setText(f"Storage used: {total_gb:.2f} GB")
        except Exception:
            self.storage_label.setText("Storage used: —")

    def _clean_up_cache_now(self) -> None:
        if getattr(self, "_cache_cleanup_running", False):
            return
        self._cache_cleanup_running = True
        self.btn_cleanup.setEnabled(False)
        active = self.settings.get("local_model", {}).get("active_model")
        worker = CacheCleanupWorker(active)
        self._cache_cleanup_worker = worker
        worker.done.connect(self._on_cache_cleanup_done)
        worker.start()

    def _on_cache_cleanup_done(self, result: dict) -> None:
        self._cache_cleanup_running = False
        self.btn_cleanup.setEnabled(True)
        self._update_storage_label()
        if result.get("error"):
            self.local_status_label.setText("Cleanup failed. Files may be in use.")
            return
        freed = sum(
            int(v)
            for k, v in result.items()
            if k.endswith("_freed") and isinstance(v, (int, float))
        )
        if freed > 0:
            self.local_status_label.setText(
                f"Cleanup complete — freed {freed / (1024 ** 3):.2f} GB."
            )
        else:
            self.local_status_label.setText("Storage is already tidy — nothing to clean.")

    def _download_local_model(self, model_id: str) -> None:
        if self._download_in_progress():
            self.local_status_label.setText("A download is already in progress.")
            return
        self._local_downloading = model_id
        for mid, widgets in self.local_model_cards.items():
            widgets["download"].setEnabled(mid != model_id)
            if mid == model_id:
                widgets["download"].setText("Downloading…")
        self.local_status_label.setObjectName("SettingsValue")
        self.local_status_label.setText(f"Preparing {get_model(model_id)['name']}…")

        worker = LocalModelDownloadWorker(model_id)
        parent_window = _find_owner_window(self)
        if parent_window is not None:
            parent_window._local_download_worker = worker
        worker.progress.connect(self._on_local_download_progress)
        worker.done.connect(self._on_local_download_done)
        worker.failed.connect(self._on_local_download_failed)
        worker.cancelled.connect(self._on_local_download_cancelled)
        worker.start()

    def _on_local_download_progress(self, done: int, total: int, stage: str) -> None:
        try:
            shown_done = 0
            if total > 0:
                shown_done = min(done, total)
                pct = int(shown_done * 100 / total) if total else 0
                size_text = f"{_format_bytes(shown_done)} / {_format_bytes(total)} ({pct}%)"
                self.local_progress.setRange(0, total)
                self.local_progress.setValue(shown_done)
                self.local_progress.setFormat(size_text)
                self.local_status_label.setObjectName("SettingsValue")
                tone(self.local_status_label, "warning")
                self.local_status_label.setText(
                    f"{stage or 'Downloading'} — {size_text}"
                )
            else:
                self.local_progress.setRange(0, 0)
                self.local_progress.setFormat(stage or "Working…")
            self.local_progress.setVisible(True)
            downloading = getattr(self, "_local_downloading", None)
            if downloading is not None and downloading in self.local_model_cards:
                card_status = self.local_model_cards[downloading]["status"]
                if total > 0:
                    pct = int(shown_done * 100 / total) if total else 0
                    if stage.startswith("Verifying"):
                        card_status.setText(f"Verifying… {pct}%")
                    else:
                        card_status.setText(
                            f"Downloading {pct}% · {_format_bytes(shown_done)} / "
                            f"{_format_bytes(total)}"
                        )
                else:
                    card_status.setText(stage or "Downloading…")
                card_status.setObjectName("SettingsStatus")
                tone(card_status, "warning")
        except RuntimeError:
            pass

    def _on_local_download_done(self, model_id: str) -> None:
        try:
            self._local_downloading = None
            self.local_progress.setVisible(False)
            self._use_local_model(model_id)
            self.local_status_label.setObjectName("SettingsValue")
            tone(self.local_status_label, "success")
            self.local_status_label.setText(
                f"{get_model(model_id)['name']} is installed and ready. "
                "It starts automatically when you proofread."
            )
        except RuntimeError:
            pass

    def _on_local_download_failed(self, error: str) -> None:
        try:
            self._local_downloading = None
            self.local_progress.setVisible(False)
            self.local_status_label.setObjectName("SettingsValue")
            tone(self.local_status_label, "error")
            self.local_status_label.setText(f"Download failed: {error}")
            self._refresh_local_tab()
        except RuntimeError:
            pass

    def _on_local_download_cancelled(self) -> None:
        try:
            self._local_downloading = None
            self.local_progress.setVisible(False)
            self.local_status_label.setObjectName("SettingsRowHelper")
            self.local_status_label.setText(
                "Download cancelled. You can resume it later from this tab."
            )
            self._refresh_local_tab()
        except RuntimeError:
            pass

    def _remove_local_model(self, model_id: str) -> None:
        model = get_model(model_id)
        answer = QMessageBox.question(
            self,
            "Remove Model",
            f"Remove {model['name']} from this computer?\n\n"
            "You can download it again later.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        info = local_server_info()
        if info.get("running") and info.get("model_id") == model_id:
            stop_local_server()
        if remove_model(model_id):
            self._refresh_local_tab()
        else:
            QMessageBox.warning(self, "Remove Model", "Could not remove the model file.")

    def _start_local_server(self) -> None:
        if self._download_in_progress():
            self.local_status_label.setText(
                "Wait for the model download to finish, then start the server."
            )
            return
        model_id = (
            resolve_model_id(self.settings.get("local_model", {}).get("active_model"))
        )
        worker = LocalServerWorker(model_id, "start")
        parent_window = _find_owner_window(self)
        if parent_window is not None:
            parent_window._local_server_worker = worker
        worker.progress.connect(self._on_local_download_progress)
        worker.result.connect(self._on_local_server_result)
        worker.cancelled.connect(self._on_local_server_cancelled)
        worker.start()

    def _stop_local_server(self) -> None:
        worker = LocalServerWorker(None, "stop")
        parent_window = _find_owner_window(self)
        if parent_window is not None:
            parent_window._local_server_worker = worker
        worker.result.connect(self._on_local_server_result)
        worker.start()

    def _on_local_server_result(self, ok: bool, message: str) -> None:
        try:
            self.local_progress.setVisible(False)
            if ok:
                self.local_status_label.setObjectName("SettingsValue")
                tone(self.local_status_label, "success")
            else:
                self.local_status_label.setObjectName("SettingsValue")
                tone(self.local_status_label, "error")
            self.local_status_label.setText(message)
            self._refresh_local_tab()
        except RuntimeError:
            pass

    def _on_local_server_cancelled(self) -> None:
        try:
            self.local_progress.setVisible(False)
            self.local_status_label.setObjectName("SettingsRowHelper")
            self.local_status_label.setText("Local AI startup cancelled.")
            self._refresh_local_tab()
        except RuntimeError:
            pass

    def _refresh_local_tab(self) -> None:
        if not hasattr(self, "local_model_cards"):
            return
        if hasattr(self, "storage_label"):
            self._update_storage_label()
        active_model = resolve_model_id(self.settings.get("local_model", {}).get("active_model"))
        self.settings["local_model"]["active_model"] = active_model
        self.settings["providers"][LOCAL_MODEL_PROVIDER]["model"] = active_model

        for model_id, widgets in self.local_model_cards.items():
            installed = is_model_installed(model_id)
            status_lbl = widgets["status"]
            download_btn = widgets["download"]
            remove_btn = widgets["remove"]
            use_btn = widgets["use"]
            is_active = (
                installed
                and model_id == active_model
                and self.settings.get("active_provider") == LOCAL_MODEL_PROVIDER
            )
            downloading = getattr(self, "_local_downloading", None) == model_id
            if downloading:
                status_lbl.setText("Downloading…")
                status_lbl.setObjectName("SettingsStatus")
                tone(status_lbl, "warning")
                download_btn.setText("Downloading…")
                download_btn.setEnabled(False)
            elif installed:
                status_lbl.setText("Installed")
                status_lbl.setObjectName("SettingsStatus")
                tone(status_lbl, "success")
                download_btn.setText("Installed")
                download_btn.setEnabled(False)
                remove_btn.setEnabled(True)
            else:
                status_lbl.setText("Not downloaded")
                status_lbl.setObjectName("SettingsHint")
                download_btn.setText("Download")
                download_btn.setEnabled(True)
                remove_btn.setEnabled(False)
            if is_active:
                use_btn.setText("Active")
                use_btn.setEnabled(False)
                use_btn.setObjectName("PrimaryBtn")
            else:
                use_btn.setText("Use")
                use_btn.setEnabled(installed)
                use_btn.setObjectName("")
            restyle(use_btn)

        info = local_server_info()
        if info.get("running"):
            self.local_engine_status.setObjectName("SettingsValue")
            tone(self.local_engine_status, "success")
            self.local_engine_status.setText(
                f"Running · {info.get('model_id')} · {info.get('base_url')}"
            )
            self.btn_start_server.setEnabled(False)
            self.btn_stop_server.setEnabled(True)
        else:
            self.local_engine_status.setObjectName("SettingsHint")
            self.local_engine_status.setText("Engine stopped. It starts automatically when you proofread.")
            self.btn_start_server.setEnabled(True)
            self.btn_stop_server.setEnabled(False)

    def _download_in_progress(self) -> bool:
        if getattr(self, "_local_downloading", None):
            return True
        parent = _find_owner_window(self)
        if parent is None:
            return False
        worker = getattr(parent, "_local_download_worker", None)
        return worker is not None and worker.isRunning()

    def init_license_tab(self) -> None:
        page = QWidget()
        self.license_page = page
        outer_layout = QVBoxLayout(page)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(20)
        
        header_layout = QHBoxLayout()
        header_layout.setSpacing(15)
        header_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        
        logo_path = resource_path(os.path.join("logo", "logo.svg"))
        if os.path.exists(logo_path):
            try:
                logo_widget = QSvgWidget(logo_path)
                logo_widget.setFixedSize(60, 60)
                logo_widget.setCursor(Qt.CursorShape.PointingHandCursor)
                def on_logo_click(a0):
                    webbrowser.open(PRODUCT_URL)
                logo_widget.mousePressEvent = on_logo_click
                header_layout.addWidget(logo_widget)
            except Exception:
                pass
        
        company_info_layout = QVBoxLayout()
        company_info_layout.setSpacing(2)
        
        lbl_company = QLabel(COMPANY_NAME)
        lbl_company.setObjectName("SettingsHero")
        
        lbl_reg = QLabel("A New Zealand registered company")
        lbl_reg.setObjectName("SettingsValue")
        lbl_reg.setObjectName("SettingsRowHelper")
        
        lbl_email = QLabel(f'<a href="mailto:{SUPPORT_EMAIL}" style=f"color: {SHELL_PRIMARY}; text-decoration: none;">Contact: {SUPPORT_EMAIL}</a>')
        lbl_email.setObjectName("SettingsValue")
        lbl_email.setOpenExternalLinks(True)
        lbl_email.setCursor(Qt.CursorShape.PointingHandCursor)
        lbl_website = QLabel(f'<a href="{PRODUCT_URL}" style=f"color: {SHELL_PRIMARY}; text-decoration: none;">{PRODUCT_URL.replace("https://", "")}</a>')
        lbl_website.setObjectName("SettingsValue")
        lbl_website.setOpenExternalLinks(True)
        lbl_website.setCursor(Qt.CursorShape.PointingHandCursor)
        
        company_info_layout.addWidget(lbl_company)
        company_info_layout.addWidget(lbl_reg)
        company_info_layout.addWidget(lbl_email)
        company_info_layout.addWidget(lbl_website)
        header_layout.addLayout(company_info_layout)
        header_layout.addStretch()
        
        layout.addLayout(header_layout)
        
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setObjectName("SettingsRowDivider")
        layout.addWidget(line)

        title = settings_page_header(
            "License",
            "What this copy of ByteProof is entitled to. "
        )
        layout.addWidget(title)
        
        self.status_frame = QFrame()
        self.status_frame.setObjectName("LicenseCard")
        vbox = QVBoxLayout(self.status_frame)
        vbox.setContentsMargins(16, 14, 16, 14)
        vbox.setSpacing(6)
        
        self.lbl_status = QLabel()
        self.lbl_status.setObjectName("SettingsHero")
        
        self.lbl_msg = QLabel()
        
        lic_info = get_license_info()
        lic_status = lic_info.get("status", "unlicensed")
        trial_ts = ensure_trial_started()
        trial = get_trial_status(trial_ts)

        if lic_status == "licensed":
            self.lbl_status.setText("Licensed")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "success")
            if lic_info.get("key_display"):
                self.lbl_msg.setText(
                    f"License key {lic_info.get('key_display', '')} is active "
                    "on this computer."
                )
            else:
                self.lbl_msg.setText(
                    f"Licensed to {lic_info.get('email', 'Unknown')}."
                )
            self.lbl_msg.setObjectName("SettingsValue")
            tone(self.lbl_msg, "success")
        elif lic_status == "expired":
            self.lbl_status.setText("License Expired")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "error")
            self.lbl_msg.setText(f"License for {lic_info.get('email', 'Unknown')} has expired. Please renew.")
            self.lbl_msg.setObjectName("SettingsValue")
            tone(self.lbl_msg, "error")
        elif trial["in_trial"]:
            self.lbl_status.setText(f"Free Trial ({trial['days_left']} day{'s' if trial['days_left'] != 1 else ''} left)")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "warning")
            self.lbl_msg.setText("Support development by purchasing a license.")
            self.lbl_msg.setObjectName("SettingsRowHelper")
        else:
            self.lbl_status.setText("Trial Expired")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "error")
            self.lbl_msg.setText("Your free trial has ended. Purchase a license to continue.")
            self.lbl_msg.setObjectName("SettingsValue")
            tone(self.lbl_msg, "error")
        
        vbox.addWidget(self.lbl_status)
        vbox.addWidget(self.lbl_msg)
        layout.addWidget(self.status_frame)
        
        self.btn_buy = QPushButton("Purchase License ($49)")
        self.btn_buy.setObjectName("PrimaryBtn")
        self.btn_buy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_buy.clicked.connect(lambda: open_purchase_url(self))

        self.btn_auto_activate = QPushButton(already_paid_label())
        self.btn_auto_activate.setObjectName("LinkBtn")
        self.btn_auto_activate.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auto_activate.clicked.connect(self._auto_activate_from_email)

        # One action row: the purchase button, with the quieter route for a
        # license bought on the website beside it.
        license_actions = QHBoxLayout()
        license_actions.setContentsMargins(0, 0, 0, 0)
        license_actions.setSpacing(12)
        license_actions.addWidget(self.btn_buy)
        license_actions.addWidget(self.btn_auto_activate)
        license_actions.addStretch(1)
        layout.addLayout(license_actions)

        self.btn_deactivate = QPushButton("Deactivate This Computer")
        self.btn_deactivate.setObjectName("DangerBtn")
        self.btn_deactivate.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_deactivate.clicked.connect(self.deactivate_license_clicked)

        self.btn_manage_licenses = QPushButton("Manage My Licenses")
        self.btn_manage_licenses.setObjectName("LinkBtn")
        self.btn_manage_licenses.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_manage_licenses.setToolTip(
            "Email yourself a link to see your license key and the computers "
            "it is active on."
        )
        self.btn_manage_licenses.clicked.connect(self.manage_licenses_clicked)

        license_manage_row = QHBoxLayout()
        license_manage_row.setContentsMargins(0, 0, 0, 0)
        license_manage_row.setSpacing(12)
        license_manage_row.addWidget(self.btn_deactivate)
        license_manage_row.addWidget(self.btn_manage_licenses)
        license_manage_row.addStretch(1)
        layout.addLayout(license_manage_row)
        
        if lic_status == "licensed" and lic_info.get("expiry") is None:
            self.btn_buy.setVisible(False)
            self.btn_auto_activate.setVisible(False)
            self.btn_deactivate.setVisible(True)
        else:
            self.btn_deactivate.setVisible(False)

        layout.addStretch()
        
        lbl_copy = QLabel(f"Version {APP_VERSION} · Copyright 2026 ByteMind Ltd. All rights reserved.")
        lbl_copy.setObjectName("SettingsHint")
        layout.addWidget(lbl_copy)

        scroll.setWidget(content)
        outer_layout.addWidget(scroll)
        self.pages.addWidget(page)

    def init_updates_tab(self) -> None:
        page = QWidget()
        self.updates_page = page
        outer_layout = QVBoxLayout(page)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(18)

        title = settings_page_header(
            "Updates",
            "Which build you are on, and whether a newer one exists. "
        )
        layout.addWidget(title)

        version_group, version_layout = settings_section("This Build")

        self.version_label = QLabel(APP_VERSION)
        self.version_label.setObjectName("SettingsDisplay")
        tone(self.version_label, "primary")
        version_layout.addWidget(self.version_label)

        channel = QLabel("Beta build" if "-" in APP_VERSION else "Release build")
        channel.setObjectName("SettingsHint")
        version_layout.addWidget(channel)

        self.update_check_btn = QPushButton("Check for Updates")
        self.update_check_btn.setObjectName("SmallBtn")
        self.update_check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_check_btn.clicked.connect(self._start_update_check)
        version_layout.addWidget(
            settings_row(
                "Check for updates",
                "ByteProof checks on its own when the app opens.",
                self.update_check_btn,
            )
        )

        version_layout.addSpacing(10)

        layout.addWidget(version_group)

        scroll.setWidget(content)
        outer_layout.addWidget(scroll)
        self.pages.addWidget(page)

    def set_active_provider(self, name: str) -> None:
        self.settings["active_provider"] = name
        self._refresh_connect_tab()

    def open_provider_settings(self, provider_name: str) -> None:
        provider_info = PROVIDERS.get(provider_name, {})
        if provider_info.get("is_local"):
            row = self._row_for_page("local_page")
            self.sidebar.setCurrentRow(row)
            self.change_page(row)
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(f"Configure {provider_name}")
        dialog.setModal(True)
        dialog.resize(440, 320)
        layout = QVBoxLayout(dialog)
        layout.setSpacing(12)
        
        install_guide = provider_info.get("install_guide", "")
        is_ollama = provider_name == "Ollama (Local)"
        key_inputs: list[QLineEdit] = []
        
        if install_guide:
            guide_frame = QFrame()
            guide_frame.setObjectName("SettingsCallout")
            guide_layout = QVBoxLayout(guide_frame)
            guide_layout.setContentsMargins(16, 14, 16, 14)
            guide_layout.setSpacing(3)
            guide_title = QLabel("Getting Started")
            guide_title.setObjectName("SettingsCardTitle")
            tone(guide_title, "primary")
            guide_layout.addWidget(guide_title)
            guide_text = QLabel(install_guide)
            guide_text.setWordWrap(True)
            guide_text.setObjectName("SettingsValue")
            tone(guide_text, "primary")
            guide_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            guide_layout.addWidget(guide_text)
            layout.addWidget(guide_frame)
        
        form = QFormLayout()
        
        default_url = PROVIDERS[provider_name]["base_url"]
        current_url = self.settings["providers"][provider_name].get("base_url", default_url)
        input_url = QLineEdit(current_url)
        if not is_ollama:
            form.addRow("Base URL:", input_url)
        
        default_model = PROVIDERS[provider_name]["model"]
        current_model = self.settings["providers"][provider_name].get("model", default_model)
        input_model = QLineEdit(current_model)
        model_label = "Model (change if using a different one):" if is_ollama else "Model:"
        form.addRow(model_label, input_model)
        
        layout.addLayout(form)
        
        if is_ollama:
            ollama_note = QLabel(
                "Ollama must be running in the background. Start it from "
                "Applications or run 'ollama serve' in Terminal."
            )
            ollama_note.setWordWrap(True)
            ollama_note.setObjectName("SettingsHint")
            layout.addWidget(ollama_note)
        else:
            layout.addWidget(QLabel("API Keys (Up to 5):"))
            
            current_keys = self.settings["providers"][provider_name].get("api_keys", [])
            while len(current_keys) < 5:
                current_keys.append("")
                
            for i in range(5):
                inp = QLineEdit(current_keys[i])
                inp.setPlaceholderText(f"API Key {i+1}")
                inp.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
                key_inputs.append(inp)
                layout.addWidget(inp)

        test_row = QHBoxLayout()
        test_btn = QPushButton("Test Connection")
        test_btn.setObjectName("SmallBtn")
        test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_result_lbl = QLabel("")
        test_result_lbl.setWordWrap(True)
        test_result_lbl.setObjectName("SettingsHint")
        test_row.addWidget(test_btn)
        test_row.addWidget(test_result_lbl, stretch=1)
        layout.addLayout(test_row)
        dialog_closed = {"value": False}

        def _on_dialog_closed(_result: int) -> None:
            dialog_closed["value"] = True

        dialog.finished.connect(_on_dialog_closed)

        def _update_test_enabled() -> None:
            if is_ollama:
                test_btn.setEnabled(True)
            else:
                test_btn.setEnabled(any(k.text().strip() for k in key_inputs))

        if not is_ollama:
            for inp in key_inputs:
                inp.textChanged.connect(lambda *_: _update_test_enabled())
        _update_test_enabled()

        def run_connection_test() -> None:
            test_btn.setEnabled(False)
            test_btn.setText("Testing…")
            test_result_lbl.setText("")
            test_result_lbl.setObjectName("SettingsHint")

            raw_url = input_url.text().strip()
            while raw_url.endswith("/"):
                raw_url = raw_url[:-1]
            first_key = ""
            if not is_ollama:
                first_key = next((k.text().strip() for k in key_inputs if k.text().strip()), "")

            worker = ConnectionTestWorker(
                first_key,
                raw_url,
                input_model.text().strip(),
                provider_name,
            )
            # Keep the worker alive on the main window; a dialog-owned
            # reference would let Qt destroy the thread while it is running.
            parent_window = _find_owner_window(self)
            if parent_window is not None:
                parent_window._provider_test_worker = worker
            worker.result.connect(lambda ok, msg: _on_test_done(ok, msg))
            worker.start()

        def _on_test_done(ok: bool, message: str) -> None:
            if dialog_closed["value"]:
                return
            try:
                test_btn.setEnabled(True)
                test_btn.setText("Test Connection")
                if ok:
                    test_result_lbl.setObjectName("SettingsStatus")
                    tone(test_result_lbl, "success")
                else:
                    test_result_lbl.setObjectName("SettingsStatus")
                    tone(test_result_lbl, "error")
                test_result_lbl.setText(message)
            except RuntimeError:
                # Dialog was destroyed while the test was running.
                pass

        test_btn.clicked.connect(run_connection_test)
            
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if not is_ollama:
                new_keys = [k.text().strip() for k in key_inputs if k.text().strip()]
                self.settings["providers"][provider_name]["api_keys"] = new_keys
                
                raw_url = input_url.text().strip()
                raw_url = raw_url.removesuffix("/")
                self.settings["providers"][provider_name]["base_url"] = raw_url
            
            self.settings["providers"][provider_name]["model"] = input_model.text().strip()
            self._refresh_connect_tab()

    def _auto_activate_from_email(self) -> None:

        title, prompt = activation_prompt()
        value, ok = QInputDialog.getText(
            self,
            title,
            prompt,
        )
        if not ok or not value.strip():
            return
        self.btn_auto_activate.setEnabled(False)
        worker = ActivationWorker("key", value.strip())
        parent_window = _find_owner_window(self)
        if parent_window is not None:
            parent_window._activation_worker = worker
        worker.done.connect(self._on_auto_activation_done)
        worker.start()

    def _on_auto_activation_done(self, ok: bool, message: str) -> None:
        self.btn_auto_activate.setEnabled(True)
        if ok:
            detail = (
                f"ByteProof is now licensed for {message}."
                if message and "@" in message
                else "ByteProof is now licensed on this computer."
            )
            QMessageBox.information(
                self,
                "Activation Successful",
                detail,
            )
            self.settings["license"]["status"] = "licensed"
            self._refresh_license_tab()
            # The General page was built while this machine was unlicensed, so
            # its licence-gated rows have to be told the tier changed.
            self.refresh_license_gated_rows()
            parent = self.parent()
            if isinstance(parent, ProofreaderApp):
                parent._update_proofread_button()
            save_runtime_settings(self.settings)
        else:
            QMessageBox.warning(self, "Activation Failed", message)
        
    def _hotkey_snapshot(
        self, general: dict[str, Any] | None = None
    ) -> dict[str, str]:
        data = general if general is not None else self.settings.get("general", {})
        return {
            key: str(data.get(key, ""))
            for key in (
                "open_hotkey",
                "proofread_hotkey",
                "live_toggle_hotkey",
                "apply_all_hotkey",
            )
        }

    # Settings keys vs the action names the conflict messages use. Keeping one
    # mapping stops the two from drifting (the filter in accept() needs the
    # same names find_hotkey_conflicts reports).
    _HOTKEY_LABELS: ClassVar[dict[str, str]] = {
        "open_hotkey": "Open Window",
        "proofread_hotkey": "Proofread Selection",
        "live_toggle_hotkey": "Turn Live Check on/off",
        "apply_all_hotkey": "Apply all suggestions",
    }

    def _hotkey_conflicts(
        self, only_labels: set[str] | None = None
    ) -> list[str]:
        """Check the four shortcuts for duplicates, system keys and menus.

        ``only_labels`` narrows the answer to actions whose shortcut changed
        in this save (see accept).
        """
        from .hotkeys import find_hotkey_conflicts

        general = self.get_settings().get("general", {})
        hotkeys = {
            label: str(general.get(key, ""))
            for key, label in self._HOTKEY_LABELS.items()
        }
        hotkeys = {name: value for name, value in hotkeys.items() if value}
        if not hotkeys:
            return []
        app = QApplication.instance()
        offscreen = bool(app is not None and "offscreen" in app.platformName())
        return find_hotkey_conflicts(
            hotkeys, check_running_apps=not offscreen, only_labels=only_labels
        )

    def _focus_hotkey_editor(self) -> None:
        for attr_name in (
            "open_hotkey_edit",
            "proofread_hotkey_edit",
            "live_toggle_hotkey_edit",
            "apply_all_hotkey_edit",
        ):
            editor = getattr(self, attr_name, None)
            if editor is not None:
                editor.setFocus()
                return

    def accept(self) -> None:
        """Save, warning only about a shortcut the user is setting now.

        Owner report, 2026-10-08: "why everytime I click save, it pop up
        this?". The warning is meant for a *change* - the user assigning a
        combination that another app or action already owns - but it was
        raised for whatever the four shortcuts happened to be, however long
        they had been in use, and it also cost a menu-bar scan of every
        running app on every save. Now an unchanged form saves silently, a
        shortcut that is being changed is checked (and warns once, the moment
        it is set), and the scan only runs when there is something to check.
        """
        current_general = self.get_settings().get("general", {})
        current_hotkeys = self._hotkey_snapshot(current_general)
        changed = {
            self._HOTKEY_LABELS.get(name, name)
            for name, value in current_hotkeys.items()
            if value and value != self._original_hotkeys.get(name, "")
        }
        if changed:
            conflicts = self._hotkey_conflicts(changed)
            if conflicts:
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Warning)
                box.setWindowTitle("That shortcut is already in use")
                box.setText(
                    "You can save it anyway, but the other action may also "
                    "run when you press it."
                )
                box.setInformativeText(
                    "\n".join(f"• {conflict}" for conflict in conflicts)
                )
                choose_button = box.addButton(
                    "Choose Another", QMessageBox.ButtonRole.RejectRole
                )
                box.addButton("Save Anyway", QMessageBox.ButtonRole.AcceptRole)
                box.exec()
                if box.clickedButton() is choose_button:
                    self._focus_hotkey_editor()
                    return
        super().accept()

    def get_settings(self) -> dict[str, Any]:
        self.settings["general"]["launch_at_login"] = self.chk_launch_login.isChecked()
        self.settings["general"]["keep_on_top"] = self.chk_keep_top.isChecked()
        self.settings["general"]["keep_running_in_menu_bar"] = (
            self.chk_keep_running.isChecked()
        )
        menu_bar_only = bool(self.chk_menu_bar_only.isChecked())
        self.settings["general"]["menu_bar_only"] = menu_bar_only
        if menu_bar_only and platform.system() == "Darwin":
            # A background utility the user cannot reopen would be a trap.
            self.settings["general"]["keep_running_in_menu_bar"] = True
        self.settings["general"]["auto_apply"] = self.chk_auto_apply.isChecked()
        self.settings["general"]["track_changes"] = self.chk_track_changes.isChecked()
        self.settings["general"]["play_sound_on_proofread"] = self.chk_sound.isChecked()
        self.settings["general"]["temperature"] = self.temp_slider.value() / 10.0
        self.settings["general"]["spelling"] = self.combo_spelling.currentText()
        self.settings["general"]["style"] = self.combo_style.currentText()
        self.settings["general"]["comment_type"] = self.combo_comment.currentText()
        self.settings["general"]["context"] = self.combo_context.currentText()

        self.settings.setdefault("automation", {})
        self.settings["automation"]["enabled"] = self.automation_enabled_check.isChecked()
        self.settings["automation"]["rules"] = self._read_automation_rules_from_list()

        self.settings.setdefault("live_preview", {})
        self.settings["live_preview"]["enabled"] = self.chk_live_preview.isChecked()
        self.settings["live_preview"]["delay_ms"] = int(
            self.live_delay_slider.value()
        )
        self.settings["live_preview"]["max_chars"] = int(
            self.live_max_chars_spin.value()
        )
        self.settings["live_preview"]["require_pointer_near"] = bool(
            self.chk_live_pointer_near.isChecked()
        )
        self.settings["live_preview"]["min_words"] = int(
            self.live_min_words_spin.value()
        )
        app_rules = self._live_app_rules()
        # Apps that were deleted keep the rule they had, so a delete is only a
        # list change and never a silent behaviour change.
        app_rules.update(self._hidden_app_rules())
        self.settings["live_preview"]["app_rules"] = app_rules
        self.settings["live_preview"]["hidden_apps"] = sorted(
            self._live_hidden_apps
        )
        self.settings["live_preview"]["use_local_model"] = (
            self.chk_live_local.isChecked()
        )
        style_value = self.live_style_combo.currentData()
        self.settings["live_preview"]["style"] = (
            str(style_value) if style_value else "strict"
        )
        
        open_seq = self.open_hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        self.settings["general"]["open_hotkey"] = self.qt_to_pynput(open_seq)
        
        proofread_seq = self.proofread_hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        self.settings["general"]["proofread_hotkey"] = self.qt_to_pynput(proofread_seq)

        live_seq = self.live_toggle_hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        self.settings["general"]["live_toggle_hotkey"] = self.qt_to_pynput(live_seq)

        apply_all_seq = self.apply_all_hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        self.settings["general"]["apply_all_hotkey"] = self.qt_to_pynput(apply_all_seq)
        
        return self.settings

    def _refresh_license_tab(self) -> None:
        lic_info = get_license_info()
        lic_status = lic_info.get("status", "unlicensed")
        trial_ts = ensure_trial_started()
        trial = get_trial_status(trial_ts)

        if lic_status == "licensed":
            self.lbl_status.setText("Licensed")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "success")
            if lic_info.get("key_display"):
                self.lbl_msg.setText(
                    f"License key {lic_info.get('key_display', '')} is active "
                    "on this computer. Works on up to 2 computers."
                )
            else:
                self.lbl_msg.setText(
                    f"Licensed to {lic_info.get('email', 'Unknown')}. "
                    "Works on up to 2 computers."
                )
            self.lbl_msg.setObjectName("SettingsValue")
            tone(self.lbl_msg, "success")
            if lic_info.get("expiry") is None:
                self.btn_buy.setVisible(False)
                self.btn_auto_activate.setVisible(False)
                self.btn_deactivate.setVisible(True)
            else:
                self.btn_buy.setVisible(True)
                self.btn_auto_activate.setVisible(False)
                self.btn_deactivate.setVisible(False)
        elif lic_status == "expired":
            self.lbl_status.setText("License Expired")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "error")
            self.lbl_msg.setText(f"License for {lic_info.get('email', 'Unknown')} has expired. Please renew.")
            self.lbl_msg.setObjectName("SettingsValue")
            tone(self.lbl_msg, "error")
            self.btn_buy.setVisible(True)
            self.btn_auto_activate.setVisible(True)
            self.btn_deactivate.setVisible(False)
        elif trial["in_trial"]:
            self.lbl_status.setText(f"Free Trial ({trial['days_left']} day{'s' if trial['days_left'] != 1 else ''} left)")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "warning")
            self.lbl_msg.setText(
                "Everything included for 7 days. Buy a license, then paste "
                "the license key from your receipt email to activate."
            )
            self.lbl_msg.setObjectName("SettingsRowHelper")
            self.btn_buy.setVisible(True)
            self.btn_auto_activate.setVisible(True)
            self.btn_deactivate.setVisible(False)
        else:
            self.lbl_status.setText("Trial Expired")
            self.lbl_status.setObjectName("SettingsStatus")
            tone(self.lbl_status, "error")
            self.lbl_msg.setText(
                "Your free trial has ended. Buy a license, then paste the "
                "license key from your receipt email to activate."
            )
            self.lbl_msg.setObjectName("SettingsValue")
            tone(self.lbl_msg, "error")
            self.btn_buy.setVisible(True)
            self.btn_auto_activate.setVisible(True)
            self.btn_deactivate.setVisible(False)

    def deactivate_license_clicked(self) -> None:
        """Deactivate this computer and free a slot on the license."""
        confirm = QMessageBox.question(
            self,
            "Deactivate License?",
            "This deactivates ByteProof on this computer and frees a device "
            "slot on your license.\n\n"
            "You can reactivate later by entering your license key again.\n\n"
            "Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self.btn_deactivate.setEnabled(False)
        worker = ActivationWorker("deactivate", "")
        self._deactivation_worker = worker
        worker.done.connect(self._on_deactivation_done)
        worker.start()

    def manage_licenses_clicked(self) -> None:
        """Email the customer a link to their license portal."""
        info = get_license_info()
        email = str(info.get("email") or "").strip()
        if not email or "@" not in email:
            QMessageBox.information(
                self,
                "Manage My Licenses",
                "We do not have an email address for this license. Use the "
                "portal link from your purchase email, or contact "
                f"{SUPPORT_EMAIL} and we will help.",
            )
            return
        self.btn_manage_licenses.setEnabled(False)
        worker = PortalLinkWorker(email)
        self._portal_link_worker = worker
        worker.done.connect(self._on_portal_link_done)
        worker.start()

    def _on_portal_link_done(self, ok: bool, message: str) -> None:
        self.btn_manage_licenses.setEnabled(True)
        if ok:
            QMessageBox.information(self, "Check Your Email", message)
        else:
            QMessageBox.warning(self, "Could Not Send Link", message)

    def _on_deactivation_done(self, ok: bool, message: str) -> None:
        self.btn_deactivate.setEnabled(True)
        if ok:
            QMessageBox.information(
                self,
                "License Deactivated",
                "ByteProof has been deactivated on this computer. "
                "A device slot is now free.",
            )
            self._refresh_license_tab()
            self.refresh_license_gated_rows()
            parent = _find_owner_window(self)
            if isinstance(parent, ProofreaderApp):
                parent._update_proofread_button()
                parent._show_toast("License deactivated on this computer.", kind="success")
        else:
            QMessageBox.warning(self, "Deactivation Failed", message)


class ProofreaderApp(QMainWindow):
    request_proofread: pyqtSignal = pyqtSignal() # pyright: ignore[reportAny]
    request_show: pyqtSignal = pyqtSignal() # pyright: ignore[reportAny]
    # Global hotkey callbacks arrive on the OS listener thread (pynput on
    # Windows, NSEvent on macOS). Emitting a signal hands the work to the GUI
    # thread instead of touching widgets from another thread.
    proofread_hotkey_pressed: pyqtSignal = pyqtSignal() # pyright: ignore[reportAny]
    escape_hotkey_pressed: pyqtSignal = pyqtSignal() # pyright: ignore[reportAny]
    live_toggle_hotkey_pressed: pyqtSignal = pyqtSignal() # pyright: ignore[reportAny]
    apply_all_hotkey_pressed: pyqtSignal = pyqtSignal() # pyright: ignore[reportAny]

    def __init__(self, max_tokens: int, settings: dict[str, Any]) -> None:
        super().__init__()
        self.max_tokens = max_tokens
        self.settings = dict(settings)
        
        keep_on_top = self.settings.get("general", {}).get("keep_on_top", True)
        
        self.proofread_actions: list[QAction] = []
        
        self.request_proofread.connect(self.run_proofread_task)
        self.request_show.connect(self.show_and_raise)
        self.proofread_hotkey_pressed.connect(self._on_proofread_hotkey)
        self.escape_hotkey_pressed.connect(self._on_escape_hotkey)
        self.live_toggle_hotkey_pressed.connect(self._on_live_toggle_hotkey)
        self.apply_all_hotkey_pressed.connect(self._on_apply_all_hotkey)
        
        self.setWindowTitle(APP_NAME)
        self.setGeometry(120, 120, 840, 600)
        self._restore_window_geometry()
        self.setMinimumSize(640, 500)
        
        if keep_on_top:
            self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.apply_menu_action: QAction | None = None
        self.keep_top_action: QAction | None = None
        
        self._configure_theme()
        self._setup_menu_bar()
        self._setup_system_tray()
        app_inst = QApplication.instance()
        if app_inst is not None:
            try:
                app_inst.aboutToQuit.disconnect(self._on_about_to_quit)
            except TypeError:
                pass
            app_inst.aboutToQuit.connect(self._on_about_to_quit)
        icon_path = resource_path(os.path.join("logo", "logo.png"))
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        central_widget = QWidget()
        central_widget.setObjectName("RootPanel")
        central_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout(central_widget)
        layout.setSpacing(16)
        layout.setContentsMargins(24, 24, 24, 24)

        # Initialize global hotkey listener
        self.hotkey_listener = None
        self.hotkey_manager = None
        self.hotkey_needs_permission = False
        self.hotkey_permission_warned = False
        self.hotkey_retry_tick = 0
        self._hotkey_stop_slot = None
        
        self.hotkey_timer = QTimer(self)
        self.hotkey_timer.timeout.connect(self._poll_hotkeys)
        self.hotkey_timer.start(500)
        
        QTimer.singleShot(800, lambda: self._setup_hotkeys(show_permission_message=True))
        
        # Header Area
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(12)

        # Clean logo-only header: the brand mark replaces the old headline
        # so the panel feels like a focused, premium utility.
        logo_path = resource_path(os.path.join("logo", "logo.svg"))
        if os.path.exists(logo_path):
            try:
                logo_widget = QSvgWidget(logo_path)
                logo_widget.setFixedSize(68, 68)
                logo_widget.setCursor(Qt.CursorShape.PointingHandCursor)

                def on_logo_click(a0=None):
                    self.show_and_raise()

                logo_widget.mousePressEvent = on_logo_click
                header_layout.addWidget(logo_widget)
            except Exception:
                pass

        header_layout.addStretch()
        
        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setObjectName("SettingsBtn")
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_btn.clicked.connect(self.open_settings)
        header_layout.addWidget(self.settings_btn)
        
        layout.addLayout(header_layout)

        # Status Bar Area
        status_container = QFrame()
        status_container.setObjectName("StatusBar")
        status_layout = QHBoxLayout(status_container)
        status_layout.setContentsMargins(14, 10, 14, 10)
        
        self.status_dot = QLabel()
        self.status_dot.setFixedSize(8, 8)
        self.status_dot.setStyleSheet("background-color: #059669; border-radius: 4px;")
        status_layout.addWidget(self.status_dot)
        
        self.status_label = QLabel("Ready")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("font-weight: 500; color: #57534E; font-size: 12px;")
        status_layout.addWidget(self.status_label, stretch=1)
        
        layout.addWidget(status_container)

        # Live Check readiness row: one-glance status plus a
        # contextual action (test now / open System Settings / settings).
        live_container = QFrame()
        live_container.setObjectName("StatusBar")
        live_layout = QHBoxLayout(live_container)
        live_layout.setContentsMargins(14, 10, 14, 10)
        self.live_dot = QLabel()
        self.live_dot.setFixedSize(8, 8)
        self.live_dot.setStyleSheet(
            "background-color: #9CA3AF; border-radius: 4px;"
        )
        live_layout.addWidget(self.live_dot)
        self.live_status_label = QLabel("Live Check: starting…")
        self.live_status_label.setWordWrap(True)
        self.live_status_label.setStyleSheet(
            "font-weight: 500; color: #57534E; font-size: 12px;"
        )
        live_layout.addWidget(self.live_status_label, stretch=1)
        self.live_action_btn = QPushButton("Test now")
        self.live_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.live_action_btn.clicked.connect(self._on_live_action)
        live_layout.addWidget(self.live_action_btn)
        layout.addWidget(live_container)
        self.live_container = live_container
        self._live_status_state = ""

        diff_group = QFrame()
        diff_group.setObjectName("Card")
        diff_layout = QVBoxLayout(diff_group)
        diff_layout.setContentsMargins(20, 18, 20, 18)
        diff_layout.setSpacing(12)
        
        diff_header = QHBoxLayout()
        diff_header.setContentsMargins(0, 0, 0, 0)
        
        diff_label = QLabel("Proposed Changes")
        diff_label.setObjectName("SectionLabel")
        diff_header.addWidget(diff_label)
        diff_header.addStretch()

        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setVisible(False)
        self.apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_btn.clicked.connect(self._apply_pending_generic)
        diff_header.addWidget(self.apply_btn)

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self._copy_corrected_text)
        diff_header.addWidget(self.copy_btn)
        
        self.diff_word_count = QLabel("")
        self.diff_word_count.setStyleSheet("color: #A89F9A; font-size: 11px; font-weight: 420;")
        diff_header.addWidget(self.diff_word_count)
        
        diff_layout.addLayout(diff_header)

        self.diff_text = QTextEdit()
        self.diff_text.setReadOnly(True)
        self.diff_text.setPlaceholderText("Select text in Word or any app, press the proofread hotkey, and the proposed changes will appear here.")
        self.diff_text.setFont(_mono_font(12))
        self.diff_text.setStyleSheet("QTextEdit { background-color: #FFFFFF; border: 1px solid #E8E4E0; border-radius: 12px; selection-background-color: #D6E4DB; selection-color: #431407; padding: 16px; line-height: 1.55; color: #44403C; } QTextEdit:focus { border-color: #D6D0CA; }")
        diff_layout.addWidget(self.diff_text, stretch=1)
        
        layout.addWidget(diff_group, stretch=1)

        controls_layout = QVBoxLayout()
        controls_layout.setSpacing(0)
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)
        
        self.run_btn = QPushButton("Proofread Selection Now")
        self.run_btn.setObjectName("ProofreadBtn")
        self.run_btn.setMinimumHeight(46)
        self.run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_btn.clicked.connect(self.run_proofread_task)
        btn_layout.addWidget(self.run_btn, stretch=3)
        
        self.quit_btn = QPushButton("Quit")
        self.quit_btn.setObjectName("SecondaryBtn")
        self.quit_btn.setMinimumHeight(46)
        self.quit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quit_btn.clicked.connect(self.request_quit)
        btn_layout.addWidget(self.quit_btn, stretch=1)
        
        controls_layout.addLayout(btn_layout)
        
        self.hotkey_hint = QLabel("")
        self.hotkey_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hotkey_hint.setStyleSheet("color: #A89F9A; font-size: 11px; margin-top: 8px;")
        controls_layout.addWidget(self.hotkey_hint)
        
        layout.addLayout(controls_layout)

        self.worker = None
        self.last_corrected = ""
        self.pending_generic_apply: dict[str, Any] | None = None
        self.pending_generic_preview: dict[str, Any] | None = None
        self.generic_apply_worker: GenericApplyWorker | None = None
        self._generic_apply_pending = False
        self.last_generic_target: dict[str, Any] | None = None
        self._last_other_app: dict[str, Any] | None = None
        self._app_history: list[dict[str, Any]] = []
        self._last_escape_ts = 0.0
        self._active_settings_dialog: SettingsDialog | None = None
        self._hotkey_target: dict[str, Any] | None = None
        self._app_observer_token = None
        self._provider_test_worker: ConnectionTestWorker | None = None
        self._activation_worker: ActivationWorker | None = None
        self._suppress_activate_until = 0.0
        self._tray_menu_open = False
        self._close_hint_shown = False
        # Last time one of the floating helpers was touched; used to tell an
        # activation they caused apart from the user clicking the Dock icon.
        self._last_helper_touch = 0.0
        # Set as soon as a quit is requested, so the close handler stops
        # treating the close that a quit sends as "user closed the window".
        self._quitting = False
        self._task_cancel_event = threading.Event()
        self._last_task_cancelled = False
        self._escape_monitor = None
        self.toast = ToastNotification()
        self._start_app_tracking()
        self.live_service = None
        # The poll reads the real frontmost app's selection: through
        # Accessibility and AppleScript on macOS, and through Word's COM
        # automation on Windows. It is pointless (and disruptive) when the app
        # runs without a screen - offscreen Qt, i.e. the test suite.
        offscreen = False
        _app = QApplication.instance()
        if _app is not None:
            offscreen = "offscreen" in _app.platformName()
        if live_check_platform_supported() and not offscreen:
            from .live_service import LivePreviewService

            self.live_service = LivePreviewService(self)
            self.live_service.refresh_settings(self.settings)
            self.live_service.preview_error.connect(self._on_live_preview_error)
            self.live_service.apply_done.connect(self._on_live_apply_done)
            self.live_service.live_status.connect(self._apply_live_status)
            self.live_service.helper_activity.connect(
                self.note_helper_activity
            )
            self._apply_live_status(
                "disabled"
                if not self.settings.get("live_preview", {}).get(
                    "enabled", True
                )
                else "waiting"
            )
            if self.settings.get("live_preview", {}).get("enabled", True):
                self.live_service.start()
            app_inst = QApplication.instance()
            if app_inst is not None:
                app_inst.aboutToQuit.connect(self.live_service.stop)
            # Post-update hint (macOS): a reinstall can silently revoke the
            # Accessibility grant, so surface the re-grant path once.
            if platform.system() == "Darwin" and note_launch_version(self.settings):
                save_runtime_settings(self.settings)
                from .generic_editing import GenericTextEditor

                permission_ok, _ = GenericTextEditor.permission_status()
                if not permission_ok:
                    QTimer.singleShot(
                        2000,
                        lambda: self._show_toast(
                            "ByteProof updated — if Live Check stopped, open "
                            "System Settings > Privacy & Security > "
                            "Accessibility, remove ByteProof with −, and let "
                            "it ask again: that entry survives updates.",
                            kind="warning",
                        ),
                    )
        register_url_scheme()
        self._apply_activation_policy()

        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.installEventFilter(self)
            self._app_event_filter_installed = True
            self.destroyed.connect(self._remove_app_event_filter)
        else:
            self._app_event_filter_installed = False
        
        self._update_proofread_button()
        # Network-backed startup work is skipped when running offscreen (the
        # test suite): it cannot succeed there and its TLS worker threads made
        # the process unstable.
        self._offscreen_run = offscreen
        QTimer.singleShot(500, self.check_api_keys)
        QTimer.singleShot(600, self._sync_launch_at_login)
        QTimer.singleShot(1200, self._check_trial_status_at_startup)
        if not self._offscreen_run:
            QTimer.singleShot(1800, self._validate_license_at_startup)
        QTimer.singleShot(2500, self._run_cache_cleanup)
        if not getattr(self, "_offscreen_run", False):
            QTimer.singleShot(3000, self._check_for_app_updates)
            QTimer.singleShot(3200, self._check_update_result_marker)

    def _copy_corrected_text(self) -> None:
        if not self.last_corrected:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.last_corrected)
        self.status_label.setText("Corrected text copied to clipboard.")
        self.copy_btn.setText("Copied ✓")
        QTimer.singleShot(1400, lambda: self.copy_btn.setText("Copy"))

    def _sync_launch_at_login(self) -> None:
        """Re-apply launch-at-login on startup so a moved app keeps working."""
        if self.settings.get("general", {}).get("launch_at_login", False):
            set_launch_at_login(True)

    def _on_proofread_hotkey(self) -> None:
        """Capture the frontmost app at the exact moment of the hotkey press.

        Querying the frontmost app later (inside the task) can race with
        window activation; capturing it here, while the source app is still in
        front, makes the hotkey path reliable.
        """
        try:
            editor = get_generic_editor()
            target = editor.frontmost_app()
            if target and not SingleProofreadWorker._is_self_target(target):
                self._hotkey_target = target
        except Exception:
            pass
        self.request_proofread.emit()

    def _start_app_tracking(self) -> None:
        """Remember the last non-ByteProof app on macOS.

        Clicking the tray menu or the ByteProof button makes ByteProof the
        frontmost app, which hides the app the user actually came from. This
        observer records every other app as it becomes active so we can still
        proofread in it.
        """
        if platform.system() != "Darwin":
            return
        try:
            from AppKit import (
                NSWorkspace,
                NSWorkspaceDidActivateApplicationNotification,
            )
            center = NSWorkspace.sharedWorkspace().notificationCenter()
            token = center.addObserverForName_object_queue_usingBlock_(
                NSWorkspaceDidActivateApplicationNotification,
                None,
                None,
                lambda note: self._on_other_app_activated(note),
            )
            self._app_observer_token = token
        except Exception as e:
            print(f"App tracking unavailable: {e}")

    def _on_other_app_activated(self, notification: Any = None) -> None:
        try:
            from AppKit import NSWorkspace
            app = None
            if notification is not None:
                info = notification.userInfo()
                if info:
                    app = info.get("NSWorkspaceApplicationKey")
            if app is None:
                app = NSWorkspace.sharedWorkspace().frontmostApplication()
            if app is None:
                return
            bundle = app.bundleIdentifier() or ""
            name = app.localizedName() or ""
            if "bytemind" in bundle.lower() or "byteproof" in name.lower():
                return
            entry = {
                "pid": app.processIdentifier(),
                "name": name,
                "bundle_id": bundle,
            }
            history = [
                item for item in self._app_history if item.get("pid") != entry.get("pid")
            ]
            history.insert(0, entry)
            self._app_history = history[:6]
            self._last_other_app = entry
        except Exception:
            pass

    def _find_target_with_selection(self, editor: Any) -> dict[str, Any] | None:
        """Find the app that actually has text selected.

        ByteProof itself is frontmost when the user triggers via the button or
        tray, so the source app is not visible. We probe recent apps read-only
        (Accessibility only, no keystrokes) and only activate an app after it
        proves it has a selection. History is searched first so a stale
        selection in an unrelated background app is never preferred over the
        app the user actually came from.
        """
        history_candidates: list[dict[str, Any]] = []
        seen: set[int] = set()
        for candidate in (
            getattr(self, "_last_other_app", None),
            getattr(self, "last_generic_target", None),
            *getattr(self, "_app_history", []),
        ):
            if not candidate:
                continue
            pid = candidate.get("pid")
            if pid in seen:
                continue
            seen.add(pid)
            if editor.is_word(candidate) or SingleProofreadWorker._is_self_target(candidate):
                continue
            history_candidates.append(candidate)

        # Probe without switching apps.
        for candidate in history_candidates:
            try:
                text = editor.get_selection_ax_only(candidate)
            except Exception:
                text = ""
            if text and text.strip():
                return candidate

        # Activate candidates one at a time and re-read (clipboard fallback is
        # safe once the candidate is frontmost). Limit to history so we never
        # flicker through unrelated apps.
        for candidate in history_candidates[:5]:
            try:
                editor.activate(candidate)
                time.sleep(0.25)
            except Exception:
                continue
            try:
                text, _, _ = editor.get_selection_info(candidate)
            except Exception:
                text = ""
            if text and text.strip():
                return candidate

        # Last resort: scan every running app read-only (never activates them).
        # Covers the case where history is empty (e.g., right after a reboot).
        try:
            for app in editor.running_apps():
                pid = app.get("pid")
                if pid in seen:
                    continue
                seen.add(pid)
                if editor.is_word(app) or SingleProofreadWorker._is_self_target(app):
                    continue
                try:
                    text = editor.get_selection_ax_only(app)
                except Exception:
                    text = ""
                if text and text.strip():
                    return app
        except Exception:
            pass
        return None

    def _ask_user_for_target(self, editor: Any) -> dict[str, Any] | None:
        """Let the user pick the app when automatic detection finds nothing."""

        apps = editor.running_apps()
        if not apps:
            return None
        last = getattr(self, "_last_other_app", None)
        last_pid = last.get("pid") if last else None
        apps = sorted(
            apps,
            key=lambda app: 0 if app.get("pid") == last_pid else 1,
        )
        labels: list[str] = []
        for app in apps:
            name = app.get("name") or "Unknown"
            bundle = app.get("bundle_id") or ""
            labels.append(f"{name} ({bundle})" if bundle else name)
        choice, ok = QInputDialog.getItem(
            self,
            "Choose App",
            "ByteProof couldn't find your selected text automatically.\n"
            "Choose the app where you selected the text:",
            labels,
            0,
            False,
        )
        if not ok:
            return None
        try:
            index = labels.index(choice)
        except ValueError:
            return None
        return apps[index]

    def note_helper_activity(self, seconds: float = HELPER_ACTIVATION_GRACE_S) -> None:
        """Record that one of our floating helpers appeared, moved or was used.

        macOS activates ByteProof whenever one of those windows is clicked,
        even though none of them ever takes keyboard focus. That activation is
        not the user asking for the main window, so it must not bring the
        window back from the menu bar.
        """
        now = time.monotonic()
        self._last_helper_touch = now
        self._suppress_activate_until = max(self._suppress_activate_until, now + seconds)

    def _helper_rects(self) -> list[QRect]:
        """Screen rectangles of the floating helpers currently on screen."""
        rects: list[QRect] = []
        try:
            if self.toast.isVisible():
                rects.append(QRect(self.toast.frameGeometry()))
        except Exception:
            pass
        service = getattr(self, "live_service", None)
        if service is not None:
            try:
                for widget in service.helper_widgets():
                    if widget.isVisible():
                        rects.append(QRect(widget.frameGeometry()))
            except Exception:
                pass
        return rects

    def _helper_woke_the_app(self) -> bool:
        """Whether this activation came from our own floating UI.

        Two signals, because either can be missing: a helper was touched or
        shown a moment ago (the helper signals and the toast arm that window),
        or the pointer is sitting on a helper right now - which is exactly what
        clicking Apply on the suggestion card looks like.
        """
        if time.monotonic() < self._suppress_activate_until:
            _debug_log(
                "APP: activation ignored — a floating helper was just used"
            )
            return True
        try:
            point = QCursor.pos()
        except Exception:
            return False
        for rect in self._helper_rects():
            if rect.contains(point):
                _debug_log(
                    "APP: activation ignored — the pointer is on a floating "
                    "helper"
                )
                return True
        return False

    def _show_toast(self, message: str, kind: str = "success") -> None:
        # Showing the floating pill can briefly activate the app on macOS.
        # Suppress the ApplicationActivate auto-show so a hotkey-triggered
        # proofread never pops the main window back up.
        self.note_helper_activity(2.0)
        if kind == "processing":
            _debug_log(f"APP: pill shown (processing): {message[:60]}")
            self.toast.show_processing(message)
        else:
            _debug_log(f"APP: pill shown ({kind}): {message[:60]}")
            self.toast.complete(message, kind=kind)

    def _hold_live_for_manual_task(self) -> None:
        """Keep the live preview out of the way of a manual proofread."""
        service = getattr(self, "live_service", None)
        hold = getattr(service, "hold_for_manual_task", None)
        if callable(hold):
            try:
                hold()
            except Exception:
                pass

    def _release_live_hold(self) -> None:
        service = getattr(self, "live_service", None)
        release = getattr(service, "release_after_manual_task", None)
        if callable(release):
            try:
                release()
            except Exception:
                pass

    def _cancel_proofread_start(self, message: str) -> None:
        """Undo the starting state when no reliable target can be found."""
        self._release_live_hold()
        self.run_btn.setEnabled(True)
        self.status_dot.setStyleSheet("background-color: #B91C1C; border-radius: 4px;")
        self.status_label.setText(message)
        toast_message = message if len(message) <= 64 else message[:61] + "…"
        self._show_toast(toast_message, kind="warning")
        self.apply_btn.setVisible(False)
        if hasattr(self, "tray_icon") and hasattr(self, "normal_icon") and not self.normal_icon.isNull():
            self.tray_icon.setIcon(self.normal_icon)

    def _on_worker_status(self, message: str) -> None:
        self.status_label.setText(message)
        if not self.toast.is_processing():
            self._show_toast(message, kind="processing")
        else:
            self.toast.update_message(message)

    def _poll_hotkeys(self) -> None:
        if self.hotkey_needs_permission:
            self.hotkey_retry_tick += 1
            if self.hotkey_retry_tick >= 8:
                self.hotkey_retry_tick = 0
                self._setup_hotkeys(show_permission_message=False)

    def _interactive_ui(self) -> bool:
        """False when no human can answer a dialog (offscreen tests, CI).

        The welcome dialogs below are modal, so in an offscreen run nobody can
        dismiss them and the caller blocks forever - that is exactly how the
        test suite hung on the CI runner for the full job timeout.
        """
        app = QApplication.instance()
        if app is None:
            return False
        return "offscreen" not in app.platformName().lower()

    def check_api_keys(self) -> None:
        if getattr(self, "_offscreen_run", False) or not self._interactive_ui():
            return
        active = self.settings.get("active_provider", LOCAL_MODEL_PROVIDER)
        provider_data = self.settings.get("providers", {}).get(active, {})
        provider_info = PROVIDERS.get(active, {})

        if provider_info.get("is_local"):
            if not any(
                is_model_installed(model["id"]) for model in MODEL_CATALOG
            ):
                msg = QMessageBox(self)
                msg.setWindowTitle(f"Welcome to {APP_NAME}")
                msg.setText("ByteProof's private local AI is ready to download.")
                msg.setInformativeText(
                    "Download a small local AI model to proofread offline with no "
                    "API key and no monthly fee. The right size is picked "
                    "automatically for your computer."
                )
                msg.setIcon(QMessageBox.Icon.Information)
                msg.setStandardButtons(QMessageBox.StandardButton.Ok)
                msg.exec()
                self.open_settings_local()
            return

        api_keys = provider_data.get("api_keys", [])
        
        if not api_keys and active != "Ollama (Local)":
            msg = QMessageBox(self)
            msg.setWindowTitle(f"Welcome to {APP_NAME}")
            msg.setText(f"Please configure API keys for {active}.")
            msg.setInformativeText(
                "You need to add at least one API key to use the proofreading features, "
                "or choose ByteProof Local in Settings."
            )
            msg.setIcon(QMessageBox.Icon.Information)
            msg.setStandardButtons(QMessageBox.StandardButton.Ok)
            msg.exec()
            self.open_settings()

    def _setup_hotkeys(self, show_permission_message: bool = True) -> None:
        # Offscreen (test/CI) runs must not install global OS input monitors:
        # they survive the tests that created them and destabilise the process.
        if getattr(self, "_offscreen_run", False):
            return
        self.hotkey_timer.start(500)
        try:
            if self.hotkey_manager:
                self.hotkey_manager.stop()
                self.hotkey_manager = None
        except Exception as e:
            print(f"Error stopping hotkeys: {e}")

        open_hk = self.settings.get("general", {}).get("open_hotkey", "<cmd>+<shift>+;")
        proofread_hk = self.settings.get("general", {}).get("proofread_hotkey", "<cmd>+<shift>+'")
        
        if hasattr(self, 'hotkey_hint') and self.hotkey_hint is not None:
            open_display = SettingsDialog.display_hotkey(open_hk)
            proof_display = SettingsDialog.display_hotkey(proofread_hk)
            self.hotkey_hint.setText(f"Hotkeys: {proof_display} to proofread  ·  {open_display} to open window")
        
        hotkeys_dict = {}
        registered: dict[str, str] = {}
        try:
            from .hotkeys import canonical_hotkey, log_debug
        except Exception:
            canonical_hotkey = None  # type: ignore[assignment]
            log_debug = None  # type: ignore[assignment]

        def register_hotkey(label: str, hotkey: str, callback: Any) -> None:
            if not hotkey:
                return
            if canonical_hotkey is not None:
                norm = canonical_hotkey(hotkey) or hotkey
            else:
                norm = hotkey
            owner = registered.get(norm)
            if owner is not None:
                if log_debug is not None:
                    log_debug(
                        f"Hotkey conflict ignored: {label} and {owner} are "
                        f"both {hotkey}"
                    )
                return
            registered[norm] = label
            hotkeys_dict[hotkey] = callback

        register_hotkey(
            "Open Window", open_hk, lambda: self.request_show.emit()
        )
        register_hotkey(
            "Proofread Selection",
            proofread_hk,
            lambda: self.proofread_hotkey_pressed.emit(),
        )
        live_toggle_hk = self.settings.get("general", {}).get(
            "live_toggle_hotkey", "<cmd>+<shift>+l"
        )
        register_hotkey(
            "Turn Live Check on/off",
            live_toggle_hk,
            lambda: self.live_toggle_hotkey_pressed.emit(),
        )
        apply_all_hk = self.settings.get("general", {}).get(
            "apply_all_hotkey", "<cmd>+<shift>+<return>"
        )
        register_hotkey(
            "Apply all suggestions",
            apply_all_hk,
            lambda: self.apply_all_hotkey_pressed.emit(),
        )
            
        if not hotkeys_dict:
            print("No hotkeys defined.")
            self.hotkey_timer.stop()
            return
            
        try:
            from .hotkeys import HotkeyManager, log_debug
            log_debug(f"Attempting to start hotkeys with {hotkeys_dict}")
            self.hotkey_manager = HotkeyManager(hotkeys_dict)
            started = self.hotkey_manager.start(prompt_user=False)
            log_debug(f"HotkeyManager started={started}")
            self.hotkey_needs_permission = not started and not self.hotkey_manager.has_permission()
            if self.hotkey_needs_permission:
                if HotkeyManager.check_permission_silently():
                    self.hotkey_needs_permission = False
                    # Permission was granted between the failed start and this
                    # check; try once more so the user does not have to restart.
                    started = self.hotkey_manager.start(prompt_user=False)
                    self.status_label.setText("Ready" if started else "Hotkeys disabled — restart the app.")
                else:
                    self.status_label.setText("Hotkeys disabled — grant Accessibility permission.")
                    if show_permission_message and not self.hotkey_permission_warned:
                        self.hotkey_permission_warned = True
                        self._show_hotkey_permission_message()
            elif not started:
                # No permission is involved here (Windows allows its low-level
                # keyboard hooks without one), so a failed start is a real
                # failure. Reporting "Ready" here is what made broken Windows
                # hotkeys look like they were working.
                detail = getattr(self.hotkey_manager, "last_error", "") or ""
                self.status_label.setText(
                    "Hotkeys unavailable — see ByteProof's debug_hotkeys.log."
                )
                self.hotkey_retry_tick = 0
                self.hotkey_timer.stop()
                if detail:
                    print(f"Global hotkeys unavailable: {detail}")
            else:
                self.status_label.setText("Ready")
                self.hotkey_retry_tick = 0
                self.hotkey_timer.stop()
            app_inst = QApplication.instance()
            if app_inst is not None:
                if self._hotkey_stop_slot is not None:
                    try:
                        app_inst.aboutToQuit.disconnect(self._hotkey_stop_slot)  # pyright: ignore[reportAny]
                    except TypeError:
                        pass
                    self._hotkey_stop_slot = None
                self._hotkey_stop_slot = self.hotkey_manager.stop
                app_inst.aboutToQuit.connect(self._hotkey_stop_slot)  # pyright: ignore[reportAny]
        except Exception as e:
            print(f"Error starting global hotkey manager: {e}")

    def _show_hotkey_permission_message(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Accessibility Permission Required")
        dlg.setModal(True)
        dlg.setFixedSize(460, 260)

        layout = QVBoxLayout(dlg)
        layout.setSpacing(12)
        layout.setContentsMargins(24, 20, 24, 20)

        title = QLabel("Global Hotkey Access Needed")
        title.setObjectName("PermTitle")
        layout.addWidget(title)

        desc = QLabel(
            "ByteProof requires Accessibility permission to register "
            "global keyboard shortcuts. Without this, hotkeys will not work."
        )
        desc.setObjectName("PermDesc")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        tip = QLabel(
            "If ByteProof is already listed but hotkeys still do not work, "
            "remove it with the minus (−) button, reopen the app, and re-enable it."
        )
        tip.setObjectName("PermTip")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        layout.addStretch()

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)

        cancel_btn = QPushButton("Not Now")
        cancel_btn.setObjectName("PermCancelBtn")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        open_btn = QPushButton("Open Accessibility Settings")
        open_btn.setObjectName("PermOpenBtn")
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        btn_layout.addWidget(cancel_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(open_btn)
        layout.addLayout(btn_layout)

        cancel_btn.clicked.connect(lambda: dlg.done(0))
        open_btn.clicked.connect(lambda: dlg.done(1))

        result = dlg.exec()
        if result == 1:
            if platform.system() == "Darwin":
                webbrowser.open("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")

    def _setup_system_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(self)
        # Both states are the same template mark: macOS tints a menu bar item
        # itself, and a colour dot painted onto a 1024px icon was invisible at
        # 18px anyway. State is carried by the menu and the tooltip.
        self.normal_icon = menu_bar_icon(18)
        self.active_icon = menu_bar_icon(18)
        if not self.normal_icon.isNull():
            self.tray_icon.setIcon(self.normal_icon)

        tray_menu = QMenu()
        tray_menu.aboutToShow.connect(lambda: setattr(self, "_tray_menu_open", True))
        tray_menu.aboutToHide.connect(lambda: setattr(self, "_tray_menu_open", False))
        
        show_action = QAction("Show Window", self)
        show_action.triggered.connect(self.show_and_raise)
        tray_menu.addAction(show_action)

        proofread_action = QAction("Proofread Selection", self)
        proofread_action.triggered.connect(self.run_proofread_task)
        tray_menu.addAction(proofread_action)
        self.proofread_actions.append(proofread_action)

        tray_menu.addSeparator()

        settings_action = QAction("Settings...", self)
        settings_action.triggered.connect(self.open_settings)
        tray_menu.addAction(settings_action)

        check_updates_action = QAction("Check for Updates…", self)
        check_updates_action.triggered.connect(lambda: self._check_for_app_updates(force=True))
        tray_menu.addAction(check_updates_action)

        tray_menu.addSeparator()
        diagnostics_action = QAction("Copy Capture Diagnostics", self)
        diagnostics_action.triggered.connect(self._copy_capture_diagnostics)
        tray_menu.addAction(diagnostics_action)

        open_log_action = QAction("Open Log Folder", self)
        open_log_action.triggered.connect(self._open_support_folder)
        tray_menu.addAction(open_log_action)
        
        quit_action = QAction("Quit", self)
        quit_action.triggered.connect(self.request_quit)
        tray_menu.addAction(quit_action)

        self.tray_menu = tray_menu
        if platform.system() == "Darwin":
            # macOS 27 opens a status item's menu through NSSceneStatusItem.
            # Qt's observer for the "menu began tracking" notification then
            # asks the current event for its clickCount, and in that path the
            # current event is a scene action rather than a mouse event: the
            # ObjC assertion that follows aborts the process before the menu
            # is even on screen (crash reports 2026-09-18 20:27 and 20:28,
            # NSMenuTrackingSession -> libqcocoa -> -[NSEvent clickCount]).
            # Letting the click reach us and opening the menu ourselves keeps
            # the status-item popup path out of the picture entirely.
            self.tray_icon.setContextMenu(None)
        else:
            self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.setToolTip(APP_NAME)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """A click on the menu bar icon opens the window; right-click the menu.

        The menu is ours to open (see _setup_system_tray, where the macOS 27
        crash forced the status item to stop owning it). Opening it on every
        click meant a click never brought the window back - the documented
        double click could not arrive either, because the first click had
        already put a menu under the pointer. A plain click raises the window
        again, and the menu stays one right-click away.
        """
        reason_map = QSystemTrayIcon.ActivationReason
        if reason == reason_map.Context:
            self._show_tray_menu()
            return
        if reason in (reason_map.Trigger, reason_map.DoubleClick):
            self.show_and_raise()

    def _show_tray_menu(self) -> None:
        """Open the menu bar menu at the pointer.

        Qt raises the popup here rather than AppKit raising it from the status
        item, which is the only way to open it without the macOS 27 assertion
        described in _setup_system_tray.
        """
        tray_menu = getattr(self, "tray_menu", None)
        if tray_menu is None:
            return
        _debug_log("APP: tray menu opened")
        tray_menu.popup(QCursor.pos())

    def eventFilter(self, a0: Any, a1: Any) -> bool:  # pyright: ignore[reportAny]
        try:
            # An ApplicationActivate can come from the Dock, a Cmd-Tab pass, or one
            # of our own floating helpers. In menu-bar-only mode the app is not in
            # Cmd-Tab and the window is opened deliberately from the tray icon, so
            # activation must never pop it over the user's document. If the user
            # chose regular Dock mode, opening from the Dock still works.
            if a1.type() == QEvent.Type.ApplicationActivate:
                if (
                    self.isHidden()
                    and not self._menu_bar_only_enabled()
                    and not self._tray_menu_open
                    and not self._helper_woke_the_app()
                ):
                    _debug_log("APP: activation — showing the main window")
                    self.show()
                    self.raise_()
                    self.activateWindow()
            elif a1.type() == QEvent.Type.FileOpen:
                url = a1.url().toString()
                if url.startswith("byteproof://"):
                    QTimer.singleShot(0, lambda: self._start_activation("url", url))
            elif a1.type() == QEvent.Type.KeyPress and a1.key() == Qt.Key.Key_Escape:
                if self._has_active_task():
                    now = time.monotonic()
                    if now - self._last_escape_ts < 0.7:
                        self._last_escape_ts = 0.0
                        self._cancel_active_tasks()
                        self.status_label.setText("Cancelling task…")
                        dlg = self._active_settings_dialog
                        if dlg is not None and hasattr(dlg, "local_status_label"):
                            dlg.local_status_label.setText("Cancelling download…")
                        return True
                    self._last_escape_ts = now
                    self.status_label.setText("Press Esc again to cancel.")
                    dlg = self._active_settings_dialog
                    if dlg is not None and hasattr(dlg, "local_status_label"):
                        dlg.local_status_label.setText("Press Esc again to cancel.")
                    return True
            return super().eventFilter(a0, a1)

        except Exception as exc:  # see the note above
            print(f"ByteProof: eventFilter failed: {exc}")
            return False
    def _has_active_task(self) -> bool:
        for worker in (
            getattr(self, "worker", None),
            getattr(self, "generic_apply_worker", None),
        ):
            if (
                worker is not None
                and callable(getattr(worker, "isRunning", None))
                and worker.isRunning()
            ):
                return True
        for attr in ("_local_download_worker", "_local_server_worker"):
            worker = getattr(self, attr, None)
            if worker is not None and worker.isRunning():
                return True
        return False

    def _cancel_active_tasks(self) -> None:
        self._task_cancel_event.set()
        for attr in ("_local_download_worker", "_local_server_worker"):
            worker = getattr(self, attr, None)
            if worker is not None and worker.isRunning():
                worker.cancel_event.set()

    def _on_live_toggle_hotkey(self) -> None:
        """Toggle Live Check on or off from anywhere."""
        general = self.settings.setdefault("general", {})
        live = self.settings.setdefault("live_preview", {})
        enabled = not bool(live.get("enabled", True))
        live["enabled"] = enabled
        general["_live_toggled_at"] = time.time()
        save_runtime_settings(self.settings)
        self._refresh_live_service()
        self._apply_live_status("waiting" if enabled else "disabled")
        self._show_toast(
            "Live Check on" if enabled else "Live Check off",
            kind="success" if enabled else "warning",
        )

    def _on_apply_all_hotkey(self) -> None:
        """Apply every suggestion in the panel that is currently on screen."""
        service = getattr(self, "live_service", None)
        if service is None:
            return
        try:
            applied = service.apply_all_now()
        except Exception as exc:
            print(f"Apply-all hotkey failed: {exc}")
            return
        if not applied:
            # Nothing on screen: stay quiet rather than showing an error for a
            # shortcut the user may have pressed out of habit.
            return

    def _on_escape_hotkey(self) -> None:
        """Double-Esc cancels the running task (always on the GUI thread)."""
        now = time.monotonic()
        if now - self._last_escape_ts < 0.7:
            self._last_escape_ts = 0.0
            self._cancel_active_tasks()
            self.status_label.setText("Cancelling task…")
        else:
            self._last_escape_ts = now
            self.status_label.setText("Press Esc again to cancel.")

    def _start_escape_monitor(self) -> None:
        """Temporarily listen for bare Esc presses while a task is running."""
        if self._escape_monitor is not None:
            return
        try:
            from .hotkeys import HotkeyManager, log_debug
        except Exception as e:
            print(f"Could not import hotkey manager for Esc: {e}")
            return

        def on_escape() -> None:
            # Runs on the OS listener thread: hand off to the GUI thread.
            self.escape_hotkey_pressed.emit()

        monitor = HotkeyManager({"<esc>": on_escape})
        try:
            started = monitor.start(prompt_user=False)
        except Exception as e:
            log_debug(f"Error starting Esc hotkey monitor: {e}")
            started = False
        if started:
            self._escape_monitor = monitor
            log_debug("Esc hotkey monitor started")

    def _stop_escape_monitor(self) -> None:
        if self._escape_monitor is not None:
            try:
                self._escape_monitor.stop()
            except Exception:
                pass
            self._escape_monitor = None

    def _on_about_to_quit(self) -> None:
        """Cancel in-flight tasks before the app exits."""
        self._quitting = True
        self._save_window_geometry()
        self._stop_escape_monitor()
        self._cancel_active_tasks()
        for worker in (
            getattr(self, "worker", None),
            getattr(self, "generic_apply_worker", None),
        ):
            if worker is not None and callable(getattr(worker, "isRunning", None)) and worker.isRunning():
                if callable(getattr(worker, "wait", None)):
                    try:
                        # Bounded: a task that will not stop must not turn a
                        # quit into "nothing happened".
                        if not worker.wait(WORKER_QUIT_GRACE_MS):
                            from .generic_editing import _debug_log

                            _debug_log(
                                "APP: a proofreading task did not stop in "
                                "time; exiting without it"
                            )
                    except Exception:
                        pass
        for attr in ("_local_download_worker", "_local_server_worker"):
            worker = getattr(self, attr, None)
            if worker is not None and worker.isRunning():
                # A background download or the local server may need a moment
                # to stop, but quitting must not look like "nothing happened":
                # the loop below only waits briefly, and the process exit takes
                # the thread with it.
                try:
                    if not worker.wait(WORKER_QUIT_GRACE_MS):
                        from .generic_editing import _debug_log

                        _debug_log(
                            "APP: a background worker did not stop in time; "
                            "exiting without it"
                        )
                except Exception:
                    pass
        try:
            stop_local_server()
        except Exception:
            pass

    def _check_trial_status_at_startup(self) -> None:
        if is_licensed() or license_needs_recovery():
            return
        trial = get_trial_status(ensure_trial_started())
        if trial["in_trial"] and 0 < trial["days_left"] <= 3:
            if trial["days_left"] == 1:
                message = "Trial ends tomorrow — purchase a license to keep unlimited access."
            else:
                message = (
                    f"Trial ends in {trial['days_left']} days — "
                    "purchase a license to keep unlimited access."
                )
            self._show_toast(
                message,
                kind="warning",
            )

    def _validate_license_at_startup(self) -> None:
        """Best-effort server validation, mirroring VoiceInk's validate flow."""
        if not is_licensed() and not license_needs_recovery():
            return
        worker = LicenseValidationWorker()
        self._license_validation_worker = worker
        worker.done.connect(self._on_license_validation_result)
        worker.start()

    def _check_update_result_marker(self) -> None:
        """Report how the unattended update ended, on the first launch after."""
        from .app_version import take_update_result

        result = take_update_result(get_app_support_dir())
        if not result:
            return
        status = str(result.get("status") or "")
        version = str(result.get("version") or "")
        if status == "ok":
            message = (
                f"{APP_NAME} updated to {version}."
                if version
                else f"{APP_NAME} updated."
            )
            self._show_toast(message, kind="success")
            return
        if status not in ("failed", "manual"):
            return
        message = str(
            result.get("message")
            or "ByteProof could not install the update automatically."
        )
        box = QMessageBox(self)
        box.setWindowTitle("Update Not Installed")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(message)
        box.setInformativeText(
            "The installer has been opened — drag ByteProof to Applications "
            "to finish, or try Settings → Updates again."
        )
        box.exec()

    def _run_cache_cleanup(self) -> None:
        """Silently tidy logs, partials, and old models in the background.

        Skipped for offscreen runs: a maintenance thread outliving a short
        test process was destabilising the suite, and there is nothing to
        clean in a headless run.
        """
        if getattr(self, "_offscreen_run", False):
            return
        active = self.settings.get("local_model", {}).get("active_model")
        worker = CacheCleanupWorker(active)
        self._cache_cleanup_worker = worker
        worker.start()

    def _on_license_validation_result(self, result: dict) -> None:
        outcome = apply_remote_validation(result)
        kind = outcome["kind"]
        if kind == "none":
            if result.get("recovered"):
                self._update_proofread_button()
                dialog = getattr(self, "_active_settings_dialog", None)
                refresh_licence = getattr(dialog, "_refresh_license_tab", None)
                if callable(refresh_licence):
                    refresh_licence()
                refresh_gated = getattr(dialog, "refresh_license_gated_rows", None)
                if callable(refresh_gated):
                    refresh_gated()
                self._show_toast(
                    "Your existing licence was restored on this computer.",
                    kind="success",
                )
            return
        if kind in ("revoked", "deactivated"):
            # The local copy is already gone; the app is back on trial/free
            # mode until the customer reactivates.
            self._update_proofread_button()
            if kind == "revoked":
                QMessageBox.warning(self, "License Revoked", outcome["message"])
            else:
                QMessageBox.information(
                    self, "Activation Released", outcome["message"]
                )
            self._open_license_tab()
            return
        # Network or transient failure: never lock a working license.
        self._show_toast(
            "Your license could not be verified online. If you deactivated "
            "this computer or changed hardware, open Settings → License "
            "and enter your license key again.",
            kind="warning",
        )

    def _start_activation(self, kind: str, value: str) -> None:
        if kind == "url" and not self._confirm_url_activation(value):
            self._show_toast("Activation cancelled.", kind="warning")
            return
        worker = ActivationWorker(kind, value)
        self._activation_worker = worker
        worker.done.connect(self._on_activation_done)
        worker.start()

    def _confirm_url_activation(self, value: str) -> bool:
        """Ask the user before a link activates a license.

        A ``byteproof://`` link can be opened by any web page, so activation
        must never happen silently: the user confirms the key being accepted.
        """
        try:
            from urllib.parse import parse_qs, urlparse

            params = parse_qs(urlparse(value).query)
            key = (params.get("key") or [""])[0].strip()
        except Exception:
            key = ""
        if key:
            preview = f"{key[:6]}…{key[-4:]}" if len(key) > 12 else key
        else:
            preview = "(this link contains no license key)"
        answer = QMessageBox.question(
            self,
            "Activate ByteProof?",
            "This link is asking ByteProof to activate a license on this "
            "computer.\n\n"
            f"License key: {preview}\n\n"
            "Only continue if you requested this activation.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _on_activation_done(self, ok: bool, message: str) -> None:
        dialog = getattr(self, "_active_settings_dialog", None)
        refresh = getattr(dialog, "refresh_sidebar_status", None)
        if callable(refresh):
            refresh()
        gated = getattr(dialog, "refresh_license_gated_rows", None)
        if callable(gated):
            gated()
        if ok:
            self._update_proofread_button()
            if message and "@" in message:
                self._show_toast(f"License activated for {message}.", kind="success")
                detail = f"ByteProof is now licensed for {message}."
            else:
                self._show_toast("License activated on this computer.", kind="success")
                detail = "ByteProof is now licensed on this computer."
            QMessageBox.information(
                self,
                "Activation Successful",
                detail,
            )
        else:
            self._show_toast(message, kind="error")
            QMessageBox.warning(self, "Activation Failed", message)

    def _prompt_auto_activation(self) -> None:

        title, prompt = activation_prompt()
        value, ok = QInputDialog.getText(
            self,
            title,
            prompt,
        )
        if ok and value.strip():
            self._start_activation("key", value.strip())

    def _remove_app_event_filter(self) -> None:
        app_inst = QApplication.instance()
        if app_inst is not None and self._app_event_filter_installed:
            app_inst.removeEventFilter(self)
            self._app_event_filter_installed = False

    def _setup_menu_bar(self) -> None:
        menu_bar = self.menuBar()
        if menu_bar is None:
            return
        is_mac = platform.system() == "Darwin"
        meta_key = "Meta" if is_mac else "Ctrl"

        # ---- File ----
        file_menu = menu_bar.addMenu("File")
        if file_menu is not None:
            # On macOS Qt moves these role actions into the application menu
            # automatically, so we never add our own ByteProof menu here.
            about_action = QAction(f"About {APP_NAME}", self)
            about_action.setMenuRole(QAction.MenuRole.AboutRole)
            about_action.triggered.connect(self._show_about)
            file_menu.addAction(about_action)

            preferences_action = QAction("Settings…", self)
            preferences_action.setMenuRole(QAction.MenuRole.PreferencesRole)
            preferences_action.setShortcut(f"{meta_key}+,")
            preferences_action.triggered.connect(self.open_settings)
            file_menu.addAction(preferences_action)

            file_menu.addSeparator()
            proofread_action = QAction("Proofread Selection", self)
            # No shortcut here on purpose: the same combination is registered
            # as a global hotkey, and a menu shortcut would fire twice.
            proofread_action.triggered.connect(self.run_proofread_task)
            file_menu.addAction(proofread_action)
            self.proofread_actions.append(proofread_action)

            self.apply_menu_action = QAction("Apply Changes", self)
            self.apply_menu_action.setShortcut(f"{meta_key}+Return")
            self.apply_menu_action.setEnabled(False)
            self.apply_menu_action.triggered.connect(self._apply_pending_generic)
            file_menu.addAction(self.apply_menu_action)

            file_menu.addSeparator()
            close_action = QAction("Close Window", self)
            close_action.setShortcut(f"{meta_key}+W")
            close_action.triggered.connect(self.close)
            file_menu.addAction(close_action)

            file_menu.addSeparator()
            quit_action = QAction(f"Quit {APP_NAME}", self)
            quit_action.setMenuRole(QAction.MenuRole.QuitRole)
            quit_action.setShortcut(f"{meta_key}+Q")
            quit_action.triggered.connect(self.request_quit)
            file_menu.addAction(quit_action)

        # ---- Edit ----
        edit_menu = menu_bar.addMenu("Edit")
        if edit_menu is not None:
            self._add_text_edit_action(edit_menu, "Undo", f"{meta_key}+Z", "undo")
            self._add_text_edit_action(edit_menu, "Redo", f"{meta_key}+Shift+Z", "redo")
            edit_menu.addSeparator()
            self._add_text_edit_action(edit_menu, "Cut", f"{meta_key}+X", "cut")
            self._add_text_edit_action(edit_menu, "Copy", f"{meta_key}+C", "copy")
            self._add_text_edit_action(edit_menu, "Paste", f"{meta_key}+V", "paste")
            self._add_text_edit_action(edit_menu, "Delete", None, "delete")
            edit_menu.addSeparator()
            self._add_text_edit_action(edit_menu, "Select All", f"{meta_key}+A", "select_all")

        # ---- View ----
        view_menu = menu_bar.addMenu("View")
        if view_menu is not None:
            keep_top_action = QAction("Keep Window on Top", self)
            keep_top_action.setCheckable(True)
            keep_top_action.setChecked(
                self.settings.get("general", {}).get("keep_on_top", True)
            )
            keep_top_action.triggered.connect(self._toggle_keep_on_top)
            self.keep_top_action = keep_top_action
            view_menu.addAction(keep_top_action)

            view_menu.addSeparator()
            full_screen_action = QAction("Enter Full Screen", self)
            full_screen_action.setShortcut(f"{meta_key}+Ctrl+F")
            full_screen_action.triggered.connect(self._toggle_full_screen)
            view_menu.addAction(full_screen_action)

        # ---- Window ----
        window_menu = menu_bar.addMenu("Window")
        if window_menu is not None:
            minimize_action = QAction("Minimize", self)
            minimize_action.setShortcut(f"{meta_key}+M")
            minimize_action.triggered.connect(self.showMinimized)
            window_menu.addAction(minimize_action)

            zoom_action = QAction("Zoom", self)
            zoom_action.triggered.connect(self._toggle_maximize)
            window_menu.addAction(zoom_action)

            window_menu.addSeparator()
            bring_all_action = QAction("Bring All to Front", self)
            bring_all_action.triggered.connect(self.show_and_raise)
            window_menu.addAction(bring_all_action)

        # ---- Help ----
        help_menu = menu_bar.addMenu("Help")
        if help_menu is not None:
            help_action = QAction(f"{APP_NAME} Help", self)
            help_action.triggered.connect(lambda: webbrowser.open(PRODUCT_URL))
            help_menu.addAction(help_action)

            contact_action = QAction("Contact Support", self)
            contact_action.triggered.connect(
                lambda: webbrowser.open(f"mailto:{SUPPORT_EMAIL}")
            )
            help_menu.addAction(contact_action)

            help_menu.addSeparator()
            diagnostics_action = QAction("Copy Capture Diagnostics", self)
            diagnostics_action.triggered.connect(self._copy_capture_diagnostics)
            help_menu.addAction(diagnostics_action)

            open_log_action = QAction("Open Log Folder", self)
            open_log_action.triggered.connect(self._open_support_folder)
            help_menu.addAction(open_log_action)

            check_updates_action = QAction("Check for Updates…", self)
            check_updates_action.triggered.connect(
                lambda: self._check_for_app_updates(force=True)
            )
            help_menu.addAction(check_updates_action)

    def _add_text_edit_action(
        self,
        menu: QMenu,
        title: str,
        shortcut: str | None,
        method: str,
    ) -> None:
        action = QAction(title, self)
        if shortcut:
            action.setShortcut(shortcut)
        action.triggered.connect(lambda: self._dispatch_text_edit(method))
        menu.addAction(action)

    def _dispatch_text_edit(self, method: str) -> None:
        widget = QApplication.focusWidget()
        if isinstance(widget, QTextEdit):
            if method == "undo":
                widget.undo()
            elif method == "redo":
                widget.redo()
            elif method == "cut":
                widget.cut()
            elif method == "copy":
                widget.copy()
            elif method == "paste":
                widget.paste()
            elif method == "delete":
                cursor = widget.textCursor()
                if cursor.hasSelection():
                    cursor.removeSelectedText()
            elif method == "select_all":
                widget.selectAll()
        elif isinstance(widget, QLineEdit):
            if method == "undo":
                widget.undo()
            elif method == "redo":
                widget.redo()
            elif method == "cut":
                widget.cut()
            elif method == "copy":
                widget.copy()
            elif method == "paste":
                widget.paste()
            elif method == "delete":
                widget.del_()
            elif method == "select_all":
                widget.selectAll()

    def _show_about(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(f"About {APP_NAME}")
        dlg.setModal(True)
        dlg.setFixedSize(380, 330)
        dlg.setStyleSheet(
            "QDialog { background-color: #FAF8F5; }"
            "QLabel#AboutTitle { font-size: 17px; font-weight: 700; color: #292524; }"
            "QLabel#AboutMeta { font-size: 12px; color: #78716C; line-height: 1.5; }"
        )
        layout = QVBoxLayout(dlg)
        layout.setSpacing(10)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo_path = resource_path(os.path.join("logo", "logo.svg"))
        if os.path.exists(logo_path):
            try:
                logo_widget = QSvgWidget(logo_path)
                logo_widget.setFixedSize(84, 84)
                layout.addWidget(logo_widget, 0, Qt.AlignmentFlag.AlignCenter)
            except Exception:
                pass

        title = QLabel(APP_NAME)
        title.setObjectName("AboutTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        meta = QLabel(
            f"Version {APP_VERSION}<br>{COMPANY_NAME}<br>"
            f'A <a href="{PRODUCT_URL}" style="color: #1A3A2A;">'
            f"{PRODUCT_URL.replace('https://', '')}</a><br>"
            'Icons by <a href="https://lucide.dev" style="color: #1A3A2A;">'
            "Lucide</a> (ISC)"
        )
        meta.setObjectName("AboutMeta")
        meta.setOpenExternalLinks(True)
        meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(meta)

        close_btn = QPushButton("Done")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(dlg.accept)
        layout.addWidget(close_btn)
        dlg.exec()

    def _toggle_keep_on_top(self) -> None:
        current = self.settings.setdefault("general", {}).get("keep_on_top", True)
        new_value = not current
        self.settings["general"]["keep_on_top"] = new_value
        current_flags = self.windowFlags()
        if new_value:
            self.setWindowFlags(current_flags | Qt.WindowType.WindowStaysOnTopHint)
        else:
            self.setWindowFlags(current_flags & ~Qt.WindowType.WindowStaysOnTopHint)
        save_runtime_settings(self.settings)
        if self.isVisible():
            self.show()
            self.raise_()

    def _toggle_full_screen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _configure_theme(self) -> None:
        chevron_path = resource_path(
            os.path.join("assets", "chevron-down.svg")
        ).replace("\\", "/")
        stylesheet = """
            QMainWindow {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #F9F7F4, stop:1 #F1EDE8);
            }
            #RootPanel {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #F9F7F4, stop:1 #F1EDE8);
            }
            #RootPanel QWidget {
                color: #292524;
                font-size: 13px;
            }
            #SettingsBtn {
                background-color: rgba(255, 255, 255, 220);
                border: 1px solid #E8E4E0;
                border-radius: 10px;
                color: #57534E;
                font-weight: 520;
                font-size: 12px;
                padding: 8px 16px;
                margin-top: 4px;
            }
            #SettingsBtn:hover {
                background-color: #FFFFFF;
                color: #292524;
                border-color: #D6D0CA;
            }
            #SettingsBtn:pressed {
                background-color: #F5F0EB;
                border-color: #C4BDB7;
            }
            #TitleLabel {
                font-size: 26px;
                font-weight: 680;
                color: #292524;
                letter-spacing: -0.4px;
                margin-bottom: 0px;
            }
            #MetaLabel {
                color: #78716C;
                font-size: 12px;
                font-weight: 420;
                margin-bottom: 4px;
            }
            #SectionLabel {
                font-size: 13px;
                font-weight: 600;
                color: #292524;
                margin-top: 4px;
                letter-spacing: -0.1px;
            }
            #SettingsTitle {
                font-size: 20px;
                font-weight: 680;
                color: #292524;
                margin-bottom: 14px;
                letter-spacing: -0.3px;
            }
            #StatusBar {
                background-color: rgba(255, 255, 255, 228);
                border: 1px solid #E8E2DB;
                border-radius: 14px;
                margin-bottom: 8px;
            }
            #Card, #ProviderCard, #LicenseCard {
                background-color: rgba(255, 255, 255, 250);
                border: 1px solid #E6E0D9;
                border-radius: 16px;
            }
            #RootPanel QTextEdit {
                background-color: #FFFFFF;
                border: 1px solid #E8E4E0;
                border-radius: 12px;
                selection-background-color: #D6E4DB;
                selection-color: #431407;
                padding: 16px;
                line-height: 1.55;
                color: #44403C;
            }
            #RootPanel QTextEdit:focus {
                border-color: #D6D0CA;
            }
            #RootPanel QLineEdit {
                background-color: #FFFFFF;
                border: 1px solid #E8E4E0;
                border-radius: 10px;
                padding: 10px 12px;
                selection-background-color: #D6E4DB;
                selection-color: #431407;
                color: #292524;
            }
            #RootPanel QLineEdit:focus {
                border-color: #1A3A2A;
            }
            #RootPanel QComboBox {
                background-color: #FFFFFF;
                border: 1px solid #DDD6CF;
                border-radius: 12px;
                padding: 10px 40px 10px 14px;
                min-height: 24px;
                color: #292524;
                font-size: 13px;
                font-weight: 520;
            }
            #RootPanel QComboBox:hover {
                border-color: #B9AFA6;
                background-color: #FEFDFC;
            }
            #RootPanel QComboBox:focus {
                border-color: #1A3A2A;
            }
            #RootPanel QComboBox:on {
                border-color: #1A3A2A;
                background-color: #FFFFFF;
            }
            #RootPanel QComboBox:disabled {
                background-color: #F5F0EB;
                color: #A89F9A;
                border-color: #E8E4E0;
            }
            #RootPanel QComboBox::drop-down {
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 38px;
                border: none;
                border-top-right-radius: 12px;
                border-bottom-right-radius: 12px;
            }
            #RootPanel QComboBox::down-arrow {
                image: url("__CHEVRON_URL__");
                width: 12px;
                height: 8px;
            }
            #RootPanel QComboBox QAbstractItemView {
                background-color: #FFFFFF;
                border: 1px solid #E3DCD4;
                border-radius: 14px;
                padding: 6px;
                outline: none;
                selection-background-color: transparent;
            }
            #RootPanel QComboBox QAbstractItemView::item {
                min-height: 34px;
                padding: 6px 12px;
                border-radius: 9px;
                color: #44403C;
                font-size: 13px;
            }
            #RootPanel QComboBox QAbstractItemView::item:hover {
                background-color: #F3EFEA;
                color: #292524;
            }
            #RootPanel QComboBox QAbstractItemView::item:selected {
                background-color: #E7F0EA;
                color: #143024;
                font-weight: 600;
            }
            #RootPanel QPushButton {
                background-color: #FFFFFF;
                border: 1px solid #E8E4E0;
                border-radius: 10px;
                color: #292524;
                padding: 10px 20px;
                font-weight: 520;
                font-size: 13px;
                min-width: 80px;
            }
            #RootPanel QPushButton:hover {
                background-color: #FAF8F5;
                border-color: #C4BDB7;
            }
            #RootPanel QPushButton:pressed {
                background-color: #F5F0EB;
                border-color: #A89F9A;
            }
            #RootPanel QPushButton:disabled {
                background-color: #FAF8F5;
                color: #C4BDB7;
                border-color: #F0ECE8;
            }
            #RootPanel QPushButton#ProofreadBtn {
                background-color: #1A3A2A;
                color: #FFFFFF;
                border: 1px solid #143024;
                font-weight: 620;
                font-size: 14px;
                letter-spacing: -0.2px;
            }
            #RootPanel QPushButton#ProofreadBtn:hover {
                background-color: #143024;
                border-color: #0E2419;
            }
            #RootPanel QPushButton#ProofreadBtn:pressed {
                background-color: #0E2419;
                border-color: #0E2419;
            }
            #RootPanel QPushButton#ProofreadBtn:disabled {
                background-color: #A9C7B3;
                color: rgba(255, 255, 255, 180);
                border-color: #79A88A;
            }
            #RootPanel QPushButton#SecondaryBtn {
                background-color: rgba(255, 255, 255, 200);
                color: #78716C;
                border: 1px solid #E8E4E0;
                font-weight: 420;
            }
            #RootPanel QPushButton#SecondaryBtn:hover {
                background-color: #FEF2F2;
                color: #B91C1C;
                border-color: #FECACA;
            }
            #RootPanel QPushButton#SecondaryBtn:pressed {
                background-color: #FEE2E2;
                border-color: #FCA5A5;
            }
            #RootPanel QListWidget {
                outline: 0;
                background-color: transparent;
            }
            #RootPanel QGroupBox {
                font-weight: 620;
                font-size: 12px;
                color: #57534E;
                border: 1px solid #E8E4E0;
                border-radius: 14px;
                margin-top: 18px;
                background-color: rgba(255, 255, 255, 235);
                padding-top: 30px;
            }
            #RootPanel QGroupBox::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 16px;
                padding: 0 8px;
                background-color: transparent;
                color: #1F5335;
                font-weight: 700;
            }
            #RootPanel QSlider::groove:horizontal {
                border: none;
                height: 6px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #1A3A2A, stop:0.45 #D97706, stop:1 #F59E0B);
                margin: 2px 0;
                border-radius: 3px;
            }
            #RootPanel QSlider::handle:horizontal {
                background: #FFFFFF;
                border: 2px solid #D6D0CA;
                width: 20px;
                height: 20px;
                margin: -8px 0;
                border-radius: 10px;
            }
            #RootPanel QSlider::handle:horizontal:hover {
                border-color: #1A3A2A;
                background: #F2EFE5;
            }
            #RootPanel QSlider::sub-page:horizontal {
                background: transparent;
                border-radius: 3px;
            }
            #RootPanel QCheckBox {
                spacing: 10px;
                color: #44403C;
            }
            #RootPanel QCheckBox::indicator {
                width: 20px;
                height: 20px;
                border: 2px solid #D6D0CA;
                border-radius: 6px;
                background-color: #FFFFFF;
            }
            #RootPanel QCheckBox::indicator:checked {
                background-color: #1A3A2A;
                border-color: #1A3A2A;
            }
            #RootPanel QCheckBox::indicator:hover {
                border-color: #1A3A2A;
            }
            #RootPanel QScrollBar:vertical {
                background: transparent;
                width: 8px;
                margin: 4px 2px;
            }
            #RootPanel QScrollBar::handle:vertical {
                background: #D6D0CA;
                border-radius: 4px;
                min-height: 32px;
            }
            #RootPanel QScrollBar::handle:vertical:hover {
                background: #A89F9A;
            }
            QScrollBar::add-line:vertical,
            #RootPanel QScrollBar::sub-line:vertical {
                height: 0;
            }
            #RootPanel QScrollBar:horizontal {
                background: transparent;
                height: 8px;
                margin: 2px 4px;
            }
            #RootPanel QScrollBar::handle:horizontal {
                background: #D6D0CA;
                border-radius: 4px;
                min-width: 32px;
            }
            #RootPanel QScrollBar::handle:horizontal:hover {
                background: #A89F9A;
            }
            QScrollBar::add-line:horizontal,
            #RootPanel QScrollBar::sub-line:horizontal {
                width: 0;
            }
            QToolTip {
                background-color: #292524;
                color: #FAFAF9;
                border: 1px solid #44403C;
                border-radius: 8px;
                padding: 6px 8px;
                font-size: 12px;
            }
            QMenu {
                background-color: #FFFFFF;
                border: 1px solid #E8E4E0;
                border-radius: 12px;
                padding: 6px;
            }
            QMenu::item {
                padding: 7px 14px;
                border-radius: 8px;
                color: #44403C;
            }
            QMenu::item:selected {
                background-color: #E7F0EA;
                color: #143024;
            }
            QMessageBox {
                background-color: #F9F7F4;
            }
            #RootPanel QProgressBar {
                background-color: #EFE9E3;
                border: none;
                border-radius: 6px;
                text-align: center;
                color: transparent;
            }
            #RootPanel QProgressBar::chunk {
                background-color: #1A3A2A;
                border-radius: 6px;
            }
        """
        self.setStyleSheet(stylesheet.replace("__CHEVRON_URL__", chevron_path))

    def current_settings(self) -> dict[str, Any]:
        return self.settings

    def _menu_bar_only_enabled(self) -> bool:
        return bool(
            platform.system() == "Darwin"
            and self.settings.get("general", {}).get("menu_bar_only", True)
        )

    def _apply_activation_policy(self) -> None:
        """Hide ByteProof from the Dock and Cmd-Tab in menu-bar-only mode.

        The main window still exists and opens from the menu bar icon, but an
        accessory app is not activated by Cmd-Tab, so switching apps can never
        drag the proofreading window over the user's document by accident.
        """
        if platform.system() != "Darwin":
            return
        app = QApplication.instance()
        if app is None or "offscreen" in app.platformName():
            return
        try:
            from AppKit import (
                NSApplication,
                NSApplicationActivationPolicyAccessory,
                NSApplicationActivationPolicyRegular,
            )

            from .generic_editing import _debug_log

            desired = (
                NSApplicationActivationPolicyAccessory
                if self._menu_bar_only_enabled()
                else NSApplicationActivationPolicyRegular
            )
            ns_app = NSApplication.sharedApplication()
            if int(ns_app.activationPolicy()) != int(desired):
                ns_app.setActivationPolicy_(desired)
            _debug_log(
                "APP: activation policy "
                + ("menu-bar-only" if self._menu_bar_only_enabled() else "regular")
            )
        except Exception as exc:
            print(f"Could not apply activation policy: {exc}")

    def show_and_raise(self):
        if self._menu_bar_only_enabled():
            # An accessory app must ask AppKit to activate before Qt can raise
            # its hidden window back over the menu bar.
            try:
                from AppKit import NSApplication

                NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            except Exception:
                pass
        self.show()
        self.raise_()
        self.activateWindow()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized | Qt.WindowState.WindowActive)

    def _show_purchase_dialog(self, title: str, text: str, recap: str = "") -> None:
        msg = QMessageBox(self)
        msg.setWindowTitle(title)
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(text)
        info = recap
        if info:
            info += "\n\n"
        info += (
            "Click 'Purchase' to buy a license. If you have already paid, "
            "choose 'Already Paid — Activate with License Key' and paste the "
            "key from your receipt email."
        )
        msg.setInformativeText(info)
        buy_btn = msg.addButton("Purchase", QMessageBox.ButtonRole.ActionRole)
        paid_btn = msg.addButton(
            already_paid_label(),
            QMessageBox.ButtonRole.ActionRole,
        )
        msg.addButton(QMessageBox.StandardButton.Cancel)
        msg.exec()

        if msg.clickedButton() == buy_btn:
            open_purchase_url(self)
        elif msg.clickedButton() == paid_btn:
            self._prompt_auto_activation()

    def _check_license_access(self) -> bool:
        access = get_access_status()
        if access.get("licensed") or access.get("in_trial"):
            return True

        provider = self.settings.get("active_provider", LOCAL_MODEL_PROVIDER)
        provider_info = PROVIDERS.get(provider, {})
        is_local = bool(provider_info.get("is_local") or provider == "Ollama (Local)")

        trial_used = int(access.get("trial_usage", 0))
        recap = (
            f"You proofread {trial_used} selection"
            f"{'s' if trial_used != 1 else ''} during your trial."
        )

        if not access.get("free_mode_allowed"):
            if not self.isVisible():
                self._show_toast(
                    "Free limit reached — open ByteProof to continue.",
                    kind="warning",
                )
                return False
            self._show_purchase_dialog(
                "Free Limit Reached",
                f"You've used all {access.get('daily_limit', 3)} free proofreads for today.",
                recap,
            )
            return False

        if not is_local:
            if not self.isVisible():
                self._show_toast(
                    "This provider needs a license — open ByteProof to continue.",
                    kind="warning",
                )
                return False
            self._show_purchase_dialog(
                "Cloud Providers Require a License",
                "Cloud AI providers are available with a ByteProof license.",
                recap,
            )
            return False

        return True

    def _update_proofread_button(self) -> None:
        access = get_access_status()
        if access.get("licensed"):
            self.run_btn.setText("Proofread Selection Now")
            self.run_btn.setToolTip("")
            self.run_btn.setEnabled(True)
            return

        if access.get("in_trial"):
            days = int(access.get("days_left", 0))
            self.run_btn.setText("Proofread Selection Now")
            self.run_btn.setToolTip(
                f"{days} day{'' if days == 1 else 's'} remaining in free trial"
            )
            self.run_btn.setEnabled(True)
            return

        remaining = max(
            0,
            int(access.get("daily_limit", 3)) - int(access.get("daily_count", 0)),
        )
        if remaining > 0:
            self.run_btn.setText(f"Free mode - {remaining} left today")
            self.run_btn.setToolTip(
                f"Local AI only · {remaining} proofread"
                f"{'' if remaining == 1 else 's'} left today · "
                "Purchase a license for unlimited use"
            )
            self.run_btn.setEnabled(True)
        else:
            self.run_btn.setText("Free Limit Reached - Upgrade")
            self.run_btn.setToolTip(
                "You've used all your free proofreads for today. "
                "Purchase a license to continue."
            )
            self.run_btn.setEnabled(True)

    def _proofread_consumes_usage(self, status_text: str) -> bool:
        if not status_text:
            return False
        if status_text.startswith("Error"):
            return False
        if status_text.startswith("REVIEW_NEEDED:"):
            return True
        non_consuming = (
            "Selection is empty.",
            "Selection too short.",
            "Skipped:",
            "No text selected",
            "No API keys configured",
            "No app with selected text",
            "Could not detect",
            "Free mode is limited",
            "You have used all your free proofreads",
        )
        return not status_text.startswith(non_consuming)

    def _record_usage_if_completed(self, status_text: str) -> None:
        if self._proofread_consumes_usage(status_text):
            record_proofread_usage()
            self._update_proofread_button()

    def _open_license_tab(self) -> None:
        try:
            dialog = SettingsDialog(self.current_settings(), self)
            self._active_settings_dialog = dialog
            dialog.finished.connect(
                lambda _result: setattr(self, "_active_settings_dialog", None)
            )
            if dialog.license_page is not None:
                dialog.pages.setCurrentWidget(dialog.license_page)
                dialog.sidebar.setCurrentRow(
                    dialog._row_for_page("license_page")
                )
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.settings = dialog.get_settings()
                save_runtime_settings(self.settings)
            self._update_proofread_button()
        except Exception as e:
            print(f"Error opening license tab: {e}")

    def _apply_local_model_selection(self, model_id: str) -> None:
        """Persist a local model choice made from the Settings dialog."""
        self.settings["active_provider"] = LOCAL_MODEL_PROVIDER
        self.settings["local_model"]["active_model"] = model_id
        self.settings["providers"][LOCAL_MODEL_PROVIDER]["model"] = model_id
        save_runtime_settings(self.settings)

    def open_settings_local(self) -> None:
        try:
            dialog = SettingsDialog(self.current_settings(), self)
            self._active_settings_dialog = dialog
            dialog.finished.connect(
                lambda _result: setattr(self, "_active_settings_dialog", None)
            )
            row = dialog._row_for_page("local_page")
            dialog.sidebar.setCurrentRow(row)
            dialog.change_page(row)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.settings = dialog.get_settings()
                save_runtime_settings(self.settings)
            self._update_proofread_button()
            self._refresh_live_service()
        except Exception as e:
            print(f"Error opening local AI settings: {e}")

    def _refresh_live_service(self) -> None:
        service = getattr(self, "live_service", None)
        if service is None:
            return
        service.refresh_settings(self.settings)
        if self.settings.get("live_preview", {}).get("enabled", True):
            service.start()
        else:
            service.stop()

    def _on_live_preview_error(self, message: str) -> None:
        self._show_toast(f"Live Check: {message}", kind="warning")

    def _note_permission_state(self, state: str) -> None:
        """Track the Accessibility grant, and repair the two update-time traps.

        Owner report, 2026-10-08: after updates macOS asked for the permission
        again, and once it was granted *while the app was running* every apply
        still failed ("could not confirm the paste") - Safari looked as if it
        could not be edited at all. Two things fix that:

        * a missing grant is asked for through the system prompt
          (``AXIsProcessTrustedWithOptions``): an entry the prompt creates is
          tied to ByteProof's identity, while one added by hand in System
          Settings is tied to that single build, which is why every update
          asked again;
        * a grant that arrives while the app is running restarts it once:
          macOS gives a running process its Accessibility answer for reading,
          but posting keystrokes - the paste an apply needs - keeps being
          refused until the app starts again.
        """
        if state == "no_permission":
            self._permission_was_missing = True
            if not getattr(self, "_permission_prompted", False):
                self._permission_prompted = True
                self._ask_for_accessibility()
            return
        if state == "ready" and getattr(
            self, "_permission_was_missing", False
        ):
            self._permission_was_missing = False
            self._restart_after_permission()

    def _ask_for_accessibility(self) -> None:
        """Ask macOS for the Accessibility grant the way that persists."""
        if platform.system() != "Darwin":
            return
        try:
            import ApplicationServices as AS

            options = {AS.kAXTrustedCheckOptionPrompt: True}
            AS.AXIsProcessTrustedWithOptions(options)
        except Exception as exc:
            from .generic_editing import _debug_log

            _debug_log(f"APP: could not ask macOS for Accessibility: {exc}")
        self._show_toast(
            "Live Check needs Accessibility permission — allow ByteProof in "
            "the macOS prompt, then ByteProof will finish by itself.",
            kind="warning",
        )

    def _restart_after_permission(self) -> None:
        """Restart once when Accessibility is granted mid-run (see above)."""
        if getattr(self, "_restarting_for_permission", False):
            return
        self._restarting_for_permission = True
        from .generic_editing import _debug_log

        _debug_log(
            "APP: Accessibility granted while running; restarting so applies "
            "can post keystrokes again"
        )
        self._show_toast(
            "Accessibility restored — restarting ByteProof so editing works…",
            kind="success",
        )
        QTimer.singleShot(1500, self._relaunch_application)

    def _relaunch_application(self) -> None:
        """Open this app again once this process has quit."""
        import shlex
        import sys

        try:
            bundle = ""
            if getattr(sys, "frozen", False):
                bundle = os.path.abspath(
                    os.path.join(
                        os.path.dirname(sys.executable), os.pardir, os.pardir
                    )
                )
            if bundle and os.path.isdir(bundle):
                # Open the app only once this process is really gone: a second
                # copy that starts while the old one is still alive would exit
                # by itself (see main.another_instance_is_running).
                script = (
                    f"for _ in $(seq 1 50); do "
                    f"/bin/kill -0 {os.getpid()} 2>/dev/null || break; "
                    f"/bin/sleep 0.2; done; "
                    f"/usr/bin/open -a {shlex.quote(bundle)}"
                )
                subprocess.Popen(
                    ["/bin/sh", "-c", script],
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception as exc:
            from .generic_editing import _debug_log

            _debug_log(f"APP: could not schedule the restart: {exc}")
        self.request_quit()

    def _apply_live_status(self, state: str) -> None:
        """Update the live-suggestions readiness row (P1)."""
        self._note_permission_state(state)
        if not hasattr(self, "live_status_label"):
            return
        self._live_status_state = state
        if state == "ready":
            dot = "#059669"
            text = "Live Check ready"
            action = "Test now"
        elif state == "no_permission":
            dot = "#D97706"
            text = (
                "Live Check needs Accessibility permission — click Enable, "
                "then allow ByteProof when macOS asks."
            )
            action = "Enable"
        elif state == "disabled":
            dot = "#9CA3AF"
            text = "Live Check is off in Settings."
            action = "Open Settings"
        else:
            dot = "#9CA3AF"
            text = "Live Check: starting…"
            action = "Test now"
        self.live_dot.setStyleSheet(
            f"background-color: {dot}; border-radius: 4px;"
        )
        self.live_status_label.setText(text)
        self.live_action_btn.setText(action)
        # When everything is working the row has nothing useful to say —
        # hide it and let it reappear automatically if anything breaks.
        if hasattr(self, "live_container"):
            self.live_container.setVisible(state != "ready")
        # Mirror the state in the tray tooltip so it stays visible while
        # the main window is hidden.
        tray = getattr(self, "tray_icon", None)
        if tray is not None:
            tray_labels = {
                "ready": "Live Check: ready",
                "no_permission": (
                    "Live Check: needs Accessibility permission"
                ),
                "disabled": "Live Check: off",
                "waiting": "Live Check: starting…",
            }
            tray.setToolTip(
                f"{APP_NAME} — "
                f"{tray_labels.get(state, 'Live Check: starting…')}"
            )

    def _on_live_action(self) -> None:
        if self._live_status_state == "no_permission":
            # Ask through the system prompt first: that is the entry macOS
            # keeps across future builds. Open the pane as well, so the user
            # can act if the prompt was dismissed earlier.
            self._permission_prompted = True
            self._ask_for_accessibility()
            try:
                from PyQt6.QtCore import QUrl
                from PyQt6.QtGui import QDesktopServices

                QDesktopServices.openUrl(
                    QUrl(
                        "x-apple.systempreferences:com.apple.preference"
                        ".security?Privacy_Accessibility"
                    )
                )
            except Exception:
                pass
            self._show_toast(
                "Allow ByteProof in Accessibility. If it is already listed "
                "but not working, remove it with − and let ByteProof ask "
                "again — that version of the entry survives updates.",
                kind="warning",
            )
            return
        if self._live_status_state == "disabled":
            self.open_settings()
            return
        self._test_live_now()

    def _test_live_now(self) -> None:
        service = getattr(self, "live_service", None)
        if service is None:
            self._show_toast(
                "Live Check is unavailable on this system.",
                kind="warning",
            )
            return
        try:
            editor = service._editor
            # Prefer the last real app the user worked in (tracked by the
            # service every poll), then the app that last produced a
            # preview, then the frontmost app. This keeps working when the
            # user selects text in Word, then switches to a PDF and wants
            # that tested instead.
            target = getattr(service, "_last_user_app", None) or {}
            if not target.get("pid"):
                remembered = getattr(service, "_selection_target", None) or {}
                if remembered.get("pid"):
                    target = remembered
            if not target.get("pid"):
                target = editor.frontmost_app()
            if not target:
                self._show_toast(
                    "Couldn't identify an app to test.", kind="warning"
                )
                return
            permission_ok, _ = editor.permission_status()
            is_word = bool(
                getattr(editor, "is_word", lambda _t: False)(target)
            )
            if is_word:
                from .word_integration import get_word_integration

                try:
                    text, _s, _e, _b, _a = (
                        get_word_integration().get_selection_info()
                    )
                except Exception:
                    text = ""
                details = {"text": text, "found": True, "editable": True}
            else:
                details = editor.selection_details(target)
            text = (details.get("text") or "").strip()
            bundle = str(target.get("bundle_id", "")).lower()
            editable = service._context_is_editable(
                target, details, is_word, bundle
            )
            name = target.get("name") or "the target app"
            if not permission_ok:
                message = (
                    f"{name}: Accessibility permission is off — re-enable "
                    "ByteProof in System Settings."
                )
            elif not text:
                message = (
                    f"{name}: no selection found — select some text there "
                    "first."
                )
            elif not editable:
                message = (
                    f"{name}: the selection is in a read-only context — "
                    "no suggestions here."
                )
            else:
                message = (
                    f"{name}: selection read OK ({len(text)} chars) — "
                    "suggestions should work."
                )
            ok_state = permission_ok and editable and bool(text)
            self._show_toast(
                message, kind="success" if ok_state else "warning"
            )
            if ok_state:
                # Clearly working: retire the readiness row.
                self._apply_live_status("ready")
        except Exception as exc:
            self._show_toast(
                f"Live test failed: {exc}", kind="warning"
            )

    def _on_live_apply_done(self, message: str) -> None:
        if not message or not message.strip():
            return
        kind = "success" if "applied" in message.lower() else "warning"
        self._show_toast(message, kind=kind)

    def _read_button_target_selection(
        self, editor: Any, target: dict[str, Any]
    ) -> tuple[str, bool]:
        """Read the button target's selection, retrying one refused read.

        The live preview's Command-C read and this one share a single rate
        limit (MIN_COPY_INTERVAL_S), so a read landing right after the
        preview's was refused and reported as if the app held no selection
        (owner log, 2026-09-29). Wait the window out and read once more;
        (text, refused) tells the caller whether to blame the selection or
        to admit the read itself did not happen.
        """
        from .generic_editing import MIN_COPY_INTERVAL_S, copy_read_refused

        text = editor.get_selection_light(target) or ""
        refused = bool(not text.strip() and copy_read_refused())
        if refused:
            time.sleep(MIN_COPY_INTERVAL_S + 0.05)
            text = editor.get_selection_light(target) or ""
            refused = bool(not text.strip() and copy_read_refused())
        return text, refused

    def run_proofread_task(self) -> None:
        if not self._check_license_access():
            return

        if self.worker is not None and self.worker.isRunning():
            self.status_label.setText("A proofreading task is already in progress.")
            return

        self.run_btn.setEnabled(False)
        self._task_cancel_event.clear()
        self._last_task_cancelled = False
        self.status_dot.setStyleSheet("background-color: #D97706; border-radius: 4px;")
        self.status_label.setText("Initializing...")
        self.diff_text.clear()
        self.diff_text.setPlaceholderText("")
        self.diff_word_count.setText("")
        self._set_corrected_for_copy("")
        self.pending_generic_apply = None
        self.pending_generic_preview = None
        self._generic_apply_pending = False
        # The live preview watches the same selection this task is about to
        # read and rewrite; it stands down until the task reports back.
        self._hold_live_for_manual_task()
        self.apply_btn.setVisible(False)
        if self.apply_menu_action is not None:
            self.apply_menu_action.setEnabled(False)
        
        if hasattr(self, 'tray_icon') and hasattr(self, 'active_icon') and not self.active_icon.isNull():
            self.tray_icon.setIcon(self.active_icon)
        
        current_settings = self.current_settings()
        temp = current_settings.get("general", {}).get("temperature", 0.3)
        print(f"Starting proofread task. Temp: {temp}")

        # Detect the target app on the main thread. AppKit is not reliable from
        # a worker thread, which previously caused generic edits to fall back
        # to Word mode and show the "open a Word document" message.
        mode = "word"
        generic_target: dict[str, Any] = {}
        activate_target = False
        try:
            editor = get_generic_editor()

            # Reading text from other apps requires Accessibility permission on
            # macOS. Fail with a clear, actionable message instead of the
            # confusing "could not find the app" error.
            permission_ok, permission_msg = editor.permission_status()
            if not permission_ok:
                self._cancel_proofread_start(
                    permission_msg
                    or "ByteProof needs Accessibility permission to read your "
                    "selected text in other apps."
                )
                self._show_hotkey_permission_message()
                return

            target = getattr(self, "_hotkey_target", None)
            self._hotkey_target = None
            if not target:
                target = editor.frontmost_app()
            if target and editor.is_word(target):
                mode = "word"
            elif target and not SingleProofreadWorker._is_self_target(target):
                mode = "generic"
                generic_target = target
                # Hotkey path: the target was frontmost at the key press. If
                # it is somehow no longer frontmost, allow worker activation.
                try:
                    front = editor.frontmost_app()
                    activate_target = not (front and front.get("pid") == target.get("pid"))
                except Exception:
                    activate_target = True
            elif not target:
                self._cancel_proofread_start(
                    "Could not detect the active app. Switch to the app with "
                    "your selected text and use the hotkey."
                )
                return
            else:
                # ByteProof is in front (button/tray). The app the user came
                # from is our best guess; verify it before probing every app.
                from .generic_editing import _debug_log

                best = None
                last = getattr(self, "_last_other_app", None)
                if last and last.get("pid"):
                    best = last
                _debug_log(
                    f"BUTTON PATH: last_other_app={last and last.get('name')!r} "
                    f"history={[a.get('name') for a in getattr(self, '_app_history', [])]}"
                )
                if best is None:
                    best = self._find_target_with_selection(editor)
                if not best:
                    best = self._ask_user_for_target(editor)
                if not best:
                    _debug_log("BUTTON PATH: no target found")
                    self._cancel_proofread_start(
                        "ByteProof couldn't find the app with your selected "
                        "text. Switch to that app, select the text, and click "
                        "Proofread again (or use the hotkey)."
                    )
                    return
                _debug_log(f"BUTTON PATH: using {best.get('name')!r} pid={best.get('pid')}")
                if editor.is_word(best):
                    mode = "word"
                else:
                    mode = "generic"
                    generic_target = best
                    try:
                        editor.activate(best)
                        time.sleep(0.5)
                        front = editor.frontmost_app()
                        if not front or front.get("pid") != best.get("pid"):
                            # Office apps can be slow to become key; give them
                            # a second chance before falling back.
                            time.sleep(0.5)
                            front = editor.frontmost_app()
                        activate_target = not (front and front.get("pid") == best.get("pid"))
                    except Exception:
                        activate_target = True
                    # Fail fast with a clear message if the chosen app has no
                    # selection, instead of starting a pointless AI task.
                    preview, read_refused = self._read_button_target_selection(
                        editor, best
                    )
                    if not preview or not preview.strip():
                        _debug_log(
                            f"BUTTON PATH: no selection in {best.get('name')!r} "
                            f"refused={read_refused}"
                        )
                        if read_refused:
                            self._cancel_proofread_start(
                                "Could not read the selection in "
                                f"{best.get('name') or 'that app'} — please try "
                                "again."
                            )
                        else:
                            self._cancel_proofread_start(
                                f"No text selected in "
                                f"{best.get('name') or 'that app'}. "
                                "Select the text you want proofread, then try "
                                "again."
                            )
                        return
        except Exception as e:
            print(f"Target detection failed: {e}")
            self._cancel_proofread_start(
                "Could not detect the active app. Switch to the app with "
                "your selected text and use the hotkey."
            )
            return

        self.worker = SingleProofreadWorker(
            self.max_tokens,
            current_settings,
            mode=mode,
            generic_target=generic_target,
            activate_target=activate_target,
            cancel_event=self._task_cancel_event,
        )
        self.worker.signals.result.connect(self.handle_result)
        self.worker.signals.error.connect(self.handle_error)
        self.worker.signals.status.connect(self._on_worker_status)
        self.worker.signals.cancelled.connect(self._on_task_cancelled)
        self.worker.signals.finished.connect(self.task_finished)
        self.worker.start()
        try:
            self._start_escape_monitor()
            if self.settings.get("general", {}).get("play_sound_on_proofread", True):
                play_start_sound()
        except Exception as e:
            print(f"Error starting proofread UI: {e}")
            self._task_cancel_event.set()
            self._stop_escape_monitor()
            self._cancel_proofread_start(
                "Could not start proofreading. Please try again."
            )
            return

    def _check_for_app_updates(
        self,
        force: bool = False,
        done_callback: Any = None,
        parent_widget: QWidget | None = None,
    ) -> None:
        # A check runs in a worker; starting another while one is in flight (or
        # while the update dialog is open) replaced the worker and re-entered
        # the dialog from its nested event loop.
        if getattr(self, "_update_dialog_open", False):
            if done_callback is not None:
                done_callback("An update window is already open.")
            return
        worker = getattr(self, "update_check_worker", None)
        if worker is not None and worker.isRunning():
            if done_callback is not None:
                done_callback("Already checking for updates…")
            return
        self._update_check_force = force
        self._update_check_done_callback = done_callback
        self._update_check_parent = parent_widget
        self.update_check_worker = UpdateCheckWorker(APP_VERSION)
        self.update_check_worker.found.connect(self._handle_update_check_result)
        self.update_check_worker.start()

    def _show_update_available_hint(self, remote_version: str) -> None:
        """Non-blocking 'update available' notification."""
        self._show_toast(
            f"{APP_NAME} {remote_version} is available — "
            "Settings → Updates to install.",
            kind="success",
        )

    def _set_corrected_for_copy(self, text: str) -> None:
        self.last_corrected = text or ""
        self.copy_btn.setEnabled(bool(self.last_corrected))

    def _handle_update_check_result(
        self, update_available: bool, version_info: dict[str, Any] | None
    ) -> None:
        if getattr(self, "_update_dialog_open", False):
            # A modal dialog is already up; its nested event loop must not
            # open a second one.
            return
        done_callback = getattr(self, "_update_check_done_callback", None)
        self._update_check_done_callback = None
        parent = getattr(self, "_update_check_parent", None) or self
        self._update_check_parent = None
        result_message = ""
        try:
            force = getattr(self, "_update_check_force", False)
            if not update_available or version_info is None:
                result_message = f"You're up to date (v{APP_VERSION})."
                if force:
                    self._show_toast(result_message, kind="success")
                return

            remote_version = version_info.get("version", "")
            release_date = version_info.get("release_date", "")
            release_notes = version_info.get("release_notes", "")
            if not force and is_update_dismissed(remote_version, self.settings):
                return
            self.pending_update_version = remote_version

            if not force:
                # The automatic startup check must never interrupt the user
                # with a modal dialog (it used to appear seconds after launch
                # and stack on top of onboarding). Point at the Updates page
                # instead; opening it there shows the full dialog.
                result_message = (
                    f"{APP_NAME} {remote_version} is available — "
                    "open Settings → Updates to install it."
                )
                dialog_open = getattr(self, "_active_settings_dialog", None)
                note = getattr(dialog_open, "note_update_available", None)
                if callable(note):
                    note(str(remote_version))
                try:
                    from .generic_editing import _debug_log as _update_log

                    _update_log(f"UPDATE: {remote_version} available (notified)")
                except Exception:
                    pass
                self._show_update_available_hint(remote_version)
                return

            dialog = UpdateDialog(
                APP_VERSION,
                remote_version,
                release_date,
                release_notes,
                parent=parent,
            )
            self._update_dialog_open = True
            try:
                dialog.exec()
            finally:
                self._update_dialog_open = False

            if dialog.result_action != "download":
                if remote_version:
                    self.settings.setdefault("general", {})[
                        "skipped_update_version"
                    ] = remote_version
                    save_runtime_settings(self.settings)
                result_message = (
                    f"Update available: {APP_NAME} {remote_version}."
                )
                return

            result_message = f"Downloading {APP_NAME} {remote_version}…"
            self._download_update(version_info)
        finally:
            if done_callback is not None:
                done_callback(result_message)

    def _download_update(self, version_info: dict[str, Any]) -> None:
        self.status_label.setText("Downloading update...")

        if platform.system() == "Windows":
            downloads_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        else:
            downloads_dir = os.path.expanduser("~/Downloads")

        self.update_download_worker = UpdateDownloadWorker(version_info, downloads_dir)
        self.update_download_worker.finished_download.connect(self._handle_download_finished)
        self.update_download_worker.progress.connect(self._on_update_progress)
        self.update_download_worker.start()

    def _on_update_progress(self, downloaded: int, total: int) -> None:
        if total > 0:
            percent = min(100, int(downloaded * 100 / total))
            self.status_label.setText(f"Downloading update… {percent}%")
        else:
            self.status_label.setText("Downloading update…")

    def _stage_macos_update(self, dmg_path: str) -> bool:
        """Hand the downloaded DMG to a detached updater and quit into it.

        The swap has to happen while ByteProof is not running, so the helper
        waits for this process to exit, replaces the bundle, and reopens the
        new build. Nothing here touches the running bundle, which is why the
        user never sees macOS' "'ByteProof' is open" warning.

        The new bundle is copied next to the installed one before quitting, so
        the headless step is only two renames and a refusal cannot leave the
        machine without a working app.
        """
        from .app_version import (
            pending_update_install,
            stage_macos_payload,
            stage_macos_update,
        )

        try:
            dest_path = installed_app_bundle_path()
            # A helper from an earlier click may already be waiting for this
            # process to exit. Quitting into it is the whole point of the
            # click - staging a rival is what made two helpers race over one
            # payload and show "could not install the update" *after* a
            # successful install (owner report, 2026-10-07).
            support_dir = get_app_support_dir()
            if pending_update_install(support_dir) is not None:
                from .generic_editing import _debug_log

                _debug_log(
                    "UPDATE: an installer is already waiting; quitting into it"
                )
                self._show_toast(
                    "Installing the update — ByteProof will reopen "
                    "automatically.",
                    kind="success",
                )
                return True
            # Copy the new bundle next to the old one while the app is still
            # running: if macOS refuses the copy (App Management permission,
            # a read-only location), the fallback dialog appears with the app
            # still up instead of a failed install after it has quit.
            staging_path = stage_macos_payload(dmg_path, dest_path)
            if not staging_path:
                from .generic_editing import _debug_log

                _debug_log(
                    "UPDATE: could not copy the new bundle next to "
                    f"{dest_path}; offering the manual install"
                )
                return False
            script_path = stage_macos_update(
                dmg_path=dmg_path,
                staging_path=staging_path,
                dest_path=dest_path,
                pid=os.getpid(),
                version=str(self.pending_update_version or ""),
                support_dir=support_dir,
            )
            subprocess.Popen(
                ["/bin/bash", script_path],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            from .generic_editing import _debug_log

            _debug_log(
                f"UPDATE: unattended installer staged for {dest_path}"
            )
            return True
        except Exception as exc:
            from .generic_editing import _debug_log

            _debug_log(f"UPDATE: could not stage the unattended installer: {exc}")
            return False

    def _quit_for_update(self) -> None:
        """Leave the stage to the detached installer and exit."""
        try:
            self._save_window_geometry()
        except Exception:
            pass
        QApplication.quit()

    def _handle_download_finished(self, download_path: str) -> None:
        if download_path and os.path.exists(download_path):
            if platform.system() == "Darwin" and download_path.lower().endswith(
                ".dmg"
            ):
                self.status_label.setText("Installing update…")
                if self._stage_macos_update(download_path):
                    self.status_label.setText(
                        "Updating — ByteProof will reopen automatically…"
                    )
                    self._show_toast(
                        "Installing the update — ByteProof will reopen "
                        "automatically.",
                        kind="success",
                    )
                    QTimer.singleShot(900, self._quit_for_update)
                    return

            # A bare "file://" + path is not a valid URI on Windows
            # ("file://C:\Users\..."); Path.as_uri() spells both platforms
            # correctly, spaces and all.
            from pathlib import Path

            webbrowser.open(Path(download_path).resolve().as_uri())
            self.status_label.setText("Update downloaded. Opening installer...")
            done_msg = QMessageBox(self)
            done_msg.setWindowTitle("Download Complete")
            done_msg.setIcon(QMessageBox.Icon.Information)
            done_msg.setText(f"{APP_NAME} {self.pending_update_version} has been downloaded.")
            if platform.system() == "Windows":
                done_informative = (
                    "The installer has been opened.\n\n"
                    "If it did not start automatically, open the downloaded file in your Downloads folder.\n"
                    "Replace the existing ByteProof folder when asked to complete the update.\n\n"
                    "Your settings, license, and hotkeys are stored separately and will be kept."
                )
            else:
                done_informative = (
                    "macOS did not let ByteProof replace itself automatically, "
                    "so the installer has been opened instead.\n\n"
                    "Double-click the DMG file in your Downloads folder if it "
                    "did not open automatically, then drag ByteProof to "
                    "Applications to complete the update.\n\n"
                    "Your settings, license, and hotkeys are stored separately and will be kept."
                )
            done_msg.setInformativeText(
                done_informative
            )
            done_msg.exec()
        else:
            self.status_label.setText("Ready")
            err_msg = QMessageBox(self)
            err_msg.setWindowTitle("Download Failed")
            err_msg.setIcon(QMessageBox.Icon.Warning)
            err_msg.setText("Could not download the update.")
            err_msg.setInformativeText(
                f"You can download it manually from the {APP_NAME} website.\n\n"
                f"{PRODUCT_URL}"
            )
            open_btn = err_msg.addButton("Open Website", QMessageBox.ButtonRole.AcceptRole)
            err_msg.addButton(QMessageBox.StandardButton.Ok)
            err_msg.exec()
            if err_msg.clickedButton() == open_btn:
                webbrowser.open(PRODUCT_URL)
        self.status_label.setText("Ready")

    def _geometry_file(self) -> str:
        return os.path.join(get_app_support_dir(), "window-geometry.bin")

    def _restore_window_geometry(self) -> None:
        """Restore the last window size and position, off-screen safe."""
        try:
            from PyQt6.QtCore import QByteArray

            path = self._geometry_file()
            if not os.path.exists(path):
                return
            with open(path, "rb") as handle:
                data = handle.read()
            if data:
                self.restoreGeometry(QByteArray(data))
        except Exception as e:
            print(f"Could not restore window geometry: {e}")

    def _save_window_geometry(self) -> None:
        try:
            path = self._geometry_file()
            with open(path, "wb") as handle:
                handle.write(bytes(self.saveGeometry()))
        except Exception as e:
            print(f"Could not save window geometry: {e}")

    def _stays_in_menu_bar(self) -> bool:
        """Whether closing the window should leave ByteProof running.

        True by default, and only when there is a menu bar icon to reopen it
        from: an app the user cannot get back to would be worse than one that
        quits.
        """
        if self._quitting:
            return False
        if not self.settings.get("general", {}).get(
            "keep_running_in_menu_bar", True
        ):
            return False
        try:
            return bool(QSystemTrayIcon.isSystemTrayAvailable())
        except Exception:
            return False

    def request_quit(self) -> None:
        """Quit for real, from any entry point.

        Closing the window deliberately keeps ByteProof in the menu bar, so a
        quit has to be marked as such: the close handler used to hide the
        window and veto the close, which cancelled the quit and left the app
        running until the user asked a second time. Every quit path goes
        through here instead, so a quit is always a quit.
        """
        self._quitting = True
        try:
            from .generic_editing import _debug_log

            _debug_log("APP: quit requested")
        except Exception:
            pass
        try:
            self._save_window_geometry()
        except Exception:
            pass
        QApplication.quit()

    def closeEvent(self, a0: Any) -> None:
        try:
            self._save_window_geometry()
            if not self._stays_in_menu_bar():
                # Either the user turned the menu-bar behaviour off, there is
                # no menu bar icon, or this close is part of a quit: let it
                # through instead of hiding and cancelling it.
                self._on_about_to_quit()
                if a0 is not None:
                    a0.accept()
                return
            self.hide()
            # First close per session: tell the user where the app went.
            if not self._close_hint_shown:
                self._close_hint_shown = True
                self._show_toast(
                    "ByteProof keeps running in the menu bar — quit from the "
                    "menu bar icon or with Cmd+Q.",
                )
            if a0 is not None:
                a0.ignore()
        except Exception as e:
            print(f"Error in closeEvent: {e}")
            if a0 is not None:
                a0.accept()

    def handle_result(self, status_text: str, original: str, corrected: str, comment: str = "", review_start: int = 0) -> None:
        self._record_usage_if_completed(status_text)
        self._set_corrected_for_copy(corrected)
        if getattr(self.worker, "mode", "word") == "generic":
            self._handle_generic_result(status_text, original, corrected, comment)
            return
        if status_text == TABLE_SKIPPED_STATUS:
            if self.isVisible():
                QMessageBox.warning(
                    self,
                    "Whole table selected",
                    "A whole table is selected.\n\nSelect the text inside the "
                    "cells you want proofread — table text is proofread like "
                    "any other text.",
                    QMessageBox.StandardButton.Ok
                )
            else:
                self._show_toast(
                    "Proofreading skipped — a whole table is selected.",
                    kind="warning",
                )
            self.status_label.setText(
                "Proofreading skipped (whole table selected)."
            )
            self.diff_text.clear()
            self.diff_word_count.setText("")
            return

        if status_text in (COMMENT_SKIPPED_STATUS, STORY_SKIPPED_STATUS):
            # Neither of these can be written through document ranges without
            # touching the manuscript, so the flow stops here with an
            # explanation instead of risking the document.
            if self.isVisible():
                QMessageBox.information(
                    self,
                    "Select text in the document body",
                    status_text,
                    QMessageBox.StandardButton.Ok
                )
            else:
                self._show_toast(status_text, kind="warning")
            self.status_label.setText(status_text)
            self.diff_text.clear()
            self.diff_word_count.setText("")
            return

        if status_text == COMMENT_BOX_SKIPPED_STATUS:
            # A draft comment is not in the document yet. The read this flow
            # starts with would close the open box and swallow the keystroke
            # being typed, so the draft is left to Live Check instead.
            if self.isVisible():
                QMessageBox.information(
                    self,
                    "Word's comment box is open",
                    status_text,
                    QMessageBox.StandardButton.Ok
                )
            else:
                self._show_toast(status_text, kind="warning")
            self.status_label.setText(status_text)
            self.diff_text.clear()
            self.diff_word_count.setText("")
            return

        if status_text.startswith("Error: Microsoft Word is not running"):
            if self.isVisible():
                self._show_word_unavailable(status_text, word_running=False)
            else:
                self._show_toast(status_text, kind="error")
                self.status_label.setText(status_text)
            return
        if status_text.startswith("Error: No active Word document"):
            if self.isVisible():
                self._show_word_unavailable(status_text, word_running=True)
            else:
                self._show_toast(status_text, kind="error")
                self.status_label.setText(status_text)
            return

        if status_text.startswith("APPLY_REVIEW:"):
            if self.isVisible():
                self.status_label.setText(
                    "Review the changes, then click Apply."
                )
            else:
                self.status_label.setText(
                    "Changes ready — review and apply in ByteProof."
                )
                self._show_toast(
                    "Couldn't apply automatically. Review and apply.",
                    kind="warning",
                )
            if original and corrected:
                self.display_diff(original, corrected)
                self.diff_word_count.setText(
                    f"{len(corrected.split())} words"
                )
                self.pending_generic_apply = {
                    "mode": "word",
                    "original": original,
                    "corrected": corrected,
                    "comment": comment,
                    "review_start": review_start,
                }
                self.apply_btn.setText("Apply Changes")
                self.apply_btn.setVisible(True)
                self.apply_btn.setEnabled(True)
                if self.apply_menu_action is not None:
                    self.apply_menu_action.setEnabled(True)
            return

        if status_text.startswith("REVIEW_NEEDED:"):
            sim_pct = status_text.split(":", 1)[1]
            try:
                sim_float = float(sim_pct)
            except ValueError:
                sim_float = 0.0

            if not self.isVisible():
                self.status_label.setText(
                    f"Low similarity ({sim_pct}) — review before applying."
                )
                self._show_toast(
                    "Review changes — open ByteProof to review.",
                    kind="warning",
                )
                if original and corrected:
                    self.display_diff(original, corrected)
                    self.diff_word_count.setText(f"{len(corrected.split())} words")
                    # Restore the panel Apply button for Word results that
                    # arrived while the window was hidden.
                    self.pending_generic_apply = {
                        "mode": "word",
                        "original": original,
                        "corrected": corrected,
                        "comment": comment,
                        "review_start": review_start,
                    }
                    self.apply_btn.setText("Apply Changes")
                    self.apply_btn.setVisible(True)
                    self.apply_btn.setEnabled(True)
                    if self.apply_menu_action is not None:
                        self.apply_menu_action.setEnabled(True)
                return

            dlg = QDialog(self)
            dlg.setWindowTitle("Unusual Result — Review Needed")
            dlg.setModal(True)
            dlg.setFixedSize(480, 280)

            dlg_layout = QVBoxLayout(dlg)
            dlg_layout.setSpacing(12)
            dlg_layout.setContentsMargins(24, 20, 24, 20)

            title = QLabel("Low-Similarity Correction Detected")
            title.setObjectName("ReviewTitle")
            dlg_layout.addWidget(title)

            desc = QLabel(
                "The AI-generated correction is very different from your original text "
                f"({sim_float:.0%} similarity). This may indicate a hallucinated or unreliable "
                "result."
            )
            desc.setObjectName("ReviewDesc")
            desc.setWordWrap(True)
            dlg_layout.addWidget(desc)

            hint = QLabel("You can review the changes in the diff panel below before deciding.")
            hint.setObjectName("ReviewHint")
            hint.setWordWrap(True)
            dlg_layout.addWidget(hint)

            dlg_layout.addStretch()

            btn_layout = QHBoxLayout()
            btn_layout.setSpacing(12)

            reject_btn = QPushButton("Reject")
            reject_btn.setObjectName("RejectBtn")
            reject_btn.setCursor(Qt.CursorShape.PointingHandCursor)

            review_btn = QPushButton("Review Diff")
            review_btn.setObjectName("ReviewBtn")
            review_btn.setCursor(Qt.CursorShape.PointingHandCursor)

            accept_btn = QPushButton("Accept Changes")
            accept_btn.setObjectName("AcceptBtn")
            accept_btn.setCursor(Qt.CursorShape.PointingHandCursor)

            btn_layout.addWidget(reject_btn)
            btn_layout.addStretch()
            btn_layout.addWidget(review_btn)
            btn_layout.addWidget(accept_btn)
            dlg_layout.addLayout(btn_layout)

            accept_btn.clicked.connect(lambda: dlg.done(2))
            review_btn.clicked.connect(lambda: dlg.done(1))
            reject_btn.clicked.connect(lambda: dlg.done(0))
            accept_btn.setDefault(False)
            review_btn.setFocus()

            result = dlg.exec()

            if result == 2:
                spans = _find_protected_spans(original)
                applied = apply_corrections_with_diff(
                    original, corrected,
                    start_offset=review_start,
                    protected_spans=spans,
                )
                if applied:
                    if comment and comment.strip():
                        try:
                            word_app = get_word_integration()
                            word_app.add_comment(comment.strip())
                        except Exception as e:
                            self._report_comment_failure(e)
                    self.status_label.setText(f"Low-similarity correction applied (user approved, {sim_float:.0%}).")
                    self._set_corrected_for_copy("")
                else:
                    self.status_label.setText(
                        "Could not apply — selection moved in Word."
                    )
                    self._show_toast(
                        "Could not apply — selection moved in Word.",
                        kind="error",
                    )
            elif result == 1:
                # Review in the panel instead of a blocking follow-up dialog,
                # so the user can scroll the full diff before deciding.
                if comment and comment.strip():
                    cursor = self.diff_text.textCursor()
                    heading_fmt = QTextCharFormat()
                    heading_fmt.setFontWeight(700)
                    heading_fmt.setForeground(QColor("#1A3A2A"))
                    heading_fmt.setFontPointSize(13)
                    cursor.insertText("Reviewer Comment\n", heading_fmt)
                    sep_fmt = QTextCharFormat()
                    sep_fmt.setForeground(QColor("#D6D0CA"))
                    cursor.insertText("─" * 40 + "\n", sep_fmt)
                    comment_fmt = QTextCharFormat()
                    comment_fmt.setForeground(QColor("#57534E"))
                    cursor.insertText(comment.strip() + "\n\n", comment_fmt)
                    sep2_fmt = QTextCharFormat()
                    sep2_fmt.setForeground(QColor("#D6D0CA"))
                    cursor.insertText("─" * 40 + "\n\n", sep2_fmt)
                self.display_diff(original, corrected)
                self.diff_word_count.setText(f"{len(corrected.split())} words")
                self.pending_generic_apply = {
                    "mode": "word",
                    "original": original,
                    "corrected": corrected,
                    "comment": comment,
                    "review_start": review_start,
                }
                self.apply_btn.setText("Apply Changes")
                self.apply_btn.setVisible(True)
                self.apply_btn.setEnabled(True)
                if self.apply_menu_action is not None:
                    self.apply_menu_action.setEnabled(True)
                self.status_label.setText(
                    f"Low similarity ({sim_pct}) — review, then click Apply."
                )
                self._show_toast(
                    "Review the changes in the panel, then click Apply.",
                    kind="warning",
                )
                return
            else:
                self.status_label.setText(
                    f"Correction rejected (low similarity {sim_float:.0%})."
                )
                self._set_corrected_for_copy("")
                corrected = ""

            self.diff_text.clear()
            if result != 2 and corrected:
                self.display_diff(original, corrected)
                self.diff_word_count.setText(f"{len(corrected.split())} words")
            return

        self.status_label.setText(status_text)
        
        self.diff_text.clear()
        if comment and comment.strip():
            cursor = self.diff_text.textCursor()
            heading_fmt = QTextCharFormat()
            heading_fmt.setFontWeight(700)
            heading_fmt.setForeground(QColor("#1A3A2A"))
            heading_fmt.setFontPointSize(13)
            cursor.insertText("Reviewer Comment\n", heading_fmt)
            
            sep_fmt = QTextCharFormat()
            sep_fmt.setForeground(QColor("#D6D0CA"))
            cursor.insertText("─" * 40 + "\n", sep_fmt)
            
            comment_fmt = QTextCharFormat()
            comment_fmt.setForeground(QColor("#57534E"))
            cursor.insertText(comment.strip() + "\n\n", comment_fmt)
            
            sep2_fmt = QTextCharFormat()
            sep2_fmt.setForeground(QColor("#D6D0CA"))
            cursor.insertText("─" * 40 + "\n\n", sep2_fmt)

        if original and corrected:
            self.display_diff(original, corrected)
            word_count = len(corrected.split())
            self.diff_word_count.setText(f"{word_count} words")
        elif "error" in status_text.lower() and not comment:
            self.diff_text.setPlainText(f"Failed: {status_text}")
            self.diff_word_count.setText("")
            self._set_corrected_for_copy("")
        elif not original:
            self.diff_text.setPlainText(status_text)
            self.diff_word_count.setText("")
            self._set_corrected_for_copy("")

    def _show_word_unavailable(self, status_text: str, word_running: bool) -> None:
        msg = QMessageBox(self)
        msg.setWindowTitle("Microsoft Word Not Running" if not word_running else "No Word Document Open")
        msg.setIcon(QMessageBox.Icon.Warning)
        if not word_running:
            msg.setText("Microsoft Word is not running.")
            if platform.system() == "Windows":
                msg.setInformativeText("Start Microsoft Word, open your document, then try proofreading again.")
            else:
                msg.setInformativeText("Open Microsoft Word from Applications, open your document, then try proofreading again.")
        else:
            msg.setText("No Word document is open.")
            msg.setInformativeText("Open a document in Microsoft Word, then try proofreading again.")
        open_word_btn = msg.addButton("Open Word", QMessageBox.ButtonRole.ActionRole)
        msg.addButton(QMessageBox.StandardButton.Ok)
        msg.exec()
        if msg.clickedButton() == open_word_btn:
            self._launch_word()
        self.status_label.setText(status_text)
        self.diff_text.clear()
        self.diff_word_count.setText("")
        self._set_corrected_for_copy("")

    @staticmethod
    def _launch_word() -> None:
        try:
            if platform.system() == "Darwin":
                subprocess.Popen(["open", "-a", "Microsoft Word"])
            elif platform.system() == "Windows":
                subprocess.Popen(["start", "winword"], shell=True)
        except Exception as e:
            print(f"Could not launch Word: {e}")

    def _handle_generic_result(
        self,
        status_text: str,
        original: str,
        corrected: str,
        comment: str,
    ) -> None:
        target = getattr(self.worker, "generic_target", None) or {}
        app_name = target.get("name") or "the active app"
        if original:
            self.last_generic_target = target

        if status_text.startswith("REVIEW_NEEDED:"):
            sim = status_text.split(":", 1)[1] if ":" in status_text else "0"
            self.status_label.setText(f"Low similarity ({sim}) — review before applying.")
            self._show_toast("Review changes — open ByteProof to review.", kind="warning")
            self._show_generic_diff(original, corrected, comment, app_name)
            return

        lowered = status_text.lower()
        if status_text.startswith("Error") or "no text" in lowered or "too short" in lowered:
            self.status_label.setText(
                status_text + " — Tray menu → Copy Capture Diagnostics"
            )
            self.diff_text.setPlainText(status_text)
            self.diff_word_count.setText("")
            self._set_corrected_for_copy("")
            self._show_toast(status_text, kind="error")
            return

        if status_text == "No changes suggested.":
            self.status_label.setText(f"No changes needed in {app_name}.")
            self._show_toast(f"No changes needed in {app_name}.", kind="success")
            return

        if status_text != "Polished.":
            self.status_label.setText(status_text)
            self.diff_text.setPlainText(status_text)
            self.diff_word_count.setText("")
            self._show_toast(status_text, kind="error")
            return

        auto_apply = self.settings.get("general", {}).get("auto_apply", True)
        if auto_apply:
            self.pending_generic_preview = {
                "original": original,
                "corrected": corrected,
                "comment": comment,
                "app_name": app_name,
            }
            self._apply_generic_text(original, corrected, target)
        else:
            self._show_toast("Ready for review — open ByteProof to apply.", kind="success")
            self._show_generic_diff(
                original,
                corrected,
                comment,
                app_name,
                show_apply_button=True,
            )

    def _report_comment_failure(self, error: BaseException) -> None:
        """Say so when Word would not take the reviewer comment.

        The apply itself worked, so this is a warning rather than a failed
        proofread: the manuscript is edited and only the note is missing. The
        note stays on the clipboard, which the message tells the user, so a
        suggestion Word refused to place is never lost.
        """
        try:
            from .word_integration import _log_word

            _log_word(f"Comment insertion failed: {error}")
        except Exception:
            pass
        message = (
            "Changes applied. Word would not open a comment box, so the "
            "reviewer note is on your clipboard instead."
        )
        self.status_label.setText(message)
        self._show_toast(message, kind="warning")

    def _show_generic_diff(
        self,
        original: str,
        corrected: str,
        comment: str,
        app_name: str,
        show_apply_button: bool = True,
    ) -> None:
        self.diff_text.clear()
        if comment and comment.strip():
            cursor = self.diff_text.textCursor()
            heading_fmt = QTextCharFormat()
            heading_fmt.setFontWeight(700)
            heading_fmt.setForeground(QColor("#1A3A2A"))
            heading_fmt.setFontPointSize(13)
            cursor.insertText("Reviewer Comment\n", heading_fmt)
            sep_fmt = QTextCharFormat()
            sep_fmt.setForeground(QColor("#D6D0CA"))
            cursor.insertText("─" * 40 + "\n", sep_fmt)
            comment_fmt = QTextCharFormat()
            comment_fmt.setForeground(QColor("#57534E"))
            cursor.insertText(comment.strip() + "\n\n", comment_fmt)
            sep2_fmt = QTextCharFormat()
            sep2_fmt.setForeground(QColor("#D6D0CA"))
            cursor.insertText("─" * 40 + "\n\n", sep2_fmt)
        self.display_diff(original, corrected)
        self.diff_word_count.setText(f"{len(corrected.split())} words")
        if show_apply_button:
            target = getattr(self.worker, "generic_target", None) or {}
            self.pending_generic_apply = {
                "original": original,
                "corrected": corrected,
                "target": target,
            }
            self.apply_btn.setText(f"Apply to {app_name}")
            self.apply_btn.setVisible(True)
            self.apply_btn.setEnabled(True)
            if self.apply_menu_action is not None:
                self.apply_menu_action.setEnabled(True)
        else:
            self.pending_generic_apply = None
            self.apply_btn.setVisible(False)
            if self.apply_menu_action is not None:
                self.apply_menu_action.setEnabled(False)

    def _apply_pending_generic(self) -> None:
        pending = self.pending_generic_apply
        if not pending:
            return
        if pending.get("mode") == "word":
            self._apply_pending_word(pending)
            return
        self._apply_generic_text(
            pending["original"],
            pending["corrected"],
            pending["target"],
        )

    def _apply_pending_word(self, pending: dict[str, Any]) -> None:
        """Apply a low-similarity Word correction from the panel."""
        self._task_cancel_event.clear()
        self.apply_btn.setEnabled(False)
        if self.apply_menu_action is not None:
            self.apply_menu_action.setEnabled(False)
        self.status_label.setText("Applying changes to Word…")
        self._show_toast("Applying changes to Word…", kind="processing")
        applied = False
        try:
            spans = _find_protected_spans(pending["original"])
            applied = apply_corrections_with_diff(
                pending["original"],
                pending["corrected"],
                start_offset=pending.get("review_start", 0),
                protected_spans=spans,
            )
            if applied:
                comment_text = pending.get("comment") or ""
                if comment_text.strip():
                    try:
                        word_app = get_word_integration()
                        word_app.add_comment(comment_text.strip())
                    except Exception as e:
                        self._report_comment_failure(e)
                self.status_label.setText("Low-similarity correction applied.")
                self._show_toast("Changes applied to Word.", kind="success")
                self._set_corrected_for_copy("")
            else:
                self.status_label.setText(
                    "Could not apply — the selection in Word moved. "
                    "Reselect the text and try again."
                )
                self._show_toast(
                    "Could not apply — selection moved in Word.",
                    kind="error",
                )
        except Exception as e:
            print(f"Error applying Word correction: {e}")
            self.status_label.setText(f"Could not apply: {e}")
            self._show_toast(f"Could not apply: {e}", kind="error")
        finally:
            self.apply_btn.setEnabled(True)
            if applied:
                self.apply_btn.setVisible(False)
                self.pending_generic_apply = None
                if self.apply_menu_action is not None:
                    self.apply_menu_action.setEnabled(False)
            else:
                # Keep the button available so the user can retry after
                # reselecting the text in Word.
                if self.apply_menu_action is not None:
                    self.apply_menu_action.setEnabled(True)

    def _apply_generic_text(
        self,
        original: str,
        corrected: str,
        target: dict[str, Any],
    ) -> None:
        self._task_cancel_event.clear()
        # The apply pastes through the clipboard, and the live preview reads
        # the selection by emptying the pasteboard and pressing Command-C. A
        # read landing between the paste and its confirmation made the user's
        # document look unchanged (Outlook, 2026-09-25), so the live preview
        # stands down for the whole write, not just until the diff is ready.
        self._hold_live_for_manual_task()
        app_name = target.get("name") or "the app"
        self.status_label.setText(f"Applying to {app_name}…")
        self._generic_apply_pending = True
        self._show_toast(f"Applying to {app_name}…", kind="processing")
        self.apply_btn.setEnabled(False)
        if self.apply_menu_action is not None:
            self.apply_menu_action.setEnabled(False)
        worker = GenericApplyWorker(
            original,
            corrected,
            target,
            cancel_event=self._task_cancel_event,
        )
        self.generic_apply_worker = worker
        worker.done.connect(self._on_generic_apply_done)
        try:
            worker.start()
            self._start_escape_monitor()
        except Exception as e:
            print(f"Error starting apply worker: {e}")
            self._generic_apply_pending = False
            self._release_live_hold()
            self.apply_btn.setEnabled(True)
            self._stop_escape_monitor()
            self._show_toast("Could not start applying the changes.", kind="error")
            return

    def _on_generic_apply_done(self, ok: bool, message: str) -> None:
        self._release_live_hold()
        self._stop_escape_monitor()
        self._generic_apply_pending = False
        self.apply_btn.setVisible(False)
        self.apply_btn.setEnabled(True)
        if self.apply_menu_action is not None:
            self.apply_menu_action.setEnabled(False)
        self.pending_generic_apply = None
        preview = getattr(self, "pending_generic_preview", None)
        self.pending_generic_preview = None
        self.status_label.setText(message)
        if not ok:
            if message == "Task cancelled.":
                self.status_dot.setStyleSheet(
                    "background-color: #D97706; border-radius: 4px;"
                )
                self._show_toast(message, kind="warning")
                return
            if preview:
                self._show_generic_diff(
                    preview["original"],
                    preview["corrected"],
                    preview["comment"],
                    preview["app_name"],
                    show_apply_button=True,
                )
            self._show_toast(message, kind="error")
        elif preview:
            # Keep the tracked-changes-style diff ready in the Proposed Changes
            # panel without interrupting the user's flow in the other app.
            self._show_generic_diff(
                preview["original"],
                preview["corrected"],
                preview["comment"],
                preview["app_name"],
                show_apply_button=False,
            )
            self._show_toast(message, kind="success")
        else:
            self._show_toast(message, kind="success")

    def _copy_capture_diagnostics(self) -> None:
        import json

        from .generic_editing import capture_diagnostics

        try:
            data = capture_diagnostics()
        except Exception as e:
            data = {"error": str(e)}
        text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self._show_toast("Capture diagnostics copied to clipboard.", kind="success")

    def _open_support_folder(self) -> None:
        from .settings import get_app_support_dir

        try:
            folder = get_app_support_dir()
            os.makedirs(folder, exist_ok=True)
            if platform.system() == "Windows":
                os.startfile(folder)  # type: ignore[attr-defined]
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as e:
            print(f"Could not open support folder: {e}")

    def handle_error(self, error_msg: str) -> None:
        self.status_dot.setStyleSheet("background-color: #B91C1C; border-radius: 4px;")
        self.status_label.setText(f"Error: {error_msg}")
        self._set_corrected_for_copy("")
        self._show_toast(f"Error: {error_msg}", kind="error")

    def _on_task_cancelled(self, message: str) -> None:
        """User pressed double-Esc while a proofread was running."""
        self._stop_escape_monitor()
        self._last_task_cancelled = True
        self.run_btn.setEnabled(True)
        self.status_dot.setStyleSheet("background-color: #D97706; border-radius: 4px;")
        self.status_label.setText(message)
        self._show_toast(message, kind="warning")
        self._set_corrected_for_copy("")
        self.apply_btn.setVisible(False)
        self.apply_btn.setEnabled(True)
        self.pending_generic_apply = None
        self.pending_generic_preview = None
        self._generic_apply_pending = False
        if self.apply_menu_action is not None:
            self.apply_menu_action.setEnabled(False)
        if hasattr(self, 'tray_icon') and hasattr(self, 'normal_icon') and not self.normal_icon.isNull():
            self.tray_icon.setIcon(self.normal_icon)

    def task_finished(self) -> None:
        apply_worker = getattr(self, "generic_apply_worker", None)
        apply_running = (
            self._generic_apply_pending
            or (apply_worker is not None and apply_worker.isRunning())
        )
        if not apply_running:
            # Auto-apply starts the write from the result handler, which runs
            # just before this one: letting the hold go here would put the live
            # preview back on the clipboard while the paste is in flight and
            # the apply's own end is what releases it.
            self._release_live_hold()
            self._stop_escape_monitor()
        self.run_btn.setEnabled(True)
        if self._last_task_cancelled:
            self._last_task_cancelled = False
            self.status_dot.setStyleSheet(
                "background-color: #D97706; border-radius: 4px;"
            )
        else:
            self.status_dot.setStyleSheet(
                "background-color: #059669; border-radius: 4px;"
            )
        if hasattr(self, 'tray_icon') and hasattr(self, 'normal_icon') and not self.normal_icon.isNull():
            self.tray_icon.setIcon(self.normal_icon)
        if self.toast.is_processing() and not self._generic_apply_pending:
            status_text = self.status_label.text()
            message = status_text if len(status_text) <= 72 else status_text[:69] + "…"
            kind = "error" if status_text.startswith("Error") else "success"
            self._show_toast(message, kind=kind)

    def open_settings(self):
        try:
            previous_launch_at_login = self.settings.get(
                "general", {}
            ).get("launch_at_login", False)
            dialog = SettingsDialog(self.current_settings(), self)
            self._active_settings_dialog = dialog
            dialog.finished.connect(
                lambda _result: setattr(self, "_active_settings_dialog", None)
            )
            
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            
            updated = dialog.get_settings()

            self.settings = updated
            
            keep_on_top = updated.get("general", {}).get("keep_on_top", True)
            current_flags = self.windowFlags()
            has_on_top = bool(current_flags & Qt.WindowType.WindowStaysOnTopHint)
            
            if keep_on_top != has_on_top:
                was_visible = self.isVisible()
                if was_visible:
                    self.hide()
                    
                if keep_on_top:
                    self.setWindowFlags(current_flags | Qt.WindowType.WindowStaysOnTopHint)
                else:
                    self.setWindowFlags(current_flags & ~Qt.WindowType.WindowStaysOnTopHint)
                    
                if was_visible:
                    self.show()
                    self.raise_()
                    self.activateWindow()
            
            save_runtime_settings(updated)
            self._apply_activation_policy()
            self._refresh_live_service()
            if self.keep_top_action is not None:
                self.keep_top_action.setChecked(
                    updated.get("general", {}).get("keep_on_top", True)
                )
            launch_wanted = updated.get("general", {}).get("launch_at_login", False)
            # Only touch launchd when the setting actually changed; re-running
            # bootstrap on every Save would briefly launch a second copy.
            if launch_wanted != previous_launch_at_login:
                if launch_wanted:
                    if not set_launch_at_login(True):
                        QMessageBox.warning(
                            self,
                            "Launch at Login",
                            "ByteProof could not be set to launch at login.\n\n"
                            "You can still launch ByteProof manually.",
                        )
                else:
                    set_launch_at_login(False)
            self.status_label.setText("Settings saved.")
            print(f"Settings saved. New Temp: {updated['general']['temperature']}")
            
            self._update_proofread_button()
            self._setup_hotkeys()
        except Exception as e:
            print(f"Error opening settings: {e}")
            QMessageBox.critical(self, "Error", f"Could not open settings: {e}")

    def display_diff(self, original: str, corrected: str) -> None:
        """Render the proposed changes with the shared word-level diff.

        Reuses the suggestion panel's renderer (struck original, green
        replacement, dimmed unchanged context) with the full text and preserved
        line breaks. The arrow the panel shows between old and new is left out:
        across a whole document it reads as noise, and the colour plus the
        strike-through already pair the two.
        """
        try:
            from .ui_theme import diff_html

            rendered = diff_html(
                original,
                corrected,
                context=100000,  # review view: never truncate
                preserve_newlines=True,
                arrow=False,
            )
            cursor = self.diff_text.textCursor()
            cursor.insertHtml(
                f"<div style='white-space:pre-wrap;'>{rendered}</div>"
            )
        except Exception:
            # Never lose the review text if rich rendering fails.
            cursor = self.diff_text.textCursor()
            cursor.insertText(corrected)


def _find_owner_window(widget: QWidget) -> ProofreaderApp | None:
    """Return the nearest ProofreaderApp ancestor for worker storage.

    QDialog.window() returns the dialog itself, so workers must be anchored to
    the main window through the parent chain; otherwise a running QThread can
    be garbage-collected and Qt aborts with "QThread: Destroyed while thread
    is still running".
    """
    current: QWidget | None = widget
    while current is not None:
        if isinstance(current, ProofreaderApp):
            return current
        current = current.parentWidget()
    return None

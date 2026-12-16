"""Tema visual modern bergaya Dark Luxury (Fusion + palet obsidian-sapphire),
ikon aplikasi vektor beresolusi tinggi, badge tipe berkas, dan titlebar gelap Windows 11.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QWidget

APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #0B0F19;
    color: #F1F5F9;
    font-family: "Segoe UI", "Inter", system-ui, sans-serif;
    font-size: 13px;
}

QWidget {
    color: #E2E8F0;
    font-family: "Segoe UI", "Inter", system-ui, sans-serif;
    font-size: 13px;
}

QLabel {
    color: #E2E8F0;
    background: transparent;
}

/* Kartu & grup */
QFrame#heroCard, QFrame#metricCard, QFrame#sectionCard {
    background-color: #131B2E;
    border: 1px solid #24324D;
    border-radius: 12px;
}

QFrame#metricCard {
    background-color: #11182A;
    border: 1px solid #1F2D47;
    border-radius: 10px;
}

QGroupBox {
    background-color: #11182A;
    border: 1px solid #22304C;
    border-radius: 10px;
    margin-top: 12px;
    padding: 14px 12px 10px 12px;
    font-weight: 600;
    color: #94A3B8;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #93C5FD;
    font-size: 12px;
}

/* Input teks */
QLineEdit, QPlainTextEdit, QSpinBox, QComboBox {
    background-color: #0F1626;
    color: #F8FAFC;
    border: 1px solid #283756;
    border-radius: 8px;
    padding: 7px 11px;
    selection-background-color: #2563EB;
    selection-color: #FFFFFF;
}

QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid #3B82F6;
    background-color: #111A2E;
}

QLineEdit:read-only {
    background-color: #0D1320;
    color: #94A3B8;
    border: 1px solid #1E293B;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #131B2E;
    color: #F8FAFC;
    border: 1px solid #2D3F63;
    selection-background-color: #2563EB;
}

/* Tombol */
QPushButton {
    background-color: #19233A;
    color: #E2E8F0;
    border: 1px solid #2B3B5E;
    border-radius: 8px;
    padding: 7px 15px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #22304E;
    border-color: #3B5280;
    color: #FFFFFF;
}

QPushButton:pressed {
    background-color: #151E32;
}

QPushButton:disabled {
    background-color: #111726;
    color: #475569;
    border-color: #1B2438;
}

QPushButton#btnPrimary {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #2563EB, stop:1 #3B82F6);
    color: #FFFFFF;
    border: 1px solid #60A5FA;
    font-weight: 700;
    padding: 8px 20px;
}

QPushButton#btnPrimary:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #3B82F6, stop:1 #60A5FA);
    border-color: #93C5FD;
}

QPushButton#btnSuccess {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #059669, stop:1 #10B981);
    color: #FFFFFF;
    border: 1px solid #34D399;
    font-weight: 700;
    padding: 8px 18px;
}

QPushButton#btnSuccess:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #10B981, stop:1 #34D399);
}

QPushButton#btnDanger {
    background-color: #231623;
    color: #FCA5A5;
    border: 1px solid #5C2333;
}

QPushButton#btnDanger:hover {
    background-color: #3B1826;
    color: #FECACA;
    border-color: #EF4444;
}

QPushButton#btnGhost {
    background-color: transparent;
    color: #94A3B8;
    border: 1px solid #1E293B;
}

QPushButton#btnGhost:hover {
    background-color: #151E32;
    color: #E2E8F0;
}

/* Checkbox */
QCheckBox {
    color: #CBD5E1;
    spacing: 8px;
}

QCheckBox:disabled {
    color: #475569;
}

QCheckBox::indicator {
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid #384B70;
    background-color: #0F1626;
}

QCheckBox::indicator:hover {
    border-color: #60A5FA;
}

QCheckBox::indicator:checked {
    background-color: #2563EB;
    border-color: #60A5FA;
}

/* Progress bar modern tebal */
QProgressBar {
    background-color: #141D30;
    border: 1px solid #243454;
    border-radius: 8px;
    text-align: center;
    color: #F8FAFC;
    font-weight: 700;
    font-size: 11.5px;
    min-height: 18px;
}

QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #1D4ED8, stop:0.55 #3B82F6, stop:1 #38BDF8);
    border-radius: 7px;
}

/* Toolbar & Tabel Utama */
QToolBar {
    background-color: #0F1626;
    border-bottom: 1px solid #1E293B;
    spacing: 6px;
    padding: 6px 8px;
}

QToolBar::separator {
    background-color: #1E293B;
    width: 1px;
    margin: 4px 6px;
}

QToolButton {
    background-color: transparent;
    color: #E2E8F0;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 10px;
    font-weight: 600;
}

QToolButton:hover {
    background-color: #19243B;
    border-color: #2A3C61;
    color: #FFFFFF;
}

QToolButton:pressed {
    background-color: #121A2C;
}

QTableWidget {
    background-color: #0B0F19;
    alternate-background-color: #0F1524;
    gridline-color: #172033;
    border: none;
    color: #E2E8F0;
    selection-background-color: #1D3563;
    selection-color: #FFFFFF;
}

QTableWidget::item {
    padding: 6px 10px;
    border-bottom: 1px solid #141C2E;
}

/* Sidebar Filter Kategori ala IDM */
QListWidget#categorySidebar {
    background-color: #0E1424;
    border: none;
    border-right: 1px solid #1E293B;
    padding: 8px 6px;
    outline: none;
}

QListWidget#categorySidebar::item {
    color: #94A3B8;
    padding: 7px 10px;
    margin: 1px 0px;
    border-radius: 7px;
    font-weight: 600;
    font-size: 12.5px;
}

QListWidget#categorySidebar::item:hover {
    background-color: #162038;
    color: #E2E8F0;
}

QListWidget#categorySidebar::item:selected {
    background-color: #1D3563;
    color: #FFFFFF;
    border: 1px solid #3B82F6;
}

QLineEdit#searchBox {
    background-color: #0B0F19;
    border: 1px solid #243454;
    border-radius: 7px;
    padding: 5px 10px;
    font-size: 12.5px;
    min-width: 175px;
}

QLineEdit#searchBox:focus {
    border-color: #38BDF8;
}

QHeaderView::section {
    background-color: #111829;
    color: #94A3B8;
    font-weight: 700;
    font-size: 11.5px;
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid #22304C;
    border-right: 1px solid #162033;
}

QStatusBar {
    background-color: #0F1626;
    color: #94A3B8;
    border-top: 1px solid #1E293B;
}

QMenu {
    background-color: #131B2E;
    color: #F1F5F9;
    border: 1px solid #2B3C5E;
    border-radius: 8px;
    padding: 5px;
}

QMenu::item {
    padding: 7px 22px;
    border-radius: 5px;
}

QMenu::item:selected {
    background-color: #2563EB;
    color: #FFFFFF;
}

QMenu::separator {
    height: 1px;
    background: #22304C;
    margin: 4px 8px;
}

QMessageBox {
    background-color: #11182A;
}
"""

_CATEGORY_PALETTES: dict[str, tuple[str, str, str]] = {
    # (grad_top, grad_bottom, default_tag)
    "Arsip": ("#F59E0B", "#D97706", "RAR"),
    "Video": ("#8B5CF6", "#6D28D9", "VID"),
    "Musik": ("#10B981", "#059669", "AUD"),
    "Program": ("#06B6D4", "#0284C7", "APP"),
    "Dokumen": ("#F43F5E", "#E11D48", "DOC"),
    "Gambar": ("#EC4899", "#DB2777", "IMG"),
    "Lainnya": ("#3B82F6", "#1D4ED8", "FILE"),
}


def _render_logo_pixmap(size: int) -> QPixmap:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    pad = size * 0.06
    rect = QRectF(pad, pad, size - 2 * pad, size - 2 * pad)
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, QColor("#38BDF8"))
    grad.setColorAt(0.45, QColor("#2563EB"))
    grad.setColorAt(1.0, QColor("#1E3A8A"))

    p.setPen(QPen(QColor(255, 255, 255, 55), max(1.0, size * 0.03)))
    p.setBrush(grad)
    p.drawRoundedRect(rect, size * 0.24, size * 0.24)

    # Panah unduh tajam berwarna putih bersih + garis landasan
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFFFFF"))

    cx = size * 0.5
    stem_w = size * 0.17
    p.drawRoundedRect(
        QRectF(cx - stem_w / 2, size * 0.21, stem_w, size * 0.30),
        stem_w * 0.35,
        stem_w * 0.35,
    )

    head = QPolygonF(
        [
            QPointF(size * 0.27, size * 0.45),
            QPointF(size * 0.73, size * 0.45),
            QPointF(cx, size * 0.69),
        ]
    )
    p.drawPolygon(head)

    bar_h = max(2.0, size * 0.075)
    p.drawRoundedRect(
        QRectF(size * 0.26, size * 0.74, size * 0.48, bar_h),
        bar_h * 0.5,
        bar_h * 0.5,
    )
    p.end()
    return pix


_CACHED_ICON: QIcon | None = None


def app_icon() -> QIcon:
    global _CACHED_ICON
    if _CACHED_ICON is None:
        icon = QIcon()
        for sz in (16, 24, 32, 48, 64, 128):
            icon.addPixmap(_render_logo_pixmap(sz))
        _CACHED_ICON = icon
    return _CACHED_ICON


def toolbar_icon(kind: str, size: int = 20) -> QIcon:
    """Ikon vektor kontras tinggi untuk toolbar bertema gelap."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)

    if kind == "add":
        p.setBrush(QColor("#38BDF8"))
        t = size * 0.16
        m = size * 0.16
        p.drawRoundedRect(QRectF((size - t) / 2, m, t, size - 2 * m), t / 2, t / 2)
        p.drawRoundedRect(QRectF(m, (size - t) / 2, size - 2 * m, t), t / 2, t / 2)
    elif kind == "play":
        p.setBrush(QColor("#34D399"))
        poly = QPolygonF(
            [
                QPointF(size * 0.24, size * 0.16),
                QPointF(size * 0.84, size * 0.50),
                QPointF(size * 0.24, size * 0.84),
            ]
        )
        p.drawPolygon(poly)
    elif kind == "pause":
        p.setBrush(QColor("#FBBF24"))
        bw = size * 0.22
        p.drawRoundedRect(QRectF(size * 0.22, size * 0.18, bw, size * 0.64), 2.5, 2.5)
        p.drawRoundedRect(QRectF(size * 0.56, size * 0.18, bw, size * 0.64), 2.5, 2.5)
    elif kind == "stop":
        p.setBrush(QColor("#F87171"))
        p.drawRoundedRect(
            QRectF(size * 0.22, size * 0.22, size * 0.56, size * 0.56), 3.0, 3.0
        )
    elif kind == "clock":
        pen = QPen(QColor("#A78BFA"), max(1.6, size * 0.10))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        m = size * 0.16
        p.drawEllipse(QRectF(m, m, size - 2 * m, size - 2 * m))
        cx = size * 0.5
        p.drawLine(QPointF(cx, cx), QPointF(cx, size * 0.30))
        p.drawLine(QPointF(cx, cx), QPointF(size * 0.68, cx + size * 0.10))
    p.end()
    return QIcon(pix)


def file_badge_pixmap(filename: str, category: str, size: int = 50) -> QPixmap:
    """Buat ikon badge 50x50 berwarna mewah sesuai ekstensi/kategori berkas."""
    c1, c2, fallback_tag = _CATEGORY_PALETTES.get(
        category, _CATEGORY_PALETTES["Lainnya"]
    )
    ext = Path(filename or "").suffix.lstrip(".").upper()
    tag = ext[:4] if (1 <= len(ext) <= 5 and ext.isalnum()) else fallback_tag

    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    rect = QRectF(1.0, 1.0, size - 2.0, size - 2.0)
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, QColor(c1))
    grad.setColorAt(1.0, QColor(c2))

    path = QPainterPath()
    path.addRoundedRect(rect, 13.0, 13.0)
    p.fillPath(path, grad)

    p.setPen(QPen(QColor(255, 255, 255, 65), 1.2))
    p.drawRoundedRect(rect, 13.0, 13.0)

    font = QFont("Segoe UI", 10 if len(tag) <= 3 else 9)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor("#FFFFFF"))
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, tag)
    p.end()
    return pix


def draw_canvas_watermark(
    painter: QPainter,
    cx: float,
    cy: float,
    *,
    alpha_scale: float = 1.0,
    zoom: float = 1.0,
) -> None:
    """Gambar watermark emblem PDM + tipografi mewah + pendaran biru-sapphire tipis."""
    a = max(0.0, min(1.0, alpha_scale))
    if a <= 0.01:
        return

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.translate(cx, cy)
    if abs(zoom - 1.0) > 1e-3:
        painter.scale(zoom, zoom)

    # 1. Pendaran radial biru-sapphire tipis tanpa tepi batas (100% seamless)
    glow_radius = 230.0
    aura = QRadialGradient(QPointF(0.0, -8.0), glow_radius)
    aura.setColorAt(0.0, QColor(37, 99, 235, int(30 * a)))
    aura.setColorAt(0.40, QColor(56, 189, 248, int(13 * a)))
    aura.setColorAt(0.72, QColor(30, 58, 138, int(4 * a)))
    aura.setColorAt(1.0, QColor(11, 15, 25, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(aura)
    painter.drawEllipse(QPointF(0.0, -8.0), glow_radius, glow_radius)

    # 2. Cincin orbit tipis & perisai emblem vektor di bagian atas
    crest_cy = -46.0
    orbit_r = 46.0
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(96, 165, 250, int(36 * a)), 1.0))
    painter.drawEllipse(QPointF(0.0, crest_cy), orbit_r, orbit_r)

    # Aksen titik-garis halus di kiri & kanan cincin orbit
    tick_pen = QPen(QColor(56, 189, 248, int(52 * a)), 1.2)
    painter.setPen(tick_pen)
    painter.drawLine(QPointF(-orbit_r - 12, crest_cy), QPointF(-orbit_r - 4, crest_cy))
    painter.drawLine(QPointF(orbit_r + 4, crest_cy), QPointF(orbit_r + 12, crest_cy))

    # Perisai squircle kaca sapphire
    box = 64.0
    shield_rect = QRectF(-box / 2, crest_cy - box / 2, box, box)
    shield_grad = QLinearGradient(shield_rect.topLeft(), shield_rect.bottomRight())
    shield_grad.setColorAt(0.0, QColor(56, 189, 248, int(46 * a)))
    shield_grad.setColorAt(0.5, QColor(37, 99, 235, int(34 * a)))
    shield_grad.setColorAt(1.0, QColor(30, 58, 138, int(24 * a)))

    painter.setPen(QPen(QColor(147, 197, 253, int(78 * a)), 1.3))
    painter.setBrush(shield_grad)
    painter.drawRoundedRect(shield_rect, 17.0, 17.0)

    # Panah vektor PDM tajam di dalam perisai
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(224, 242, 254, int(105 * a)))
    stem_w = 10.0
    painter.drawRoundedRect(
        QRectF(-stem_w / 2, crest_cy - 18.0, stem_w, 19.0), 3.2, 3.2
    )
    arrow_head = QPolygonF(
        [
            QPointF(-14.5, crest_cy - 2.0),
            QPointF(14.5, crest_cy - 2.0),
            QPointF(0.0, crest_cy + 13.5),
        ]
    )
    painter.drawPolygon(arrow_head)
    painter.setBrush(QColor(56, 189, 248, int(115 * a)))
    painter.drawRoundedRect(QRectF(-15.0, crest_cy + 17.5, 30.0, 4.2), 2.1, 2.1)

    # 3. Tipografi Monogram "PDM" (presisi simetris di atas titik berlian)
    font_pdm = QFont("Segoe UI", 24)
    font_pdm.setBold(True)
    font_pdm.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.0)
    painter.setFont(font_pdm)
    painter.setPen(QColor(241, 245, 249, int(78 * a)))
    painter.drawText(
        QRectF(-219.0, 10.0, 440.0, 38.0),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "P D M",
    )

    # 4. Garis pembatas tipis meruncing (hairline) dengan aksen berlian di tengah
    line_y = 54.0
    line_grad = QLinearGradient(-130.0, line_y, 130.0, line_y)
    line_grad.setColorAt(0.0, QColor(56, 189, 248, 0))
    line_grad.setColorAt(0.5, QColor(96, 165, 250, int(78 * a)))
    line_grad.setColorAt(1.0, QColor(56, 189, 248, 0))
    painter.setPen(QPen(line_grad, 1.1))
    painter.drawLine(QPointF(-130.0, line_y), QPointF(130.0, line_y))

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(125, 211, 252, int(95 * a)))
    diamond = QPolygonF(
        [
            QPointF(0.0, line_y - 3.0),
            QPointF(3.0, line_y),
            QPointF(0.0, line_y + 3.0),
            QPointF(-3.0, line_y),
        ]
    )
    painter.drawPolygon(diamond)

    # 5. Sub-judul "PALEVI DOWNLOAD MANAGER" + tagline mesin
    font_sub = QFont("Segoe UI", 10)
    font_sub.setWeight(QFont.Weight.DemiBold)
    font_sub.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 3.6)
    painter.setFont(font_sub)
    painter.setPen(QColor(147, 197, 253, int(72 * a)))
    painter.drawText(
        QRectF(-280.0, 63.0, 560.0, 20.0),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "PALEVI DOWNLOAD MANAGER",
    )

    font_tag = QFont("Segoe UI", 8)
    font_tag.setWeight(QFont.Weight.Medium)
    font_tag.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.4)
    painter.setFont(font_tag)
    painter.setPen(QColor(148, 163, 184, int(52 * a)))
    painter.drawText(
        QRectF(-280.0, 83.0, 560.0, 16.0),
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
        "MULTI-CONNECTION ACCELERATOR",
    )

    painter.restore()


def enable_dark_titlebar(widget: QWidget) -> None:
    """Aktifkan immersive dark titlebar di Windows 10/11 agar menyatu dengan tema gelap."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        hwnd = int(widget.winId())
        dwmapi = ctypes.windll.dwmapi
        value = ctypes.c_int(1)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+ & Win11), 19 = build lama
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_int(attr),
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if res == 0:
                break
    except Exception:  # noqa: BLE001
        pass


def apply_app_theme(app: QApplication) -> None:
    """Pasang gaya Fusion + palet Dark Luxury + ikon vektor ke seluruh aplikasi."""
    app.setStyle("Fusion")

    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#0B0F19"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#F1F5F9"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#0F1626"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#131B2E"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1E293B"))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#F8FAFC"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#F1F5F9"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#19233A"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#F1F5F9"))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#2563EB"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#64748B"))
    app.setPalette(pal)

    app.setStyleSheet(APP_STYLESHEET)
    app.setWindowIcon(app_icon())

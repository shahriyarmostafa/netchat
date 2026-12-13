"""Shared Cosmos editorial dark/light Qt stylesheets, color tokens, and 3D asset helpers."""

from __future__ import annotations

import os
from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QImage, QPixmap

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

AVATAR_COLORS = [
    "#2563eb",
    "#0284c7",
    "#0d9488",
    "#d97706",
    "#db2777",
    "#7c3aed",
]


def avatar_color(name: str) -> str:
    """Deterministic vibrant accent color for user avatars."""
    h = 0
    for ch in name or "":
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return AVATAR_COLORS[h % len(AVATAR_COLORS)]


def asset_path(*parts: str) -> str:
    """Return absolute path under project assets/ directory."""
    return os.path.join(_BASE_DIR, "assets", *parts)


@lru_cache(maxsize=32)
def load_logo_pixmap(size: int = 36) -> QPixmap:
    """Load and smoothly scale the NetChat 3D logo pixmap."""
    pix = QPixmap(asset_path("logo.png"))
    if pix.isNull():
        return QPixmap()
    return pix.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


@lru_cache(maxsize=96)
def load_3d_pixmap(name: str, size: int = 20, invert: bool = False) -> QPixmap:
    """Load and smoothly scale a 3D icon pixmap; optionally invert RGB for dark pill CTAs."""
    path = asset_path("icons", f"{name}.png")
    if invert:
        img = QImage(path)
        if img.isNull():
            return QPixmap()
        img = img.convertToFormat(QImage.Format.Format_RGBA8888)
        img.invertPixels(QImage.InvertMode.InvertRgb)
        pix = QPixmap.fromImage(img)
    else:
        pix = QPixmap(path)
    if pix.isNull():
        return QPixmap()
    return pix.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


@lru_cache(maxsize=96)
def load_3d_icon(name: str, size: int = 20, invert: bool = False) -> QIcon:
    """Load a QIcon backed by a smoothly scaled 3D icon pixmap."""
    pix = load_3d_pixmap(name, size, invert=invert)
    return QIcon(pix) if not pix.isNull() else QIcon()


def palette(theme: str = "dark") -> dict[str, str]:
    """Return OLED Obsidian dark-only tokens matching the NetChat Messenger UI."""
    _ = theme
    return {
        "bg_app": "#000000",
        "bg_panel": "#0C101A",
        "bg_rail": "#0C101A",
        "bg_drawer": "#111624",
        "bg_stage": "#0C101A",
        "bg_elevated": "#121724",
        "bg_surface": "#161B28",
        "bg_hover": "#1D2436",
        "bg_active": "#172542",
        "border": "#1F2638",
        "border_strong": "#2C354D",
        "text_primary": "#F4F7FF",
        "text_secondary": "#94A3B8",
        "text_muted": "#64748B",
        "msg_text": "#F4F7FF",
        "accent": "#3B82F6",
        "accent_indigo": "#4338CA",
        "accent_hover": "#60A5FA",
        "accent_fg": "#FFFFFF",
        "accent_soft": "#172542",
        "badge_bg": "#1F2638",
        "badge_fg": "#F4F7FF",
        "bubble_in": "#161C2A",
        "bubble_in_border": "#263046",
        "bubble_self": "#2563EB",
        "bubble_self_border": "#4F46E5",
        "green": "#10B981",
        "green_bg": "#0F2922",
        "amber": "#F59E0B",
        "amber_bg": "#29200F",
        "red": "#F87171",
        "red_bg": "#2C161D",
        "purple": "#A78BFA",
        "dm_bg": "#1E1933",
    }


def build_stylesheet(theme: str = "dark") -> str:
    """Build OLED Obsidian / Pearl Light Qt QSS stylesheet."""
    p = palette(theme)
    return f"""
QWidget {{
    background-color: {p['bg_app']};
    color: {p['text_primary']};
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}}

QWidget#TransparentWrap, QFrame#TransparentWrap {{
    background-color: transparent;
    border: none;
}}

QMainWindow, QDialog {{
    background-color: {p['bg_app']};
}}

QFrame#GlassPanel {{
    background-color: {p['bg_panel']};
    border: 1px solid {p['border']};
    border-radius: 26px;
}}

QFrame#TopBar, QFrame#Panel, QFrame#Sidebar {{
    background-color: {p['bg_panel']};
    border-color: {p['border']};
}}

QFrame#TopBar {{
    border-bottom: 1px solid {p['border']};
}}

QFrame#Sidebar {{
    background-color: {p['bg_panel']};
    border-right: 1px solid {p['border']};
}}

QFrame#IconRail {{
    background-color: {p['bg_rail']};
    border-right: 1px solid {p['border']};
}}

QFrame#RailPanel {{
    background-color: {p['bg_drawer']};
    border: 1px solid {p['border']};
    border-radius: 20px;
}}

QFrame#ProfileDock {{
    background-color: {p['bg_surface']};
    border: 1px solid {p['border']};
    border-radius: 28px;
}}

QFrame#RightPanel {{
    background-color: {p['bg_drawer']};
    border-left: 1px solid {p['border']};
    border-top-right-radius: 28px;
    border-bottom-right-radius: 28px;
}}

QFrame#Stage, QFrame#Card {{
    background-color: {p['bg_stage']};
}}

QFrame#BubbleIn {{
    background-color: {p['bubble_in']};
    border: 1px solid {p['bubble_in_border']};
    border-radius: 22px;
}}

QFrame#BubbleOut {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #2563EB, stop:1 #4338CA);
    border: 1px solid #3B82F6;
    border-radius: 22px;
}}

QFrame#ConvCard {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 28px;
}}

QFrame#ConvCard:hover {{
    background-color: {p['bg_hover']};
}}

QFrame#ConvCard[active="true"] {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(59, 130, 246, 52), stop:1 rgba(79, 70, 229, 30));
    border: 1px solid {p['accent']};
}}

QFrame#MemberCard {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 24px;
}}

QFrame#MemberCard:hover {{
    background-color: {p['bg_hover']};
}}

QFrame#MemberCard[selected="true"] {{
    background-color: {p['bg_active']};
    border: 1px solid {p['accent']};
}}

QFrame#AnnouncePill {{
    background-color: {p['amber_bg']};
    border: 1px solid {p['amber']};
    border-radius: 16px;
}}

QPushButton#ActionCircleSm {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    color: {p['text_muted']};
    font-size: 12px;
    padding: 0px;
    min-height: 0px;
}}

QPushButton#ActionCircleSm:hover {{
    background-color: {p['bg_hover']};
    color: {p['text_primary']};
}}

QPushButton#TlsPill {{
    background-color: {p['green_bg']};
    border: 1px solid {p['green']};
    color: {p['green']};
    border-radius: 13px;
    min-height: 24px;
    padding: 0px 12px;
    font-family: "Cascadia Code", monospace;
    font-size: 11px;
    font-weight: 600;
}}

QPushButton#MembersPill {{
    background-color: {p['bg_surface']};
    border: 1px solid {p['border_strong']};
    color: {p['text_primary']};
    border-radius: 17px;
    min-height: 32px;
    padding: 0px 14px;
    font-weight: 600;
}}

QPushButton#MembersPill[active="true"] {{
    background-color: {p['accent_soft']};
    border-color: {p['accent']};
}}

QFrame#ComposerPill {{
    background-color: {p['bg_elevated']};
    border: 1px solid {p['border_strong']};
    border-radius: 25px;
}}

QPushButton#RailBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 14px;
    padding: 0px;
    min-height: 0px;
    color: {p['text_muted']};
    font-size: 15px;
}}

QPushButton#RailBtn:hover {{
    background-color: {p['bg_hover']};
    color: {p['text_primary']};
}}

QPushButton#RailBtn[active="true"] {{
    background-color: {p['accent_soft']};
    border-color: {p['border']};
    color: {p['accent']};
}}

QLabel#CountBadge {{
    background-color: {p['badge_bg']};
    color: {p['badge_fg']};
    border-radius: 9px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 700;
}}

QFrame#RightPanel {{
    background-color: {p['bg_panel']};
    border-left: 1px solid {p['border']};
}}

QFrame#Stage, QFrame#Card {{
    background-color: {p['bg_stage']};
}}

QFrame#Card, QFrame#KpiCard, QFrame#QrFrame, QFrame#FileCard, QFrame#MsgCard {{
    background-color: {p['bg_stage']};
    border: 1px solid {p['border']};
    border-radius: 19px;
}}

QFrame#RoomChip {{
    background-color: {p['bg_stage']};
    border: 1px solid {p['border_strong']};
    border-radius: 15px;
}}

QFrame#MsgCard {{
    background-color: transparent;
    border: 1px solid transparent;
}}

QFrame#MsgCard[selfMsg="true"] {{
    background-color: {p['bubble_self']};
    border: 1px solid {p['bubble_self_border']};
}}

QFrame#LoginCard, QFrame#PopupBoard {{
    background-color: {p['bg_stage']};
    border: 1px solid {p['border_strong']};
    border-radius: 26px;
}}

QFrame#KpiCard:hover {{
    border-color: {p['border_strong']};
    background-color: {p['bg_elevated']};
}}

QFrame#ConfigBar {{
    background-color: {p['bg_app']};
    border-bottom: 1px solid {p['border']};
}}

QFrame#SubPanel {{
    background-color: {p['bg_panel']};
    border-top: 1px solid {p['border']};
}}

QFrame#ComposerBox {{
    background-color: {p['bg_elevated']};
    border: 1px solid {p['border_strong']};
    border-radius: 22px;
}}

QFrame#CalloutDm {{
    background-color: {p['dm_bg']};
    border: 1px solid {p['border']};
    border-left: 3px solid {p['purple']};
    border-radius: 20px;
}}

QFrame#CalloutAnnounce {{
    background-color: {p['amber_bg']};
    border: 1px solid {p['border']};
    border-left: 3px solid {p['amber']};
    border-radius: 20px;
}}

QFrame#CalloutError {{
    background-color: {p['red_bg']};
    border: 1px solid {p['border']};
    border-left: 3px solid {p['red']};
    border-radius: 20px;
}}

QFrame#FileCard {{
    background-color: {p['bg_panel']};
    border: 1px solid {p['border_strong']};
}}

QFrame#StatusPill {{
    background-color: {p['bg_stage']};
    border: 1px solid {p['border_strong']};
    border-radius: 16px;
}}

QLabel {{
    background-color: transparent;
}}

QLabel#BrandLogoSq {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3B82F6, stop:0.55 #2563EB, stop:1 #4338CA);
    color: #FFFFFF;
    font-weight: 800;
    font-size: 18px;
    border-radius: 18px;
}}

QFrame#StageHeader {{
    background-color: transparent;
    border-bottom: 1px solid {p['border']};
}}

QLabel#RoomSquircle {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3B82F6, stop:1 #2563EB);
    color: #FFFFFF;
    font-weight: 700;
    font-size: 17px;
    border-radius: 20px;
}}

QLabel#Muted {{
    color: {p['text_muted']};
}}

QLabel#Secondary {{
    color: {p['text_secondary']};
}}

QLabel#SectionTitle {{
    color: {p['text_muted']};
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.9px;
}}

QLabel#BrandBadge {{
    background-color: {p['accent_soft']};
    color: {p['text_primary']};
    font-weight: 700;
    border-radius: 16px;
}}

QLabel#ErrorBanner {{
    background-color: {p['red_bg']};
    border: 1px solid {p['red']};
    color: {p['red']};
    border-radius: 18px;
    padding: 9px 14px;
    font-size: 12px;
}}

QLineEdit, QPlainTextEdit {{
    background-color: {p['bg_stage']};
    border: 1px solid {p['border_strong']};
    border-radius: 17px;
    min-height: 32px;
    padding: 0px 15px;
    color: {p['text_primary']};
    selection-background-color: {p['accent']};
    selection-color: {p['accent_fg']};
}}

QLineEdit:focus, QPlainTextEdit:focus {{
    border: 1.5px solid {p['accent']};
}}

QLineEdit:disabled {{
    opacity: 0.5;
    color: {p['text_muted']};
}}

QLineEdit#ComposerInput {{
    background-color: transparent;
    border: none;
    padding: 8px 6px;
    font-size: 13.5px;
}}

QCheckBox {{
    spacing: 8px;
    color: {p['text_secondary']};
    background-color: transparent;
}}

QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 8px;
    border: 1px solid {p['border_strong']};
    background-color: {p['bg_app']};
}}

QCheckBox::indicator:checked {{
    background-color: {p['accent']};
    border-color: {p['accent']};
}}

QPushButton {{
    background-color: {p['bg_stage']};
    border: 1px solid {p['border_strong']};
    border-radius: 16px;
    color: {p['text_secondary']};
    padding: 0px 16px;
    min-height: 30px;
    font-weight: 500;
}}

QPushButton:hover {{
    background-color: {p['bg_hover']};
    color: {p['text_primary']};
}}

QPushButton:pressed {{
    background-color: {p['bg_active']};
}}

QPushButton:disabled {{
    color: {p['text_muted']};
    border-color: {p['border']};
    opacity: 0.45;
}}

QPushButton#PrimaryBtn {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3B82F6, stop:0.55 #2563EB, stop:1 #4F46E5);
    border: 1px solid #3B82F6;
    border-radius: 18px;
    color: #FFFFFF;
    font-weight: 600;
    min-height: 34px;
    padding: 0px 18px;
}}

QPushButton#PrimaryBtn:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #60A5FA, stop:1 #4338CA);
    border-color: #60A5FA;
    color: #FFFFFF;
}}

QPushButton#OkBtn {{
    background-color: {p['green_bg']};
    border: 1px solid {p['green']};
    border-radius: 16px;
    min-height: 20px;
    padding: 6px 15px;
    color: {p['green']};
    font-weight: 600;
}}

QPushButton#DangerBtn {{
    background-color: {p['red_bg']};
    border: 1px solid {p['red']};
    border-radius: 16px;
    min-height: 20px;
    padding: 6px 15px;
    color: {p['red']};
    font-weight: 600;
}}

QPushButton#WarnBtn {{
    background-color: {p['amber_bg']};
    border: 1px solid {p['amber']};
    border-radius: 16px;
    min-height: 20px;
    padding: 6px 15px;
    color: {p['amber']};
    font-weight: 600;
}}

QPushButton#FlatTab {{
    border: none;
    background-color: transparent;
    color: {p['text_muted']};
    min-height: 16px;
    padding: 5px 13px;
    border-radius: 13px;
}}

QPushButton#FlatTab[active="true"] {{
    background-color: {p['accent_soft']};
    color: {p['accent']};
    font-weight: 700;
}}

QPushButton#ReactPill {{
    background-color: {p['bg_panel']};
    border: 1px solid {p['border_strong']};
    border-radius: 12px;
    min-height: 18px;
    padding: 3px 11px;
    font-size: 12px;
    color: {p['text_secondary']};
}}

QPushButton#ReactPill[mine="true"] {{
    background-color: {p['accent']};
    border-color: {p['accent']};
    color: {p['accent_fg']};
    font-weight: 600;
}}

QPushButton#HoverBtn {{
    background-color: {p['bg_elevated']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
    min-height: 14px;
    padding: 3px 10px;
    font-size: 11px;
    color: {p['text_secondary']};
}}

QPushButton#HoverBtn:hover {{
    background-color: {p['bg_active']};
    color: {p['text_primary']};
}}

QPushButton#IconCircle {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 16px;
    padding: 0px;
    min-height: 0px;
}}

QPushButton#IconCircle:hover {{
    background-color: {p['bg_hover']};
    border-color: {p['border']};
}}

QPushButton#IconCircleSm {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 12px;
    padding: 0px;
    min-height: 0px;
}}

QPushButton#IconCircleSm:hover {{
    background-color: {p['bg_hover']};
    border-color: {p['border']};
}}

QPushButton#EmojiCell {{
    background-color: transparent;
    border: none;
    border-radius: 16px;
    font-family: "Segoe UI Emoji", "Apple Color Emoji", "Segoe UI", sans-serif;
    font-size: 18px;
    padding: 0px;
    min-height: 0px;
}}

QPushButton#EmojiCell:hover {{
    background-color: {p['bg_hover']};
}}

QMenu {{
    background-color: {p['bg_stage']};
    border: 1px solid {p['border_strong']};
    border-radius: 14px;
    padding: 6px;
}}

QMenu::item {{
    padding: 6px 14px;
    border-radius: 10px;
    color: {p['text_primary']};
}}

QMenu::item:selected {{
    background-color: {p['bg_hover']};
}}

QSplitter::handle {{
    background-color: {p['border']};
    width: 1px;
    height: 1px;
}}

QListWidget {{
    background-color: transparent;
    border: none;
    outline: none;
}}

QListWidget::item {{
    padding: 0px;
    border-radius: 16px;
    color: {p['text_secondary']};
    margin-bottom: 2px;
}}

QListWidget::item:hover {{
    background-color: transparent;
}}

QListWidget::item:selected {{
    background-color: transparent;
}}

QTableWidget {{
    background-color: {p['bg_stage']};
    border: none;
    gridline-color: {p['border']};
    outline: none;
    selection-background-color: {p['bg_hover']};
}}

QHeaderView::section {{
    background-color: {p['bg_panel']};
    color: {p['text_muted']};
    border: none;
    border-bottom: 1px solid {p['border']};
    padding: 10px 12px;
    font-size: 11px;
    font-weight: 700;
    text-align: left;
}}

QTableWidget::item {{
    padding: 6px 12px;
    border-bottom: 1px solid {p['border']};
}}

QTabWidget::pane {{
    border: none;
    background-color: {p['bg_panel']};
}}

QTabBar::tab {{
    background-color: transparent;
    color: {p['text_muted']};
    height: 28px;
    padding: 0px 14px;
    border-radius: 14px;
    margin: 0px 4px;
    font-weight: 500;
}}

QTabBar::tab:selected {{
    background-color: {p['accent_soft']};
    color: {p['accent']};
    font-weight: 700;
}}

QTextBrowser {{
    background-color: {p['bg_app']};
    border: none;
    padding: 12px;
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: 12px;
}}

QScrollArea {{
    border: none;
    background-color: transparent;
}}

QProgressBar {{
    background-color: {p['bg_active']};
    border: none;
    border-radius: 4px;
    height: 6px;
    text-align: center;
}}

QProgressBar::chunk {{
    background-color: {p['accent']};
    border-radius: 4px;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 5px;
    margin: 2px;
}}

QScrollBar::handle:vertical {{
    background: {p['border_strong']};
    border-radius: 2px;
    min-height: 28px;
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 5px;
    margin: 2px;
}}

QScrollBar::handle:horizontal {{
    background: {p['border_strong']};
    border-radius: 2px;
    min-width: 28px;
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}
"""


def get_toast_style(theme: str = "light") -> str:
    """Return Cosmos elevated toast pill style."""
    p = palette(theme)
    return (
        f"background-color: {p['bg_elevated']}; "
        f"color: {p['text_primary']}; "
        f"border: 1px solid {p['border_strong']}; "
        f"border-radius: 18px; padding: 8px 18px;"
    )

"""Native PySide6 Desktop Client window wrapping ClientBridge."""

from __future__ import annotations

import http.client
import json
import os
import sys
import threading
from typing import Any, Optional

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from client_gui import ClientBridge
from file_store import MAX_FILE_BYTES
from protocol import DEFAULT_CERT_FILE, DEFAULT_HOST, DEFAULT_PORT, create_client_ssl_context
from qt_animations import (
    AmbientAuraFrame,
    EmojiBoardPopup,
    FluidSegmentedPill,
    FluidStack,
    LatencySparklineWidget,
    PulsingDot,
    ReactionBarPopup,
    animate_height_toggle,
    animate_toast_in,
    animate_width_toggle,
    fade_in,
    install_hover_shadow,
    install_press_spring,
    smooth_scroll_to_bottom,
)
from qt_theme import (
    asset_path,
    avatar_color,
    build_stylesheet,
    get_toast_style,
    load_3d_icon,
    load_3d_pixmap,
    load_logo_pixmap,
    palette,
)

QUICK_REACTIONS = ["👍", "❤️", "😂", "🔥", "😮", "😢", "👏", "🎉"]
EMOJIS = ["👍", "❤️", "🔥", "😂", "🎉", "👀", "✅", "❌", "🚀", "💻", "🔒", "⚡", "👏", "🙌"]


def _format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


class _ClientSignals(QObject):
    packet = Signal(dict)
    connect_done = Signal(str, int, dict)
    image_loaded = Signal(str, bytes)
    upload_progress = Signal(int, str)
    upload_finished = Signal(bool, str)
    download_finished = Signal(bool, str)


class ImagePreviewDialog(QDialog):
    """Native full-size image preview dialog with explicit Download button."""

    def __init__(
        self,
        pix: QPixmap,
        filename: str,
        on_download: Any,
        theme: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(filename)
        self.resize(780, 620)
        self.setStyleSheet(build_stylesheet(theme))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        img_lbl = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scaled = pix.scaled(740, 520, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        img_lbl.setPixmap(scaled)
        lay.addWidget(img_lbl, 1)

        bar = QHBoxLayout()
        bar.addWidget(QLabel(filename))
        bar.addStretch()
        dl_btn = QPushButton("Download")
        dl_btn.setObjectName("PrimaryBtn")
        dl_btn.clicked.connect(on_download)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        bar.addWidget(dl_btn)
        bar.addWidget(close_btn)
        lay.addLayout(bar)


class TlsInspectorDialog(QDialog):
    """Glass modal dialog inspecting live TLSv1.3 transport details and sparkline."""

    def __init__(
        self,
        tls_ver: str,
        cipher: str,
        endpoint: str,
        pkts: str,
        theme: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Connection & Encryption")
        self.setFixedWidth(440)
        self.setStyleSheet(build_stylesheet(theme))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        hdr.addWidget(PulsingDot(palette(theme)["green"], size=10))
        title = QLabel("Connection & Encryption")
        title.setStyleSheet("font-size: 16.5px; font-weight: 700;")
        hdr.addWidget(title)
        hdr.addStretch()
        lay.addLayout(hdr)

        for k, v, green in [
            ("Socket Transport", "TCP / IPv4 (SOCK_STREAM)", False),
            ("TLS Protocol", tls_ver, True),
            ("Cipher Suite", cipher, False),
            ("Remote Endpoint", endpoint, False),
            ("Packets Sent / Recv", pkts, False),
        ]:
            row = QFrame()
            row.setObjectName("Card")
            row.setFixedHeight(38)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(14, 0, 14, 0)
            kl = QLabel(k)
            kl.setObjectName("Secondary")
            vl = QLabel(v)
            vl.setStyleSheet(
                f'font-family: "Cascadia Code", monospace; font-size: 11.5px; font-weight: 600;'
                + (f" color: {palette(theme)['green']};" if green else "")
            )
            rl.addWidget(kl)
            rl.addStretch()
            rl.addWidget(vl)
            lay.addWidget(row)

        spark_box = QFrame()
        spark_box.setObjectName("Card")
        sl = QVBoxLayout(spark_box)
        sl.setContentsMargins(12, 10, 12, 10)
        sh = QHBoxLayout()
        s_lbl = QLabel("Live Socket Activity")
        s_lbl.setObjectName("Muted")
        s_lbl.setStyleSheet("font-size: 11px;")
        s_tag = QLabel(tls_ver)
        s_tag.setStyleSheet(f'font-family: "Cascadia Code", monospace; font-size: 11px; color: {palette(theme)["green"]};')
        sh.addWidget(s_lbl)
        sh.addStretch()
        sh.addWidget(s_tag)
        sl.addLayout(sh)
        self.spark = LatencySparklineWidget()
        sl.addWidget(self.spark)
        lay.addWidget(spark_box)

        import random
        self._timer = QTimer(self)
        self._timer.timeout.connect(lambda: self.spark.push_sample(random.uniform(11.0, 22.0)))
        self._timer.start(900)

        close_btn = QPushButton("Close")
        close_btn.setObjectName("PrimaryBtn")
        close_btn.clicked.connect(self.accept)
        lay.addWidget(close_btn)


class ClientWindow(QMainWindow):
    """Native PySide6 3-pane NetChat Desktop Client."""

    def __init__(self, bridge: ClientBridge) -> None:
        super().__init__()
        self.bridge = bridge
        self.theme = "dark"
        self.conv_filter = "all"
        self.connected = False
        self.is_admin_login = False
        self.nickname = ""
        self.is_admin = False
        self.current_room = "general"
        self.rooms: list[dict[str, Any]] = []
        self.users: list[dict[str, Any]] = []
        self.selected_user: Optional[str] = None
        self.unread: dict[str, int] = {}
        self.histories: dict[str, list[tuple[str, dict[str, Any], int]]] = {}
        self.global_events: list[tuple[str, dict[str, Any], int]] = []
        self.reactions: dict[str, dict[str, list[str]]] = {}
        self.seq = 0
        self.tx = 0
        self.rx = 0
        self.reply_target: Optional[dict[str, str]] = None
        self._msg_widgets: dict[str, dict[str, Any]] = {}
        self._image_pixmaps: dict[str, QPixmap] = {}
        self._image_targets: dict[str, list[QLabel]] = {}
        self._upload_cancel = threading.Event()
        self._uploading = False
        self._stop_listener = threading.Event()

        self.signals = _ClientSignals()
        self.signals.packet.connect(self._handle_packet)
        self.signals.connect_done.connect(self._on_connect_done)
        self.signals.image_loaded.connect(self._on_image_loaded)
        self.signals.upload_progress.connect(self._on_upload_progress)
        self.signals.upload_finished.connect(self._on_upload_finished)
        self.signals.download_finished.connect(self._on_download_finished)

        self.setWindowTitle("NetChat")
        self.setWindowIcon(QIcon(asset_path("logo.png")))
        self.resize(1240, 800)
        self.setMinimumSize(860, 580)
        self._build_ui()
        self.setStyleSheet(build_stylesheet(self.theme))

        self._sub_q = self.bridge.subscribe()
        self._listener_thread = threading.Thread(
            target=self._listen_bridge, name="QtClient-Sub", daemon=True
        )
        self._listener_thread.start()

    def _listen_bridge(self) -> None:
        while not self._stop_listener.is_set() and not self.bridge.shutdown_event.is_set():
            try:
                pkt = self._sub_q.get(timeout=0.35)
            except Exception:
                continue
            self.signals.packet.emit(pkt)

    def _build_ui(self) -> None:
        self.stack = FluidStack()
        self.setCentralWidget(self.stack)

        # ---------------- PAGE 0: SIGN-IN ----------------
        login_page = QWidget()
        lp_lay = QVBoxLayout(login_page)
        lp_lay.setContentsMargins(20, 20, 20, 20)
        lp_lay.addStretch()

        card = QFrame()
        card.setObjectName("LoginCard")
        card.setFixedWidth(440)
        install_hover_shadow(card, blur_idle=14.0, blur_hover=28.0)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(32, 32, 32, 32)
        card_lay.setSpacing(14)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(14)
        badge = QLabel("N")
        badge.setFixedSize(44, 44)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #3B82F6, stop:0.55 #2563EB, stop:1 #4338CA);"
            " color: #FFFFFF; font-weight: 800; font-size: 19px; border-radius: 22px;"
        )
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        h1 = QLabel("NetChat")
        h1.setStyleSheet("font-size: 22px; font-weight: 800; letter-spacing: -0.03em;")
        sub = QLabel("TLSv1.3 Encrypted Messenger")
        sub.setObjectName("Muted")
        sub.setStyleSheet("font-size: 12.5px;")
        title_col.addWidget(h1)
        title_col.addWidget(sub)
        brand_row.addWidget(badge)
        brand_row.addLayout(title_col)
        brand_row.addStretch()
        card_lay.addLayout(brand_row)

        net_grid = QGridLayout()
        net_grid.setSpacing(8)
        self.host_input = QLineEdit(DEFAULT_HOST)
        self.port_input = QLineEdit(str(DEFAULT_PORT))
        self.port_input.setFixedWidth(90)
        net_grid.addWidget(QLabel("Server host"), 0, 0)
        net_grid.addWidget(QLabel("Port"), 0, 1)
        net_grid.addWidget(self.host_input, 1, 0)
        net_grid.addWidget(self.port_input, 1, 1)
        card_lay.addLayout(net_grid)

        card_lay.addWidget(QLabel("Nickname"))
        self.nick_input = QLineEdit()
        self.nick_input.setPlaceholderText("Enter nickname (Arif for Admin)")
        self.nick_input.setMaxLength(20)
        self.nick_input.returnPressed.connect(self._do_connect)
        card_lay.addWidget(self.nick_input)

        self.role_seg = FluidSegmentedPill(
            ["Member", "Admin"],
            on_change=lambda i: self._set_login_admin(i == 1),
            theme=self.theme,
            height=36,
        )
        card_lay.addWidget(self.role_seg)

        self.pass_label = QLabel("Admin password")
        self.pass_input = QLineEdit()
        self.pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_input.setPlaceholderText("Admin password")
        self.pass_input.returnPressed.connect(self._do_connect)
        self.pass_label.hide()
        self.pass_input.hide()
        card_lay.addWidget(self.pass_label)
        card_lay.addWidget(self.pass_input)

        tls_row = QHBoxLayout()
        tls_row.setSpacing(8)
        shield_lbl = QLabel()
        shield_lbl.setFixedSize(18, 18)
        shield_pix = load_3d_pixmap("shield", 18)
        if not shield_pix.isNull():
            shield_lbl.setPixmap(shield_pix)
        self.tls_checkbox = QCheckBox("Encrypt connection with TLS / SSL")
        self.tls_checkbox.setChecked(True)
        tls_row.addWidget(shield_lbl)
        tls_row.addWidget(self.tls_checkbox, 1)
        card_lay.addLayout(tls_row)

        self.login_err = QLabel()
        self.login_err.setObjectName("ErrorBanner")
        self.login_err.setWordWrap(True)
        self.login_err.hide()
        card_lay.addWidget(self.login_err)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setObjectName("PrimaryBtn")
        self.connect_btn.setFixedHeight(40)
        install_press_spring(self.connect_btn)
        self.connect_btn.clicked.connect(self._do_connect)
        card_lay.addWidget(self.connect_btn)

        lp_lay.addWidget(card, alignment=Qt.AlignmentFlag.AlignCenter)
        lp_lay.addStretch()
        self.stack.addWidget(login_page)

        # ---------------- PAGE 1: OLED 2-PANE FLOATING GLASS WORKSPACE ----------------
        chat_page = QWidget()
        ws_lay = QHBoxLayout(chat_page)
        ws_lay.setContentsMargins(16, 16, 16, 16)
        ws_lay.setSpacing(14)

        # Left Floating Glass Sidebar (324px)
        self.sidebar_drawer = QFrame()
        self.sidebar_drawer.setObjectName("GlassPanel")
        self.sidebar_drawer.setFixedWidth(324)
        sb_lay = QVBoxLayout(self.sidebar_drawer)
        sb_lay.setContentsMargins(14, 16, 14, 14)
        sb_lay.setSpacing(10)

        sb_hdr = QWidget()
        sb_hdr.setObjectName("TransparentWrap")
        sh_lay = QHBoxLayout(sb_hdr)
        sh_lay.setContentsMargins(4, 0, 2, 4)
        sh_lay.setSpacing(10)
        sb_logo = QLabel("N")
        sb_logo.setFixedSize(42, 42)
        sb_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sb_logo.setStyleSheet(
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #3B82F6, stop:0.55 #2563EB, stop:1 #4338CA);"
            " color: #FFFFFF; font-weight: 800; font-size: 18px; border-radius: 21px;"
        )
        ws_title = QLabel("NetChat")
        ws_title.setStyleSheet("font-weight: 700; font-size: 16.5px; letter-spacing: -0.02em;")
        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(5)
        self.sidebar_dot = PulsingDot(palette(self.theme)["green"], size=8)
        self.endpoint_lbl = QLabel("TLSv1.3 · Encrypted")
        self.endpoint_lbl.setObjectName("Muted")
        self.endpoint_lbl.setStyleSheet('font-size: 11px; font-family: "Cascadia Code", monospace;')
        sub_row.addWidget(self.sidebar_dot)
        sub_row.addWidget(self.endpoint_lbl)
        sub_row.addStretch()
        sh_meta = QVBoxLayout()
        sh_meta.setSpacing(1)
        sh_meta.addWidget(ws_title)
        sh_meta.addLayout(sub_row)

        new_room_btn = QPushButton("+")
        new_room_btn.setObjectName("IconCircle")
        new_room_btn.setFixedSize(34, 34)
        new_room_btn.setToolTip("New Room")
        new_room_btn.clicked.connect(self._create_room_prompt)

        sh_lay.addWidget(sb_logo)
        sh_lay.addLayout(sh_meta, 1)
        sh_lay.addWidget(new_room_btn)
        sb_lay.addWidget(sb_hdr)

        self.conv_search = QLineEdit()
        self.conv_search.setPlaceholderText("Search rooms or people...")
        self.conv_search.textChanged.connect(self._render_conversations)
        sb_lay.addWidget(self.conv_search)

        self.conv_filter_seg = FluidSegmentedPill(
            ["All", "Rooms", "Direct"],
            on_change=lambda i: self._set_conv_filter(["all", "room", "direct"][i]),
            theme=self.theme,
            height=36,
        )
        sb_lay.addWidget(self.conv_filter_seg)

        self.conv_list = QListWidget()
        self.conv_list.setSpacing(4)
        self.conv_list.viewport().setObjectName("TransparentWrap")
        self.conv_list.setStyleSheet("background: transparent; border: none;")
        self.conv_list.itemClicked.connect(self._on_conv_clicked)
        sb_lay.addWidget(self.conv_list, 1)

        user_foot = QFrame()
        user_foot.setObjectName("ProfileDock")
        user_foot.setFixedHeight(58)
        uf_lay = QHBoxLayout(user_foot)
        uf_lay.setContentsMargins(12, 8, 10, 8)
        uf_lay.setSpacing(10)
        self.my_avatar_lbl = QLabel("U")
        self.my_avatar_lbl.setFixedSize(36, 36)
        self.my_avatar_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.my_nick_lbl = QLabel("User")
        self.my_nick_lbl.setStyleSheet("font-weight: 700; font-size: 13.5px;")
        self.my_role_lbl = QLabel("Member · Online")
        self.my_role_lbl.setObjectName("Muted")
        self.my_role_lbl.setStyleSheet("font-size: 11px;")
        um_col = QVBoxLayout()
        um_col.setSpacing(1)
        um_col.addWidget(self.my_nick_lbl)
        um_col.addWidget(self.my_role_lbl)
        disc_btn = QPushButton("⎋")
        disc_btn.setObjectName("IconCircle")
        disc_btn.setFixedSize(34, 34)
        disc_btn.setToolTip("Disconnect")
        disc_btn.clicked.connect(self._do_disconnect)
        uf_lay.addWidget(self.my_avatar_lbl)
        uf_lay.addLayout(um_col, 1)
        uf_lay.addWidget(disc_btn)
        sb_lay.addWidget(user_foot)
        ws_lay.addWidget(self.sidebar_drawer)

        # Right Floating Glass Viewport with Ambient Aura (Chat Main + Slide-Over Members Drawer)
        self.viewport_frame = AmbientAuraFrame(theme=self.theme, radius=26.0)
        vp_lay = QHBoxLayout(self.viewport_frame)
        vp_lay.setContentsMargins(0, 0, 0, 0)
        vp_lay.setSpacing(0)

        stage = QWidget()
        stage.setObjectName("TransparentWrap")
        st_lay = QVBoxLayout(stage)
        st_lay.setContentsMargins(0, 0, 0, 0)
        st_lay.setSpacing(0)

        stage_hdr = QFrame()
        stage_hdr.setObjectName("StageHeader")
        stage_hdr.setFixedHeight(66)
        self._stage_hdr = stage_hdr
        sh = QHBoxLayout(stage_hdr)
        sh.setContentsMargins(20, 10, 20, 10)
        sh.setSpacing(12)
        room_sq = QLabel("#")
        room_sq.setObjectName("RoomSquircle")
        room_sq.setFixedSize(40, 40)
        room_sq.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title_top = QHBoxLayout()
        title_top.setSpacing(8)
        self.room_title_lbl = QLabel("#general")
        self.room_title_lbl.setStyleSheet("font-size: 16.5px; font-weight: 700; letter-spacing: -0.02em;")
        self.tls_pill_btn = QPushButton("TLSv1.3")
        self.tls_pill_btn.setObjectName("TlsPill")
        self.tls_pill_btn.setFixedHeight(26)
        self.tls_pill_btn.clicked.connect(self._open_tls_inspector)
        title_top.addWidget(self.room_title_lbl)
        title_top.addWidget(self.tls_pill_btn)
        title_top.addStretch()

        self.room_count_lbl = QLabel("0 members active · Encrypted socket")
        self.room_count_lbl.setObjectName("Muted")
        self.room_count_lbl.setStyleSheet("font-size: 11.5px;")
        hdr_meta = QVBoxLayout()
        hdr_meta.setSpacing(1)
        hdr_meta.addLayout(title_top)
        hdr_meta.addWidget(self.room_count_lbl)

        self.search_toggle_btn = QPushButton("⌕")
        self.search_toggle_btn.setObjectName("IconCircle")
        self.search_toggle_btn.setFixedSize(34, 34)
        self.search_toggle_btn.setToolTip("Search messages")
        self.search_toggle_btn.clicked.connect(self._toggle_search)

        self.hdr_announce_btn = QPushButton("Announce")
        self.hdr_announce_btn.setFixedHeight(34)
        self.hdr_announce_btn.hide()
        self.hdr_announce_btn.clicked.connect(self._announce_prompt)

        self.members_pill_btn = QPushButton("Members · 0")
        self.members_pill_btn.setObjectName("MembersPill")
        self.members_pill_btn.setFixedHeight(34)
        self.members_pill_btn.setProperty("active", False)
        self.members_pill_btn.clicked.connect(self._toggle_right_panel)

        sh.addWidget(room_sq)
        sh.addLayout(hdr_meta, 1)
        sh.addWidget(self.search_toggle_btn)
        sh.addWidget(self.hdr_announce_btn)
        sh.addWidget(self.members_pill_btn)
        st_lay.addWidget(stage_hdr)

        self.search_strip = QFrame()
        self.search_strip.hide()
        ss_lay = QHBoxLayout(self.search_strip)
        ss_lay.setContentsMargins(20, 6, 20, 6)
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Filter messages in this channel...")
        self.search_in.textChanged.connect(self._render_feed)
        ss_close = QPushButton("Close")
        ss_close.clicked.connect(self._toggle_search)
        ss_lay.addWidget(self.search_in, 1)
        ss_lay.addWidget(ss_close)
        st_lay.addWidget(self.search_strip)

        # Centered Amber Announcement Pill
        self.announce_wrap = QWidget()
        self.announce_wrap.setObjectName("TransparentWrap")
        self.announce_wrap.hide()
        aw_lay = QHBoxLayout(self.announce_wrap)
        aw_lay.setContentsMargins(18, 10, 18, 2)
        aw_lay.addStretch()
        ann_pill = QFrame()
        ann_pill.setObjectName("AnnouncePill")
        ann_pill.setFixedHeight(32)
        ap_lay = QHBoxLayout(ann_pill)
        ap_lay.setContentsMargins(14, 6, 10, 6)
        ap_lay.setSpacing(8)
        self.announce_banner_lbl = QLabel("Announcement")
        self.announce_banner_lbl.setStyleSheet("font-size: 12px; font-weight: 600;")
        ann_close = QPushButton("×")
        ann_close.setObjectName("ActionCircleSm")
        ann_close.setFixedSize(20, 20)
        ann_close.clicked.connect(self.announce_wrap.hide)
        ap_lay.addWidget(QLabel("✨"))
        ap_lay.addWidget(self.announce_banner_lbl)
        ap_lay.addWidget(ann_close)
        aw_lay.addWidget(ann_pill)
        aw_lay.addStretch()
        st_lay.addWidget(self.announce_wrap)

        self.feed_scroll = QScrollArea()
        self.feed_scroll.setWidgetResizable(True)
        self.feed_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.feed_scroll.viewport().setObjectName("TransparentWrap")
        self.feed_container = QWidget()
        self.feed_container.setObjectName("TransparentWrap")
        self.feed_layout = QVBoxLayout(self.feed_container)
        self.feed_layout.setContentsMargins(20, 14, 20, 14)
        self.feed_layout.setSpacing(4)
        self.feed_layout.addStretch()
        self.feed_scroll.setWidget(self.feed_container)
        st_lay.addWidget(self.feed_scroll, 1)

        # Toast banner label
        self.toast_lbl = QLabel()
        self.toast_lbl.hide()
        self.toast_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        st_lay.addWidget(self.toast_lbl)

        # Composer area
        comp_wrap = QWidget()
        cw_lay = QVBoxLayout(comp_wrap)
        cw_lay.setContentsMargins(18, 6, 18, 14)
        cw_lay.setSpacing(6)

        self.reply_bar = QFrame()
        self.reply_bar.setObjectName("FileCard")
        self.reply_bar.hide()
        rb_lay = QHBoxLayout(self.reply_bar)
        rb_lay.setContentsMargins(10, 4, 10, 4)
        self.reply_lbl = QLabel("Replying")
        self.reply_lbl.setObjectName("Secondary")
        rc_btn = QPushButton("×")
        rc_btn.setObjectName("IconCircleSm")
        rc_btn.setFixedSize(24, 24)
        rc_btn.clicked.connect(self._clear_reply)
        rb_lay.addWidget(self.reply_lbl, 1)
        rb_lay.addWidget(rc_btn)
        cw_lay.addWidget(self.reply_bar)

        self.upload_bar = QFrame()
        self.upload_bar.setObjectName("FileCard")
        self.upload_bar.hide()
        ub_lay = QHBoxLayout(self.upload_bar)
        ub_lay.setContentsMargins(10, 6, 10, 6)
        self.upload_lbl = QLabel("Uploading...")
        self.upload_prog = QProgressBar()
        self.upload_pct_lbl = QLabel("0%")
        uc_btn = QPushButton("×")
        uc_btn.setObjectName("IconCircleSm")
        uc_btn.setFixedSize(24, 24)
        uc_btn.clicked.connect(lambda: self._upload_cancel.set())
        ub_lay.addWidget(self.upload_lbl)
        ub_lay.addWidget(self.upload_prog, 1)
        ub_lay.addWidget(self.upload_pct_lbl)
        ub_lay.addWidget(uc_btn)
        cw_lay.addWidget(self.upload_bar)

        comp_box = QFrame()
        comp_box.setObjectName("ComposerPill")
        cb_lay = QHBoxLayout(comp_box)
        cb_lay.setContentsMargins(10, 6, 8, 6)
        cb_lay.setSpacing(6)
        self.attach_btn = QPushButton("+")
        self.attach_btn.setObjectName("IconCircle")
        self.attach_btn.setFixedSize(36, 36)
        self.attach_btn.setStyleSheet("font-size: 18px; font-weight: 700;")
        self.attach_btn.setToolTip("Attach file, photo, or video (max 300 MB)")
        self.attach_btn.clicked.connect(self._choose_file)
        self.msg_input = QLineEdit()
        self.msg_input.setObjectName("ComposerInput")
        self.msg_input.setPlaceholderText("Message #general...")
        self.msg_input.returnPressed.connect(self._send_chat)
        self.emoji_btn = QPushButton("☺")
        self.emoji_btn.setObjectName("IconCircle")
        self.emoji_btn.setFixedSize(36, 36)
        self.emoji_btn.setStyleSheet("font-size: 17px;")
        self.emoji_btn.setToolTip("Emoji board")
        self.emoji_btn.clicked.connect(self._show_emoji_menu)
        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("PrimaryBtn")
        self.send_btn.setFixedHeight(38)
        install_press_spring(self.send_btn)
        self.send_btn.clicked.connect(self._send_chat)
        cb_lay.addWidget(self.attach_btn)
        cb_lay.addWidget(self.msg_input, 1)
        cb_lay.addWidget(self.emoji_btn)
        cb_lay.addWidget(self.send_btn)
        cw_lay.addWidget(comp_box)
        st_lay.addWidget(comp_wrap)
        vp_lay.addWidget(stage, 1)

        # Collapsible Slide-Over Right Members & TLS Panel (hidden until Members/TLS clicked)
        self.right_panel = QFrame()
        self.right_panel.setObjectName("RightPanel")
        self.right_panel.setFixedWidth(284)
        self.right_panel.hide()
        rp_lay = QVBoxLayout(self.right_panel)
        rp_lay.setContentsMargins(12, 12, 12, 14)
        rp_lay.setSpacing(10)

        rp_hdr = QHBoxLayout()
        rp_hdr.setSpacing(6)
        self.right_seg = FluidSegmentedPill(
            ["Members", "TLS Info"],
            on_change=lambda i: self.right_stack.slide_to(i),
            theme=self.theme,
            height=34,
        )
        close_rp = QPushButton("×")
        close_rp.setObjectName("IconCircle")
        close_rp.setFixedSize(30, 30)
        close_rp.clicked.connect(self._toggle_right_panel)
        rp_hdr.addWidget(self.right_seg, 1)
        rp_hdr.addWidget(close_rp)
        rp_lay.addLayout(rp_hdr)

        self.right_stack = FluidStack()
        mem_tab = QWidget()
        mt_lay = QVBoxLayout(mem_tab)
        mt_lay.setContentsMargins(2, 4, 2, 2)
        mt_lay.setSpacing(6)
        self.members_list = QListWidget()
        self.members_list.viewport().setObjectName("TransparentWrap")
        self.members_list.itemClicked.connect(self._on_member_clicked)
        self.members_list.itemDoubleClicked.connect(self._on_member_dblclicked)
        mt_lay.addWidget(self.members_list, 1)

        self.dm_btn = QPushButton("Message")
        self.dm_btn.setObjectName("PrimaryBtn")
        install_press_spring(self.dm_btn)
        self.dm_btn.clicked.connect(self._dm_selected)
        mt_lay.addWidget(self.dm_btn)

        self.admin_dock = QWidget()
        ad_lay = QVBoxLayout(self.admin_dock)
        ad_lay.setContentsMargins(0, 4, 0, 0)
        ad_lay.setSpacing(6)
        ad_grid = QGridLayout()
        ad_grid.setSpacing(6)
        self.mute_btn = QPushButton("Mute")
        self.kick_btn = QPushButton("Kick")
        self.ban_btn = QPushButton("Ban")
        self.ban_btn.setObjectName("DangerBtn")
        unban_btn = QPushButton("Unban...")
        self.mute_btn.clicked.connect(self._mute_selected)
        self.kick_btn.clicked.connect(lambda: self._mod_action("kick"))
        self.ban_btn.clicked.connect(lambda: self._mod_action("ban"))
        unban_btn.clicked.connect(self._unban_prompt)
        ad_grid.addWidget(self.mute_btn, 0, 0)
        ad_grid.addWidget(self.kick_btn, 0, 1)
        ad_grid.addWidget(self.ban_btn, 1, 0)
        ad_grid.addWidget(unban_btn, 1, 1)
        ad_lay.addLayout(ad_grid)
        ann_btn = QPushButton("Global Announcement")
        ann_btn.clicked.connect(self._announce_prompt)
        ad_lay.addWidget(ann_btn)
        self.admin_dock.hide()
        mt_lay.addWidget(self.admin_dock)

        conn_tab = QWidget()
        ct_lay = QVBoxLayout(conn_tab)
        ct_lay.setContentsMargins(4, 6, 4, 6)
        ct_lay.setSpacing(8)
        self.kv_tls = self._add_kv_card(ct_lay, "TLS Protocol", "TLSv1.3")
        self.kv_cipher = self._add_kv_card(ct_lay, "Cipher Suite", "—")
        self.kv_endpoint = self._add_kv_card(ct_lay, "Remote Endpoint", "127.0.0.1:55555")
        self.kv_pkts = self._add_kv_card(ct_lay, "Packets Sent / Received", "0 / 0")
        ct_lay.addStretch()

        self.right_stack.addWidget(mem_tab)
        self.right_stack.addWidget(conn_tab)
        rp_lay.addWidget(self.right_stack, 1)
        vp_lay.addWidget(self.right_panel)
        ws_lay.addWidget(self.viewport_frame, 1)

        self.stack.addWidget(chat_page)

    def _add_kv_card(self, parent_lay: QVBoxLayout, label: str, initial: str) -> QLabel:
        card = QFrame()
        card.setObjectName("Card")
        install_hover_shadow(card, blur_idle=8.0, blur_hover=20.0)
        l = QVBoxLayout(card)
        l.setContentsMargins(10, 8, 10, 8)
        l.setSpacing(2)
        cap = QLabel(label)
        cap.setObjectName("Muted")
        cap.setStyleSheet("font-size: 11px;")
        val = QLabel(initial)
        val.setWordWrap(True)
        val.setStyleSheet('font-family: "Cascadia Code", monospace; font-size: 12px; font-weight: 600;')
        l.addWidget(cap)
        l.addWidget(val)
        parent_lay.addWidget(card)
        return val

    def _set_login_admin(self, val: bool) -> None:
        self.is_admin_login = val
        if self.role_seg.current_index() != (1 if val else 0):
            self.role_seg.set_index(1 if val else 0, animate=True, notify=False)
        self.pass_label.setVisible(val)
        self.pass_input.setVisible(val)
        if val:
            self.pass_input.setFocus()

    def _show_login(self, err: str = "") -> None:
        self.connected = False
        self.stack.slide_to(0, direction=-1, duration=280)
        self.connect_btn.setEnabled(True)
        self.connect_btn.setText("Connect")
        if err:
            self.login_err.setText(err)
            self.login_err.show()
        else:
            self.login_err.hide()

    def _do_connect(self) -> None:
        host = self.host_input.text().strip()
        nick = self.nick_input.text().strip()
        try:
            port = int(self.port_input.text().strip())
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            self._show_login("Enter a valid host and port (1-65535).")
            return
        if not nick:
            self._show_login("Enter a valid nickname.")
            return

        self.login_err.hide()
        self.connect_btn.setEnabled(False)
        self.connect_btn.setText("Connecting...")
        pw = self.pass_input.text()
        use_tls = self.tls_checkbox.isChecked()
        is_adm = self.is_admin_login

        def _worker() -> None:
            res = self.bridge.connect(host, port, nick, is_adm, pw, use_tls=use_tls)
            self.signals.connect_done.emit(host, port, res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_connect_done(self, host: str, port: int, res: dict[str, Any]) -> None:
        if not res.get("ok"):
            self._show_login(str(res.get("reason") or "Connection failed."))
            return
        pkt = res.get("data") or {}
        self.connected = True
        self.nickname = str(pkt.get("nickname", ""))
        self.is_admin = bool(pkt.get("is_admin", False))
        self.current_room = str(pkt.get("room") or "general")
        self.rooms = list(pkt.get("rooms") or [])
        self.users = list(pkt.get("users") or [])
        self.selected_user = None
        self.unread = {}
        self.histories = {}
        self.global_events = []
        self.reactions = {}
        self.seq = 0
        self.tx = 1
        self.rx = 1

        self.endpoint_lbl.setText(f"{host}:{port}")
        self.my_nick_lbl.setText(self.nickname)
        self.my_role_lbl.setText("Admin · Online" if self.is_admin else "Member · Online")
        bg = "#b45309" if self.is_admin else avatar_color(self.nickname)
        self.my_avatar_lbl.setText(self.nickname[:2].upper())
        self.my_avatar_lbl.setStyleSheet(f"background: {bg}; color: #fff; border-radius: 18px; font-weight: 700;")

        tls_meta = pkt.get("tls")
        tls_ver = tls_meta.get("version") if tls_meta else "Plain TCP"
        cipher = f"{tls_meta['cipher']} ({tls_meta['bits']}-bit)" if tls_meta else "None"
        self.tls_pill_btn.setText(str(tls_ver))
        self.tls_pill_btn.setObjectName("TlsPill" if tls_meta else "WarnBtn")
        self.tls_pill_btn.style().unpolish(self.tls_pill_btn)
        self.tls_pill_btn.style().polish(self.tls_pill_btn)
        self.kv_tls.setText(str(tls_ver))
        self.kv_cipher.setText(cipher)
        self.kv_endpoint.setText(f"{host}:{port}")
        self.kv_pkts.setText(f"{self.tx} / {self.rx}")
        p = palette(self.theme)
        self.sidebar_dot.set_color(p["green"] if tls_meta else p["amber"], pulsing=True)

        self.admin_dock.setVisible(self.is_admin)
        self.hdr_announce_btn.setVisible(self.is_admin)

        self._hydrate_history(self.current_room, pkt.get("history") or [])
        anns = [a for a in (pkt.get("announcements") or []) if a]
        for ann in anns:
            self.seq += 1
            self.global_events.append(("announcement", ann, self.seq))
        if anns and anns[-1].get("text"):
            self._set_announcement_banner(str(anns[-1]["text"]))
        else:
            self.announce_wrap.hide()

        self._push_entry(
            self.current_room,
            "system",
            {"text": f"Joined #{self.current_room} ({tls_ver}).", "timestamp": pkt.get("timestamp", "")},
            append_ui=False,
        )
        self._render_rooms()
        self._render_members()
        self._render_feed()
        self.stack.slide_to(1, direction=1, duration=300)
        self.msg_input.setFocus()

    def _hydrate_history(self, room: str, items: list[dict[str, Any]]) -> None:
        if not room or not items:
            return
        hist = self.histories.setdefault(room, [])
        seen = {it[1].get("msg_id") for it in hist if it[1].get("msg_id")}
        for item in items:
            mid = item.get("msg_id")
            if mid and item.get("reactions"):
                self.reactions[mid] = item["reactions"]
            if mid and mid in seen:
                continue
            if mid:
                seen.add(mid)
            self.seq += 1
            hist.append(("file" if item.get("type") == "file" else "chat", item, self.seq))

    def _handle_packet(self, pkt: dict[str, Any]) -> None:
        if not self.connected:
            return
        self.rx += 1
        self.kv_pkts.setText(f"{self.tx} / {self.rx}")
        t = pkt.get("type")

        if t == "state_update":
            self.rooms = list(pkt.get("rooms") or self.rooms)
            self.users = list(pkt.get("users") or self.users)
            self._render_rooms()
            self._render_members()
        elif t == "room_changed":
            self.current_room = str(pkt.get("room") or "general")
            self.unread[self.current_room] = 0
            self.rooms = list(pkt.get("rooms") or self.rooms)
            self.users = list(pkt.get("users") or self.users)
            self.selected_user = None
            self._hydrate_history(self.current_room, pkt.get("history") or [])
            self._render_rooms()
            self._render_members()
            self._render_feed()
        elif t == "role_changed":
            self.is_admin = bool(pkt.get("is_admin"))
            self.my_role_lbl.setText("Admin · Online" if self.is_admin else "Member · Online")
            bg = "#b45309" if self.is_admin else avatar_color(self.nickname)
            self.my_avatar_lbl.setStyleSheet(f"background: {bg}; color: #fff; border-radius: 18px; font-weight: 700;")
            self.admin_dock.setVisible(self.is_admin)
            self.hdr_announce_btn.setVisible(self.is_admin)
            self._update_member_action_buttons()
            self._show_toast(str(pkt.get("text") or "Role updated."))
        elif t == "chat":
            self._push_entry(str(pkt.get("room") or self.current_room), "chat", pkt)
        elif t == "file":
            self._push_entry(str(pkt.get("room") or self.current_room), "file", pkt)
        elif t == "reaction_update":
            mid = pkt.get("msg_id")
            if mid:
                self.reactions[mid] = pkt.get("reactions") or {}
                if not pkt.get("room") or pkt.get("room") == self.current_room:
                    self._refresh_reactions_ui(mid)
        elif t == "system":
            self._push_entry(str(pkt.get("room") or self.current_room), "system", pkt)
        elif t == "dm":
            if pkt.get("sender") != self.nickname:
                self._show_toast(f"DM from {pkt.get('sender')}")
            self.seq += 1
            self.global_events.append(("dm", pkt, self.seq))
            self._append_widget("dm", pkt)
        elif t == "announcement":
            self._show_toast(f"Announcement: {pkt.get('text')}")
            self._set_announcement_banner(str(pkt.get("text") or ""))
            self.seq += 1
            self.global_events.append(("announcement", pkt, self.seq))
            self._append_widget("announcement", pkt)
        elif t == "error":
            self._push_entry(self.current_room, "error", pkt)
        elif t in ("kicked", "banned"):
            title = "Banned" if t == "banned" else "Kicked"
            self._show_login(f"{title}: {pkt.get('reason') or 'Disconnected by admin.'}")
        elif t == "_disconnected":
            self._show_login("Disconnected from server.")

    def _send_packet(self, payload: dict[str, Any]) -> None:
        self.tx += 1
        self.kv_pkts.setText(f"{self.tx} / {self.rx}")
        res = self.bridge.send(payload)
        if not res.get("ok"):
            self._show_toast(str(res.get("reason") or "Send failed"), err=True)

    def _push_entry(self, room: str, kind: str, data: dict[str, Any], append_ui: bool = True) -> None:
        self.seq += 1
        self.histories.setdefault(room, []).append((kind, data, self.seq))
        if room == self.current_room:
            if append_ui:
                self._append_widget(kind, data)
        elif kind in ("chat", "file"):
            self.unread[room] = self.unread.get(room, 0) + 1
            self._render_rooms()

    def _set_conv_filter(self, key: str) -> None:
        self.conv_filter = key
        self._render_conversations()

    def _render_rooms(self) -> None:
        self._render_conversations()

    def _set_announcement_banner(self, text: str) -> None:
        if not text:
            self.announce_wrap.hide()
            return
        self.announce_banner_lbl.setText(f"Announcement: {text}")
        self.announce_wrap.show()

    def _open_tls_inspector(self) -> None:
        dlg = TlsInspectorDialog(
            self.kv_tls.text(),
            self.kv_cipher.text(),
            self.kv_endpoint.text(),
            self.kv_pkts.text(),
            self.theme,
            self,
        )
        dlg.exec()

    def _render_conversations(self) -> None:
        self.conv_list.clear()
        q = self.conv_search.text().strip().lower() if hasattr(self, "conv_search") else ""
        p = palette(self.theme)

        if self.conv_filter in ("all", "room"):
            for r in self.rooms:
                name = str(r["name"])
                if q and q not in name.lower():
                    continue
                active = name == self.current_room
                unread = 0 if active else self.unread.get(name, 0)
                hist = self.histories.get(name) or []
                preview_txt = f"{r['count']} {'member' if r['count'] == 1 else 'members'} in room"
                for k, d, _s in reversed(hist):
                    if k == "chat":
                        preview_txt = f"{d.get('sender', '?')}: {d.get('text', '')}"
                        break
                    if k == "file":
                        preview_txt = f"{d.get('sender', '?')}: {d.get('filename', 'file')}"
                        break

                card = QFrame()
                card.setObjectName("ConvCard")
                card.setProperty("active", active)
                card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                cl = QHBoxLayout(card)
                cl.setContentsMargins(10, 8, 10, 8)
                cl.setSpacing(10)

                sq = QLabel("#")
                sq.setFixedSize(40, 40)
                sq.setAlignment(Qt.AlignmentFlag.AlignCenter)
                if active:
                    sq.setStyleSheet(
                        "background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #3B82F6, stop:1 #2563EB); "
                        "color: #FFFFFF; border-radius: 20px; font-weight: 800; font-size: 17px;"
                    )
                else:
                    sq.setStyleSheet(
                        f"background: {p['bg_surface']}; border: 1px solid {p['border']}; "
                        f"color: {p['text_secondary']}; border-radius: 20px; font-weight: 700; font-size: 17px;"
                    )

                meta = QVBoxLayout()
                meta.setSpacing(2)
                nm = QLabel(f"#{name}")
                nm.setStyleSheet(f"font-weight: 700; font-size: 13.5px; color: {p['text_primary']};")
                pv = QLabel(preview_txt[:34] + ("…" if len(preview_txt) > 34 else ""))
                pv.setStyleSheet(f"font-size: 11.5px; color: {p['text_secondary']};")
                meta.addWidget(nm)
                meta.addWidget(pv)

                badge = QLabel(str(unread if unread > 0 else r["count"]))
                badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
                badge.setFixedSize(22, 22)
                if unread > 0:
                    badge.setStyleSheet(
                        "background: #2563EB; color: #FFFFFF; border-radius: 11px; font-size: 11px; font-weight: 700;"
                    )
                else:
                    badge.setStyleSheet(
                        f"background: {p['bg_surface']}; border: 1px solid {p['border']}; "
                        f"color: {p['text_muted']}; border-radius: 11px; font-size: 11px; font-weight: 600;"
                    )

                cl.addWidget(sq)
                cl.addLayout(meta, 1)
                cl.addWidget(badge)

                it = QListWidgetItem()
                it.setSizeHint(QSize(0, 62))
                it.setData(Qt.ItemDataRole.UserRole, ("room", name))
                self.conv_list.addItem(it)
                self.conv_list.setItemWidget(it, card)
                if active:
                    self.conv_list.setCurrentItem(it)

        if self.conv_filter in ("all", "direct"):
            for u in self.users:
                nick = str(u["nickname"])
                if nick == self.nickname or (q and q not in nick.lower()):
                    continue
                is_adm = bool(u.get("is_admin"))
                is_muted = bool(u.get("is_muted"))

                card = QFrame()
                card.setObjectName("ConvCard")
                card.setProperty("active", False)
                card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                cl = QHBoxLayout(card)
                cl.setContentsMargins(10, 8, 10, 8)
                cl.setSpacing(10)

                av = QLabel(nick[:2].upper())
                av.setFixedSize(40, 40)
                av.setAlignment(Qt.AlignmentFlag.AlignCenter)
                bg = "#D97706" if is_adm else avatar_color(nick)
                av.setStyleSheet(f"background: {bg}; color: #FFFFFF; border-radius: 20px; font-weight: 700; font-size: 13px;")

                meta = QVBoxLayout()
                meta.setSpacing(2)
                nm = QLabel(nick)
                nm.setStyleSheet(f"font-weight: 700; font-size: 13.5px; color: {p['text_primary']};")
                sub = "Muted" if is_muted else ("Admin · Tap to DM" if is_adm else "Online · Tap to DM")
                pv = QLabel(sub)
                pv.setStyleSheet(f"font-size: 11.5px; color: {p['red'] if is_muted else p['text_secondary']};")
                meta.addWidget(nm)
                meta.addWidget(pv)

                dot = PulsingDot(p["red"] if is_muted else p["green"], size=10)
                if is_muted:
                    dot.set_color(p["red"], pulsing=False)

                cl.addWidget(av)
                cl.addLayout(meta, 1)
                cl.addWidget(dot)

                it = QListWidgetItem()
                it.setSizeHint(QSize(0, 62))
                it.setData(Qt.ItemDataRole.UserRole, ("dm", nick))
                self.conv_list.addItem(it)
                self.conv_list.setItemWidget(it, card)

        self.room_title_lbl.setText(f"#{self.current_room}")
        cnt = len(self.users)
        self.room_count_lbl.setText(f"{cnt} {'member' if cnt == 1 else 'members'} active · Encrypted socket")
        self.members_pill_btn.setText(f"Members · {cnt}")
        self.msg_input.setPlaceholderText(f"Message #{self.current_room}...")

    def _render_members(self) -> None:
        self._render_conversations()
        self.members_list.clear()
        p = palette(self.theme)
        for u in self.users:
            nick = str(u["nickname"])
            is_adm = bool(u.get("is_admin"))
            is_muted = bool(u.get("is_muted"))
            sel = self.selected_user == nick

            card = QFrame()
            card.setObjectName("MemberCard")
            card.setProperty("selected", sel)
            card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            ml = QHBoxLayout(card)
            ml.setContentsMargins(8, 6, 8, 6)
            ml.setSpacing(10)

            av = QLabel(nick[:2].upper())
            av.setFixedSize(32, 32)
            av.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bg = "#D97706" if is_adm else avatar_color(nick)
            av.setStyleSheet(f"background: {bg}; color: #FFFFFF; border-radius: 16px; font-weight: 700; font-size: 11px;")

            meta = QVBoxLayout()
            meta.setSpacing(1)
            suffix = " (you)" if nick == self.nickname else ""
            nm = QLabel(f"{nick}{suffix}")
            nm.setStyleSheet(f"font-weight: 600; font-size: 13px; color: {p['text_primary']};")
            role = "Muted" if is_muted else ("Admin" if is_adm else "Online")
            role_col = p["red"] if is_muted else (p["amber"] if is_adm else p["green"])
            rl = QLabel(role)
            rl.setStyleSheet(f"font-size: 11px; color: {role_col}; font-weight: 600;")
            meta.addWidget(nm)
            meta.addWidget(rl)

            ml.addWidget(av)
            ml.addLayout(meta, 1)

            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 50))
            it.setData(Qt.ItemDataRole.UserRole, nick)
            self.members_list.addItem(it)
            self.members_list.setItemWidget(it, card)
            if sel:
                self.members_list.setCurrentItem(it)
        self._update_member_action_buttons()

    def _update_member_action_buttons(self) -> None:
        if self.selected_user and not any(u["nickname"] == self.selected_user for u in self.users):
            self.selected_user = None
        target = next((u for u in self.users if u["nickname"] == self.selected_user), None)
        can_act = bool(target and target["nickname"] != self.nickname)
        self.dm_btn.setEnabled(can_act)
        self.dm_btn.setText(f"Message {target['nickname']}" if can_act else "Message")
        is_muted = bool(can_act and target and target.get("is_muted"))
        self.mute_btn.setEnabled(can_act)
        self.mute_btn.setText("Unmute" if is_muted else "Mute")
        self.mute_btn.setObjectName("WarnBtn" if is_muted else "")
        self.mute_btn.style().unpolish(self.mute_btn)
        self.mute_btn.style().polish(self.mute_btn)
        self.kick_btn.setEnabled(can_act)
        self.ban_btn.setEnabled(can_act)

    def _render_feed(self) -> None:
        self._msg_widgets.clear()
        while self.feed_layout.count() > 1:
            it = self.feed_layout.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()

        intro = QLabel(f"🔒 TLSv1.3 Encrypted · #{self.current_room}")
        intro.setObjectName("Muted")
        intro.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro.setStyleSheet("font-size: 11.5px; padding: 8px 0 6px;")
        self.feed_layout.insertWidget(0, intro)

        q = self.search_in.text().strip().lower()
        merged = sorted(
            [*(self.histories.get(self.current_room) or []), *self.global_events],
            key=lambda x: x[2],
        )
        for kind, data, _seq in merged:
            if q:
                hay = f"{data.get('text', '')} {data.get('caption', '')} {data.get('filename', '')} {data.get('sender', '')}".lower()
                if q not in hay:
                    continue
            self._append_widget(kind, data, auto_scroll=False)
        QTimer.singleShot(0, self._scroll_bottom)

    def _scroll_bottom(self, animate: bool = False) -> None:
        if animate:
            smooth_scroll_to_bottom(self.feed_scroll, 300)
            return
        sb = self.feed_scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _append_widget(self, kind: str, data: dict[str, Any], auto_scroll: bool = True) -> None:
        ts = str(data.get("timestamp") or "")
        idx = max(0, self.feed_layout.count() - 1)

        if kind in ("chat", "file"):
            sender = str(data.get("sender") or "?")
            is_adm = bool(data.get("is_admin"))
            is_self = sender == self.nickname
            msg_id = str(data.get("msg_id") or "")

            p = palette(self.theme)
            row_wrap = QWidget()
            row_wrap.setObjectName("TransparentWrap")
            rl = QHBoxLayout(row_wrap)
            rl.setContentsMargins(0, 4, 0, 4)
            rl.setSpacing(10)

            msg_col = QVBoxLayout()
            msg_col.setSpacing(4)
            if not is_self:
                sline = QHBoxLayout()
                sline.setContentsMargins(4, 0, 0, 0)
                sline.setSpacing(6)
                auth = QLabel(sender)
                auth_col = p["amber"] if is_adm else p["text_primary"]
                auth.setStyleSheet(f"font-weight: 600; font-size: 12px; color: {auth_col};")
                sline.addWidget(auth)
                if is_adm:
                    adm_lbl = QLabel("Admin")
                    adm_lbl.setStyleSheet(f"color: {p['amber']}; font-size: 10.5px; font-weight: 700;")
                    sline.addWidget(adm_lbl)
                ts_lbl = QLabel(ts)
                ts_lbl.setStyleSheet(f'font-size: 11px; font-family: "Cascadia Code", monospace; color: {p["text_muted"]};')
                sline.addWidget(ts_lbl)
                if msg_id:
                    rb = QPushButton("☺")
                    rb.setObjectName("ActionCircleSm")
                    rb.setFixedSize(22, 22)
                    rb.setToolTip("React")
                    rb.clicked.connect(lambda _=False, m=msg_id, b=rb: self._open_react_menu(m, b))
                    sline.addWidget(rb)
                if kind == "chat":
                    rep = QPushButton("↩")
                    rep.setObjectName("ActionCircleSm")
                    rep.setFixedSize(22, 22)
                    rep.setToolTip("Reply")
                    rep.clicked.connect(lambda _=False, s=sender, tx=str(data.get("text", "")): self._set_reply(s, tx))
                    sline.addWidget(rep)
                sline.addStretch()
                msg_col.addLayout(sline)

            card = QFrame()
            card.setObjectName("BubbleOut" if is_self else "BubbleIn")
            card.setMaximumWidth(460)
            card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            card.customContextMenuRequested.connect(
                lambda pos, c=card, m=msg_id, k=kind, s=sender, tx=str(data.get("text", "")): self._open_bubble_context(c, pos, m, k, s, tx)
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(15, 11, 15, 11)
            cl.setSpacing(6)

            text_color = "#FFFFFF" if is_self else p["msg_text"]
            if kind == "chat":
                raw_txt = str(data.get("text") or "")
                cl.addWidget(self._make_bubble_label(raw_txt, text_color))
            else:
                cap = str(data.get("caption") or "").strip()
                if cap:
                    cl.addWidget(self._make_bubble_label(cap, text_color))

                fid = str(data.get("file_id") or "")
                fname = str(data.get("filename") or "file")
                fsize = _format_bytes(int(data.get("size") or 0))
                mime = str(data.get("mime") or "").lower()

                if mime.startswith("image/") and mime != "image/svg+xml" and fid:
                    img_lbl = QLabel("Loading preview...")
                    img_lbl.setObjectName("Muted")
                    img_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
                    img_lbl.mousePressEvent = lambda _e, f=fid, fn=fname: self._open_image_lightbox(f, fn)
                    cl.addWidget(img_lbl)
                    self._load_image_preview(fid, img_lbl)

                fcard = QFrame()
                fcard.setObjectName("FileCard")
                fl = QHBoxLayout(fcard)
                fl.setContentsMargins(10, 7, 10, 7)
                fl.setSpacing(10)
                fn_lbl = QLabel(f"{fname}  ({fsize})")
                fn_lbl.setWordWrap(True)
                fl.addWidget(fn_lbl, 1)
                dl_btn = QPushButton("Download")
                dl_btn.clicked.connect(lambda _=False, f=fid, fn=fname: self._download_file(f, fn))
                fl.addWidget(dl_btn)
                cl.addWidget(fcard)

            msg_col.addWidget(card, 0, Qt.AlignmentFlag.AlignRight if is_self else Qt.AlignmentFlag.AlignLeft)

            react_row = QHBoxLayout()
            react_row.setContentsMargins(2, 1, 2, 0)
            react_row.setSpacing(4)
            if is_self:
                react_row.addStretch()
            else:
                react_row.addStretch()
            msg_col.addLayout(react_row)

            if is_self:
                out_meta = QHBoxLayout()
                out_meta.setContentsMargins(0, 0, 4, 0)
                out_meta.setSpacing(5)
                out_meta.addStretch()
                if msg_id:
                    rb = QPushButton("☺")
                    rb.setObjectName("ActionCircleSm")
                    rb.setFixedSize(20, 20)
                    rb.setToolTip("React")
                    rb.clicked.connect(lambda _=False, m=msg_id, b=rb: self._open_react_menu(m, b))
                    out_meta.addWidget(rb)
                if kind == "chat":
                    rep = QPushButton("↩")
                    rep.setObjectName("ActionCircleSm")
                    rep.setFixedSize(20, 20)
                    rep.setToolTip("Reply")
                    rep.clicked.connect(lambda _=False, s=sender, tx=str(data.get("text", "")): self._set_reply(s, tx))
                    out_meta.addWidget(rep)
                om = QLabel(f"{ts}  ✓✓")
                om.setStyleSheet(f'font-size: 11px; font-family: "Cascadia Code", monospace; color: {p["accent"]};')
                out_meta.addWidget(om)
                msg_col.addLayout(out_meta)

            if is_self:
                rl.addStretch()
                rl.addLayout(msg_col)
            else:
                av = QLabel(sender[:2].upper())
                av.setFixedSize(32, 32)
                av.setAlignment(Qt.AlignmentFlag.AlignCenter)
                bg = "#D97706" if is_adm else avatar_color(sender)
                av.setStyleSheet(f"background: {bg}; color: #fff; border-radius: 16px; font-weight: 700; font-size: 11px;")
                rl.addWidget(av, 0, Qt.AlignmentFlag.AlignBottom)
                rl.addLayout(msg_col)
                rl.addStretch()

            self.feed_layout.insertWidget(idx, row_wrap)
            if auto_scroll:
                fade_in(row_wrap, 220)
            if msg_id:
                self._msg_widgets[msg_id] = {"row_layout": react_row}
                self._refresh_reactions_ui(msg_id)
        elif kind == "system":
            lbl = QLabel(f"[{ts}] {data.get('text', '')}" if ts else str(data.get("text", "")))
            lbl.setObjectName("Muted")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size: 12px; padding: 3px 6px;")
            self.feed_layout.insertWidget(idx, lbl)
        elif kind in ("dm", "announcement", "error"):
            box = QFrame()
            box.setObjectName(
                "CalloutDm" if kind == "dm" else ("CalloutAnnounce" if kind == "announcement" else "CalloutError")
            )
            bl = QVBoxLayout(box)
            bl.setContentsMargins(12, 8, 12, 8)
            bl.setSpacing(2)
            if kind == "dm":
                is_out = data.get("sender") == self.nickname
                hdr_txt = f"Direct message {'to ' + str(data.get('recipient')) if is_out else 'from ' + str(data.get('sender'))} · {ts}"
            elif kind == "announcement":
                hdr_txt = f"Announcement · {data.get('sender', 'Server')} · {ts}"
            else:
                hdr_txt = "Error"
            hl = QLabel(hdr_txt)
            hl.setStyleSheet("font-weight: 700; font-size: 12px;")
            tl = QLabel(str(data.get("text") or ""))
            tl.setWordWrap(True)
            bl.addWidget(hl)
            bl.addWidget(tl)
            self.feed_layout.insertWidget(idx, box)
            if auto_scroll:
                fade_in(box, 220)

        if auto_scroll:
            QTimer.singleShot(0, lambda: self._scroll_bottom(animate=True))

    def _refresh_reactions_ui(self, msg_id: str) -> None:
        entry = self._msg_widgets.get(msg_id)
        if not entry:
            return
        lay: QHBoxLayout = entry["row_layout"]
        while lay.count() > 1:
            it = lay.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        rmap = self.reactions.get(msg_id) or {}
        for emoji, users in rmap.items():
            if not users:
                continue
            mine = self.nickname in users
            pill = QPushButton(f"{emoji} {len(users)}")
            pill.setObjectName("ReactPill")
            pill.setProperty("mine", mine)
            pill.setToolTip(", ".join(users))
            pill.clicked.connect(lambda _=False, m=msg_id, em=emoji: self._send_packet({"type": "react", "msg_id": m, "emoji": em}))
            lay.insertWidget(max(0, lay.count() - 1), pill)

    def _make_bubble_label(self, text: str, color: str) -> QLabel:
        """Create a wrapped bubble QLabel with exact bounding height so multi-line text never clips."""
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lbl.setStyleSheet(f"color: {color}; font-size: 13.5px;")
        lbl.ensurePolished()
        fm = lbl.fontMetrics()
        target_w = min(380, max(40, fm.horizontalAdvance(text) + 12))
        lbl.setFixedWidth(target_w)
        rect = fm.boundingRect(0, 0, target_w, 10000, int(Qt.TextFlag.TextWordWrap), text)
        lbl.setMinimumHeight(rect.height() + 8)
        return lbl

    def _open_bubble_context(
        self, card: QFrame, pos: Any, msg_id: str, kind: str, sender: str, text: str
    ) -> None:
        menu = QMenu(self)
        if msg_id:
            react_act = menu.addAction("React...")
            react_act.triggered.connect(lambda: self._open_react_menu(msg_id, card))
        if kind == "chat":
            rep_act = menu.addAction("Reply")
            rep_act.triggered.connect(lambda: self._set_reply(sender, text))
            copy_act = menu.addAction("Copy Text")
            copy_act.triggered.connect(lambda: self._copy_text(text))
        if sender and sender != self.nickname:
            dm_act = menu.addAction(f"Direct Message {sender}")
            dm_act.triggered.connect(lambda: (self.msg_input.setText(f"/dm {sender} "), self.msg_input.setFocus()))
        tls_act = menu.addAction("Inspect TLS Socket")
        tls_act.triggered.connect(self._open_tls_inspector)
        menu.exec(card.mapToGlobal(pos))

    def _open_react_menu(self, msg_id: str, anchor: QWidget) -> None:
        self._react_popup = ReactionBarPopup(
            QUICK_REACTIONS,
            lambda e, m=msg_id: self._send_packet({"type": "react", "msg_id": m, "emoji": e}),
            theme=self.theme,
            parent=self,
        )
        self._react_popup.popup_near(anchor)

    def _show_emoji_menu(self) -> None:
        self._emoji_popup = EmojiBoardPopup(
            lambda e: (self.msg_input.setText(self.msg_input.text() + e), self.msg_input.setFocus()),
            theme=self.theme,
            parent=self,
        )
        self._emoji_popup.popup_above(self.emoji_btn)

    def _file_http_conn(self) -> tuple[Optional[http.client.HTTPSConnection], str]:
        with self.bridge._lock:
            host = self.bridge.remote_host
            fport = self.bridge.file_port
            tok = self.bridge.file_token
            verify = self.bridge.file_verify_cert
        if not host or fport <= 0 or not tok:
            return None, ""
        ctx = create_client_ssl_context(verify=verify, cafile=DEFAULT_CERT_FILE if verify else None)
        return http.client.HTTPSConnection(host, fport, context=ctx, timeout=60.0), tok

    def _load_image_preview(self, file_id: str, target_lbl: QLabel) -> None:
        if file_id in self._image_pixmaps:
            pix = self._image_pixmaps[file_id]
            target_lbl.setText("")
            target_lbl.setPixmap(pix.scaled(360, 260, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            return
        lst = self._image_targets.setdefault(file_id, [])
        first = len(lst) == 0
        lst.append(target_lbl)
        if not first:
            return

        def _fetch() -> None:
            conn, tok = self._file_http_conn()
            if conn is None:
                return
            try:
                conn.request("GET", f"/api/files/{file_id}", headers={"X-NetChat-File-Token": tok})
                resp = conn.getresponse()
                if resp.status == 200:
                    raw = resp.read()
                    self.signals.image_loaded.emit(file_id, raw)
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()

        threading.Thread(target=_fetch, daemon=True).start()

    def _on_image_loaded(self, file_id: str, raw: bytes) -> None:
        pix = QPixmap()
        if not pix.loadFromData(raw):
            return
        self._image_pixmaps[file_id] = pix
        scaled = pix.scaled(360, 260, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        for lbl in self._image_targets.pop(file_id, []):
            try:
                lbl.setText("")
                lbl.setPixmap(scaled)
            except RuntimeError:
                pass

    def _open_image_lightbox(self, file_id: str, filename: str) -> None:
        pix = self._image_pixmaps.get(file_id)
        if pix is None:
            return
        dlg = ImagePreviewDialog(
            pix, filename, lambda: self._download_file(file_id, filename), self.theme, self
        )
        dlg.exec()

    def _choose_file(self) -> None:
        if not self.connected or self._uploading:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Share File, Photo, or Video (max 300 MB)")
        if not path:
            return
        size = os.path.getsize(path)
        if size <= 0:
            self._show_toast("Cannot send an empty file.", err=True)
            return
        if size > MAX_FILE_BYTES:
            self._show_toast("File exceeds 300 MB limit.", err=True)
            return

        caption = self.msg_input.text().strip()
        filename = os.path.basename(path)
        self._uploading = True
        self._upload_cancel.clear()
        self.attach_btn.setEnabled(False)
        self.upload_lbl.setText(filename)
        self.upload_prog.setValue(0)
        self.upload_pct_lbl.setText("0%")
        self.upload_bar.show()

        def _worker() -> None:
            conn, tok = self._file_http_conn()
            if conn is None:
                self.signals.upload_finished.emit(False, "File service unavailable.")
                return
            upload_id = ""
            try:
                conn.request(
                    "POST",
                    "/api/files/init",
                    body=json.dumps({"filename": filename, "size": size, "sender": self.nickname, "room": self.current_room}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-NetChat-File-Token": tok},
                )
                init_resp = conn.getresponse()
                init_data = json.loads(init_resp.read().decode("utf-8"))
                if init_resp.status != 200 or not init_data.get("ok"):
                    self.signals.upload_finished.emit(False, str(init_data.get("reason") or "Upload init failed."))
                    return
                upload_id = str(init_data["upload_id"])
                chunk_sz = int(init_data.get("chunk_size") or 4 * 1024 * 1024)
                offset = 0
                with open(path, "rb") as fh:
                    while offset < size:
                        if self._upload_cancel.is_set():
                            conn.request(
                                "POST",
                                "/api/files/abort",
                                body=json.dumps({"upload_id": upload_id}).encode("utf-8"),
                                headers={"Content-Type": "application/json", "X-NetChat-File-Token": tok},
                            )
                            conn.getresponse().read()
                            self.signals.upload_finished.emit(False, "Upload cancelled.")
                            return
                        chunk = fh.read(chunk_sz)
                        conn.request(
                            "POST",
                            f"/api/files/chunk?upload_id={upload_id}&offset={offset}",
                            body=chunk,
                            headers={"Content-Type": "application/octet-stream", "X-NetChat-File-Token": tok},
                        )
                        cr = conn.getresponse()
                        cd = json.loads(cr.read().decode("utf-8"))
                        if cr.status != 200 or not cd.get("ok"):
                            self.signals.upload_finished.emit(False, str(cd.get("reason") or "Chunk failed."))
                            return
                        offset += len(chunk)
                        pct = min(100, int((offset / size) * 100))
                        self.signals.upload_progress.emit(pct, f"{pct}%")

                conn.request(
                    "POST",
                    "/api/files/complete",
                    body=json.dumps({"upload_id": upload_id, "broadcast": False, "caption": caption}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-NetChat-File-Token": tok},
                )
                comp_r = conn.getresponse()
                comp_d = json.loads(comp_r.read().decode("utf-8"))
                if comp_r.status != 200 or not comp_d.get("ok"):
                    self.signals.upload_finished.emit(False, str(comp_d.get("reason") or "Finalize failed."))
                    return
                meta = comp_d["file"]
                self.bridge.send(
                    {
                        "type": "file",
                        "file_id": meta["file_id"],
                        "filename": meta["filename"],
                        "size": meta["size"],
                        "mime": meta["mime"],
                        "caption": caption,
                    }
                )
                self.signals.upload_finished.emit(True, f"Shared {filename}")
            except (OSError, ValueError, http.client.HTTPException) as exc:
                self.signals.upload_finished.emit(False, f"Upload failed: {exc}")
            finally:
                conn.close()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_upload_progress(self, pct: int, label: str) -> None:
        self.upload_prog.setValue(pct)
        self.upload_pct_lbl.setText(label)

    def _on_upload_finished(self, ok: bool, msg: str) -> None:
        self._uploading = False
        self.attach_btn.setEnabled(True)
        self.upload_bar.hide()
        if ok:
            self.msg_input.clear()
        self._show_toast(msg, err=not ok)

    def _download_file(self, file_id: str, filename: str) -> None:
        save_path, _ = QFileDialog.getSaveFileName(self, "Save File", filename)
        if not save_path:
            return

        def _worker() -> None:
            conn, tok = self._file_http_conn()
            if conn is None:
                self.signals.download_finished.emit(False, "File service unavailable.")
                return
            try:
                conn.request("GET", f"/api/files/{file_id}?download=1", headers={"X-NetChat-File-Token": tok})
                resp = conn.getresponse()
                if resp.status != 200:
                    self.signals.download_finished.emit(False, f"Download failed (HTTP {resp.status}).")
                    return
                with open(save_path, "wb") as fh:
                    while True:
                        buf = resp.read(65536)
                        if not buf:
                            break
                        fh.write(buf)
                self.signals.download_finished.emit(True, f"Saved {os.path.basename(save_path)}")
            except (OSError, http.client.HTTPException) as exc:
                self.signals.download_finished.emit(False, f"Download error: {exc}")
            finally:
                conn.close()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_download_finished(self, ok: bool, msg: str) -> None:
        self._show_toast(msg, err=not ok)

    def _send_chat(self) -> None:
        raw = self.msg_input.text().strip()
        if not raw:
            return
        self.viewport_frame.shift_aura()
        text = f"[Reply to {self.reply_target['sender']}] {raw}" if (self.reply_target and not raw.startswith("/")) else raw
        self.msg_input.clear()
        self._clear_reply()
        self._send_packet({"type": "chat", "text": text})

    def _set_reply(self, sender: str, text: str) -> None:
        self.reply_target = {"sender": sender, "text": text}
        self.reply_lbl.setText(f"Replying to {sender}: {text[:56]}")
        self.reply_bar.show()
        self.msg_input.setFocus()

    def _clear_reply(self) -> None:
        self.reply_target = None
        self.reply_bar.hide()

    def _copy_text(self, text: str) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self._show_toast("Copied")

    def _on_conv_clicked(self, item: QListWidgetItem) -> None:
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        kind, val = payload
        if kind == "room" and val != self.current_room:
            fade_in(self.feed_scroll, 200)
            self._send_packet({"type": "join_room", "room": val})
        elif kind == "dm":
            self.msg_input.setText(f"/dm {val} ")
            self.msg_input.setFocus()

    def _on_member_clicked(self, item: QListWidgetItem) -> None:
        self.selected_user = item.data(Qt.ItemDataRole.UserRole)
        self._render_members()

    def _on_member_dblclicked(self, item: QListWidgetItem) -> None:
        nick = item.data(Qt.ItemDataRole.UserRole)
        if nick and nick != self.nickname:
            self.msg_input.setText(f"/dm {nick} ")
            self.msg_input.setFocus()

    def _dm_selected(self) -> None:
        if not self.selected_user or self.selected_user == self.nickname:
            return
        self.msg_input.setText(f"/dm {self.selected_user} ")
        self.msg_input.setFocus()

    def _mute_selected(self) -> None:
        target = next((u for u in self.users if u["nickname"] == self.selected_user), None)
        if not target or target["nickname"] == self.nickname:
            return
        act = "unmute" if target.get("is_muted") else "mute"
        self._send_packet({"type": "admin_action", "action": act, "target": target["nickname"]})

    def _mod_action(self, action: str) -> None:
        if not self.selected_user or self.selected_user == self.nickname:
            return
        reason, ok = QInputDialog.getText(
            self, f"{action.capitalize()} {self.selected_user}", "Optional reason:", text="Rule violation"
        )
        if ok:
            self._send_packet({"type": "admin_action", "action": action, "target": self.selected_user, "detail": reason.strip()})

    def _unban_prompt(self) -> None:
        target, ok = QInputDialog.getText(self, "Unban User", "Enter exact nickname:")
        if ok and target.strip():
            self._send_packet({"type": "admin_action", "action": "unban", "target": target.strip()})

    def _announce_prompt(self) -> None:
        detail, ok = QInputDialog.getText(self, "Global Announcement", "Broadcast to all channels:")
        if ok and detail.strip():
            self._send_packet({"type": "admin_action", "action": "announce", "detail": detail.strip()})

    def _create_room_prompt(self) -> None:
        name, ok = QInputDialog.getText(self, "Create Channel", "Channel name (e.g. lab-demo):")
        if ok and name.strip():
            self._send_packet({"type": "create_room", "room": name.strip().lower().lstrip("#")})

    def _toggle_right_panel(self) -> None:
        show = not self.right_panel.isVisible()
        animate_width_toggle(self.right_panel, show, 284, 320)
        self.members_pill_btn.setProperty("active", show)
        self.members_pill_btn.style().unpolish(self.members_pill_btn)
        self.members_pill_btn.style().polish(self.members_pill_btn)

    def _switch_right_tab(self, idx: int) -> None:
        if not self.right_panel.isVisible():
            self._toggle_right_panel()
        self.right_seg.set_index(idx, animate=True, notify=False)
        self.right_stack.slide_to(idx)

    def _toggle_search(self) -> None:
        show = not self.search_strip.isVisible()
        animate_height_toggle(self.search_strip, show, 48, 220)
        if show:
            self.search_in.setFocus()
        else:
            self.search_in.clear()

    def _do_disconnect(self) -> None:
        self.bridge.disconnect()
        self._show_login()

    def _show_toast(self, msg: str, err: bool = False) -> None:
        p = palette(self.theme)
        border = p["red"] if err else p["border_strong"]
        self.toast_lbl.setStyleSheet(
            get_toast_style(self.theme) + f" border: 1px solid {border}; margin: 0 18px;"
        )
        self.toast_lbl.setText(msg)
        self.toast_lbl.show()
        animate_toast_in(self.toast_lbl, 260)
        QTimer.singleShot(2800, self.toast_lbl.hide)

    def closeEvent(self, event: Any) -> None:
        self._stop_listener.set()
        self.bridge.unsubscribe(self._sub_q)
        self.bridge.shutdown()
        super().closeEvent(event)


def run_client_qt() -> int:
    """Launch the native PySide6 Desktop Client."""
    app = QApplication.instance() or QApplication(sys.argv)
    bridge = ClientBridge()
    win = ClientWindow(bridge)
    win.show()
    return int(app.exec())

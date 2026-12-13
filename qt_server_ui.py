"""Native PySide6 Server Console window wrapping ServerBridge."""

from __future__ import annotations

from html import escape
import json
import secrets
import sys
import threading
import time
from typing import Any, Optional

from PySide6.QtCore import QByteArray, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from protocol import DEFAULT_ADMIN_PASSWORD, DEFAULT_PORT
from qt_animations import (
    FluidSegmentedPill,
    FluidStack,
    PulsingDot,
    animate_height_toggle,
    animate_kpi_number,
    fade_in,
    install_hover_shadow,
    install_press_spring,
)
from qt_theme import (
    asset_path,
    avatar_color,
    build_stylesheet,
    load_3d_icon,
    load_3d_pixmap,
    load_logo_pixmap,
    palette,
)
from server_gui import ServerBridge
from web_gateway import DEFAULT_WEB_PORT


class _BridgeSignals(QObject):
    log_item = Signal(dict)
    status_ready = Signal(dict)


class SparklineWidget(QWidget):
    """Lightweight custom-painted activity sparkline matching the KPI strip."""

    def __init__(self, parent: Optional[QWidget] = None, stroke_color: str = "#f5f4f0") -> None:
        super().__init__(parent)
        self.buckets: list[int] = [0] * 24
        self.stroke_color = stroke_color
        self.setFixedSize(92, 30)

    def push_bucket(self, val: int) -> None:
        self.buckets.pop(0)
        self.buckets.append(val)
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        max_v = max(2, max(self.buckets))
        path = QPainterPath()
        for i, v in enumerate(self.buckets):
            x = (i / max(1, len(self.buckets) - 1)) * (w - 6) + 3
            y = h - 4 - (v / max_v) * (h - 8)
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        pen = QPen(QColor(self.stroke_color), 1.8)
        painter.setPen(pen)
        painter.drawPath(path)
        painter.end()


class ShareQrDialog(QDialog):
    """Modal dialog showing Internet (Cloudflare) & Same Wi-Fi QR codes + Join Code."""

    def __init__(self, bridge: ServerBridge, theme: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.share_mode = "auto"
        self.tunnel_status = "off"
        self.setWindowTitle("Share / Mobile Join (QR)")
        self.setWindowIcon(QIcon(asset_path("logo.png")))
        self.setMinimumWidth(460)
        self.setStyleSheet(build_stylesheet(theme))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(12)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        qr_ico = QLabel()
        qr_ico.setFixedSize(28, 28)
        qr_pix = load_3d_pixmap("qr", 28)
        if not qr_pix.isNull():
            qr_ico.setPixmap(qr_pix)
        hdr = QLabel("Join from Android, iOS, or Browser")
        hdr.setStyleSheet("font-size: 17px; font-weight: 700; letter-spacing: -0.02em;")
        hdr_row.addWidget(qr_ico)
        hdr_row.addWidget(hdr, 1)
        sub = QLabel("Zero app installs required — encrypted end-to-server over HTTPS + TLS")
        sub.setObjectName("Muted")
        sub.setStyleSheet("font-size: 12px;")
        root.addLayout(hdr_row)
        root.addWidget(sub)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        self.mode_seg = FluidSegmentedPill(
            ["Internet (Everyone)", "Same Wi-Fi (LAN)"],
            on_change=lambda i: self.refresh("auto" if i == 0 else "lan"),
            theme=theme,
            height=34,
        )
        self.tunnel_toggle_btn = QPushButton("Start Public Link")
        self.tunnel_toggle_btn.clicked.connect(self._toggle_tunnel)
        mode_row.addWidget(self.mode_seg)
        mode_row.addStretch()
        mode_row.addWidget(self.tunnel_toggle_btn)
        root.addLayout(mode_row)

        self.tunnel_status_lbl = QLabel("Public tunnel: off")
        self.tunnel_status_lbl.setWordWrap(True)
        self.tunnel_status_lbl.setStyleSheet("font-size: 11.5px;")
        root.addWidget(self.tunnel_status_lbl)

        qr_frame = QFrame()
        qr_frame.setObjectName("QrFrame")
        qr_frame.setStyleSheet("background-color: #ffffff; border-radius: 16px; padding: 12px;")
        install_hover_shadow(qr_frame, blur_idle=10.0, blur_hover=24.0)
        qr_lay = QVBoxLayout(qr_frame)
        qr_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.svg_widget = QSvgWidget()
        self.svg_widget.setFixedSize(190, 190)
        qr_lay.addWidget(self.svg_widget)
        root.addWidget(qr_frame, alignment=Qt.AlignmentFlag.AlignCenter)

        url_row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setReadOnly(True)
        self.url_edit.setStyleSheet('font-family: "Cascadia Code", "Consolas", monospace; font-size: 12px;')
        self.copy_btn = QPushButton("Copy URL")
        self.copy_btn.clicked.connect(self._copy_url)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.copy_btn)
        root.addLayout(url_row)

        code_lbl = QLabel("Optional Join Access Code")
        code_lbl.setObjectName("Secondary")
        code_lbl.setStyleSheet("font-size: 12px; font-weight: 600; margin-top: 4px;")
        root.addWidget(code_lbl)

        code_row = QHBoxLayout()
        self.code_input = QLineEdit()
        self.code_input.setPlaceholderText("Leave blank for open join")
        self.gen_btn = QPushButton("Generate")
        self.save_btn = QPushButton("Save")
        self.save_btn.setObjectName("PrimaryBtn")
        install_press_spring(self.save_btn)
        self.clear_btn = QPushButton("Clear")
        self.gen_btn.clicked.connect(self._generate_code)
        self.save_btn.clicked.connect(self._save_code)
        self.clear_btn.clicked.connect(self._clear_code)
        code_row.addWidget(self.code_input, 1)
        code_row.addWidget(self.gen_btn)
        code_row.addWidget(self.save_btn)
        code_row.addWidget(self.clear_btn)
        root.addLayout(code_row)

        note = QLabel(
            "Internet (Everyone): Scan QR from any Wi-Fi or 4G/5G network (trusted HTTPS).\n"
            "Same Wi-Fi (LAN): Direct local access on the same router."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11.5px; padding-top: 4px;")
        root.addWidget(note)

        self.refresh("auto")

    def refresh(self, mode: Optional[str] = None) -> None:
        if mode is not None:
            self.share_mode = mode
        res = self.bridge.get_qr_payload(mode=self.share_mode)
        self.tunnel_status = str(res.get("tunnel_status", "off"))
        public_url = str(res.get("public_url", ""))
        tunnel_err = str(res.get("tunnel_error", ""))

        self.url_edit.setText(str(res.get("url", "")))
        svg_str = str(res.get("svg", ""))
        if svg_str:
            self.svg_widget.load(QByteArray(svg_str.encode("utf-8")))
        if not self.code_input.hasFocus():
            self.code_input.setText(str(res.get("join_code", "")))

        is_public = res.get("mode") == "public"
        self.mode_seg.set_index(0 if is_public else 1, animate=True, notify=False)

        p = palette("dark")
        if self.parent() is not None and hasattr(self.parent(), "theme"):
            p = palette(getattr(self.parent(), "theme"))

        if self.tunnel_status == "running" and public_url:
            self.tunnel_status_lbl.setText("Public link active — anyone on 4G/5G or any Wi-Fi can scan this QR")
            self.tunnel_status_lbl.setStyleSheet(f"color: {p['green']}; font-size: 11.5px;")
            self.tunnel_toggle_btn.setText("Stop Public Link")
            self.tunnel_toggle_btn.setObjectName("DangerBtn")
        elif self.tunnel_status == "starting":
            self.tunnel_status_lbl.setText("Connecting Cloudflare public tunnel (showing LAN QR until ready)...")
            self.tunnel_status_lbl.setStyleSheet(f"color: {p['amber']}; font-size: 11.5px;")
            self.tunnel_toggle_btn.setText("Stop Public Link")
            self.tunnel_toggle_btn.setObjectName("DangerBtn")
        elif self.tunnel_status == "error":
            self.tunnel_status_lbl.setText(f"Public tunnel unavailable ({tunnel_err or 'error'}) — showing LAN QR")
            self.tunnel_status_lbl.setStyleSheet(f"color: {p['red']}; font-size: 11.5px;")
            self.tunnel_toggle_btn.setText("Retry Public Link")
            self.tunnel_toggle_btn.setObjectName("OkBtn")
        else:
            self.tunnel_status_lbl.setText("Public tunnel is off — showing Same Wi-Fi (LAN) QR")
            self.tunnel_status_lbl.setStyleSheet(f"color: {p['text_muted']}; font-size: 11.5px;")
            self.tunnel_toggle_btn.setText("Start Public Link")
            self.tunnel_toggle_btn.setObjectName("OkBtn")

        self.tunnel_toggle_btn.style().unpolish(self.tunnel_toggle_btn)
        self.tunnel_toggle_btn.style().polish(self.tunnel_toggle_btn)

    def _toggle_tunnel(self) -> None:
        if self.tunnel_status in ("running", "starting"):
            self.bridge.stop_public_tunnel()
        else:
            self.bridge.start_public_tunnel()
        self.refresh(self.share_mode)

    def _copy_url(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.url_edit.text())
        self.copy_btn.setText("Copied!")
        QTimer.singleShot(1400, lambda: self.copy_btn.setText("Copy URL"))

    def _generate_code(self) -> None:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        self.code_input.setText("".join(secrets.choice(alphabet) for _ in range(6)))

    def _save_code(self) -> None:
        self.bridge.update_gateway_config(self.code_input.text().strip())

    def _clear_code(self) -> None:
        self.code_input.clear()
        self.bridge.update_gateway_config("")


class ServerWindow(QMainWindow):
    """Native PySide6 Server Dashboard replacing the Chromium web/server.html shell."""

    def __init__(self, bridge: ServerBridge, auto_start: bool = True) -> None:
        super().__init__()
        self.bridge = bridge
        self.theme = "dark"
        self.running = False
        self.port = DEFAULT_PORT
        self.use_tls = True
        self.started_at: Optional[float] = None
        self.admin_nickname = "Arif"
        self.clients: list[dict[str, Any]] = []
        self.rooms: list[dict[str, Any]] = []
        self.bans: list[str] = []
        self.logs: list[dict[str, str]] = []
        self.log_filter = "all"
        self.events_this_sec = 0
        self._kpi_events_total = 0
        self._last_clients_sig: Any = None
        self._share_dialog: Optional[ShareQrDialog] = None
        self._stop_listener = threading.Event()

        self.signals = _BridgeSignals()
        self.signals.log_item.connect(self._on_log_item)
        self.signals.status_ready.connect(self._apply_status)

        self.setWindowTitle("NetChat Server Console")
        self.setWindowIcon(QIcon(asset_path("logo.png")))
        self.resize(1280, 820)
        self.setMinimumSize(960, 620)
        self._build_ui()
        self.setStyleSheet(build_stylesheet(self.theme))

        self._sub_q = self.bridge.subscribe()
        self._listener_thread = threading.Thread(
            target=self._listen_bridge, name="QtServer-Sub", daemon=True
        )
        self._listener_thread.start()

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._on_tick)
        self._clock_timer.start(1000)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(lambda: self._apply_status(self.bridge.get_status(include_logs=False)))
        self._poll_timer.start(1500)

        if auto_start:
            self.bridge.start_server(
                host="0.0.0.0",
                port=DEFAULT_PORT,
                password=DEFAULT_ADMIN_PASSWORD,
                use_tls=True,
                web_port=DEFAULT_WEB_PORT,
            )

        init_status = self.bridge.get_status(include_logs=True)
        self.logs = list(init_status.get("logs", []))
        self._apply_status(init_status)
        self._render_logs()

    def _listen_bridge(self) -> None:
        while not self._stop_listener.is_set() and not self.bridge.shutdown_event.is_set():
            try:
                pkt = self._sub_q.get(timeout=0.35)
            except Exception:
                continue
            kind = pkt.get("kind")
            if kind == "log" and pkt.get("item"):
                self.signals.log_item.emit(pkt["item"])
            if pkt.get("status"):
                self.signals.status_ready.emit(pkt["status"])

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(12)

        # Top Floating Glass Bar
        topbar = QFrame()
        topbar.setObjectName("GlassPanel")
        topbar.setFixedHeight(60)
        top_lay = QHBoxLayout(topbar)
        top_lay.setContentsMargins(20, 0, 20, 0)
        top_lay.setSpacing(12)

        mark = QLabel("N")
        mark.setObjectName("BrandLogoSq")
        mark.setFixedSize(36, 36)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        crumb = QLabel("NetChat  ·  Server")
        crumb.setStyleSheet("font-size: 15px; font-weight: 700; letter-spacing: -0.02em;")

        status_pill = QFrame()
        status_pill.setObjectName("StatusPill")
        status_pill.setFixedHeight(32)
        pill_lay = QHBoxLayout(status_pill)
        pill_lay.setContentsMargins(10, 4, 12, 4)
        pill_lay.setSpacing(6)
        self.status_dot = PulsingDot(palette(self.theme)["red"], size=12)
        self.status_dot.set_color(palette(self.theme)["red"], pulsing=False)
        self.status_lbl = QLabel("Offline")
        self.status_lbl.setStyleSheet('font-family: "Cascadia Code", monospace; font-size: 11.5px;')
        pill_lay.addWidget(self.status_dot)
        pill_lay.addWidget(self.status_lbl)

        self.lan_btn = QPushButton("LAN 127.0.0.1")
        self.lan_btn.setFixedHeight(32)
        self.lan_btn.setStyleSheet('font-family: "Cascadia Code", monospace; font-size: 11.5px;')
        self.lan_btn.clicked.connect(self._copy_lan_ip)

        self.share_btn = QPushButton("Share / Mobile QR")
        self.share_btn.setFixedHeight(32)
        self.share_btn.setIcon(load_3d_icon("qr", 18))
        self.share_btn.setIconSize(QSize(18, 18))
        self.share_btn.clicked.connect(self._open_share_dialog)
        self.cfg_btn = QPushButton("Settings")
        self.cfg_btn.setFixedHeight(32)
        self.cfg_btn.clicked.connect(self._toggle_config)
        self.start_stop_btn = QPushButton("Start")
        self.start_stop_btn.setFixedHeight(32)
        self.start_stop_btn.setObjectName("OkBtn")
        self.start_stop_btn.clicked.connect(self._toggle_server)
        self.new_client_btn = QPushButton("+ New Client")
        self.new_client_btn.setFixedHeight(36)
        self.new_client_btn.setObjectName("PrimaryBtn")
        install_press_spring(self.new_client_btn)
        self.new_client_btn.setIcon(load_3d_icon("server", 16, invert=True))
        self.new_client_btn.setIconSize(QSize(16, 16))
        self.new_client_btn.clicked.connect(self._launch_client)

        top_lay.addWidget(mark)
        top_lay.addWidget(crumb)
        top_lay.addWidget(status_pill)
        top_lay.addWidget(self.lan_btn)
        top_lay.addStretch()
        top_lay.addWidget(self.share_btn)
        top_lay.addWidget(self.cfg_btn)
        top_lay.addWidget(self.start_stop_btn)
        top_lay.addWidget(self.new_client_btn)
        root.addWidget(topbar)

        # Collapsible Settings Bar
        self.config_bar = QFrame()
        self.config_bar.setObjectName("GlassPanel")
        self.config_bar.hide()
        cfg_lay = QHBoxLayout(self.config_bar)
        cfg_lay.setContentsMargins(18, 8, 18, 8)
        cfg_lay.setSpacing(10)

        self.host_in = QLineEdit("0.0.0.0")
        self.host_in.setFixedWidth(100)
        self.port_in = QLineEdit(str(DEFAULT_PORT))
        self.port_in.setFixedWidth(74)
        self.web_port_in = QLineEdit(str(DEFAULT_WEB_PORT))
        self.web_port_in.setFixedWidth(74)
        self.pass_in = QLineEdit(DEFAULT_ADMIN_PASSWORD)
        self.pass_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_in.setFixedWidth(110)
        self.pass_gen_btn = QPushButton("Random Pass")
        self.pass_gen_btn.clicked.connect(self._gen_admin_pass)
        self.tls_toggle_btn = QPushButton("TLS: Enabled")
        self.tls_toggle_btn.setObjectName("OkBtn")
        self.tls_toggle_btn.clicked.connect(self._toggle_tls)

        for lbl_text, widget in [
            ("Host", self.host_in),
            ("TCP Port", self.port_in),
            ("Web Port", self.web_port_in),
            ("Admin Pass (Arif)", self.pass_in),
        ]:
            lbl = QLabel(lbl_text)
            lbl.setObjectName("Muted")
            cfg_lay.addWidget(lbl)
            cfg_lay.addWidget(widget)
        cfg_lay.addWidget(self.pass_gen_btn)
        cfg_lay.addWidget(self.tls_toggle_btn)
        cfg_lay.addStretch()
        root.addWidget(self.config_bar)

        # 4 KPI Cards
        metrics_wrap = QWidget()
        metrics_wrap.setObjectName("TransparentWrap")
        metrics_lay = QGridLayout(metrics_wrap)
        metrics_lay.setContentsMargins(0, 0, 0, 0)
        metrics_lay.setSpacing(12)

        self.kpi_clients_val, self.kpi_clients_sub, c1 = self._make_kpi("Connected clients", "0", "TLS 1.3", icon_name="members")
        self.kpi_rooms_val, _, c2 = self._make_kpi("Active rooms", "0", "Isolated", icon_name="rooms")
        self.kpi_events_val, self.kpi_rate_lbl, c3 = self._make_kpi("Events", "0", "0/m", with_spark=True, icon_name="server")
        self.kpi_bans_val, _, c4 = self._make_kpi("Banned users", "0", "bans.txt", icon_name="shield")
        metrics_lay.addWidget(c1, 0, 0)
        metrics_lay.addWidget(c2, 0, 1)
        metrics_lay.addWidget(c3, 0, 2)
        metrics_lay.addWidget(c4, 0, 3)
        root.addWidget(metrics_wrap)

        # Workspace Splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(12)
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter, 1)

        # Left Floating Glass Column
        left_frame = QFrame()
        left_frame.setObjectName("GlassPanel")
        left_frame.setMinimumWidth(520)
        left_lay = QVBoxLayout(left_frame)
        left_lay.setContentsMargins(10, 8, 10, 10)
        left_lay.setSpacing(6)

        left_hdr = QWidget()
        left_hdr_lay = QHBoxLayout(left_hdr)
        left_hdr_lay.setContentsMargins(16, 10, 16, 10)
        self.clients_hdr_lbl = QLabel("Connected Clients (0)")
        self.clients_hdr_lbl.setStyleSheet("font-weight: 600;")
        self.client_search = QLineEdit()
        self.client_search.setPlaceholderText("Filter clients...")
        self.client_search.setFixedWidth(180)
        self.client_search.textChanged.connect(lambda: self._render_clients(force=True))
        left_hdr_lay.addWidget(self.clients_hdr_lbl)
        left_hdr_lay.addStretch()
        left_hdr_lay.addWidget(self.client_search)
        left_lay.addWidget(left_hdr)

        self.clients_table = QTableWidget(0, 6)
        self.clients_table.setHorizontalHeaderLabels(["User", "Address", "Room", "TLS / Role", "Status", "Actions"])
        self.clients_table.verticalHeader().setVisible(False)
        self.clients_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.clients_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        hdr = self.clients_table.horizontalHeader()
        hdr.setMinimumSectionSize(54)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.clients_table.setColumnWidth(0, 145)
        self.clients_table.setColumnWidth(1, 110)
        self.clients_table.setColumnWidth(2, 70)
        self.clients_table.setColumnWidth(3, 96)
        self.clients_table.setColumnWidth(4, 56)
        left_lay.addWidget(self.clients_table, 1)

        sub_panel = QFrame()
        sub_panel.setObjectName("SubPanel")
        sub_panel.setFixedHeight(176)
        sub_lay = QVBoxLayout(sub_panel)
        sub_lay.setContentsMargins(12, 10, 12, 10)
        sub_lay.setSpacing(8)
        self.sub_seg = FluidSegmentedPill(
            ["Rooms (0)", "Banned Users (0)"],
            on_change=lambda i: self.sub_stack.slide_to(i),
            theme=self.theme,
            height=32,
        )
        sub_lay.addWidget(self.sub_seg, 0, Qt.AlignmentFlag.AlignLeft)
        self.sub_stack = FluidStack()
        self.rooms_tab = QWidget()
        self.rooms_lay = QHBoxLayout(self.rooms_tab)
        self.rooms_lay.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.bans_tab = QWidget()
        self.bans_lay = QVBoxLayout(self.bans_tab)
        self.bans_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.sub_stack.addWidget(self.rooms_tab)
        self.sub_stack.addWidget(self.bans_tab)
        sub_lay.addWidget(self.sub_stack, 1)
        left_lay.addWidget(sub_panel)

        # Right Floating Glass Column (Logs + Announce)
        right_frame = QFrame()
        right_frame.setObjectName("GlassPanel")
        right_frame.setMinimumWidth(360)
        right_lay = QVBoxLayout(right_frame)
        right_lay.setContentsMargins(10, 8, 10, 10)
        right_lay.setSpacing(6)

        log_hdr = QWidget()
        log_hdr_lay = QHBoxLayout(log_hdr)
        log_hdr_lay.setContentsMargins(14, 10, 14, 10)
        log_hdr_lay.setSpacing(6)
        log_title = QLabel("Activity Log")
        log_title.setStyleSheet("font-weight: 600;")
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Filter...")
        self.log_search.setFixedWidth(78)
        self.log_search.textChanged.connect(self._render_logs)

        self.log_filter_seg = FluidSegmentedPill(
            ["All", "Chat", "Join", "Adm"],
            on_change=lambda i: self._set_log_filter(["all", "chat", "join", "admin"][i]),
            theme=self.theme,
            height=30,
        )
        log_hdr_lay.addWidget(log_title)
        log_hdr_lay.addStretch()
        log_hdr_lay.addWidget(self.log_search)
        log_hdr_lay.addWidget(self.log_filter_seg)
        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("FlatTab")
        clear_btn.clicked.connect(self._clear_logs)
        log_hdr_lay.addWidget(clear_btn)
        right_lay.addWidget(log_hdr)

        self.log_view = QTextBrowser()
        self.log_view.setOpenExternalLinks(False)
        right_lay.addWidget(self.log_view, 1)

        ann_frame = QFrame()
        ann_lay = QHBoxLayout(ann_frame)
        ann_lay.setContentsMargins(12, 10, 12, 10)
        ann_lay.setSpacing(8)
        self.announce_in = QLineEdit()
        self.announce_in.setPlaceholderText("Broadcast global announcement...")
        self.announce_in.returnPressed.connect(self._send_announce)
        self.announce_btn = QPushButton("Broadcast")
        self.announce_btn.setObjectName("PrimaryBtn")
        install_press_spring(self.announce_btn)
        self.announce_btn.clicked.connect(self._send_announce)
        ann_lay.addWidget(self.announce_in, 1)
        ann_lay.addWidget(self.announce_btn)
        right_lay.addWidget(ann_frame)

        splitter.addWidget(left_frame)
        splitter.addWidget(right_frame)
        splitter.setStretchFactor(0, 62)
        splitter.setStretchFactor(1, 38)
        splitter.setSizes([770, 470])

    def _make_kpi(
        self,
        title: str,
        initial_val: str,
        sub_text: str,
        with_spark: bool = False,
        icon_name: str = "",
    ) -> tuple[QLabel, QLabel, QFrame]:
        card = QFrame()
        card.setObjectName("KpiCard")
        install_hover_shadow(card, blur_idle=8.0, blur_hover=22.0)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)
        if icon_name:
            ico_lbl = QLabel()
            ico_lbl.setFixedSize(28, 28)
            ico_pix = load_3d_pixmap(icon_name, 28)
            if not ico_pix.isNull():
                ico_lbl.setPixmap(ico_pix)
            lay.addWidget(ico_lbl)
        left = QVBoxLayout()
        left.setSpacing(2)
        lbl = QLabel(title)
        lbl.setObjectName("Muted")
        lbl.setStyleSheet("font-size: 11.5px;")
        val = QLabel(initial_val)
        val.setStyleSheet("font-size: 25px; font-weight: 700; letter-spacing: -0.03em;")
        left.addWidget(lbl)
        left.addWidget(val)
        lay.addLayout(left)
        lay.addStretch()
        if with_spark:
            self.sparkline = SparklineWidget(stroke_color=palette(self.theme)["accent"])
            lay.addWidget(self.sparkline)
        sub = QLabel(sub_text)
        sub.setObjectName("Muted")
        sub.setStyleSheet('font-family: "Cascadia Code", monospace; font-size: 11.5px;')
        lay.addWidget(sub)
        return val, sub, card

    def _on_tick(self) -> None:
        if hasattr(self, "sparkline"):
            self.sparkline.push_bucket(self.events_this_sec)
            self.events_this_sec = 0
            rate = round((sum(self.sparkline.buckets) / 24) * 60)
            self.kpi_rate_lbl.setText(f"{rate}/m")
        self._update_clock_text()

    def _update_clock_text(self) -> None:
        if not self.running:
            self.status_lbl.setText("Offline")
            return
        if not self.started_at:
            self.status_lbl.setText(f"Running :{self.port}")
            return
        sec = max(0, int(time.time() - self.started_at))
        hh, rem = divmod(sec, 3600)
        mm, ss = divmod(rem, 60)
        self.status_lbl.setText(f"Running :{self.port} · {hh:02d}:{mm:02d}:{ss:02d}")

    def _apply_status(self, data: dict[str, Any]) -> None:
        self.running = bool(data.get("running", False))
        self.port = int(data.get("port") or DEFAULT_PORT)
        self.started_at = data.get("started_at")
        if "use_tls" in data:
            self.use_tls = bool(data["use_tls"])
        if data.get("admin_nickname"):
            self.admin_nickname = str(data["admin_nickname"])

        p = palette(self.theme)
        self.status_dot.set_color(p["green"] if self.running else p["red"], pulsing=self.running)
        self._update_clock_text()

        self.lan_btn.setText(f"LAN {data.get('lan_ip') or '127.0.0.1'}")
        self.share_btn.setText("Share QR · Public" if data.get("public_url") else "Share / Mobile QR")

        self.start_stop_btn.setText("Stop" if self.running else "Start")
        self.start_stop_btn.setObjectName("DangerBtn" if self.running else "OkBtn")
        self.start_stop_btn.style().unpolish(self.start_stop_btn)
        self.start_stop_btn.style().polish(self.start_stop_btn)

        self.kpi_clients_sub.setText("TLS Enabled" if self.use_tls else "Plain TCP")
        self.tls_toggle_btn.setText("TLS: Enabled" if self.use_tls else "TLS: Disabled")
        self.tls_toggle_btn.setObjectName("OkBtn" if self.use_tls else "DangerBtn")
        self.tls_toggle_btn.style().unpolish(self.tls_toggle_btn)
        self.tls_toggle_btn.style().polish(self.tls_toggle_btn)

        for w in (self.host_in, self.port_in, self.web_port_in, self.pass_in, self.pass_gen_btn, self.tls_toggle_btn):
            w.setDisabled(self.running)
        self.announce_in.setDisabled(not self.running)
        self.announce_btn.setDisabled(not self.running)

        if data.get("host") and not self.host_in.hasFocus():
            self.host_in.setText(str(data["host"]))
        if data.get("port") and not self.port_in.hasFocus():
            self.port_in.setText(str(data["port"]))
        if data.get("web_port") and not self.web_port_in.hasFocus():
            self.web_port_in.setText(str(data["web_port"]))

        snap = data.get("snapshot") or {"clients": [], "rooms": [], "bans": []}
        self.clients = list(snap.get("clients") or [])
        self.rooms = list(snap.get("rooms") or [])
        self.bans = list(snap.get("bans") or [])

        animate_kpi_number(self.kpi_clients_val, len(self.clients))
        animate_kpi_number(self.kpi_rooms_val, len(self.rooms))
        animate_kpi_number(self.kpi_bans_val, len(self.bans))
        self.clients_hdr_lbl.setText(f"Connected Clients ({len(self.clients)})")
        self.sub_seg.set_label(0, f"Rooms ({len(self.rooms)})")
        self.sub_seg.set_label(1, f"Banned Users ({len(self.bans)})")

        self._render_clients()
        self._render_rooms_and_bans()
        if self._share_dialog is not None and self._share_dialog.isVisible():
            self._share_dialog.refresh()

    def _render_clients(self, force: bool = False) -> None:
        q = self.client_search.text().strip().lower()
        visible = [
            c for c in self.clients
            if not q or q in c["nickname"].lower() or q in c["room"].lower() or q in c["addr"]
        ]
        sig = json.dumps(visible, sort_keys=True)
        if not force and sig == self._last_clients_sig:
            return
        self._last_clients_sig = sig

        p = palette(self.theme)
        self.clients_table.setRowCount(len(visible))
        for row_idx, c in enumerate(visible):
            nick = str(c["nickname"])
            is_admin = bool(c.get("is_admin"))
            is_muted = bool(c.get("is_muted"))
            tls_ver = (c.get("tls") or {}).get("version", "Plain")

            user_w = QWidget()
            user_w.setObjectName("TransparentWrap")
            ul = QHBoxLayout(user_w)
            ul.setContentsMargins(8, 4, 8, 4)
            ul.setSpacing(8)
            av = QLabel(nick[:1].upper())
            av.setFixedSize(28, 28)
            av.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bg = "#b45309" if is_admin else avatar_color(nick)
            av.setStyleSheet(f"background: {bg}; color: #fff; border-radius: 14px; font-weight: 700; font-size: 12px;")
            nm = QLabel(nick)
            nm.setStyleSheet("font-weight: 600; background: transparent;")
            ul.addWidget(av)
            ul.addWidget(nm, 1)
            self.clients_table.setCellWidget(row_idx, 0, user_w)

            self.clients_table.setItem(row_idx, 1, QTableWidgetItem(str(c["addr"])))
            self.clients_table.setItem(row_idx, 2, QTableWidgetItem(f"#{c['room']}"))
            role_item = QTableWidgetItem(f"{tls_ver} · {'Admin' if is_admin else 'Member'}")
            role_item.setForeground(QColor(p["amber"] if is_admin else p["text_secondary"]))
            self.clients_table.setItem(row_idx, 3, role_item)

            st_item = QTableWidgetItem("Muted" if is_muted else "Active")
            st_item.setForeground(QColor(p["red"] if is_muted else p["green"]))
            self.clients_table.setItem(row_idx, 4, st_item)

            act_w = QWidget()
            act_w.setObjectName("TransparentWrap")
            al = QHBoxLayout(act_w)
            al.setContentsMargins(4, 4, 4, 4)
            al.setSpacing(4)
            is_primary = nick.lower() == self.admin_nickname.lower()
            if is_primary:
                role_btn = QPushButton("Primary")
                role_btn.setEnabled(False)
            else:
                role_btn = QPushButton("Demote" if is_admin else "Admin")
                role_btn.clicked.connect(
                    lambda _=False, n=nick, act=("demote" if is_admin else "promote"): self._admin_act(act, n)
                )
            mute_btn = QPushButton("Unmute" if is_muted else "Mute")
            mute_btn.clicked.connect(
                lambda _=False, n=nick, act=("unmute" if is_muted else "mute"): self._admin_act(act, n)
            )
            kick_btn = QPushButton("Kick")
            kick_btn.clicked.connect(lambda _=False, n=nick: self._admin_act("kick", n))
            ban_btn = QPushButton("Ban")
            ban_btn.setObjectName("DangerBtn")
            ban_btn.clicked.connect(lambda _=False, n=nick: self._admin_act("ban", n))
            for b in (role_btn, mute_btn, kick_btn, ban_btn):
                b.setStyleSheet("border-radius: 12px; padding: 0px 7px; font-size: 11px; min-height: 22px;")
                b.setFixedHeight(24)
                b.setMinimumWidth(0)
                b.adjustSize()
                al.addWidget(b)
            al.addStretch()
            self.clients_table.setCellWidget(row_idx, 5, act_w)
            self.clients_table.setRowHeight(row_idx, 48)

    def _render_rooms_and_bans(self) -> None:
        while self.rooms_lay.count():
            it = self.rooms_lay.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        for r in self.rooms:
            chip = QFrame()
            chip.setObjectName("RoomChip")
            chip.setFixedHeight(30)
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(12, 4, 12, 4)
            cl.addWidget(QLabel(f"#{r['name']}"))
            cnt = QLabel(str(r["count"]))
            cnt.setObjectName("Muted")
            cl.addWidget(cnt)
            self.rooms_lay.addWidget(chip)

        while self.bans_lay.count():
            it = self.bans_lay.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        if not self.bans:
            empty = QLabel("No banned users")
            empty.setObjectName("Muted")
            self.bans_lay.addWidget(empty)
        else:
            for bname in self.bans:
                row = QFrame()
                row.setObjectName("RoomChip")
                row.setFixedHeight(34)
                rl = QHBoxLayout(row)
                rl.setContentsMargins(12, 4, 12, 4)
                rl.addWidget(QLabel(bname))
                rl.addStretch()
                ub = QPushButton("Unban")
                ub.setStyleSheet("border-radius: 11px; padding: 2px 10px; font-size: 11px; min-height: 18px;")
                ub.clicked.connect(lambda _=False, t=bname: self._admin_act("unban", t))
                rl.addWidget(ub)
                self.bans_lay.addWidget(row)

    def _matches_log(self, item: dict[str, str]) -> bool:
        q = self.log_search.text().strip().lower()
        if q and q not in item.get("msg", "").lower() and q not in item.get("type", "").lower():
            return False
        t = item.get("type", "")
        if self.log_filter == "all":
            return True
        if self.log_filter == "chat":
            return t in ("chat", "dm", "room")
        if self.log_filter == "join":
            return t in ("join", "leave")
        if self.log_filter == "admin":
            return t in ("admin", "announce", "warn")
        return True

    def _format_log_html(self, item: dict[str, str]) -> str:
        p = palette(self.theme)
        t = item.get("type", "info")
        color_map = {
            "info": p["text_secondary"],
            "join": p["green"],
            "leave": p["text_muted"],
            "chat": p["text_primary"],
            "dm": p["purple"],
            "room": p["accent"],
            "admin": p["amber"],
            "announce": p["amber"],
            "warn": p["red"],
        }
        col = color_map.get(t, p["text_secondary"])
        ts = escape(item.get("ts", ""))
        msg = escape(item.get("msg", ""))
        return f'<div><span style="color:{p["text_muted"]}">{ts}</span> <span style="color:{col}">[{escape(t)}]</span> {msg}</div>'

    def _render_logs(self) -> None:
        html_lines = [self._format_log_html(it) for it in self.logs if self._matches_log(it)]
        self.log_view.setHtml("".join(html_lines))
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())
        self._kpi_events_total = len(self.logs)
        animate_kpi_number(self.kpi_events_val, self._kpi_events_total)

    def _on_log_item(self, item: dict[str, str]) -> None:
        self.logs.append(item)
        if len(self.logs) > 400:
            self.logs.pop(0)
        self.events_this_sec += 1
        self._kpi_events_total += 1
        animate_kpi_number(self.kpi_events_val, self._kpi_events_total)
        if self._matches_log(item):
            self.log_view.append(self._format_log_html(item))

    def _set_log_filter(self, key: str) -> None:
        self.log_filter = key
        idx_map = {"all": 0, "chat": 1, "join": 2, "admin": 3}
        idx = idx_map.get(key, 0)
        if self.log_filter_seg.current_index() != idx:
            self.log_filter_seg.set_index(idx, animate=True, notify=False)
        self._render_logs()

    def _clear_logs(self) -> None:
        self.logs.clear()
        self._render_logs()

    def _admin_act(self, action: str, target: str, detail: str = "") -> None:
        res = self.bridge.admin_action(action, target, detail)
        self._apply_status(res)

    def _send_announce(self) -> None:
        txt = self.announce_in.text().strip()
        if not txt:
            return
        self.announce_in.clear()
        res = self.bridge.admin_action("announce", "", txt)
        self._apply_status(res)

    def _toggle_config(self) -> None:
        animate_height_toggle(self.config_bar, not self.config_bar.isVisible(), 56, 220)

    def _toggle_tls(self) -> None:
        if self.running:
            return
        self.use_tls = not self.use_tls
        self.tls_toggle_btn.setText("TLS: Enabled" if self.use_tls else "TLS: Disabled")
        self.tls_toggle_btn.setObjectName("OkBtn" if self.use_tls else "DangerBtn")
        self.tls_toggle_btn.style().unpolish(self.tls_toggle_btn)
        self.tls_toggle_btn.style().polish(self.tls_toggle_btn)

    def _gen_admin_pass(self) -> None:
        if self.running:
            return
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
        self.pass_in.setText("".join(secrets.choice(alphabet) for _ in range(10)))

    def _toggle_server(self) -> None:
        if self.running:
            self._apply_status(self.bridge.stop_server())
            return
        try:
            tcp_port = int(self.port_in.text().strip())
            web_port = int(self.web_port_in.text().strip() or str(DEFAULT_WEB_PORT))
            if not (1 <= tcp_port <= 65535) or not (0 <= web_port <= 65535):
                raise ValueError
        except ValueError:
            return
        res = self.bridge.start_server(
            host=self.host_in.text().strip() or "0.0.0.0",
            port=tcp_port,
            password=self.pass_in.text() or DEFAULT_ADMIN_PASSWORD,
            use_tls=self.use_tls,
            web_port=web_port,
        )
        self._apply_status(res)

    def _open_share_dialog(self) -> None:
        if self._share_dialog is None:
            self._share_dialog = ShareQrDialog(self.bridge, self.theme, self)
        else:
            self._share_dialog.setStyleSheet(build_stylesheet(self.theme))
            self._share_dialog.refresh()
        self._share_dialog.show()
        self._share_dialog.raise_()

    def _copy_lan_ip(self) -> None:
        txt = self.lan_btn.text().replace("LAN ", "")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)

    def _launch_client(self) -> None:
        self.bridge.launch_client()

    def closeEvent(self, event: Any) -> None:
        self._stop_listener.set()
        self.bridge.unsubscribe(self._sub_q)
        self.bridge.shutdown()
        super().closeEvent(event)


def run_server_qt(auto_start: bool = True, enable_public_tunnel: bool = True) -> int:
    """Launch the native PySide6 Server Console."""
    app = QApplication.instance() or QApplication(sys.argv)
    bridge = ServerBridge(enable_gateway=True, enable_public_tunnel=enable_public_tunnel)
    win = ServerWindow(bridge, auto_start=auto_start)
    win.show()
    return int(app.exec())


_ = QInputDialog

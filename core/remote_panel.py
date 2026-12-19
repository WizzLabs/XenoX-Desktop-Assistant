"""Desktop-only controls for the mobile session. All owner decisions stay on Qt."""
import asyncio
import io
import os
import threading
import time
from concurrent.futures import Future

import qrcode
import uvicorn
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel, QPushButton, QVBoxLayout

from gateway.controller_route import ControllerRoute
from gateway.remote_control import OwnerSession, controller_app


async def answer_question(question):
    """Isolated text generation. No Live session, tool declarations, history, or local context."""
    from core.gemini import client
    try:
        with client(timeout_ms=12000) as provider:
            async with provider.aio as session:
                response = await session.models.generate_content(
                    model="gemini-2.5-flash-lite", contents=question,
                    config={"system_instruction": "You are XenoX in mobile Q&A. Answer in plain text. "
                            "You cannot access or operate the user's computer, files or memory.",
                            "max_output_tokens": 1024})
                return response.text
    except Exception:
        raise RuntimeError("Mobile Q&A unavailable") from None


class RemotePanel(QDialog):
    incoming = pyqtSignal(object)

    def __init__(self, window, button):
        super().__init__(window)
        self.window = window
        self.button = button
        self.session = self.server = self.worker = None
        self.setWindowTitle("XenoX mobile access")
        self.setFixedWidth(466)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(21,18,21,18)
        layout.setSpacing(10)
        heading=QLabel("Mobile access")
        heading.setStyleSheet("color:#bcefff;font-size:21px;font-weight:600")
        layout.addWidget(heading)
        self.note = QLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.chat = QCheckBox("Allow text questions via Gemini using desktop quota")
        self.allow = QCheckBox("Also allow muting the assistant microphone")
        self.quick = QCheckBox("Open a temporary public Cloudflare tunnel for testing")
        self.start = QPushButton("Enable access and create invitation")
        self.accept = QPushButton("Fingerprints match — approve selected access")
        self.stop = QPushButton("Revoke and disable mobile access")
        for item in (self.note, self.qr, self.allow, self.quick, self.start, self.chat, self.accept, self.stop):
            if isinstance(item,QPushButton):
                item.setMinimumHeight(36)
            layout.addWidget(item)
        self.stop.setStyleSheet("QPushButton {background:#392033;color:#ff9caf;border-color:#703751}")
        self.start.clicked.connect(self.enable)
        self.stop.clicked.connect(self.disable)
        self.accept.clicked.connect(self.approve)
        self.incoming.connect(self.receive)
        QApplication.instance().aboutToQuit.connect(self.disable)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def enable(self):
        if self.session or (self.worker and self.worker.is_alive()):
            return
        self.origin = os.getenv("XENOX_CONTROLLER_ORIGIN", "").strip().rstrip("/")
        if self.quick.isChecked():
            self.origin = ""
        self.route = ControllerRoute(self.origin)
        self.probing = False
        self.verified = False
        log = self.window._log.append_log
        owner = OwnerSession(lambda: self.window._muted, self.window._toggle_mute, log)

        async def dispatch(key, action, code):
            answer = Future()
            self.incoming.emit((owner, answer, time.monotonic() + 5, key, action, code))
            return await asyncio.wrap_future(answer)

        try:
            app = controller_app("https://pending.invalid" if self.quick.isChecked() else self.origin, dispatch, ask=answer_question)
            app.state.origin = None
            self.app = app
        except ValueError as error:
            self.note.setText(str(error) + " Mobile access remains disabled.")
            return
        config = uvicorn.Config(app, host="127.0.0.1", port=8766, access_log=False,
                                log_config=None, proxy_headers=False, ws="none",
                                timeout_keep_alive=5, limit_concurrency=32)
        self.server = uvicorn.Server(config)
        self.session = owner
        self.allow.setChecked(False)
        self.chat.setChecked(False)
        self.worker = threading.Thread(target=self.server.run, name="mobile-local", daemon=True)
        self.worker.start()
        log("REMOTE: Starting private controller on loopback.")
        self.timer.start(500)
        self.refresh()

    def receive(self, packet):
        owner, answer, deadline, *command = packet
        if not answer.set_running_or_notify_cancel():
            return
        try:
            if self.session is not owner or not self.verified or time.monotonic() >= deadline:
                raise PermissionError
            answer.set_result(owner.handle(*command))
        except Exception as error:
            answer.set_exception(error)
        if owner is self.session and owner.state == "revoked":
            # Authorization is already gone. Let the signed requester receive the
            # revocation response before closing its temporary connector.
            self.timer.stop()
            QTimer.singleShot(1000, lambda: self.disable() if self.session is owner else None)
        else:
            self.refresh()

    def approve(self):
        if self.session:
            self.session.approve(self.allow.isChecked(), self.chat.isChecked())
        self.refresh()

    def disable(self):
        if self.session:
            self.session.revoke()
            self.session = None
            self.route.close()
            self.verified = False
            self.quick.setChecked(False)
            self.server.should_exit = True
        self.timer.stop()
        self.refresh()

    def refresh(self):
        owner = self.session
        state = owner.check() if owner else "off"
        if owner and (state == "revoked" or not self.worker.is_alive()):
            failed = state != "revoked"
            self.disable()
            if failed:
                self.note.setText("Controller stopped. Check whether loopback port 8766 is available.")
            return
        if owner and self.server.started:
            if not self.probing:
                self.probing = True
                threading.Thread(target=self.route.prepare, args=(self.app,),
                                 name="mobile-route-check", daemon=True).start()
            process = self.route.process
            if self.route.error or (process is not None and process.poll() is not None):
                reason = self.route.error or "Temporary tunnel stopped."
                self.disable()
                self.note.setText(reason + " Mobile access is disabled.")
                return
            if self.route.ready and not self.verified:
                self.origin = self.route.origin
                owner.deadline = owner.clock() + 120
                self.verified = True
        self.button.setText("Mobile · " + state.capitalize())
        self.button.setToolTip(self.button.text())
        self.button.setAccessibleName(self.button.text())
        from glass import icon
        self.button.setIcon(icon("mobile","#ffb768" if self.session else "#a6bfdf"))
        self.quick.setVisible(not owner)
        self.start.setVisible(not owner)
        self.stop.setVisible(bool(owner))
        self.allow.setVisible(state == "pending")
        self.chat.setVisible(state == "pending")
        self.accept.setVisible(state == "pending")
        if state != "waiting":
            self.qr.clear()
        if not owner:
            self.note.setText("Disabled. Use a dedicated HTTPS route to 127.0.0.1:8766 or choose a temporary test URL. Temporary URLs change each session. "
                              "Access ends at revocation, expiry or application exit.")
        elif state == "waiting" and self.verified:
            if not self.qr.pixmap() or self.qr.pixmap().isNull():
                image = io.BytesIO()
                qrcode.make(self.origin + "/pwa/#" + owner.code).save(image, format="PNG")
                pix = QPixmap()
                pix.loadFromData(image.getvalue())
                self.qr.setPixmap(pix.scaledToWidth(300))
            self.note.setText(f"Scan within {max(0, int(owner.deadline-time.monotonic()))}s. "
                              f"Check the address on your phone.\n{self.origin}/pwa/\nCode: {owner.code}")
        elif state == "waiting":
            self.note.setText(self.route.note)
        elif state == "pending":
            self.note.setText("Compare this fingerprint with your phone before approving.\n" + owner.key[:16])
        else:
            self.note.setText(f"Connected: {owner.key[:16]}\nPermissions: {', '.join(owner.permissions)}"
                              f"\nExpires in {int((owner.deadline-time.monotonic()) / 60)} minutes. "
                              "Closing this window keeps access enabled.")


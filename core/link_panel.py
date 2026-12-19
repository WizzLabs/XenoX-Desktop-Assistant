"""Accountless Link controls, owned exclusively by the desktop UI thread."""
import io
import hashlib
import time
import qrcode
from PyQt6.QtCore import Qt,QTimer,pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (QApplication,QCheckBox,QDialog,QHBoxLayout,QInputDialog,
    QLabel,QListWidget,QMessageBox,QPushButton,QVBoxLayout)
from gateway.link import Trust
from gateway.lan import LocalConnector, interfaces
from PyQt6.QtWidgets import QComboBox, QFileDialog
from memory.config_manager import CONFIG_DIR


class LinkPanel(QDialog):
    packet=pyqtSignal(object)
    collision=pyqtSignal(object)

    def __init__(self,window,button):
        super().__init__(window)
        self.window,self.button=window,button
        CONFIG_DIR.mkdir(parents=True,exist_ok=True)
        self.trust=Trust(CONFIG_DIR/"link.sqlite",window)
        self.client=None
        self.rendered=""
        self.snapshot=None
        self.setWindowTitle("XenoX Link")
        self.setFixedWidth(470)
        layout=QVBoxLayout(self)
        layout.setContentsMargins(18,14,18,14)
        layout.setSpacing(7)
        def label(size):
            w=QLabel()
            w.setTextFormat(Qt.TextFormat.PlainText)
            w.setWordWrap(True)
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            w.setStyleSheet(f"font-size:{size}px;color:#9beaff")
            layout.addWidget(w)
            return w
        def row(*items):
            line=QHBoxLayout()
            layout.addLayout(line)
            buttons=[]
            for name,fn in items:
                b=QPushButton(name)
                b.setMinimumHeight(33)
                b.clicked.connect(fn)
                line.addWidget(b)
                buttons.append(b)
            return buttons
        self.title=label(18)
        self.note=label(13)
        self.network=QComboBox()
        self.network.setAccessibleName("Local network adapter")
        layout.addWidget(self.network)
        self.rescan,self.export=row(("Refresh networks",self.networks),("Export phone certificate",self.certificate))
        self.networks()
        self.qr=label(12)
        self.code=label(23)
        self.enable,self.stop=row(("Enable local Link",self.start),("Disconnect all and disable",self.disable))
        self.stop.setStyleSheet("color:#ffb0bb;background:#412133")
        self.new,self.cancel=row(("Pair new device",self.pair),("Cancel pairing",lambda:self.trust.offer(False)))
        self.options={}
        for key,title in (("mute","Mute desktop microphone"),("ask","Ask Gemini using desktop quota"),
                          ("task","Request desktop tasks · confirm each on desktop")):
            box=QCheckBox(title)
            self.options[key]=box
            layout.addWidget(box)
        self.match=QCheckBox("I compared both fingerprints and they match")
        layout.addWidget(self.match)
        self.approve,=row(("Approve this device",self.accept_phone))
        self.list=QListWidget()
        self.list.setFixedHeight(90)
        layout.addWidget(self.list)
        self.ops=row(("Grants",self.grants),("Rename",self.rename),("Disconnect",self.drop),("Revoke",self.forget),("Revoke all",self.clear))
        self.packet.connect(self.receive)
        self.collision.connect(self.retry)
        QApplication.instance().aboutToQuit.connect(self.disable)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def networks(self):
        self.network.clear()
        for name,address in interfaces():
            self.network.addItem(f"{name} · {address.ip}",address)

    def certificate(self):
        if not self.client or not self.client.anchor:
            return
        data=self.client.anchor.read_bytes()
        digest=hashlib.sha256(data).hexdigest()
        QMessageBox.information(self,"Trust this desktop only",
            "Transfer the public .cer file directly to your phone. Verify its SHA-256 fingerprint before trusting it as a CA. Never bypass a browser warning.\n\n"+
            digest[:32]+"\n"+digest[32:]+"\n\nRemove this certificate when you stop using Link.")
        destination,_=QFileDialog.getSaveFileName(self,"Export public certificate","XenoX-Link.cer","Certificate (*.cer)")
        if destination:
            try:
                with open(destination,"xb") as out:
                    out.write(data)
            except OSError:
                QMessageBox.warning(self,"Export failed","Choose a new filename in a writable folder.")

    def start(self):
        if self.client or self.network.currentData() is None:
            return
        self.trust.reset()
        self.client=LocalConnector(self,self.network.currentData())
        self.client.thread.start()
        self.trust.log("Link","starting on the selected local network")
        self.timer.start(400)
        self.refresh()

    def disable(self):
        if self.client:
            self.client.stop.set()
            self.client=None
            self.trust.log("Link","disabled")
        self.timer.stop()
        self.trust.reset()
        self.refresh()

    def pair(self):
        if self.client and self.client.online:
            self.trust.offer(True)
            self.match.setChecked(False)
            for box in self.options.values():
                box.setChecked(False)
            self.refresh()

    def retry(self,packet):
        client,code=packet
        if client is self.client and code==self.trust.code:
            self.pair()

    def accept_phone(self):
        if self.client and self.client.online and self.match.isChecked():
            self.trust.approve(["status"]+[k for k,b in self.options.items() if b.isChecked()])
            self.refresh()

    def receive(self,packet):
        client,f,deadline,args=packet
        if not f.set_running_or_notify_cancel():
            return
        try:
            if client is not self.client or not client.online or time.monotonic()>=deadline:
                raise PermissionError
            result=self.trust.handle(*args)
            client.offer=self.trust.code
            f.set_result(result)
        except Exception as e:
            f.set_exception(e)

    def selected(self):
        item=self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def grants(self):
        key=self.selected()
        if not key:
            return
        dialog=QDialog(self)
        dialog.setWindowTitle("Permissions · "+key[:16])
        layout=QVBoxLayout(dialog)
        layout.addWidget(QLabel("Status is always included. Changes end the current session."))
        saved=self.trust.db.execute("SELECT grants FROM phones WHERE key=?",(key,)).fetchone()[0]
        boxes={}
        for perm,source in self.options.items():
            box=QCheckBox(source.text())
            box.setChecked(perm in saved.split(","))
            boxes[perm]=box
            layout.addWidget(box)
        save=QPushButton("Save and allow reconnection")
        save.clicked.connect(dialog.accept)
        layout.addWidget(save)
        if dialog.exec():
            updated=["status"]+[k for k,b in boxes.items() if b.isChecked()]
            with self.trust.db:
                self.trust.db.execute("UPDATE phones SET grants=? WHERE key=?",(",".join(updated),key))
            self.trust.disconnect(key)
            self.trust.blocked.discard(key)
            self.refresh()

    def rename(self):
        key=self.selected()
        if key:
            name,ok=QInputDialog.getText(self,"Rename phone","Device name")
            if ok:
                self.trust.rename(key,name)
                self.refresh()

    def drop(self):
        key=self.selected()
        if key:
            self.trust.disconnect(key)
            self.refresh()

    def forget(self):
        key=self.selected()
        if key and self.confirm("Revoke "+key[:16]+"? Fresh pairing will be required."):
            self.trust.disconnect(key,True)
            self.refresh()

    def confirm(self,text):
        b=QMessageBox.StandardButton
        return QMessageBox.question(self,"XenoX Link",text,b.Yes|b.No,b.No)==b.Yes

    def clear(self):
        if self.confirm("Revoke every trusted phone and disable Link?"):
            self.disable()
            for key,*_ in self.trust.rows():
                self.trust.disconnect(key,True)
            self.refresh()

    def refresh(self):
        c,t=self.client,self.trust
        now=time.monotonic()
        if c and not c.thread.is_alive():
            reason=c.note
            self.disable()
            self.note.setText(reason)
            return
        if t.deadline and now>=t.deadline:
            t.offer(False)
        if c:
            c.offer=t.code
        ready=bool(c and c.online)
        pending=bool(t.pending)
        visible=bool(ready and t.code and c.registered==t.code)
        enabled=bool(c)
        self.enable.setVisible(not enabled)
        self.enable.setEnabled(self.network.count()>0)
        self.network.setVisible(not enabled)
        self.rescan.setVisible(not enabled)
        self.export.setVisible(ready)
        self.stop.setVisible(enabled)
        self.new.setVisible(ready)
        self.new.setText("Generate new code" if t.deadline else "Pair new device")
        self.cancel.setVisible(bool(t.deadline))
        self.qr.setVisible(visible)
        self.code.setVisible(visible or pending)
        if not visible:
            self.qr.clear()
            self.rendered=""
        if visible and self.rendered!=t.code:
            data=io.BytesIO()
            qrcode.make(c.origin+"/pwa/#"+t.code).save(data,format="PNG")
            pix=QPixmap()
            pix.loadFromData(data.getvalue())
            self.qr.setPixmap(pix.scaledToWidth(192))
            self.rendered=t.code
        for w in (*self.options.values(),self.match,self.approve):
            w.setVisible(pending)
        self.approve.setEnabled(ready and self.match.isChecked())
        self.code.setText(t.pending[:16] if pending else t.code if visible else "")
        self.title.setText("XenoX Link · "+(c.note if c else "Local network"))
        text=("Both devices must be on the same local network. First trust the exported certificate on the phone. Open "+c.origin+"/pwa/ and select Pair new device here. Closing this panel leaves Link on.") if ready else "Starting local HTTPS…"
        if not enabled:
            text="Connect both devices to the same local network. Choose your Wi-Fi or Ethernet adapter. Enabling reconnects trusted phones for up to eight hours." if self.enable.isEnabled() else "Join a private Wi-Fi or Ethernet network, then refresh networks."
        if t.deadline:
            text=("Compare the fingerprint on the phone. Status is included." if pending else
                  "Open "+c.origin+"/pwa/ and enter the code or scan the QR." if visible else "Registering invitation…")
            text+=f"   {int(t.deadline-now)}s"
        self.note.setText(text)
        rows=[]
        for key,name,grants,seen in t.rows():
            state="Disconnected" if key in t.blocked else "Expired" if t.active.get(key,now+1)<=now else "Active" if ready and key in t.active and time.time()-seen<90 else "Trusted"
            rows.append((key,f"{name} · {state} · {key[:12]}\n{grants}  ·  "+time.strftime("%d %b %H:%M",time.localtime(seen))))
        if rows!=self.snapshot:
            current=self.selected()
            self.snapshot=rows
            self.list.clear()
            for i,(key,line) in enumerate(rows):
                self.list.addItem(line)
                self.list.item(i).setData(Qt.ItemDataRole.UserRole,key)
                if key==current:
                    self.list.setCurrentRow(i)
            if rows and not self.selected():
                self.list.setCurrentRow(0)
        for b in self.ops:
            b.setEnabled(bool(rows))
        self.list.setVisible(bool(rows))
        self.button.setText("Devices · "+("Approval" if pending else "LAN on" if ready else "Starting" if c else "Off"))
        self.button.setToolTip(self.title.text())
        from glass import icon
        self.button.setIcon(icon("devices","#ffbe73" if c else "#a6bfdf"))
        if self.isVisible():
            self.adjustSize()

"""Shared desktop surfaces, vector glyphs and audio-reactive scene."""
import math
import random
import time
from PyQt6.QtCore import Qt, QTimer, QPointF, QRectF, QSize, QSettings, QPropertyAnimation, QEasingCurve
from PyQt6.QtGui import QColor, QPainter, QPixmap, QIcon, QPen, QFont, QPainterPath, QRadialGradient, QLinearGradient
from PyQt6.QtWidgets import QWidget, QPushButton
from PyQt6.QtSvg import QSvgRenderer
from filament import paint_orb

PREF = QSettings("XenoX", "Appearance")
def reduced():
    return PREF.value("still", False, type=bool)

def animate(widget, prop, end, duration=225):
    anim = QPropertyAnimation(widget, prop, widget)
    anim.setDuration(0 if reduced() else duration)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.setEndValue(end)
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

def reveal(widget):
    if reduced():
        return
    end=widget.pos()
    widget.move(end.x(),end.y()+9)
    animate(widget,b"pos",end)

PATHS = {

"home":"M3 11L12 3l9 8v10h-6v-7H9v7H3Z",
"memory":"M4 6a8 3 0 1 0 16 0a8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
"tools":"M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M17 14v6m-3-3h6",
"mobile":"M7 2h10q2 0 2 2v16q0 2-2 2H7q-2 0-2-2V4q0-2 2-2M10 18h4",
"devices":"M2 4h20v13H2z M12 17v4m-5 0h10",
"provider":"M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10",
"settings":"M3 6h4m4 0h10M3 17h10m4 0h4M7 3h4v6H7zM13 14h4v6h-4z",
"mic":"M8 6a4 4 0 0 1 8 0v5a4 4 0 0 1-8 0z M4 10a8 8 0 0 0 16 0M12 18v4",
"attach":"M8 13l7-7a3 3 0 0 1 4 4L9 20a5 5 0 0 1-7-7L13 2M6 16l10-10",
"send":"M4 3l17 9-17 9 3-9zM7 12h14",
"menu":"M3 4h18v16H3z M9 4v16",
"bell":"M4 17h16l-2-4V9A6 6 0 0 0 6 9v4zM10 21h4",
"search":"M17 10a7 7 0 1 1-14 0a7 7 0 0 1 14 0M15 15l6 6",
"pulse":"M2 12h5l3-8 4 16 3-8h5",
"file":"M5 3h9l5 5v13H5zM14 3v6h5M9 14h6M9 17h4",
"globe":"M21 12a9 9 0 1 1-18 0a9 9 0 1 1 18 0M3 12h18M12 3q-8 9 0 18q8-9 0-18",
}
def icon(name, color="#9fb9df"):
    if name == "brand":
        from pathlib import Path
        return QIcon(str(Path(__file__).resolve().parent / "pwa" / "icon-512.png"))
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" d="{PATHS[name]}"/></svg>'
    pix = QPixmap(80,80)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    QSvgRenderer(svg.encode()).render(p)
    p.end()
    return QIcon(pix)

SURFACE = "qlineargradient(x1:0,y1:0,x2:0.8,y2:1,stop:0 #162841,stop:0.55 #0e1b31,stop:1 #0a1427)"
BUTTON = """QPushButton {background:rgba(111,157,215,24);color:#dfeeff;border:1px solid #293e59;border-radius:13px;padding:4px}
QPushButton:hover,QPushButton:focus {background:#203e60;border-color:#517ca2}
QPushButton:pressed,QPushButton:checked {background:#14486a;color:#81ecff}
QPushButton:disabled {color:#7990aa}"""
THEME = """QMainWindow,QDialog,QMessageBox,QMenu {background:#0b1426;color:#eff5ff}
QLabel,QCheckBox,QRadioButton,QGroupBox {color:#deebff;background:transparent}
QLineEdit,QTextEdit,QPlainTextEdit,QComboBox,QSpinBox,QAbstractItemView {color:#eef6ff;background:#101e34;border:1px solid #30455e;border-radius:10px;padding:6px;selection-background-color:#18618a}
QMenu::item {padding:8px 18px} QMenu::item:selected {background:#214063}
QScrollBar:vertical {background:transparent;width:7px} QScrollBar::handle:vertical {background:#374f6c;border-radius:3px;min-height:24px}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0}""" + BUTTON

def button(key, title, action):
    b = QPushButton()
    b.setIcon(icon(key))
    b.setIconSize(QSize(19,19))
    b.setAccessibleName(title)
    b.setToolTip(title)
    b.setFixedSize(38,38)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.clicked.connect(action)
    return b

def glow(p,x,y,r,color):
    g=QRadialGradient(x,y,r)
    g.setColorAt(0,QColor(color))
    g.setColorAt(1,QColor(0,0,0,0))
    p.setBrush(g)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(x,y),r,r)

class NavButton(QPushButton):
    def paintEvent(self,event):
        from PyQt6.QtWidgets import QStyleOptionButton,QStyle
        if self.width()>=160:
            return super().paintEvent(event)
        opt=QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text=""
        p=QPainter(self)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton,opt,p,self)

class Sky(QWidget):
    def paintEvent(self,event):
        if getattr(self,"cache",None) is None or self.cache.size()!=self.size():
            w,h=self.width(), self.height()
            self.cache=QPixmap(self.size())
            self.cache.fill(QColor("#050b19"))
            p=QPainter(self.cache)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            glow(p,w*.35,h*.42,w*.43,"#173758")
            glow(p,w*.68,h*.56,w*.32,"#271c50")
            rng=random.Random(704)
            for i in range(w*h//2100):
                p.setPen(QPen(QColor(150,200,255,rng.randrange(25,156)),rng.uniform(.4,1.8)))
                p.drawPoint(QPointF(rng.random()*w,rng.random()*h))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for layer in range(2):
                for i in range(55):
                    path=QPainterPath(QPointF(0,h*(.39+i*.003)))
                    path.cubicTo(w*.29,h*(.47+i*.003+layer*.1),w*.55,h*(.93-i*.002),w,h*(.41+i*.003-layer*.06))
                    p.setPen(QPen(QColor(79+layer*86,153,255,round(19*(1-i/55))),.8))
                    p.drawPath(path)
            p.end()
        QPainter(self).drawPixmap(0,0,self.cache)

class Orb(QWidget):
    def __init__(self,assistant_name="XenoX",parent=None):
        super().__init__(parent)
        self._assistant_name=assistant_name
        self.muted=self.speaking=False
        self.state="INITIALISING"
        self._live_amp=self.amp=self.phase=self.error_until=0.
        self.last=time.monotonic()
        self.budget=1.
        self._tmr=QTimer(self)
        self._tmr.timeout.connect(self.tick)
        self._tmr.setTimerType(Qt.TimerType.PreciseTimer)
        self._tmr.start(32)
        self.setMinimumSize(120,110)
        self.reload()
    def reload(self):
        self.still=reduced()
        self.limit=.5 if PREF.value("eco",False,type=bool) else 1.
        self.update()
    def set_audio_level(self,level):
        self._live_amp=max(0,min(1,float(level)))
        self.sample=time.monotonic()
    def push_visemes(self,frames,hop,at):
        # Speech energy is supplied directly by the PCM playback callback.
        pass
    def tick(self):
        if not self.isVisible() or self.window().isMinimized():
            self._tmr.setInterval(350)
            return
        now=time.monotonic()
        dt=min(.15,now-self.last)
        self.last=now
        quiet=self.state.lower() in ("idle","sleeping","initialising","disconnected")
        interval=400 if self.still else 72 if quiet else 16 if self.budget>.7 else 33
        if self._tmr.interval()!=interval:
            self._tmr.setInterval(interval)
        if not self.still:
            self.phase+=dt*{"sleeping":.24,"initialising":.16,"thinking":1.7,"executing":1.4}.get(self.state.lower(),1.)
            level=self._live_amp if now-getattr(self,"sample",0)<.22 else 0
            self.amp+=(level-self.amp)*min(1,dt*13)
        if not self.still or getattr(self,"last_state",None)!=(self.state,self.muted,bool(getattr(self.window(),"_confirm_overlay",None)),now<self.error_until):
            self.update()
    def paintEvent(self,e):
        start=time.monotonic()
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w,h=self.width(),self.height()
        cx,cy=w*.5,h*.455
        r=min(w*.393,h*.322)
        state=self.state.lower()
        if getattr(self.window(),"_confirm_overlay",None):
            state="approval"
        elif start<self.error_until:
            state="error"
        if state=="initialising":
            state="disconnected"
        p.save()
        p.translate(cx,cy+r*1.21)
        p.scale(1,.104)
        glow(p,0,0,r*1.22,"#782b99ed")
        p.restore()
        p.save()
        self.last_state=(self.state,self.muted,bool(getattr(self.window(),"_confirm_overlay",None)),start<self.error_until)
        quality=min(self.limit,self.budget)
        if getattr(self,"visual_state",state)!=state and not self.still:
            self.previous=getattr(self,"frame",None)
            self.changed=start
        self.visual_state=state
        from PyQt6.QtGui import QImage
        size=640 if quality>.72 else 392
        image=QImage(size,size,QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter=QPainter(image)
        try:
            paint_orb(painter,size/2,size/2,size*.305,self.phase,state,0 if self.still else self.amp,quality)
        finally:
            painter.end()
        self.frame=image
        dst=QRectF(cx-r/.61,cy-r/.61,r/.305,r/.305)
        # Feather the halo inside the available canvas, including narrow splits.
        mask=QPainter(image)
        mask.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        for horizontal,span in ((True,w),(False,h)):
            fraction=min(.995,span/dst.width())
            edge=(1-fraction)/2
            g=QLinearGradient(0,0,size if horizontal else 0,0 if horizontal else size)
            g.setColorAt(edge,QColor(0,0,0,0))
            g.setColorAt(edge+.047,QColor(0,0,0,255))
            g.setColorAt(1-edge-.047,QColor(0,0,0,255))
            g.setColorAt(1-edge,QColor(0,0,0,0))
            mask.fillRect(image.rect(),g)
        mask.end()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        fade=min(1,(start-getattr(self,"changed",-1))/.25)
        if fade<1 and getattr(self,"previous",None) is not None:
            p.setOpacity(1-fade)
            p.drawImage(dst,self.previous)
            p.setOpacity(fade)
        p.drawImage(dst,image)
        p.restore()
        label={"approval":"Waiting for approval","error":"Action failed"}.get(state,self.state.capitalize())
        if self.muted:
            label+="  ·  Mic muted"
        if self.accessibleName()!=label:
            self.setAccessibleName(label)
        f=QFont("Segoe UI")
        f.setPixelSize(14 if h>300 else 12)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        width=p.fontMetrics().horizontalAdvance(label)+53
        y=min(h-33,h*.873,cy+r*1.41)
        p.setPen(QColor("#364c69"))
        p.setBrush(QColor("#e9101c30"))
        p.drawRoundedRect(QRectF(cx-width/2,y,width,32),16,16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor({"approval":"#ffc46d","error":"#ff748c","sleeping":"#a998ff","disconnected":"#889ab2"}.get(state,"#57e8d4")))
        p.drawEllipse(QPointF(cx-width/2+19,y+16),4,4)
        p.setPen(QColor("#eff6ff"))
        p.drawText(QRectF(cx-width/2+7,y,width,32),Qt.AlignmentFlag.AlignCenter,label)
        p.end()
        elapsed=time.monotonic()-start
        self.budget=max(.5,min(1.,self.budget+(-.05 if elapsed>.017 else .01 if elapsed<.011 else 0)))

class Trace(QWidget):
    def __init__(self,label,color,parent=None):
        super().__init__(parent)
        self.label,self.color=label,color
        self.history=[0]*34
        self.text="—"
        self.setFixedHeight(27)
        self.progress=1.
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.advance)
    def advance(self):
        self.progress=min(1,self.progress+.08)
        if self.progress>=1:
            self.timer.stop()
        self.update()
    def set_value(self,pct,text):
        self.history=self.history[1:]+[pct]
        self.text=text
        self.progress=1 if reduced() else 0
        self.timer.start(16)
    def paintEvent(self,e):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor("#b3c7e0"))
        p.drawText(0,18,self.label)
        p.setPen(QColor(self.color))
        p.drawText(48,18,self.text)
        path=QPainterPath()
        for i,y in enumerate(self.history):
            if i==33:
                y=self.history[-2]*(1-self.progress)+y*self.progress
            pos=QPointF(117+(self.width()-118)*i/33,23-.19*y)
            if i: path.lineTo(pos)
            else: path.moveTo(pos)
        p.setPen(QPen(QColor(self.color),1.6))
        p.drawPath(path)


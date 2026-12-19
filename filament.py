"""Procedural plasma volume. Qt raster and accelerated paint engines share the same paths."""
from functools import lru_cache
from math import sin, cos, pi

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QImage, QColor, QPainter, QPen, QPolygonF, QRadialGradient, QLinearGradient


def _poly(points):
    poly = QPolygonF()
    poly.resize(len(points))
    # Qt 6 QPointF is two contiguous qreal doubles. Keep the buffer local to the copy.
    data = poly.data()
    data.setsize(len(points)*16)
    np.frombuffer(data, dtype=np.float64).reshape(-1, 2)[:] = points
    return poly


@lru_cache(maxsize=4)
def _seeds(n):
    rng = np.random.default_rng(101)
    return rng.uniform(-1, 1, (n, 4))


@lru_cache(maxsize=32)
def _sprite(size, stops):
    x = y = size
    sprite = QImage(2*size, 2*size, QImage.Format.Format_ARGB32_Premultiplied)
    sprite.fill(0)
    p = QPainter(sprite)
    p.setPen(Qt.PenStyle.NoPen)
    g = QRadialGradient(x, y, size)
    for pos, c, a in stops:
        g.setColorAt(pos, QColor(*c, a))
    p.setBrush(g)
    p.drawEllipse(QPointF(x, y), size, size)
    p.end()
    return sprite


def _cloud(p, x, y, size, stops):
    p.drawImage(QRectF(x-size, y-size, 2*size, 2*size), _sprite(size, tuple(stops)))


def paint_orb(painter, cx, cy, radius, seconds, state, level, quality):
    if radius <= 0:
        return
    painter.save()
    try:
        painter.translate(cx, cy)
        painter.scale(radius/150, radius/150)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        _volume(painter, seconds, state.lower(), min(1., max(0., level)),
                min(1., max(.5, quality)))
    finally:
        painter.restore()


def _volume(p, t, state, level, quality):
    cyan, blue, violet = (0, 217, 255), (27, 87, 255), (155, 78, 255)
    if state in ("approval", "waiting", "waiting for approval"):
        cyan, blue, violet = (255, 218, 113), (243, 101, 11), (255, 152, 34)
    elif state == "error":
        cyan, blue, violet = (255, 101, 88), (210, 30, 48), (255, 78, 116)
    elif state in ("disconnected", "offline", "initialising"):
        cyan, blue, violet = (149, 184, 215), (74, 98, 127), (115, 128, 151)
        p.setOpacity(p.opacity() * .56)
    elif state == "sleeping":
        p.setOpacity(p.opacity() * .73)
    elif state in ("thinking", "processing"):
        cyan, violet = (89, 169, 255), (197, 91, 255)
    active = state in ("executing", "processing")
    audio = level if state in ("listening", "speaking") else 0.
    p.scale(1 + .013*sin(1.3*t) + .055*audio, 1 + .013*sin(1.3*t) + .055*audio)
    p.setPen(Qt.PenStyle.NoPen)
    _cloud(p, 0, 0, 261, [(0, blue, 92), (.55, blue, 51), (.74, blue, 23), (1, blue, 0)])
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
    _cloud(p, 0, 0, 154, [(0, blue, 6), (.57, blue, 13), (.86, blue, 59),
                            (.962, blue, 109), (.972, cyan, 111), (.981, blue, 32), (1, blue, 0)])
    for x,y,c in [(-104, -48, cyan), (102, 35, violet), (-50, 112, blue)]:
        _cloud(p, x + 8*cos(t), y + 9*sin(t), 116, [(0, c, 95), (.45, c, 41), (1, c, 0)])
    # Sample twisted ribbons on nested shells, tilt in three dimensions, perspective
    # project. Back faces recede through the plasma with depth-dependent absorption.
    n = int(128*quality)
    strands = int(12*quality)
    theta = np.linspace(0, 2*pi, n+1)
    offsets = np.linspace(-1, 1, strands)[:, None]
    for i, (radius, tilt, roll, pigment) in enumerate([
        (138, .13, .15, cyan), (139, -.24, -.22, violet),
        (129, .67, .83, blue), (112, -.85, -.85, violet),
        (105, 1.03, -.29, cyan), (146, .16, .08, cyan),
    ]):
        phase = t*.53 + i*2.1
        bend = offsets*(.22 if i not in (0, 5) else .066)
        angle = theta + (t*.7 if active else .13*sin(phase)) + i
        lat = (bend + (.24 + audio*.105)*np.sin(3*angle + phase + 1.9*bend)
               + .19*np.sin(2*angle - phase*.65 - 2*bend)
               + (.047 + audio*.09)*np.sin(6*angle - phase + 5*bend))
        r = radius*(1 + .024*np.sin(5*angle + phase + offsets)
                    + audio*.07*np.sin(8*angle - t*3) - .026*offsets)
        a, b = tilt + .2*sin(phase), roll + .38*sin(.4*phase)
        x = r*np.cos(lat)*np.cos(angle)
        y = r*np.cos(lat)*np.sin(angle)
        z = r*np.sin(lat)
        y, z = y*cos(a) - z*sin(a), y*sin(a) + z*cos(a)
        k = 1/(1.03-z/760)
        xy = np.stack(((x*cos(b)-y*sin(b))*k, (x*sin(b)+y*cos(b))*k), axis=-1)
        transmission = .71 + .27*z.mean(axis=1)/radius
        for j, pts in enumerate(xy):
            poly = _poly(pts)
            if j == strands//2:
                for width, opacity in ([(8, 19), (3, 44)] if quality > .7 else [(5, 32)]):
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                    p.setPen(QPen(QColor(*pigment, opacity), width))
                    p.drawPolyline(poly)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(QColor(*pigment, int((54 if j%4 else 118)*transmission[j])), .85)
            p.setPen(pen)
            p.drawPolyline(poly)
        # Localised specular glints sweep along each central strand.
        mid = strands//2
        path = xy[mid, :-1]
        position = (phase*.13 % 1)*n
        index = int(position)
        span = n//9
        indices = np.arange(index-span, index+span+1)
        arc = (path[indices % n]*(1-position+index)
               + path[(indices+1) % n]*(position-index))
        glow = QLinearGradient(QPointF(*arc[0]), QPointF(*arc[-1]))
        for pos, opacity in [(0, 0), (.5, 223), (1, 0)]:
            glow.setColorAt(pos, QColor(174, 218, 255, opacity))
        p.setPen(QPen(glow, 1.3))
        p.drawPolyline(_poly(arc))
        p.setPen(Qt.PenStyle.NoPen)
        x, y = arc[span]
        _cloud(p, x, y, 34, [(0, pigment, 165), (.28, pigment, 46), (1, pigment, 0)])
    # Differential rotation of a seeded particle field, with perspective parallax.
    u,v,w,f = _seeds(460 if quality >= .75 else 196).T
    angle = u*pi + t*(.15+.07*w)
    r = (w+1)*68+27
    y = v*r
    d = np.sqrt(1-v*v)*r
    z = np.cos(angle)*d
    x = np.sin(angle)*d
    k = (1 + audio*.11)/(1-z/710)
    positions = np.stack((x*k, (y+4*np.sin(t+f*5))*k), axis=-1)
    brightness = z/300 + .23*np.sin(f*12+t*1.25)
    for lo, hi, width, opacity in [(-1,0,1,74), (0,.29,1.4,154), (.29,1,2,229)]:
        pen = QPen(QColor(*cyan, opacity), width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        pts = positions[(brightness>lo)&(brightness<=hi)]
        if len(pts):
            p.drawPoints(_poly(pts))


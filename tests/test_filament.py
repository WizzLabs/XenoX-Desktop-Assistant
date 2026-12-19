import unittest

import numpy as np
from PyQt6.QtGui import QImage, QPainter

from filament import paint_orb


class OrbTests(unittest.TestCase):
    def frame(self, state, level=0., seconds=1., quality=.5):
        image = QImage(220, 220, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        try:
            transform = painter.transform()
            mode = painter.compositionMode()
            paint_orb(painter, 110, 110, 76, seconds, state, level, quality)
            self.assertEqual(painter.transform(), transform)
            self.assertEqual(painter.compositionMode(), mode)
        finally:
            painter.end()
        return np.frombuffer(image.constBits().asstring(image.sizeInBytes()),
                             dtype=np.uint32)

    def test_audio_only_moves_active_states(self):
        self.assertTrue(np.array_equal(self.frame("idle"), self.frame("idle", 1)))
        for state in ("speaking", "listening"):
            self.assertFalse(np.array_equal(self.frame(state), self.frame(state, 1)))

    def test_color_and_motion(self):
        idle = self.frame("idle")
        self.assertGreater(np.count_nonzero(idle), 10000)
        self.assertLess(self.frame("sleeping").sum(), idle.sum())
        for state in ("error", "approval"):
            frame = self.frame(state)
            self.assertGreater(((frame >> 16) & 255).sum(), (frame & 255).sum())
        for state in ("executing", "thinking", "disconnected"):
            self.assertFalse(np.array_equal(self.frame(state, quality=1),
                                            self.frame(state, seconds=2, quality=1)))

import unittest

from core.viseme import VisemeStream, coverage, text_to_visemes, to_latin


class VisemeCharacterizationTests(unittest.TestCase):
    def test_latin_reduction_handles_accents_undecomposed_cyrillic_and_greek(self):
        self.assertEqual("u", to_latin("Ü"))
        self.assertEqual("l", to_latin("ł"))
        self.assertEqual("j", to_latin("ж"))
        self.assertEqual("o", to_latin("ω"))

    def test_unsupported_script_has_zero_coverage_and_no_text_visemes(self):
        self.assertEqual(0.0, coverage("你好"))
        self.assertEqual([], text_to_visemes("你好"))

    def test_digraphs_and_lip_closures_use_current_duration_weights(self):
        self.assertEqual(
            [("S", 0.9), ("O", 1.1), ("E", 1.05), ("E", 0.35), ("MBP", 0.5)],
            text_to_visemes("shoe m"),
        )

    def test_word_gap_repeats_the_previous_shape_as_a_short_beat(self):
        self.assertEqual(
            [("AA", 1.15), ("AA", 0.35)],
            text_to_visemes("a a"),
        )

    def test_punctuation_inserts_the_current_rest_weight(self):
        self.assertEqual(
            [("AA", 1.15), ("REST", 1.4), ("MBP", 0.5)],
            text_to_visemes("a,m"),
        )

    def test_silent_audio_does_not_consume_pending_text(self):
        stream = VisemeStream()
        stream.feed_text("map")
        pending = stream.pending

        frames = stream.frames([(0.0, 0.8, 0.4)], hop=0.02)

        self.assertEqual([(0.0, 0.0, 0.0)], frames)
        self.assertEqual(pending, stream.pending)


if __name__ == "__main__":
    unittest.main()

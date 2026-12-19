import unittest

from actions.browser_control import _normalize_url


class UrlNormalizationCharacterizationTests(unittest.TestCase):
    def test_empty_url_becomes_about_blank(self):
        self.assertEqual("about:blank", _normalize_url("   "))

    def test_bare_word_gains_dot_com_and_https(self):
        self.assertEqual("https://instagram.com", _normalize_url("instagram"))

    def test_domain_gains_https_without_an_extra_suffix(self):
        self.assertEqual("https://example.org/path", _normalize_url(" example.org/path "))

    def test_any_value_containing_scheme_separator_passes_through_unchanged(self):
        self.assertEqual("custom://resource", _normalize_url("custom://resource"))

    def test_current_bare_localhost_behavior_is_characterized(self):
        self.assertEqual("https://localhost.com", _normalize_url("localhost"))


if __name__ == "__main__":
    unittest.main()

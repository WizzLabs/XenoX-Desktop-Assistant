import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memory import memory_manager


class MemoryCharacterizationTests(unittest.TestCase):
    def test_empty_memory_formats_as_an_empty_prompt_block(self):
        self.assertEqual("", memory_manager.format_memory_for_prompt(None))
        self.assertEqual("", memory_manager.format_memory_for_prompt({}))

    def test_identity_and_language_use_the_current_prompt_wording(self):
        memory = {
            "identity": {
                "name": {"value": "Ada", "updated": "2026-01-01"},
                "language": "Turkish",
                "favorite_editor": {"value": "Vim", "updated": "2026-01-02"},
            }
        }

        rendered = memory_manager.format_memory_for_prompt(memory)

        self.assertTrue(rendered.endswith("\n"))
        self.assertIn("Name: Ada", rendered)
        self.assertIn("Favorite Editor: Vim", rendered)
        self.assertIn("Has spoken to you in: Turkish", rendered)
        self.assertIn("always answer in the language of their CURRENT message", rendered)

    def test_category_cap_moves_the_seventh_item_to_the_recall_index(self):
        preferences = {
            f"preference_{index}": {
                "value": f"value {index}",
                "updated": f"2026-01-{index + 1:02d}",
            }
            for index in range(7)
        }

        rendered = memory_manager.format_memory_for_prompt({"preferences": preferences})

        self.assertEqual(6, rendered.count("  - Preference "))
        self.assertIn("[ALSO REMEMBERED", rendered)
        self.assertIn("preference 0", rendered)

    def test_search_prefers_an_exact_key_match_and_reports_remaining_rows(self):
        memory = {
            "projects": {
                "alpha": {"value": "Primary project", "updated": "2026-01-01"},
                "beta": {"value": "Contains alpha notes", "updated": "2026-01-02"},
            },
            "sessions": [{"summary": "not a searchable dictionary"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            path.write_text(json.dumps(memory), encoding="utf-8")
            with patch.object(memory_manager, "MEMORY_PATH", path):
                result = memory_manager.search_memory("alpha", limit=1)

        lines = result.splitlines()
        self.assertEqual("Stored facts matching 'alpha':", lines[0])
        self.assertEqual("projects/alpha: Primary project", lines[1])
        self.assertEqual("(+1 more — search with a narrower keyword)", lines[2])

    def test_empty_search_lists_stored_facts_in_key_order_when_scores_tie(self):
        memory = {
            "notes": {
                "zebra": {"value": "last alphabetically"},
                "apple": {"value": "first alphabetically"},
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            path.write_text(json.dumps(memory), encoding="utf-8")
            with patch.object(memory_manager, "MEMORY_PATH", path):
                result = memory_manager.search_memory("")

        self.assertEqual(
            [
                "Everything currently stored:",
                "notes/apple: first alphabetically",
                "notes/zebra: last alphabetically",
            ],
            result.splitlines(),
        )

    def test_missing_search_term_uses_the_current_not_found_message(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            path.write_text(json.dumps({"notes": {"alpha": "known"}}), encoding="utf-8")
            with patch.object(memory_manager, "MEMORY_PATH", path):
                result = memory_manager.search_memory("missing")

        self.assertEqual("Nothing stored about 'missing'.", result)


if __name__ == "__main__":
    unittest.main()

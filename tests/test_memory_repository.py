import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from memory import memory_manager
from memory.memory_repository import (
    CURRENT_MEMORY_SCHEMA_VERSION,
    MEMORY_SCHEMA_VERSION_KEY,
    MemoryDataError,
    MemoryRepository,
    empty_memory,
)


class MemoryRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "long_term.json"
        self.lock = threading.RLock()
        self.repository = MemoryRepository(self.path, lock=self.lock)

    def tearDown(self):
        self.temp.cleanup()

    def _write(self, value):
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def test_missing_file_returns_current_empty_memory_without_creating_file(self):
        self.assertEqual(self.repository.load(), empty_memory())
        self.assertFalse(self.path.exists())

    def test_loading_empty_object_supplies_existing_categories(self):
        self._write({})

        loaded = self.repository.load()

        self.assertEqual(loaded, empty_memory())
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(
            stored[MEMORY_SCHEMA_VERSION_KEY], CURRENT_MEMORY_SCHEMA_VERSION
        )

    def test_loading_existing_memory_preserves_entries_and_unknown_sections(self):
        original = {
            MEMORY_SCHEMA_VERSION_KEY: CURRENT_MEMORY_SCHEMA_VERSION,
            "identity": {"name": {"value": "Ada"}},
            "monitors": {"xenox": {"topic": "XenoX"}},
            "future_compatible": {"kept": True},
        }
        self._write(original)

        loaded = self.repository.load()

        self.assertEqual(loaded["identity"], original["identity"])
        self.assertEqual(loaded["monitors"], original["monitors"])
        self.assertEqual(loaded["future_compatible"], {"kept": True})
        self.assertNotIn(MEMORY_SCHEMA_VERSION_KEY, loaded)

    def test_save_and_reload_persists_memory(self):
        memory = empty_memory()
        memory["notes"]["editor"] = {"value": "Vim", "updated": "2026-01-01"}

        self.repository.save(memory)
        reloaded = MemoryRepository(self.path).load()

        self.assertEqual(reloaded["notes"], memory["notes"])
        self.assertEqual(
            json.loads(self.path.read_text(encoding="utf-8"))[MEMORY_SCHEMA_VERSION_KEY],
            CURRENT_MEMORY_SCHEMA_VERSION,
        )

    def test_unversioned_memory_migrates_idempotently(self):
        self._write({"notes": {"legacy": "bare value"}, "unknown": [1, 2]})

        first = self.repository.load()
        first_disk = self.path.read_text(encoding="utf-8")
        second = self.repository.load()

        self.assertEqual(first, second)
        self.assertEqual(self.path.read_text(encoding="utf-8"), first_disk)
        self.assertEqual(first["notes"]["legacy"], "bare value")
        self.assertEqual(first["unknown"], [1, 2])

    def test_future_version_is_not_downgraded_during_load_or_mutation(self):
        future = CURRENT_MEMORY_SCHEMA_VERSION + 9
        self._write({MEMORY_SCHEMA_VERSION_KEY: future, "notes": {}, "future": "kept"})

        self.repository.load()
        self.repository.mutate(
            lambda memory: memory["notes"].update({"new": {"value": "fact"}})
        )

        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(stored[MEMORY_SCHEMA_VERSION_KEY], future)
        self.assertEqual(stored["future"], "kept")

    def test_malformed_memory_raises_without_modifying_source(self):
        malformed = '{"identity": '
        self.path.write_text(malformed, encoding="utf-8")

        with self.assertRaises(MemoryDataError):
            self.repository.load()
        with self.assertRaises(MemoryDataError):
            self.repository.mutate(lambda memory: memory.update({"notes": {}}))

        self.assertEqual(self.path.read_text(encoding="utf-8"), malformed)

    def test_atomic_replace_failure_preserves_previous_file_and_cleans_temp(self):
        original = {
            MEMORY_SCHEMA_VERSION_KEY: CURRENT_MEMORY_SCHEMA_VERSION,
            "notes": {"stable": {"value": "yes"}},
        }
        self._write(original)

        with patch(
            "memory.memory_repository.os.replace", side_effect=OSError("replace failed")
        ):
            with self.assertRaises(OSError):
                self.repository.mutate(
                    lambda memory: memory["notes"].update(
                        {"stable": {"value": "no"}}
                    )
                )

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), original)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_atomic_write_uses_same_directory_temp_before_replace(self):
        real_replace = os.replace
        observed = {}

        def inspect_replace(source, destination):
            observed["source"] = Path(source)
            observed["destination"] = Path(destination)
            observed["payload"] = json.loads(Path(source).read_text(encoding="utf-8"))
            real_replace(source, destination)

        with patch("memory.memory_repository.os.replace", side_effect=inspect_replace):
            self.repository.save({"notes": {"atomic": {"value": "yes"}}})

        self.assertEqual(observed["source"].parent, self.path.parent)
        self.assertEqual(observed["destination"], self.path)
        self.assertEqual(observed["payload"]["notes"]["atomic"]["value"], "yes")

    def test_process_local_concurrent_mutations_do_not_lose_entries(self):
        def worker(index):
            self.repository.mutate(
                lambda memory: memory["notes"].update(
                    {f"note_{index}": {"value": str(index)}}
                )
            )

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(self.repository.load()["notes"]), 12)


class MemoryManagerRepositoryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "long_term.json"
        self.path_patch = patch.object(memory_manager, "MEMORY_PATH", self.path)
        self.path_patch.start()
        self.print_patch = patch("builtins.print")
        self.print_patch.start()

    def tearDown(self):
        self.print_patch.stop()
        self.path_patch.stop()
        self.temp.cleanup()

    def test_add_update_delete_and_persistence_keep_existing_semantics(self):
        memory_manager.update_memory({"notes": {"editor": {"value": "Vim"}}})
        memory_manager.update_memory({"notes": {"editor": {"value": "Emacs"}}})

        reloaded = MemoryRepository(self.path).load()
        self.assertEqual(reloaded["notes"]["editor"]["value"], "Emacs")
        self.assertEqual(memory_manager.forget("editor", "notes"), "Forgotten: notes/editor")
        self.assertEqual(memory_manager.forget("editor", "notes"), "Not found: notes/editor")

    def test_search_and_prompt_formatting_use_repository_loaded_data(self):
        memory_manager.update_memory(
            {
                "identity": {"name": {"value": "Ada"}},
                "projects": {"xenox": {"value": "Desktop migration"}},
            }
        )

        rendered = memory_manager.format_memory_for_prompt(memory_manager.load_memory())
        searched = memory_manager.search_memory("xenox")

        self.assertIn("Name: Ada", rendered)
        self.assertIn("projects/xenox: Desktop migration", searched)

    def test_replacing_monitor_section_preserves_other_memory(self):
        memory_manager.update_memory({"notes": {"stable": {"value": "kept"}}})

        memory_manager.replace_memory_section(
            "monitors", {"xenox": {"topic": "XenoX", "last_check": ""}}
        )

        reloaded = memory_manager.load_memory()
        self.assertEqual(reloaded["notes"]["stable"]["value"], "kept")
        self.assertEqual(reloaded["monitors"]["xenox"]["topic"], "XenoX")

    def test_manager_load_of_malformed_data_is_empty_and_non_destructive(self):
        malformed = "not-json"
        self.path.write_text(malformed, encoding="utf-8")

        loaded = memory_manager.load_memory()

        self.assertEqual(loaded, empty_memory())
        self.assertEqual(self.path.read_text(encoding="utf-8"), malformed)


if __name__ == "__main__":
    unittest.main()

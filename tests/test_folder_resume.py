import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ll_folder_resume_test", ROOT / "__init__.py")
pkg = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pkg
spec.loader.exec_module(pkg)
from ll_folder_resume_test.modules import folder_resume as resume


class FolderResumeTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.base / "input"
        self.source.mkdir()
        for name in ("1.png", "2.png", "4.png"):
            (self.source / name).touch()
        self.enterContext(patch.dict(sys.modules, {"folder_paths": SimpleNamespace(
            get_input_directory=lambda: str(self.source))}))
        self.store = resume.BatchLedger(self.base / "ledger")
        self.prompt = {"1": {"class_type": resume.NODE_ID, "inputs": {"folders": "."}},
                       "2": {"class_type": "Save", "inputs": {"images": ["1", 0]}},
                       "3": {"class_type": "Save", "inputs": {"images": ["1", 0]}},
                       "4": {"class_type": "Save", "inputs": {}},
                       }

    def test_connected_outputs_only_and_stale_preview_rejected(self):
        options = resume.output_options(self.prompt, "1", {"Save": SimpleNamespace(OUTPUT_NODE=True)})
        self.assertEqual([item["id"] for item in options], ["2", "3"])
        with self.assertRaisesRegex(ValueError, "排序已变化"):
            self.store.plan(self.prompt, "1", ["2"], "name_asc", False, [], "stale")

    def test_reopened_ledger_keeps_original_order_holes_pending_and_partial_outputs(self):
        first = self.store.plan(self.prompt, "1", ["2", "3"], "name_asc", False, [])
        with self.assertRaisesRegex(ValueError, "另一个窗口"):
            self.store.plan(self.prompt, "1", ["2", "3"], "name_asc", True, [])
        self.store.release(first["scope"], first["lease"])
        run = first["jobs"][0]["item"][3]
        good = SimpleNamespace(completed=True, status_str="success", messages=[])
        interrupted = SimpleNamespace(completed=False, status_str="error",
                                      messages=[("execution_interrupted", {"executed": ["1", "2"]})])
        self.store.record((run, 0, "1.png", 1, {"2", "3"}), {}, good)
        self.store.record((run, 0, "2.png", 2, {"2", "3"}), {}, interrupted)
        (self.source / "0.png").touch()
        self.prompt["1"]["inputs"]["sort_order"] = "name_desc"
        reopened = resume.BatchLedger(self.base / "ledger")
        pending = [(run, 0, "4.png", 3, {"2", "3"})]
        second = reopened.plan(self.prompt, "1", ["2", "3"], "name_desc", True, pending)
        self.assertEqual((second["complete"], second["pending"], second["sort_order"]), (1, 1, "name_asc"))
        self.assertEqual(second["jobs"], [{"item": [0, "2.png", 2, run], "targets": ["3"]}])
        reopened.release(second["scope"], second["lease"])
        reopened.record((run, 0, "2.png", 2, {"3"}), {}, good)
        third = reopened.plan(self.prompt, "1", ["2", "3"], "name_desc", True, [])
        self.assertEqual(third["complete"], 2)
        self.assertEqual(third["jobs"], [{"item": [0, "4.png", 3, run], "targets": ["2", "3"]}])

"""Offline unit tests for active-window UIA + fallback routing, mid-workflow cancel, and UndoManager file ops."""
import os
import tempfile
import threading
import unittest

from core.agent_tools import BUILTIN_TOOLS, validate_tool_args
from core.device_control import copy_path, get_mounted_drives, move_path, rename_path, transform_clipboard
from core.laptop_ops import run_automation_steps
from core.screen_clipboard_ai import perform_ui_action
from core.undo_manager import UndoManager
from core.win_uia import verify_ui_change


class TestAutomationAndUndo(unittest.TestCase):
    def test_uia_first_then_vision_fallback_and_verification(self):
        clicks = []
        states = iter([{"hwnd": 1, "title": "A"}, {"hwnd": 2, "title": "B"}])

        # UIA hit skips vision fallback completely
        vision_called = {"n": 0}

        def _vision(_t):
            vision_called["n"] += 1
            return (100, 200)

        res_uia = perform_ui_action(
            "Save",
            uia_finder=lambda _t: {"name": "Save", "center": [50, 60]},
            click_xy_fn=lambda x, y: clicks.append((x, y)),
            vision_locator_fn=_vision,
            get_state_fn=lambda: next(states),
        )
        self.assertTrue(res_uia["ok"])
        self.assertEqual(res_uia["method"], "uia")
        self.assertTrue(res_uia["verified_change"])
        self.assertEqual(vision_called["n"], 0)
        self.assertEqual(clicks, [(50, 60)])

        # UIA miss falls back to vision coordinates
        states2 = iter([{"hwnd": 10, "title": "Canvas"}, {"hwnd": 11, "title": "Modal"}])
        res_vis = perform_ui_action(
            "Submit",
            uia_finder=lambda _t: None,
            click_xy_fn=lambda x, y: clicks.append((x, y)),
            vision_locator_fn=lambda _t: (320, 480),
            get_state_fn=lambda: next(states2),
        )
        self.assertTrue(res_vis["ok"])
        self.assertEqual(res_vis["method"], "vision_fallback")
        self.assertEqual(res_vis["coords"], [320, 480])
        self.assertTrue(res_vis["verified_change"])

    def test_mid_workflow_cancel_stops_remaining_steps(self):
        cancel = threading.Event()
        executed = []

        def _step(s):
            executed.append(s)
            if s == "step2":
                cancel.set()
            return f"done:{s}"

        out = run_automation_steps(["step1", "step2", "step3"], _step, cancel_event=cancel)
        self.assertFalse(out["ok"])
        self.assertTrue(out["cancelled"])
        self.assertEqual(executed, ["step1", "step2"])
        self.assertEqual(out["completed_steps"], 2)

    def test_rename_copy_move_with_undo_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            undo = UndoManager(tmp)
            src = os.path.join(tmp, "alpha.txt")
            with open(src, "w", encoding="utf-8") as f:
                f.write("hello")

            # Rename + undo
            ok, renamed = rename_path(src, "beta.txt", undo_mgr=undo)
            self.assertTrue(ok)
            self.assertTrue(os.path.isfile(renamed))
            self.assertFalse(os.path.isfile(src))
            rb = undo.undo_last()
            self.assertTrue(rb["ok"])
            self.assertTrue(os.path.isfile(src))

            # Copy + undo
            dest_dir = os.path.join(tmp, "sub")
            ok, copied = copy_path(src, dest_dir, undo_mgr=undo)
            self.assertTrue(ok)
            self.assertTrue(os.path.isfile(copied))
            rb2 = undo.undo_last()
            self.assertTrue(rb2["ok"])
            self.assertFalse(os.path.isfile(copied))

            # Move + undo
            ok, moved = move_path(src, os.path.join(tmp, "archive"), undo_mgr=undo)
            self.assertTrue(ok)
            self.assertTrue(os.path.isfile(moved))
            self.assertFalse(os.path.isfile(src))
            rb3 = undo.undo_last()
            self.assertTrue(rb3["ok"])
            self.assertTrue(os.path.isfile(src))

    def test_mounted_drives_and_verify_ui_change(self):
        drives = get_mounted_drives()
        self.assertIsInstance(drives, list)
        self.assertGreaterEqual(len(drives), 1)
        self.assertTrue(verify_ui_change({"hwnd": 1, "title": "A"}, {"hwnd": 2, "title": "A"}))
        self.assertFalse(verify_ui_change({"hwnd": 1, "title": "A"}, {"hwnd": 1, "title": "A"}))

    def test_clipboard_transform_offline(self):
        ok, res = transform_clipboard("upper", text="hello world")
        self.assertTrue(ok)
        self.assertEqual(res, "HELLO WORLD")
        ok, res = transform_clipboard("title", text="hello world")
        self.assertTrue(ok)
        self.assertEqual(res, "Hello World")

    def test_new_tool_schemas_validate(self):
        clean, err = validate_tool_args("window_control", {"action": "focus", "target": "Chrome"}, BUILTIN_TOOLS)
        self.assertIsNone(err)
        self.assertEqual(clean["action"], "focus")

        _, bad_err = validate_tool_args("window_control", {"action": "fly_away"}, BUILTIN_TOOLS)
        self.assertIsNotNone(bad_err)

        clean2, err2 = validate_tool_args("file_ops", {"action": "rename", "src": "a.txt", "dest": "b.txt"}, BUILTIN_TOOLS)
        self.assertIsNone(err2)
        self.assertEqual(clean2["action"], "rename")


if __name__ == "__main__":
    unittest.main()

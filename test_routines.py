"""Offline unit tests for core.routines.

Run:  python test_routines.py
"""
import os
import tempfile
import unittest

from core.routines import RoutineManager, parse_steps_text


class TestRoutines(unittest.TestCase):
    def test_parse_steps_variants(self):
        self.assertEqual(parse_steps_text("open vs code\nstart focus 25\n"), ["open vs code", "start focus 25"])
        self.assertEqual(parse_steps_text("open chrome, open github then start focus 25"), ["open chrome", "open github", "start focus 25"])

    def test_crud_match_and_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "routines.json")
            mgr = RoutineManager(path)
            # Seeds default routines
            names = {r["name"] for r in mgr.list_routines()}
            self.assertIn("coding", names)
            self.assertIn("bedtime", names)

            ok, _ = mgr.save_routine("demo", "demo mode, run demo", "step one\nstep two")
            self.assertTrue(ok)
            self.assertEqual(mgr.match_command("demo mode")["name"], "demo")
            self.assertEqual(mgr.match_command("start demo routine")["name"], "demo")

            ran = []
            spoken = []
            ok_run, _ = mgr.run_routine("demo", lambda s, sp: ran.append(s), speak_fn=spoken.append, delay_s=0.0)
            self.assertTrue(ok_run)
            self.assertEqual(ran, ["step one", "step two"])
            self.assertEqual(mgr.get_routine("demo")["run_count"], 1)

            ok_del, _ = mgr.delete_routine("demo")
            self.assertTrue(ok_del)
            self.assertIsNone(mgr.get_routine("demo"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

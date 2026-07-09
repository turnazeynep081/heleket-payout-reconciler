"""Offline regression test for the reconciliation script.

Standard library only; the script touches no external systems.
"""

import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


class ReconcileScript(unittest.TestCase):
    def test_reconcile_reports_pass(self):
        proc = subprocess.run(
            [sys.executable, str(REPO / "reconcile_payouts.py")],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(REPO),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Result: PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()

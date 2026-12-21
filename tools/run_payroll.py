#!/usr/bin/env python3
"""Run one ClockShark, Field Ledger, or payroll job.

Examples, from the repo folder on NobleOfficeMgr:

    py -3 tools\\run_payroll.py --help
    py -3 tools\\run_payroll.py --check
    py -3 tools\\run_payroll.py clockshark-sunday --live
    py -3 tools\\run_payroll.py field-ledger --live
    py -3 tools\\run_payroll.py payroll --live
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from payroll.cli import main

if __name__ == "__main__":
    sys.exit(main())

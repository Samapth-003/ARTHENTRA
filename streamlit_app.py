"""Start file for online hosting such as Streamlit Community Cloud. On your own computer use run.ps1 or run.sh."""

import os
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
# Visitors can read everything but save nothing.
os.environ.setdefault("ARTHANETRA_PUBLIC", "1")
runpy.run_path(str(ROOT / "src/arthanetra/ui/app.py"), run_name="__main__")

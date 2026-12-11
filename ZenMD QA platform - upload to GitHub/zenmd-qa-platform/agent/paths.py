"""Filesystem locations. Overridable by env so the platform can keep data on a persistent disk."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT))
CHECKLIST_DIR = Path(os.getenv("CHECKLIST_DIR", ROOT / "checklist"))
RESULTS_DIR = Path(os.getenv("RESULTS_DIR", ROOT / "results"))
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The demo services are standalone apps (each has its own Dockerfile), not packages.
for path in (
    ROOT,
    ROOT / "demo_estate" / "api",
    ROOT / "demo_estate" / "job",
    ROOT / "demo_estate" / "loadgen",
):
    sys.path.insert(0, str(path))

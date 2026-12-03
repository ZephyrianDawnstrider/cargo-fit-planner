"""Create the allowlisted, database-free runtime directory used by Render."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / ".render-runtime"
MARKER = ".cargo-fit-planner-generated"
MARKER_CONTENT = "Cargo Fit Planner allowlisted runtime v1\n"
ALLOWLIST = (
    "dcd_project/__init__.py",
    "dcd_project/settings_render.py",
    "dcd_project/urls_render.py",
    "dcd_project/wsgi_render.py",
    "optimization/__init__.py",
    "optimization/admission.py",
    "optimization/mvp_views.py",
    "optimization/equipment_catalog.py",
    "optimization/benchmark.py",
    "optimization/benchmark_views.py",
    "optimization/multi_views.py",
    "optimization/multi_container.py",
    "optimization/stuffing.py",
    "optimization/packing.py",
    "optimization/packing_watch.py",
    "optimization/loading_order.py",
    "optimization/manual_layout.py",
    "optimization/allocation.py",
    "optimization/allowances.py",
    "optimization/pricing.py",
    "optimization/ecb_fx.py",
    "optimization/vessels.py",
    "optimization/vessel_directory.py",
    "optimization/openwaters.py",
    "optimization/tracking.py",
    "optimization/templates/optimization/mvp.html",
    "optimization/templates/optimization/planner_draft.js",
    "optimization/templates/optimization/benchmark.html",
    "optimization/templates/optimization/multi.html",
    "optimization/templates/optimization/ecb_prefill.js",
    "optimization/templates/optimization/loading_playback.js",
    "optimization/templates/optimization/scene.js",
    "optimization/templates/optimization/submitted_result.js",
    "optimization/templates/optimization/multi_submitted_result.js",
    "optimization/templates/optimization/theme.css",
    "optimization/templates/optimization/allocation.js",
    "optimization/templates/optimization/allowances.js",
)


def build_runtime() -> list[str]:
    if TARGET.exists() or TARGET.is_symlink():
        if TARGET.is_symlink() or not TARGET.is_dir():
            raise RuntimeError("Refusing to replace a non-directory runtime target")
        marker = TARGET / MARKER
        if not marker.is_file() or marker.read_text(encoding="utf-8") != MARKER_CONTENT:
            raise RuntimeError("Refusing to replace an unrecognized .render-runtime directory")
        shutil.rmtree(TARGET)

    copied = []
    for relative in ALLOWLIST:
        source = (ROOT / relative).resolve()
        if not source.is_relative_to(ROOT) or not source.is_file() or (ROOT / relative).is_symlink():
            raise RuntimeError(f"Missing or unsafe runtime input: {relative}")
        destination = TARGET / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        copied.append(relative)
    (TARGET / MARKER).write_text(MARKER_CONTENT, encoding="utf-8")
    return copied


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] != ".render-runtime":
        raise SystemExit("The only supported output path is .render-runtime")
    for path in build_runtime():
        print(path)
    print(f"staged {len(ALLOWLIST)} allowlisted files under .render-runtime")

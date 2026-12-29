"""No hostkit test writes under the real ~/.cache/huggingface: DOCK_HF_HUB points weights.HUB (and the dock-pins
records beside it) at a temp folder for this process and any dock subprocess it starts. Set before hostkit is
imported; HOME is left alone (Docker on macOS reads ~/.docker)."""

import atexit
import os
import shutil
import tempfile

_TMP = tempfile.mkdtemp(prefix="dock-test-")
atexit.register(shutil.rmtree, _TMP, True)
os.environ["DOCK_HF_HUB"] = os.path.join(_TMP, "hf", "hub")
# Every other temp folder a test or a dock subprocess makes goes in there too, so a run leaves none behind. pytest's
# own tmp_path stays outside: pytest keeps the last few for looking into a failure.
os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", tempfile.gettempdir())
os.environ["TMPDIR"] = tempfile.tempdir = _TMP

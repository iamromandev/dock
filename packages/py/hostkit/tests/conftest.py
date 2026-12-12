"""No hostkit test writes under the real ~/.cache/huggingface: DOCK_HF_HUB points weights.HUB (and the dock-pins
records beside it) at a temp folder for this process and any dock subprocess it starts. Set before hostkit is
imported; HOME is left alone (Docker on macOS reads ~/.docker)."""

import atexit
import os
import shutil
import tempfile

_HF_TMP = tempfile.mkdtemp(prefix="dock-test-hf-")
os.environ["DOCK_HF_HUB"] = os.path.join(_HF_TMP, "hub")
atexit.register(shutil.rmtree, _HF_TMP, True)

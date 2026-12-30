"""Optional isolated launcher for an existing tau2 installation with a relocated interpreter."""
import os
from pathlib import Path
import runpy
import sys

root = Path(os.environ["OW_TAU_ROOT"])
site = Path(os.environ["OW_TAU_SITE"])
os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True", TAU2_DATA_DIR=str(root / "data"),
                  USE_LANGFUSE="false", LLM_CACHE_ENABLED="false", PYTHON_DOTENV_DISABLED="1")
sys.dont_write_bytecode = True
sys.path = [str(root / "src"), str(site)] + [p for p in sys.path if "site-packages" not in p.lower()]


def offline(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1"):
        raise PermissionError("This worker delegates inference to its parent")


sys.addaudithook(offline)
script = "tau_eval_worker.py" if "--snapshot" in sys.argv else "tau_user_worker.py"
runpy.run_path(str(Path(os.environ["OW_PROJECT_ROOT"]) / "evaluation" / script), run_name="__main__")

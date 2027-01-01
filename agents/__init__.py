"""Live agent modules. Load deprecated import aliases only on demand."""
from pathlib import Path

# Keep import agents.v10_controller etc. working without importing a legacy
# controller when the process only uses the semantic or classic profile.
__path__.append(str(Path(__file__).parent / "legacy" / "aliases"))

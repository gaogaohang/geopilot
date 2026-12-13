"""Environment-only configuration; no automatic .env loading."""
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    scenario_dir: Path
    amap_js_key: str = field(default="", repr=False)
    amap_js_secret: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "Settings":
        default = Path(__file__).resolve().parents[3] / "scenarios"
        return cls(Path(os.environ.get("GEOPILOT_SCENARIO_DIR", str(default))),
                   os.environ.get("AMAP_JS_KEY", "").strip(),
                   os.environ.get("AMAP_JS_SECRET", "").strip())

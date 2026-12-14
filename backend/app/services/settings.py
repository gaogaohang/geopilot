"""Environment-only configuration; no automatic .env loading."""
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    scenario_dir: Path
    amap_js_key: str = field(default="", repr=False)
    amap_js_secret: str = field(default="", repr=False)
    amap_web_key: str = field(default="", repr=False)
    solver_workers: int = 4
    amap_cache_ttl_seconds: int = 300

    def __post_init__(self):
        if not 1 <= self.solver_workers <= 32:
            raise ValueError('GEOPILOT_SOLVER_WORKERS must be 1..32')
        if not 1 <= self.amap_cache_ttl_seconds <= 3600:
            raise ValueError('AMAP_CACHE_TTL_SECONDS must be 1..3600')

    @classmethod
    def from_env(cls) -> "Settings":
        default = Path(__file__).resolve().parents[3] / "scenarios"
        return cls(Path(os.environ.get("GEOPILOT_SCENARIO_DIR", str(default))),
                   os.environ.get("AMAP_JS_KEY", "").strip(),
                   os.environ.get("AMAP_JS_SECRET", "").strip(),
                   os.environ.get("AMAP_WEB_KEY", "").strip(),
                   int(os.environ.get('GEOPILOT_SOLVER_WORKERS', '4')),
                   int(os.environ.get('AMAP_CACHE_TTL_SECONDS', '300')))

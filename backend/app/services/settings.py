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
    amap_mcp_url: str = "https://mcp.amap.com/mcp"
    llm_base_url: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = "deepseek-chat"
    qianyu_api_key: str = field(default="", repr=False)
    qianyu_base_url: str = "https://aicloud.amap.com/rest/api/qianyu"
    demo_token: str = field(default="", repr=False)
    isochrone_max_new_calls: int = 12
    parse_rate_limit_per_min: int = 15
    parse_max_new_calls: int = 60

    def __post_init__(self):
        if not 1 <= self.solver_workers <= 32:
            raise ValueError('GEOPILOT_SOLVER_WORKERS must be 1..32')
        if not 1 <= self.amap_cache_ttl_seconds <= 3600:
            raise ValueError('AMAP_CACHE_TTL_SECONDS must be 1..3600')
        if not 1 <= self.isochrone_max_new_calls <= 500:
            raise ValueError('GEOPILOT_ISOCHRONE_MAX_NEW_CALLS must be 1..500')
        if not 1 <= self.parse_rate_limit_per_min <= 600:
            raise ValueError('GEOPILOT_PARSE_RATE_LIMIT_PER_MIN must be 1..600')
        if not 1 <= self.parse_max_new_calls <= 5000:
            raise ValueError('GEOPILOT_PARSE_MAX_NEW_CALLS must be 1..5000')

    @classmethod
    def from_env(cls) -> "Settings":
        default = Path(__file__).resolve().parents[3] / "scenarios"
        return cls(
            Path(os.environ.get("GEOPILOT_SCENARIO_DIR", str(default))),
            os.environ.get("AMAP_JS_KEY", "").strip(),
            os.environ.get("AMAP_JS_SECRET", "").strip(),
            os.environ.get("AMAP_WEB_KEY", "").strip(),
            int(os.environ.get("GEOPILOT_SOLVER_WORKERS", "4")),
            int(os.environ.get("AMAP_CACHE_TTL_SECONDS", "300")),
            os.environ.get("AMAP_MCP_URL", "https://mcp.amap.com/mcp").strip() or "https://mcp.amap.com/mcp",
            os.environ.get("LLM_BASE_URL", "").strip(),
            os.environ.get("LLM_API_KEY", "").strip(),
            os.environ.get("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat",
            os.environ.get("QIANYU_API_KEY", "").strip(),
            os.environ.get("QIANYU_BASE_URL", "https://aicloud.amap.com/rest/api/qianyu").strip()
            or "https://aicloud.amap.com/rest/api/qianyu",
            os.environ.get("GEOPILOT_DEMO_TOKEN", "").strip(),
            int(os.environ.get("GEOPILOT_ISOCHRONE_MAX_NEW_CALLS", "12")),
            int(os.environ.get("GEOPILOT_PARSE_RATE_LIMIT_PER_MIN", "15")),
            int(os.environ.get("GEOPILOT_PARSE_MAX_NEW_CALLS", "60")),
        )

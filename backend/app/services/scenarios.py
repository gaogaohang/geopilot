from pathlib import Path

from app.domain.models import Scenario


class ScenarioCatalog:
    """Validate fixtures once at startup; the D1 API exposes read-only responses."""

    def __init__(self, directory: Path):
        self._items: dict[str, Scenario] = {}
        for path in sorted(directory.glob("gz_power_4x*.json")):
            scenario = Scenario.model_validate_json(path.read_text(encoding="utf-8"))
            if scenario.id in self._items or scenario.id != path.stem:
                raise ValueError("scenario ID duplicate or filename mismatch")
            self._items[scenario.id] = scenario
        if not self._items:
            raise ValueError("no valid scenarios found")

    def all(self) -> list[Scenario]:
        return list(self._items.values())

    def get(self, scenario_id: str) -> Scenario | None:
        return self._items.get(scenario_id)

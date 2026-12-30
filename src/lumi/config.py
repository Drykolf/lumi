"""Settings read from environment variables."""

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    # repr=False keeps the key hidden if someone prints the settings.
    deepinfra_api_key: str = field(repr=False)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lumi.db"


def load_settings() -> Settings:
    return Settings(
        data_dir=Path(os.environ.get("LUMI_DATA_DIR", "data")),
        deepinfra_api_key=os.environ.get("DEEPINFRA_API_KEY", "").strip(),
    )

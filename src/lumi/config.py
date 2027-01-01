"""Settings read from environment variables."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    waha_url: str
    # repr=False keeps these hidden if someone prints the settings.
    deepinfra_api_key: str = field(repr=False)
    waha_api_key: str = field(repr=False)
    waha_hmac_key: str = field(repr=False)
    owner_phone: str = field(repr=False)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lumi.db"


def load_settings() -> Settings:
    def read(name: str, default: str = "") -> str:
        # Docker Compose passes missing variables as empty text.
        return os.environ.get(name, "").strip() or default

    return Settings(
        data_dir=Path(read("LUMI_DATA_DIR", "data")),
        waha_url=read("WAHA_URL", "http://waha:3000").rstrip("/"),
        deepinfra_api_key=read("DEEPINFRA_API_KEY"),
        waha_api_key=read("WAHA_API_KEY"),
        waha_hmac_key=read("WAHA_HMAC_KEY"),
        # Only the digits, so "+57 300..." and "57300..." are the same number.
        owner_phone=re.sub(r"[^0-9]", "", read("OWNER_PHONE")),
    )

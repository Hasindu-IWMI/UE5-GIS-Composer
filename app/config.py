"""
Centralized configuration — reads from .env or environment variables.
"""

from pathlib import Path
from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # API keys
    opentopo_api_key: str = ""
    mapbox_token: str = ""

    # Server
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = False

    # Paths
    upload_dir: str = "data/uploads"
    output_dir: str = "data/outputs"
    max_upload_mb: int = 500

    # Processing defaults
    max_concurrent_jobs: int = 3
    default_sat_source: str = "esri"
    default_sat_size: int = 8129
    default_ue_size: int = 2017

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}

    def ensure_dirs(self):
        """Create data directories if they don't exist."""
        Path(self.upload_dir).mkdir(parents=True, exist_ok=True)
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)


@lru_cache()
def get_settings() -> Settings:
    return Settings()

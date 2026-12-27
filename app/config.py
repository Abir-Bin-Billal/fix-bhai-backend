from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE / ".env", extra="ignore")

    data_dir: Path = BASE / "data"
    database_url: str = ""
    cookie_secure: bool = False
    session_days: int = 60

    max_open_jobs: int = 5  # per customer, stops spam
    max_active_jobs: int = 3  # per technician, stops one person grabbing everything
    max_photos: int = 4
    max_photo_bytes: int = 10 * 1024 * 1024

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{self.data_dir / 'mistri.db'}"

    @property
    def photo_dir(self) -> Path:
        return self.data_dir / "photos"


settings = Settings()
settings.photo_dir.mkdir(parents=True, exist_ok=True)

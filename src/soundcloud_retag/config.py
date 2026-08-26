from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, loaded from .env at the repo root."""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    spotify_client_id: str = Field(default="")
    spotify_client_secret: str = Field(default="")
    spotify_playlist_url: str = Field(default="")
    spotify_redirect_uri: str = Field(default="http://127.0.0.1:8888/callback")
    anthropic_api_key: str = Field(default="")
    music_dir: Path = Field(default=Path.home() / "Documents/DRmare Music Converter/OP001")

    @property
    def cache_dir(self) -> Path:
        return Path(__file__).resolve().parents[2] / ".cache"

    @property
    def token_cache_path(self) -> Path:
        return self.cache_dir / "spotify-token.json"

    @property
    def artwork_dir(self) -> Path:
        return Path(__file__).resolve().parents[2] / "artwork"

    def require_credentials(self) -> None:
        missing = [
            name
            for name, value in (
                ("SPOTIFY_CLIENT_ID", self.spotify_client_id),
                ("SPOTIFY_CLIENT_SECRET", self.spotify_client_secret),
            )
            if not value
        ]
        if missing:
            raise SystemExit(f"Missing in .env: {', '.join(missing)}")


settings = Settings()

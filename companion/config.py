"""Application settings (environment variables)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    whisparr_url: str = ""
    whisparr_api_key: str = ""
    stash_url: str = ""
    stash_api_key: str = ""
    path_map_whisparr: str = "/data/media/whisparr"
    path_map_stash: str = "/data/whisparr"

    webhook_secret: str = ""
    store_raw_payloads: bool = False

    notify_type: str = "none"
    notify_url: str = ""
    notify_token: str = ""
    pushover_user: str = ""
    pushover_token: str = ""
    notify_min_level: str = "warning"
    notify_events: str = "Download,Health,ManualInteractionRequired,ApplicationUpdate"
    notify_include_titles: bool = False
    alert_cooldown_minutes: int = 360

    collect_interval_minutes: int = 10
    digest_enabled: bool = True
    digest_time: str = "08:30"
    tz: str = "Europe/Brussels"

    stuck_grab_hours: float = 6
    stuck_queue_hours: float = 2
    stash_lag_hours: float = 2
    disk_free_min_gb: float = 100
    disk_path: str = ""
    metadata_check_url: str = "https://api.whisparr.com/v4/"
    metadata_fail_threshold: int = 3
    snapshot_retention_days: int = 30

    rules_file: str = "/config/rules.yaml"
    retention_max_actions_per_run: int = 25
    store_titles_in_actions: bool = True

    ui_username: str = "david"
    ui_password_hash: str = ""
    session_secret: str = ""
    session_hours: int = 12

    data_dir: str = "/config"
    log_level: str = "INFO"
    http_retry_backoff: float = 1.0

    @property
    def notify_event_set(self) -> set[str]:
        return {e.strip() for e in self.notify_events.split(",") if e.strip()}

    @property
    def db_path(self) -> str:
        return f"{self.data_dir.rstrip('/')}/companion.db"

    def secrets(self) -> list[str]:
        vals = [
            self.whisparr_api_key,
            self.stash_api_key,
            self.webhook_secret,
            self.notify_token,
            self.pushover_token,
            self.pushover_user,
            self.session_secret,
            self.ui_password_hash,
        ]
        return [v for v in vals if v]

    def missing_for_serve(self) -> list[str]:
        """Return Dutch error messages for missing required settings."""
        required = {
            "WHISPARR_URL": self.whisparr_url,
            "WHISPARR_API_KEY": self.whisparr_api_key,
            "STASH_URL": self.stash_url,
            "STASH_API_KEY": self.stash_api_key,
            "WEBHOOK_SECRET": self.webhook_secret,
            "UI_PASSWORD_HASH": self.ui_password_hash,
            "SESSION_SECRET": self.session_secret,
        }
        errors = [f"Verplichte instelling ontbreekt: {k}" for k, v in required.items() if not v]
        if self.notify_type not in {"none", "ntfy", "pushover", "discord", "webhook"}:
            errors.append(
                f"NOTIFY_TYPE moet none, ntfy, pushover, discord of webhook zijn (nu: {self.notify_type})"
            )
        if self.notify_type in {"ntfy", "discord", "webhook"} and not self.notify_url:
            errors.append("NOTIFY_URL ontbreekt voor het gekozen meldingstype")
        if self.notify_type == "pushover" and not (self.pushover_user and self.pushover_token):
            errors.append("PUSHOVER_USER en PUSHOVER_TOKEN zijn verplicht voor pushover")
        return errors

    def masked(self) -> dict[str, str]:
        """Active configuration for the settings page, with secrets masked."""
        secret_keys = {
            "whisparr_api_key",
            "stash_api_key",
            "webhook_secret",
            "notify_token",
            "pushover_user",
            "pushover_token",
            "ui_password_hash",
            "session_secret",
        }
        out: dict[str, str] = {}
        for key, value in self.model_dump().items():
            if key in secret_keys:
                out[key.upper()] = "••••••" if value else "(leeg)"
            else:
                out[key.upper()] = str(value)
        return out


@lru_cache
def get_settings() -> Settings:
    return Settings()

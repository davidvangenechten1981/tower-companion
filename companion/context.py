"""Application context shared by routes, jobs and the CLI."""

from __future__ import annotations

from dataclasses import dataclass

from companion.alerts import AlertManager
from companion.clients.prowlarr import ProwlarrClient
from companion.clients.sab import SabClient
from companion.clients.stash import StashClient
from companion.clients.whisparr import WhisparrClient
from companion.config import Settings
from companion.db import Database
from companion.notify import Notifier


@dataclass
class Context:
    settings: Settings
    db: Database
    whisparr: WhisparrClient
    stash: StashClient
    notifier: Notifier
    alerts: AlertManager
    sab: SabClient | None = None
    prowlarr: ProwlarrClient | None = None

    @classmethod
    def build(cls, settings: Settings, db: Database | None = None) -> Context:
        database = db or Database(settings.db_path)
        notifier = Notifier(settings, database)
        return cls(
            settings=settings,
            db=database,
            whisparr=WhisparrClient(
                settings.whisparr_url, settings.whisparr_api_key, settings.http_retry_backoff
            ),
            stash=StashClient(settings.stash_url, settings.stash_api_key, settings.http_retry_backoff),
            notifier=notifier,
            alerts=AlertManager(database, notifier, settings),
            sab=SabClient(settings.sabnzbd_url, settings.sabnzbd_api_key, settings.http_retry_backoff)
            if settings.sabnzbd_url
            else None,
            prowlarr=ProwlarrClient(
                settings.prowlarr_url, settings.prowlarr_api_key, settings.http_retry_backoff
            )
            if settings.prowlarr_url
            else None,
        )

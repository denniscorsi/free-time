"""Settings for a run. Loaded from a TOML file; every field has a default."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Prices:
    """USD per million tokens, except web_search_each (USD per search).

    Claude Fable 5.2 list prices, checked against the pricing docs on 2026-12-15.
    """

    input: float = 8.00
    output: float = 40.00
    cache_write_5m: float = 10.00
    cache_write_1h: float = 16.00
    cache_read: float = 0.20
    web_search_each: float = 0.01


@dataclass
class Config:
    # --- model ---
    model: str = "claude-fable-5-2"
    effort: str = ""  # "" leaves the model's default (high on Fable 5.2)
    thinking_display: str = "summarized"  # so the logs show a summary of its reasoning
    max_tokens: int = 32000

    # --- time ---
    timezone: str = "America/New_York"

    # --- energy (USD) ---
    daily_energy_usd: float = 10.00
    borrow_limit_usd: float = 5.00
    # The keeper stops the run for good once this much has been spent.
    # Worst case from energy alone is 6 days x $10 + $5 borrowed on the last day = $65.
    # The rest is headroom for granted requests (more time, more energy).
    total_cap_usd: float = 96.00

    # --- lifespan ---
    # The run really lasts lifespan_days. The resident is told only the range below, never the day.
    lifespan_days: float = 6.0
    told_min_days: float = 5.0
    told_max_days: float = 9.0

    # --- tools ---
    command_timeout_s: int = 120
    max_tool_output_chars: int = 20000
    web_search: bool = True
    web_fetch: bool = True
    web_fetch_max_content_tokens: int = 15000
    # Sites kept out of its web tools, so it can't read about its own experiment while it runs.
    # Search entries are a domain with an optional path ("example.com" or "example.com/blog").
    # Fetch entries are a domain only: the API ignores a fetch entry that has a path.
    # A domain covers its subdomains. No scheme, no wildcard in the domain, ASCII only.
    web_search_blocked: list[str] = field(default_factory=list)
    web_fetch_blocked: list[str] = field(default_factory=list)
    energy_footer: bool = True

    # --- notes between two residents on the same server (see mail.py). Off while mail_peer_home is empty. ---
    mail_peer_home: str = ""       # the other resident's folder on this server, e.g. "/srv/keeper2/home"
    mail_open_boxes: bool = False  # true: it has mail/inbox and mail/outbox from the start.
                                   # false: it has neither until the first note arrives.
    mail_dir: str = "mail"
    mail_max_bytes: int = 20000    # a longer note is not delivered
    mail_settle_s: float = 5.0     # a note is left alone until it has been unchanged this long

    # --- sandbox ---
    sandbox: str = "docker"  # "docker" on the server, "local" for tests only
    container: str = "resident"
    container_user: str = "resident"
    container_home: str = "/home/resident"
    container_past: str = "/past"  # where the record of its earlier sessions is mounted, read-only

    # --- where things live on the server ---
    base_dir: str = "/srv/keeper"
    archive_max_file_mb: float = 5.0
    archive_max_total_mb: float = 200.0

    prices: Prices = field(default_factory=Prices)

    # derived paths -----------------------------------------------------
    @property
    def state_dir(self) -> Path:
        return Path(self.base_dir) / "state"

    @property
    def log_dir(self) -> Path:
        return Path(self.base_dir) / "logs"

    @property
    def home_dir(self) -> Path:
        """The resident's folder as seen from the host."""
        return Path(self.base_dir) / "home"

    @property
    def archive_dir(self) -> Path:
        return Path(self.base_dir) / "archive"

    @property
    def past_dir(self) -> Path:
        """The record of the resident's earlier sessions, as seen from the host."""
        return Path(self.base_dir) / "past"

    @property
    def past_shown(self) -> str:
        """The path the resident sees that record at."""
        return self.container_past if self.sandbox == "docker" else str(self.past_dir)

    @classmethod
    def load(cls, path: str | Path | None) -> "Config":
        if path is None:
            return cls()
        data = tomllib.loads(Path(path).read_text())
        prices = Prices(**data.pop("prices", {}))
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"Unknown config keys: {sorted(unknown)}")
        return cls(prices=prices, **data)

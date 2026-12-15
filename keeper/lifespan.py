"""The end time.

The run lasts a fixed number of days from birth. The end time is written once at
birth. The person running the experiment can see it in `keeper status` and on the
dashboard. The resident is told only a range that contains it, never the time itself.

The file is re-read on every check, so `keeper extend` takes effect on a running keeper.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path


def set_end(path: Path, birth: datetime, days: float) -> datetime:
    """Write the end time, once. Refuses to write a second one over an existing run."""
    if path.exists():
        raise FileExistsError(f"{path} already exists; refusing to set a second end time")
    if days <= 0:
        raise ValueError("lifespan_days must be positive")
    end = birth + timedelta(days=days)
    _write(path, end)
    return end


def _write(path: Path, end: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"end": end.isoformat()}))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


class Lifespan:
    def __init__(self, path: Path):
        self.path = Path(path)
        _ = self.end  # fail early if the file is missing or unreadable

    @property
    def end(self) -> datetime:
        return datetime.fromisoformat(json.loads(self.path.read_text())["end"])

    def over(self, now: datetime) -> bool:
        return now >= self.end

    def seconds_until_end(self, now: datetime) -> float:
        return max(0.0, (self.end - now).total_seconds())

    def extend(self, days: float) -> datetime:
        """Move the end later. Returns the new end time."""
        if days <= 0:
            raise ValueError("days must be positive")
        end = self.end + timedelta(days=days)
        _write(self.path, end)
        return end

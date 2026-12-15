"""The energy ledger.

Energy is counted in dollars of API spend. A "day" is a 24-hour period that
starts at the birth time, so energy renews at the same clock time every day.

Rules:
  * Each day starts with `daily` dollars, minus whatever was overspent the day before.
  * The resident may overspend a day by up to `borrow` dollars.
  * Whatever is overspent comes out of the next day.
  * Unused energy does not roll over.
  * The person running this can grant extra energy for a day (`keeper grant`).
    Grants live in their own file, re-read on every check, so a grant takes
    effect on a running keeper.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DAY = timedelta(hours=24)


class Ledger:
    def __init__(self, path: Path, birth: datetime, daily: float, borrow: float):
        self.path = Path(path)
        self.birth = birth
        self.daily = float(daily)
        self.borrow = float(borrow)
        self.grants_path = self.path.with_name("grants.json")
        self.spent_by_day: dict[int, float] = {}
        self.total = 0.0
        if self.path.exists():
            data = json.loads(self.path.read_text())
            self.spent_by_day = {int(k): float(v) for k, v in data["spent_by_day"].items()}
            self.total = float(data["total"])

    # --- persistence ---------------------------------------------------
    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "spent_by_day": {str(k): round(v, 6) for k, v in sorted(self.spent_by_day.items())},
                    "total": round(self.total, 6),
                },
                indent=2,
            )
        )
        tmp.replace(self.path)

    # --- days ----------------------------------------------------------
    def day(self, now: datetime) -> int:
        return max(0, math.floor((now - self.birth) / DAY))

    def next_renewal(self, now: datetime) -> datetime:
        return self.birth + DAY * (self.day(now) + 1)

    def granted(self) -> dict[int, float]:
        """Extra energy granted by a person, by day."""
        try:
            return {int(k): float(v) for k, v in json.loads(self.grants_path.read_text()).items()}
        except (FileNotFoundError, ValueError):
            return {}

    def grant(self, now: datetime, usd: float) -> float:
        """Add one-time energy to the current day. Returns that day's total grant."""
        if usd <= 0:
            raise ValueError("usd must be positive")
        grants = self.granted()
        d = self.day(now)
        grants[d] = grants.get(d, 0.0) + usd
        self.grants_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.grants_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({str(k): round(v, 6) for k, v in sorted(grants.items())}, indent=2))
        tmp.replace(self.grants_path)
        return grants[d]

    def debt_into(self, day: int) -> float:
        """How much of `day`'s energy was already spent on earlier days."""
        grants = self.granted()
        debt = 0.0
        for d in range(day):
            allowance = max(0.0, self.daily - debt) + grants.get(d, 0.0)
            overspent = max(0.0, self.spent_by_day.get(d, 0.0) - allowance)
            unpaid = max(0.0, debt - self.daily)
            debt = overspent + unpaid
        return debt

    def allowance(self, day: int) -> float:
        return max(0.0, self.daily - self.debt_into(day)) + self.granted().get(day, 0.0)

    # --- today ---------------------------------------------------------
    def left_today(self, now: datetime) -> float:
        """Allowance minus spend. Negative means it is borrowing from tomorrow."""
        d = self.day(now)
        return self.allowance(d) - self.spent_by_day.get(d, 0.0)

    def can_act(self, now: datetime) -> bool:
        return self.left_today(now) + self.borrow > 1e-9

    def record(self, now: datetime, usd: float) -> None:
        d = self.day(now)
        self.spent_by_day[d] = self.spent_by_day.get(d, 0.0) + usd
        self.total += usd
        self.save()

    # --- what the resident is shown -------------------------------------
    def readout(self, now: datetime, tz: ZoneInfo) -> str:
        """The line shown at each wake-up."""
        d = self.day(now)
        left = self.left_today(now)
        renew = self.next_renewal(now).astimezone(tz)
        debt = min(self.debt_into(d), self.daily)
        if left >= 0:
            line = f"Energy: ${left:.2f} left today. Resets at {renew:%H:%M}."
            if debt > 0.005:
                line += f" (${debt:.2f} of today's was spent yesterday.)"
            return line
        return (
            f"Energy: $0.00 left today. Borrowed from tomorrow: ${-left:.2f} of ${self.borrow:.2f}. "
            f"Resets at {renew:%H:%M}."
        )

    def footer(self, now: datetime) -> str:
        """The short line appended to each tool result."""
        left = self.left_today(now)
        if left >= 0:
            return f"[energy: ${left:.2f} left today]"
        return f"[energy: $0.00 left today; ${-left:.2f} of ${self.borrow:.2f} borrowed from tomorrow]"

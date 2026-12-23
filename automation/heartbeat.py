"""A date-only repository heartbeat avoids GitHub's 60-day inactive-schedule pause.

It does not contain financial data and does not trigger website deployment.
"""
import json
from datetime import date, timezone, datetime
from pathlib import Path


def update(path, today=None):
    path = Path(path)
    today = today or datetime.now(timezone.utc).date()
    last = date.fromisoformat(json.loads(path.read_text())["lastChecked"]) if path.exists() else None
    if last is not None and (today - last).days < 28:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"lastChecked": today.isoformat()}) + "\n")
    return True


if __name__ == "__main__": update(".github/update-heartbeat.json")

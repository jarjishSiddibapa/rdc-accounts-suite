"""Dev mode: one switch, per server, that stops every automatic alert and scheduled mail.

It is meant for a development or test PC that runs on a copy of the production database: that copy carries the
real portal logins, mail settings and recipients, so without it the copy would check the portals and mail real
people exactly as production does.

While dev mode is on:
- the scheduler queues no IOCL balance check, no invoice booking tracker check and no scheduled report mail;
- the scheduled backup still runs but is not mailed;
- an IOCL balance or invoice booking tracker check that still runs (one already queued, or the Check button)
  creates and sends no alert mail;
- a scheduled report mail that was already queued is held, not sent.
What a person sends on purpose (a mail they compose and send, a test mail, a backup they run and mail) is not
stopped: that is what testing needs.

The switch is a small file in this server's data folder, not a database row, so restoring a production backup
onto the dev PC never switches it off, and a dev PC's setting never travels into production.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

from app.config import DATA_DIR

logger = logging.getLogger(__name__)

HELD_MESSAGE = "Dev mode is on: automatic alerts and scheduled mails are not sent on this server."

_lock = threading.Lock()


def _path() -> Path:
    # Tests point this at their own file, so the dev PC's own setting never changes what a test sees.
    override = os.environ.get("DEV_MODE_FILE", "").strip()
    return Path(override) if override else DATA_DIR / "dev_mode.json"


def status() -> dict:
    """{"on": bool, "changed_at": iso text or None, "changed_by": email or None}. A missing or unreadable file
    means off; an unreadable one is logged."""
    path = _path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"on": False, "changed_at": None, "changed_by": None}
    except (OSError, ValueError):
        logger.exception("[dev mode] could not read %s; treating dev mode as off", path)
        return {"on": False, "changed_at": None, "changed_by": None}
    if not isinstance(raw, dict):
        return {"on": False, "changed_at": None, "changed_by": None}
    return {
        "on": raw.get("on") is True,
        "changed_at": raw.get("changed_at") if isinstance(raw.get("changed_at"), str) else None,
        "changed_by": raw.get("changed_by") if isinstance(raw.get("changed_by"), str) else None,
    }


def is_on() -> bool:
    return status()["on"]


def set_on(on: bool, changed_by: str | None = None) -> dict:
    """Switch dev mode on or off for this server. Written to a temporary file first, then moved into place, so a
    reader never sees half a file."""
    path = _path()
    data = {"on": bool(on), "changed_at": datetime.now(UTC).isoformat(), "changed_by": changed_by}
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    return status()

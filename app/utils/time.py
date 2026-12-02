from __future__ import annotations

from datetime import datetime, timedelta, timezone

# Spring: GENERAL_CONSTANT.CURRENT_TIME_ZONE = "GMT+1" (a fixed offset, no daylight saving).
_TZ = timezone(timedelta(hours=1))


def now_local() -> datetime:
    """Current time in GMT+1 as a *naive* datetime, which is how the timestamps are stored/returned."""
    return datetime.now(_TZ).replace(tzinfo=None)

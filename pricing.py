"""Nepal clock. Ticket prices are NOT stored here: they are read from the QFX seat map on every capture."""
from datetime import datetime
from zoneinfo import ZoneInfo

import config


def now():
    """Current Nepal time as a plain (naive) datetime."""
    return datetime.now(ZoneInfo(config.TZ)).replace(tzinfo=None)

"""Constants for the coachbox integration."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Final

DOMAIN: Final = "coachbox"
LOGGER = logging.getLogger(__package__)

SCAN_INTERVAL: Final = timedelta(minutes=5)
"""coachbox reads the mailbox every 30 minutes: a problem is notified a few minutes after."""
TIMEOUT_SECONDS: Final = 15

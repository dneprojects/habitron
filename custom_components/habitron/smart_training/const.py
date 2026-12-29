"""Constants of the interface to the Smart Training app."""

from pathlib import Path
import re
from typing import Final

from ..const import DOMAIN

# Another version is not controlled.
API_VERSION: Final = 1

# Folder shared with the app.
SHARE: Final = Path("/share/habitron_training")

# Names of devices, wake words, versions and files; safe in a path or URL.
NAME_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z"
NAME: Final = re.compile(NAME_PATTERN)

REPORT_STATES: Final = ("shadow", "active", "rolled_back", "refused")
REPORT_STATS: Final = (
    "hours",
    "calls_lost",
    "calls_gained",
    "false_new",
    "false_shipped",
)

# The app signed on or was removed.
SIGNAL_SIGN_ON: Final = f"{DOMAIN}_smart_training_sign_on"
# A panel reported its wake words: stream name, whether it just registered.
SIGNAL_PANEL_REPORT: Final = f"{DOMAIN}_smart_training_panel"
# A voice run started (True) or ended (False).
SIGNAL_VOICE_RUN: Final = f"{DOMAIN}_smart_training_voice"
# What a panel did with a net: wake word, version, stream name, state, stats.
SIGNAL_NET_REPORT: Final = f"{DOMAIN}_smart_training_net"

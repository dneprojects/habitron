"""Constants for the Habitron integration.

Protocol indices, module codes and event ids now live in the
``habitron_client`` library (the integration is a thin wrapper). Only the
integration-level constants (domain, service keys, heartbeat interval) remain
here.
"""

from datetime import timedelta
from enum import Enum
from typing import Final

DOMAIN = "habitron"  # internal name of the integration, matches the directory
CONF_DEFAULT_HOST = "local"

# The stored-message list carries the bus id of its current option, so an
# action that sends "the selected one" does not have to parse the label.
ATTR_MESSAGE_ID: Final = "message_id"

SERVICE_SEND_SELECTED_MESSAGE: Final = "send_selected_message"
SERVICE_CLEAR_SENT_MESSAGE: Final = "clear_sent_message"
# Long-lived access token the hub uses for its Home Assistant websocket
# connection (SmartController Touch and Assist).
KEY_TOKEN: Final = "websock_token"
# Hex secret the SmartHub app hands over by Supervisor discovery; every
# command is signed with it.
KEY_PAIRING: Final = "pairing_secret"

# Heartbeat interval used by the coordinator. Not user-configurable per
# Home Assistant integration guidelines — the bus protocol itself is
# CRC-deduplicated and state changes arrive on a separate push channel,
# so a fixed value is the right shape.
SCAN_INTERVAL: Final = timedelta(seconds=10)
RESTART_RTR = 0
RESTART_ALL = 0xFF
HUB_UID = "hub_uid"
ROUTER_NMBR = "rtr_nmbr"
MOD_NMBR = "mod_nmbr"
EVNT_TYPE = "evnt_type"
EVNT_ARG1 = "evnt_arg1"
EVNT_ARG2 = "evnt_arg2"
EVNT_ARG3 = "evnt_arg3"
EVNT_ARG4 = "evnt_arg4"
EVNT_ARG5 = "evnt_arg5"
RESTART_KEY_NMBR = "mod_nmbr"
FILE_MOD_NMBR = "mod_nmbr"

# A config entry of this type is the Smart Energy Agent add-on, not a SmartHub.
CONF_ENTRY_TYPE: Final = "entry_type"
ENTRY_TYPE_SEA: Final = "sea"
SEA_ID: Final = "sea"


class DaytimeMode(Enum):
    """Habitron daytime mode states."""

    day = 1
    night = 2
    undefined = 3


class AlarmMode(Enum):
    """Habitron alarm mode states."""

    off = 0
    on = 4


class GroupMode(Enum):
    """Habitron group mode states."""

    absent = 16
    present = 32
    sleeping = 48
    update = 63
    config = 64
    user1 = 80
    user2 = 96
    vacation = 112


# Ekey finger number (1..10) to its event type.
EKEY_FINGER_EVENT_TYPES: Final = {
    1: "left_pinky",
    2: "left_ring",
    3: "left_middle",
    4: "left_index",
    5: "left_thumb",
    6: "right_thumb",
    7: "right_index",
    8: "right_middle",
    9: "right_ring",
    10: "right_pinky",
}
# Dispatcher signal carrying whether a panel's assist satellite listens.
SIGNAL_SATELLITE_LISTENING: Final = "habitron_satellite_listening_{}"
# Options key: id of the HA user every SC Touch panel logs in as.
CONF_PANEL_USER: Final = "panel_user"

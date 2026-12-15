"""Constants for the Habitron integration."""

from datetime import timedelta
from typing import Final

DOMAIN = "habitron"
CONF_DEFAULT_HOST = "local"

# Module type codes; the product names are in coordinator.MODULE_MODELS.
TYPE_TOUCH: Final = b"\x01\x04"
TYPE_COMPACT: Final = b"\x32\x01"
TYPE_SENSOR: Final = b"\x32\x28"
TYPE_COM_E: Final = b"\x1e\x01"

# Bus id of the stored-message list's current option.
ATTR_MESSAGE_ID: Final = "message_id"

SERVICE_SEND_SELECTED_MESSAGE: Final = "send_selected_message"
SERVICE_CLEAR_SENT_MESSAGE: Final = "clear_sent_message"
# Access token the hub uses for its Home Assistant websocket connection.
KEY_TOKEN: Final = "websock_token"
# Pairing secret from Supervisor discovery; every command is signed with it.
KEY_PAIRING: Final = "pairing_secret"

SCAN_INTERVAL: Final = timedelta(seconds=10)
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

# A config entry of this type is the Smart Energy Agent add-on, not a SmartHub.
CONF_ENTRY_TYPE: Final = "entry_type"
ENTRY_TYPE_SEA: Final = "sea"
SEA_ID: Final = "sea"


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
# Options form field only, never stored.
CONF_UNBIND_PANELS: Final = "unbind_panels"

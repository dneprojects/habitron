"""Bus models for the actuator platform tests that run through a real setup."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock

from habitron_client import (
    Area,
    ColorLed,
    Cover,
    Dimmer,
    Flag,
    HbtnCommand,
    Led,
    Logic,
    Output,
    Router,
    Sensor,
    SetValue,
    SmartController,
)
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

TOUCH_UID = "mod_touch"
TOUCH_ADDR = 5
TOUCH_STREAM = "touch_5"
ROUTER_UID = "rt_1"


def touch_controller(**kwargs: object) -> SmartController:
    """Return a Smart Controller Touch with one of every actuator."""
    module = SmartController(
        uid=TOUCH_UID,
        addr=TOUCH_ADDR,
        typ=b"\x01\x04",
        name="Touch",
        mod_type="Smart Controller Touch",
        group=1,
        stream_name=TOUCH_STREAM,
        climate_settings=1,
        climate_ctl12=1,
    )
    module.mode.value = 0x21  # present, day
    module.outputs = [Output(name=f"Out {i + 1}", nmbr=i, type=1) for i in range(16)]
    # Shutter on outputs 1/2, dimmers on outputs 11/12.
    module.outputs[10].type = 2
    module.outputs[10].name = "Dim light"
    module.outputs[11].type = 2
    module.outputs[11].name = "Dim light 2"
    module.dimmers = [
        Dimmer(name="Dim light", nmbr=0, type=2, brightness=40),
        Dimmer(name="Dim light 2", nmbr=1, type=2, brightness=0),
    ]
    module.analog_outputs = [Dimmer(name="Analog", nmbr=15, type=8, brightness=40)]
    module.covers = [Cover(name="Shutter", nmbr=0, type=1, position=0)]
    module.sensors = [
        Sensor(name="Movement", nmbr=0, type=1, value=0),
        Sensor(name="Temperature", nmbr=1, type=2, value=21.0),
        Sensor(name="Temperature ext.", nmbr=2, type=2, value=19.0),
        Sensor(name="Humidity", nmbr=3, type=2, value=45),
    ]
    module.setvalues = [
        SetValue(name="Set temperature", nmbr=0, type=2, value=21.0),
        SetValue(name="Set temperature 2", nmbr=1, type=2, value=20.0),
    ]
    module.leds = [Led(name="", nmbr=i, type=0) for i in range(3)]
    module.leds[2].name = "Night"
    module.color_leds = [
        ColorLed(name="", nmbr=i, type=4, rgb=[0, 0, 0, 0]) for i in range(5)
    ]
    module.color_leds[0].is_on = True
    module.color_leds[0].rgb = [100, 50, 0, 0]
    module.flags = [Flag(name="Module flag", nmbr=1, type=1)]
    module.messages = [HbtnCommand(name="Hello", nmbr=3, type=0)]
    module.dir_commands = [HbtnCommand(name="Scene", nmbr=2, type=0)]
    module.vis_commands = [HbtnCommand(name="Visu", nmbr=258, type=0)]
    module.logic = [Logic(name="Counter", nmbr=0, type=5)]
    for key, value in kwargs.items():
        setattr(module, key, value)
    return module


def router_with(*modules: SmartController, **kwargs: object) -> Router:
    """Return a router carrying ``modules``."""
    router = Router(uid=ROUTER_UID, name="Router")
    router.modules = list(modules)
    router.areas = [Area(nmbr=1, name="Living"), Area(nmbr=2, name="Garden")]
    router.coll_commands = [HbtnCommand(name="All off", nmbr=1, type=0)]
    for key, value in kwargs.items():
        setattr(router, key, value)
    return router


type RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]


def entity_id_of(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    """Return the entity id registered for a Habitron unique id."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id

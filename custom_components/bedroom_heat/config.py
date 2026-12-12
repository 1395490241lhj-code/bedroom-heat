"""Validate a single set of explicitly mapped Home Assistant entities."""
try:
    import probatio as vol
except ImportError:
    import voluptuous as vol

from homeassistant.components.sensor import PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA
from homeassistant.helpers import config_validation as cv

from .learning import MODES
from .preferences import Preferences


def preferences(value):
    try:
        return Preferences.parse(value, device_targets=True).as_dict()
    except ValueError as error:
        raise vol.Invalid(f"Invalid Bedroom Heat preferences ({error})") from error


PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend({
    vol.Required("thermostat"): cv.entity_domain("climate"),
    vol.Optional("thermostat_type", default="range"): vol.In(("single", "range")),
    vol.Required("bedroom_sensor"): cv.entity_domain("sensor"),
    vol.Optional("living_sensor"): cv.entity_domain("sensor"),
    vol.Optional("weather"): cv.entity_domain("weather"),
    vol.Optional("erv_switch"): cv.entity_domain("switch"),
    vol.Optional("preferences"): preferences,
    vol.Optional("learning_mode", default="standard"): vol.In(MODES),
    vol.Optional("learning_generation", default=0): cv.positive_int,
    vol.Optional("localized_entities", default=False): cv.boolean,
})

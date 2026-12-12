"""Validate a single set of explicitly mapped Home Assistant entities."""
try:
    import probatio as vol
except ImportError:
    import voluptuous as vol

from homeassistant.components.sensor import PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA
from homeassistant.helpers import config_validation as cv

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend({
    vol.Required("thermostat"): cv.entity_domain("climate"),
    vol.Required("bedroom_sensor"): cv.entity_domain("sensor"),
    vol.Optional("living_sensor"): cv.entity_domain("sensor"),
    vol.Optional("weather"): cv.entity_domain("weather"),
    vol.Optional("erv_switch"): cv.entity_domain("switch"),
})

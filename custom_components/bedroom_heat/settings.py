"""Control identities and recovery invariants shared by YAML and config entries."""
from dataclasses import dataclass, field

DOMAIN = "bedroom_heat"
PLATFORMS = ("select", "datetime", "button")
HUMIDIFIER_PLATFORMS = ("select", "number")
HUMIDIFIER_MODES = ["关闭", "仅记录", "自动"]
CONTROL_OPTIONS = ["暂停", "自动"]
AI_OPTIONS = ["仅本地", "OpenAI", "Claude", "Gemini"]
LEGACY = {
    "control": "input_select.bedroom_heat_control",
    "ai": "input_select.bedroom_heat_ai",
    "departure": "input_button.bedroom_heat_departure",
    "arrival": "input_button.bedroom_heat_arrival",
    "return": "input_datetime.bedroom_heat_return",
}


@dataclass
class Runtime:
    controls: dict = field(default_factory=dict)
    status: object | None = None
    humidifier: dict = field(default_factory=dict)
    humidifier_status: object | None = None
    loaded: list = field(default_factory=list)  # Platform groups to unload, in setup order.


def platform_groups(config):
    """Platform groups forwarded before the sensor, in order."""
    if config.get("reuse_helpers"):
        return [HUMIDIFIER_PLATFORMS] if config.get("humidifier") else []
    return [PLATFORMS + ("number",)] if config.get("humidifier") else [PLATFORMS]


def bindings(config):
    return {key: config.get(key) for key in ("thermostat", "bedroom_sensor", "erv_switch")}


def pending(data):
    """Ownership can outlive the original trip, even with control paused."""
    return any(data.get(key) is not None for key in (
        "trip", "departure_setback", "away_hold", "boost", "cancelled_setback_restore",
        "night_session", "night_erv", "preheat_raised",
    ))


def check_store(saved, config, owner=None):
    """Allow a resume only by the same entry on its existing equipment."""
    if pending(saved) and (not owner or saved.get("controller_id") != owner
                           or saved.get("bindings") != bindings(config)):
        return "busy"
    if "bindings" in saved and saved["bindings"] != bindings(config):
        return "mapping_conflict"
    return None


def legacy_ready(hass, *, migrating=False):
    for key, entity_id in LEGACY.items():
        state = hass.states.get(entity_id)
        if not state or state.attributes.get("restored") or state.state == "unavailable":
            return False
        if key in ("control", "ai"):
            choices = CONTROL_OPTIONS if key == "control" else AI_OPTIONS
            if state.state not in choices or (migrating and state.state != choices[0]):
                return False
        if key == "return" and not (state.attributes.get("has_date") and state.attributes.get("has_time")):
            return False
    return True

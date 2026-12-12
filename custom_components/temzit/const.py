"""Constants for Temzit integration."""
from logging import Logger, getLogger

LOGGER: Logger = getLogger(__package__)

NAME = "Temzit heat pump"
DOMAIN = "temzit"
VERSION = "2024.1.1"
ATTRIBUTION = "Data provided by Temzit heat pump"

CONF_FLOW_COEFFICIENT = "flow_coefficient"
DEFAULT_FLOW_COEFFICIENT = 4.2

# Settings byte 9, same order as WiFiControl array KKBlimit.
# "unlimited" is "без ограничений"; the rest are percent steps.
COMPRESSOR_POWER_LIMIT_OPTIONS: tuple[str, ...] = (
    "unlimited",
    "10",
    "20",
    "30",
    "40",
    "50",
    "60",
    "70",
    "80",
    "90",
)

# Settings byte 0, same order as WiFiControl array "mode".
MODE_STOP = 0
MODE_HEAT = 1
MODE_FAST_HEAT = 2
MODE_HEATER_ONLY = 3
MODE_COOL = 4

PRESET_HEAT = "heat"
PRESET_FAST_HEAT = "fast_heat"
PRESET_HEATER_ONLY = "heater_only"

# Configured mode -> (climate hvac mode, preset or None).
OPERATION_MODES: dict[int, tuple[str, str | None]] = {
    MODE_STOP: ("off", None),
    MODE_HEAT: ("heat", PRESET_HEAT),
    MODE_FAST_HEAT: ("heat", PRESET_FAST_HEAT),
    MODE_HEATER_ONLY: ("heat", PRESET_HEATER_ONLY),
    MODE_COOL: ("cool", None),
}

HVAC_TO_MODE: dict[str, int] = {
    "off": MODE_STOP,
    "heat": MODE_HEAT,
    "cool": MODE_COOL,
}

PRESET_TO_MODE: dict[str, int] = {
    PRESET_HEAT: MODE_HEAT,
    PRESET_FAST_HEAT: MODE_FAST_HEAT,
    PRESET_HEATER_ONLY: MODE_HEATER_ONLY,
}

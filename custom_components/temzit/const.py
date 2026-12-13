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

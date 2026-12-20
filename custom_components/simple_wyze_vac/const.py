"""Constants for the Simple Wyze Vacuum integration."""

from datetime import timedelta

DOMAIN = "simple_wyze_vac"

# Config-entry data keys
CONF_KEY_ID = "key_id"
CONF_API_KEY = "api_key"
CONF_TOTP = "totp"

# Options keys
CONF_POLLING = "poll"
WYZE_SCAN_INTERVAL = "scan_interval"
CONF_ACTIVE_SCAN_INTERVAL = "active_scan_interval"

# Default polling interval when polling is enabled without a configured one.
DEFAULT_SCAN_INTERVAL = timedelta(hours=4)

# While a vacuum is cleaning, returning or paused, poll at this faster
# interval instead, so progress shows up promptly. Floored to stay well
# clear of Wyze's rate limit.
DEFAULT_ACTIVE_SCAN_INTERVAL = timedelta(minutes=1)
MIN_ACTIVE_SCAN_INTERVAL = timedelta(seconds=30)

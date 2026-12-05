"""Staged next-candidate group On/Off delta; never apply to a sealed image.

Apply after the v0159 parent overlay, in a NEW versioned build only.
The build integration, lux qualification and OR-rule ABI are intentionally pending.
"""
from native_release_overlay import once


def group_onoff_source(text):
    # A previous-target cycle uses standard explicit On/Off for every
    # On/Off-capable destination, including groups. No Level command, no
    # blind healthy-delivery repeat, no change to correlation or OFF debt.
    return once(
        text,
        "if (nc.want_native == 2) return !r->addr.group && (r->caps & NC_ONOFF);",
        "if (nc.want_native == 2) return (r->caps & NC_ONOFF);",
    )

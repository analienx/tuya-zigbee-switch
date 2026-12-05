"""Add previous-target group On/Off after the sealed v0159 parent overlay."""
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

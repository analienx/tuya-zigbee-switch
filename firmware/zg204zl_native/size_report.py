"""Hosted-only linker-map accounting for issue #164's flash budget."""
import argparse
import json
import re
from pathlib import Path


def scheduler_bss(text):
    sections = re.findall(r'^\s*(\.bss(?:\.\S+)?)\s+0x[0-9a-fA-F]+\s+0x([0-9a-fA-F]+)'
                          r'\s+\S*\bzb_appCb\.o$', text, re.MULTILINE)
    pending = {name.removeprefix('.bss.'): int(size, 16) for name, size in sections
               if name.startswith('.bss.pendingRejoin')}
    if not sections:
        return {}
    return {'rejoin_application_bss_bytes': sum(int(size, 16) for _, size in sections),
            'rejoin_pending_symbols_bytes': pending}


def report(image, map_path):
    totals = {}
    # GNU ld prints a section/address/size/object line, sometimes wrapped.
    pending = ""
    text = map_path.read_text(errors="replace")
    # Telink's GNU ld fork inserts this banner between a section and its
    # object filename. Exclude discarded sections before collecting bytes.
    _, marker, text = text.partition("Linker script and memory map")
    if not marker:
        raise ValueError("Missing linker-map start marker")
    text = text.replace(" ok now generated...\n", " ")
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^\.(?:text|rodata|data|ram_code|vectors)(?:\.|\s|$)", stripped):
            pending = stripped
        elif pending and stripped.startswith("0x"):
            pending += " " + stripped
        else:
            pending = ""
        match = re.search(r"0x[0-9a-fA-F]+\s+0x([0-9a-fA-F]+)\s+(.+?\.o(?:\))?)$", pending)
        if match:
            obj = match.group(2)
            totals[obj] = totals.get(obj, 0) + int(match.group(1), 16)
            pending = ""
    length = image.stat().st_size
    result = {"native_bytes": length, "free_bytes": 0x20000 - length,
              "usable_flash_bytes": 0x20000 - 256 - length,
              "objects": dict(sorted(totals.items(), key=lambda item: -item[1]))}
    result.update(scheduler_bss(text))
    lux = dict(re.findall(
        r'^\s*\.(?:data|bss)\.(zg_lux_(?:diag|sample_ms))\s+0x[0-9a-fA-F]+\s+0x([0-9a-fA-F]+)\s+\S*\bsensor_lx\.o$',
        text, re.MULTILINE))
    if lux:
        result['lux_state_symbols_bytes'] = {name: int(size, 16) for name, size in lux.items()}
    state = re.search(r"\.bss\.nc\s+0x[0-9a-fA-F]+\s+0x([0-9a-fA-F]+)\s", text)
    if not state:
        # GCC 4.5 uses COMMON for tentative definitions even with data-sections.
        state = re.search(r"\bCOMMON\s+0x[0-9a-fA-F]+\s+0x([0-9a-fA-F]+)\s+"
                          r"\S*nc_all\.o\s+0x[0-9a-fA-F]+\s+nc\b", text)
    if state:
        result['native_state_bytes'] = int(state.group(1), 16)
        # Four-byte pointers/scalars for owned timer, allocation throttle and RTC;
        # allow a fourth word, matching the compile-time budget in nc.h.
        result['new_ram_budgeted_bytes'] = result['native_state_bytes'] + 16
    elif any(obj.endswith('/nc_all.o') for obj in totals):
        raise ValueError('Native object present but RAM symbol missing from map')
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", type=Path, required=True)
    p.add_argument("--map", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    result = report(a.image, a.map)
    if not result["objects"]:
        raise SystemExit("No loaded input sections found in linker map")
    a.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "objects"}))

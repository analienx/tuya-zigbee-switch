"""Exercise AVATTO startup with a modeled legacy application NVM record."""
import struct

from bseed_pm_boot import BOOT_SLOTS, BootFailure, read_payload, read_symbols, trace_boot


CONFIG_ITEM = 2
CONFIG_BYTES = 132  # device_config_str_t, including the TC32 ABI's trailing padding.


def verify_startup(ota, symbols_path, ota_hash, target):
    payload, symbols = read_payload(ota, ota_hash), read_symbols(symbols_path)
    config = (target['config'] + f"i{target['legacy_type']};").encode('ascii')
    record = struct.pack('<H128s2x', len(config), config)
    expected = (target['manufacturer_code'], target['type'], target['version'])

    def run(slot, persisted=None):
        observed = {}

        def install(machine, layout):
            def read_config(m):
                if m.r[0] == CONFIG_ITEM and m.r[1] == CONFIG_BYTES:
                    for offset, value in enumerate(record):
                        m.write(m.r[2] + offset, 1, value)
                    m.r[0] = 0  # HAL_NVM_SUCCESS
                    m.r[15] = m.r[14] & ~1

            def forbid_config_rewrite(m):
                if m.r[0] == CONFIG_ITEM:
                    raise BootFailure('AVATTO startup unexpectedly rewrote legacy configuration')

            def legacy_token(m):
                observed['legacyType'] = m.r[0]

            def ota_init(m):
                # Telink V3.7.2.0 ota_preamble_t as passed to the real OTA client.
                preamble = m.r[2]
                observed['otaIdentity'] = (m.read(preamble + 10, 2),
                                           m.read(preamble + 8, 2), m.read(preamble, 4))

            machine.hooks[layout['hal_nvm_read']] = read_config
            machine.hooks[layout['hal_nvm_write']] = forbid_config_rewrite
            machine.hooks[layout['hal_zigbee_set_image_type']] = legacy_token
            machine.hooks[layout['ota_init']] = ota_init

        passed, at, reason, flash = trace_boot(payload, symbols, slot, persisted, install_probe=install)
        if not passed:
            raise BootFailure(f"{target['name']} boot slot {slot:#x} failed at {at}: {reason}")
        if observed != {'legacyType': target['legacy_type'], 'otaIdentity': expected}:
            raise BootFailure(f"{target['name']} boot slot {slot:#x} reported {observed}, expected {expected}")
        return flash

    for slot in BOOT_SLOTS:
        run(slot, run(slot))

    return {'slots': BOOT_SLOTS, 'rebootPerSlot': True, 'legacyConfigRetained': True,
            'otaClientPreamble': expected}

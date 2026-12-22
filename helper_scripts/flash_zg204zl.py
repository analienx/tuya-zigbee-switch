"""Wire a ZG-204ZL-3.0 with the pinned SWire programmer.

Full-backup and app-only modes both verify the write before boot.
No automatic write retries, CPU restart, pairing or mains operation.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import NamedTuple, Optional

import telink_swire_recovery as swire

IMAGE = swire.STATE_ROOT / 'tools' / 'zg204zl' / 'ZG204ZL_v0140.bin'
IMAGE_URL = ('https://raw.githubusercontent.com/pvvx/ZigbeeTLc/'
             'c249d8a7caddb5012d06aba580d4a53d1957f9c1/bin/ZG204ZL_v0140.bin')
IMAGE_SHA = '792bb4452a249e1408e316d37a0daadf11626343f7f625ebaa9815497d04807a'
IMAGE_BYTES = 129140
FLASH_BYTES = 0x80000
ERASE_END = 0x20000
RUNS = swire.STATE_ROOT / 'zg204zl-runs'
V0145_FILENAME = 'ZG204ZL_v0145.bin'
V0145_SHA = 'd31624949aeec6f95fd983899e1b679dbd7a44db209a690d6a2ded57e3cc1031'
V0145_BYTES = 130628
V0145_ARTIFACT = 'https://github.com/analienx/tuya-zigbee-switch/actions/runs/44706913369/artifacts/14615831032'
VANT_BUILD = 'https://github.com/analienx/tuya-zigbee-switch/actions/runs/44788806210'
NATIVE_VERSION = 'v0156'
NATIVE_FILE = 'ZG204ZL_v0156.bin'
NATIVE_SHA = 'cec5b1a2fc081a24cd192b440fafb1a72c075379721703d92aadfdee3ed4e06e'
IDENTITY_ADDRESS = 0x76000
ALTERNATE_SLOTS = (0x20000, 0x40000)


class Firmware(NamedTuple):
    filename: str
    sha256: str
    size: int
    cache: Path
    source: Optional[str] = None
    artifact: Optional[str] = None


def firmware_profiles():
    return {
        'v0140': Firmware('ZG204ZL_v0140.bin', IMAGE_SHA, IMAGE_BYTES, IMAGE, IMAGE_URL),
        'v0145': Firmware(V0145_FILENAME, V0145_SHA, V0145_BYTES,
                          IMAGE.with_name(V0145_FILENAME), artifact=V0145_ARTIFACT),
        'v0146': Firmware('ZG204ZL_v0146.bin',
                          '08ccff0e662f9f65fb9e2b486023a974ca0c075367d8edabe935a660567ba90e',
                          130628, IMAGE.with_name('ZG204ZL_v0146.bin'),
                          artifact=f'{VANT_BUILD}/artifacts/14654568352'),
        'v0147': Firmware('ZG204ZL_v0147.bin',
                          'cd9903e291c7052256c5471478300b763db2abcb49ec5194b974b10c1358bcce',
                          130628, IMAGE.with_name('ZG204ZL_v0147.bin'),
                          artifact=f'{VANT_BUILD}/artifacts/14655910771'),
        'v0148': Firmware('ZG204ZL_v0148.bin',
                          '161ae8a21a920a4156ddc82a7434266b2eae517a31e760e1078536a390c79537',
                          130660, IMAGE.with_name('ZG204ZL_v0148.bin'),
                          artifact='https://github.com/analienx/tuya-zigbee-switch/actions/runs/44793479388/artifacts/14657327700'),
        NATIVE_VERSION: Firmware(
            NATIVE_FILE, NATIVE_SHA, 130772, IMAGE.with_name(NATIVE_FILE),
            source='https://github.com/analienx/tuya-zigbee-switch/releases/download/zg204zl-v0156/'
                   + NATIVE_FILE),
    }


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_firmware(firmware, image_path):
    if image_path is not None:
        data = image_path.read_bytes()
    elif firmware.cache.exists():
        data = firmware.cache.read_bytes()
    elif firmware.source:
        print('Downloading the pinned ZG-204ZL firmware...', flush=True)
        data = swire.download(firmware.source, firmware.size)
    else:
        raise RuntimeError(f'Download {firmware.filename} from {firmware.artifact} '
                           'and pass its path with --image.')
    if len(data) != firmware.size or len(data) > ERASE_END or digest(data) != firmware.sha256:
        raise RuntimeError('ZG-204ZL firmware size/hash mismatch. Nothing written.')
    if image_path is None and not firmware.cache.exists():
        firmware.cache.parent.mkdir(parents=True, exist_ok=True)
        temporary = firmware.cache.with_name(firmware.filename + '.' + uuid.uuid4().hex + '.tmp')
        temporary.write_bytes(data)
        temporary.replace(firmware.cache)
    return data


def require_application_header(before):
    # The documented stock and ZigbeeTLc images both begin at zero on this board.
    identity = (int.from_bytes(before[18:20], 'little'), int.from_bytes(before[20:22], 'little'))
    version = int.from_bytes(before[2:6], 'little')
    size = int.from_bytes(before[24:28], 'little')
    # This stock revision declares 228 bytes beyond our new image's erase area.
    # The replacement is smaller, and verification preserves that old tail with
    # every other byte above ERASE_END. This does not enlarge the writer's range.
    extended_stock = (identity == (0x1286, 0x0203)
                      and (version, size) == (0x20013001, 0x200E4))
    supported_size = 4096 <= size <= ERASE_END or extended_stock
    if (before[6:12] != b'\x5d\x02KNLT' or identity not in {(0x1286, 0x0203), (0x1141, 0x0232)}
            or not supported_size):
        raise RuntimeError(
            'Backup does not show a supported ZG-204ZL application at zero '
            f'(identity 0x{identity[0]:04X}/0x{identity[1]:04X}, '
            f'version 0x{version:08X}, declared size {size:,} bytes). Inspect before writing.')


def require_inactive_header(header, address):
    # The ZigbeeTLc boot path can copy an active OTA image from 0x20000.
    if len(header) != 32 or header[8:12] == b'KNLT':
        raise RuntimeError(f'Unreadable header or active alternate image at 0x{address:05X}. Inspect before writing.')


def require_candidate_layout(before):
    require_application_header(before[:32])
    for address in ALTERNATE_SLOTS:
        require_inactive_header(before[address:address + 32], address)


def verify(before, after, image):
    if len(before) != FLASH_BYTES or len(after) != FLASH_BYTES:
        raise RuntimeError('Incomplete 512 KiB flash read.')
    expected = image + b'\xff' * (ERASE_END - len(image)) + before[ERASE_END:]
    if after != expected:
        first = next(i for i, (a, b) in enumerate(zip(after, expected)) if a != b)
        region = 'firmware' if first < len(image) else ('erased tail' if first < ERASE_END else 'preserved data')
        raise RuntimeError(f'{region} mismatch at 0x{first:05X}; keep the sensor connected for inspection.')


def verify_application(after, image):
    if after != image.ljust(ERASE_END, b'\xff'):
        raise RuntimeError('Application or erased tail differs; keep the sensor connected for inspection.')


def programmer_clock(divider):
    clock_mhz = round(divider * 921600 / 2_000_000)
    if round(clock_mhz * 2_000_000 / 921600) != divider:
        raise RuntimeError('Saved divider cannot be represented by the pinned clock option.')
    return clock_mhz


# The upstream CLI accepts integer MHz only. A qualified divider such as 53
# at 921600 baud is 24.4224 MHz and cannot be expressed by that CLI.
# Load the unchanged, hash-pinned programmer in a child and replace only its
# auto-speed callback with an exact, fail-closed speed/CPU check. No fallback.
EXACT_CLOCK_CHILD = r"""
import hashlib
import importlib.util
import sys
from pathlib import Path
path, divider, sha, *args = sys.argv[1:]
divider = int(divider)
if not 1 <= divider <= 127 or hashlib.sha256(Path(path).read_bytes()).hexdigest() != sha:
    raise SystemExit('Invalid divider or pinned programmer hash')
spec = importlib.util.spec_from_file_location('pinned_pvvx', path)
pinned = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pinned)
def qualify(port):
    if port.baudrate != 921600:
        return False
    if not pinned.set_sws_speed(port, port.baudrate * divider / 2):
        return False
    if any(pinned.sws_read_data(port, 0xB2) != [divider] for _ in range(2)):
        return False
    if any(pinned.sws_read_data(port, 0x602) != [5] for _ in range(2)):
        return False
    print(f'QUALIFIED SWIRE DIVIDER {divider}; CPU STOPPED', flush=True)
    return True
pinned.set_sws_auto_speed = qualify
sys.argv = [path, *args]
pinned.main()
"""


def exact_clock_command(command, divider):
    if type(divider) is not int or not 1 <= divider <= 127:
        raise RuntimeError('Invalid qualified SWire divider.')
    return [command[0], '-u', '-c', EXACT_CLOCK_CHILD, command[1], str(divider),
            swire.READER_SHA256, *command[2:]]


def clock_marker(divider):
    return f'QUALIFIED SWIRE DIVIDER {divider}; CPU STOPPED'


def writer(reader, image, port, folder, report, *, divider=None, exact_clock=False):
    # No activation/reset/run flags: the preflight left the CPU stopped.
    if digest(reader.read_bytes()) != swire.READER_SHA256:
        raise RuntimeError('Pinned programmer changed; write cancelled.')
    command = [sys.executable, str(reader), '-p', port, '-b', '921600', 'wf', '0x0', str(image)]
    if divider is not None:
        confirm_stopped(port, divider)
        # Always pin the actual divider before the first destructive command;
        # the upstream integer-clock path otherwise silently tries fallbacks.
        command = exact_clock_command(command, divider)
        report(f'  Writing at qualified SWire divider {divider}; no clock fallback.')
    elif exact_clock:
        raise RuntimeError('Exact-clock write requires a qualified divider.')
    else:
        command.insert(1, '-u')
    with (folder / 'write.log').open('x', encoding='utf-8') as log:
        child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        started = last_change = last_report = time.monotonic()
        previous = None
        try:
            while child.poll() is None:
                now = time.monotonic()
                tail = swire.log_tail(folder / 'write.log')
                addresses = re.findall(r'(Write to|Erase Sector at) 0x([0-9a-fA-F]+)', tail)
                current = addresses[-1] if addresses else None
                if current != previous:
                    previous, last_change = current, now
                if now - started > 1800 or now - last_change > 120:
                    raise RuntimeError('Programming stopped making progress; write is uncertain. Do not retry.')
                if now - last_report >= 5:
                    detail = f'{current[0]} 0x{int(current[1], 16):05X}' if current else 'connecting'
                    report(f'  Writing: {detail} ({int(now - started)} s); verification follows.')
                    last_report = now
                time.sleep(0.2)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        if child.returncode:
            raise RuntimeError(f'Programmer exited {child.returncode}. See write.log; do not retry the write.')
    if divider is not None:
        log = (folder / 'write.log').read_text(encoding='utf-8', errors='replace')
        if clock_marker(divider) not in log or 'Done!' not in log:
            raise RuntimeError('Programmer did not confirm the qualified clock and completion. Inspect write.log.')


def confirm_stopped(port, divider):
    with swire.open_port(port, timeout=0.02, baud=921600) as connection:
        probe = swire.SwireDiagnostic(connection, 921600)
        probe.write_register(0xB2, bytes([divider]))
        if [probe.read_register(0xB2)[0] for _ in range(3)] != [divider] * 3:
            raise RuntimeError('Saved SWire divider is not stable; no flash read started.')
        if [probe.read_register(0x602)[0] for _ in range(2)] != [5, 5]:
            raise RuntimeError('CPU is no longer stopped; no reset or flash read attempted.')


def readback(port, output, reader, backup_receipt, report, *, address=0, size=FLASH_BYTES,
             exact_clock=True):
    """Reuse the preflight's confirmed SWire divider."""
    checks = backup_receipt.get('haltChecks', [])
    if not checks or checks[-1].get('cpuControls') != [5, 5]:
        raise RuntimeError('Preflight has no confirmed stopped-CPU/divider evidence.')
    divider = checks[-1]['divider']
    try:
        clock_mhz = programmer_clock(divider)
    except RuntimeError:
        exact_clock = True
        clock_mhz = None
    confirm_stopped(port, divider)
    report(f'  Reusing qualified divider {divider}; no reset or activation.')
    def runner(command, **_kwargs):
        # Only rf is permitted; no -t, -r or write/erase command is added.
        command = (exact_clock_command(command, divider) if exact_clock else
                   [*command[:2], '-c', str(clock_mhz), *command[2:]])
        result = swire.run_reader_with_progress(command, log_path=output.with_name(output.name + '.clock.log'),
                                                size=size, label='Verify read', out=report)
        # Upstream may silently fall back to another clock after -c fails.
        # Keep that as failed evidence rather than claiming this timing worked.
        log = output.with_name(output.name + '.clock.log').read_text(encoding='utf-8', errors='replace')
        expected = (clock_marker(divider) if exact_clock else
                    f'SWire speed for CLK {clock_mhz:.1f} MHz... ok.')
        if result.returncode == 0 and expected not in log:
            raise RuntimeError('Pinned reader did not confirm the saved timing; inspect its clock log.')
        return result
    return swire._read_flash(port, output, address=address, size=size, reader=reader,
                             halt=False, reads=1, runner=runner, out=report)


def preflight_without_backup(port, reader, folder, report, retry_seconds):
    halt = swire.await_cpu_halted(port, reader, retry_seconds=retry_seconds, out=report)
    receipt = {'haltChecks': [halt]}
    for address in (0, *ALTERNATE_SLOTS):
        header = folder / f'header-{address:05x}.bin'
        readback(port, header, reader, receipt, report, address=address, size=32)
        data = header.read_bytes()
        if address == 0:
            if len(data) != 32:
                raise RuntimeError('Application header read is incomplete.')
            require_application_header(data)
        else:
            require_inactive_header(data, address)
    identity = folder / 'identity.bin'
    readback(port, identity, reader, receipt, report, address=IDENTITY_ADDRESS, size=8)
    data = identity.read_bytes()
    if len(data) != 8 or data in (b'\xff' * 8, b'\0' * 8):
        raise RuntimeError('Sensor identity read is invalid. Inspect before writing.')
    receipt['identitySha256'] = digest(data)
    swire.atomic_json(folder / 'preflight.json', receipt)
    return receipt


def write_saved(port):
    """Continue the last complete backup whose operation stopped before writing."""
    state_path = swire.STATE_ROOT / 'zg204zl' / (swire.port_key(port) + '.json')
    with swire.PortGuard(port):
        state = swire.read_json(state_path)
        if (state.get('device') != 'ZG-204ZL' or state.get('port') != port
                or state.get('writeAttempted') is not False
                or state.get('phase') != 'FAILED' or state.get('failedPhase') != 'BACKUP'):
            raise RuntimeError('No complete pre-write stop is available for this port.')
        folder = swire.private_output(state['folder'])
        if swire.read_json(folder / 'summary.json') != state:
            raise RuntimeError('Saved operation records disagree; inspect before writing.')
        authority = swire.authority_path(port)
        if authority.exists() and swire.read_json(authority)['phase'] not in swire.HALT_READ_PHASES:
            raise RuntimeError('An existing recovery owns this port.')
        firmware = firmware_profiles().get(state.get('imageVersion'))
        if firmware is None or firmware.sha256 != state.get('imageSha256'):
            raise RuntimeError('Saved firmware pin is unsupported.')
        snapshot = folder / firmware.filename
        image, before = snapshot.read_bytes(), (folder / 'before.bin').read_bytes()
        receipt = swire.read_json(folder / 'before.bin.json')
        if (len(image) != firmware.size or len(image) > ERASE_END or digest(image) != firmware.sha256
                or len(before) != FLASH_BYTES or digest(before) != state.get('backupSha256')
                or receipt.get('status') != 'READ_SINGLE' or receipt.get('port') != port
                or receipt.get('address') != 0 or receipt.get('bytes') != FLASH_BYTES
                or [r.get('sha256') for r in receipt.get('reads', [])] != [digest(before)]):
            raise RuntimeError('Saved firmware, full backup or receipt changed; inspect before writing.')
        require_candidate_layout(before)
        identity = before[0x76000:0x76008]
        if identity in (b'\xff' * 8, b'\0' * 8):
            raise RuntimeError('Saved device identity is blank; inspect before writing.')

        def report(message):
            print(message, file=sys.stderr, flush=True)
            with (folder / 'progress.log').open('a', encoding='utf-8') as stream:
                stream.write(datetime.datetime.now().isoformat(timespec='seconds') + ' ' + message + '\n')

        def save(phase):
            state['phase'] = phase
            swire.atomic_json(folder / 'summary.json', state)
            swire.atomic_json(state_path, state)

        reader = Path(swire.ensure_reader(out=report)['reader'])
        report('Reusing the saved complete backup. Keep the same sensor powered and attached.')
        check = folder / ('identity-' + uuid.uuid4().hex[:6] + '.bin')
        # Eight identity bytes check the attached target without another backup.
        # readback also requires the saved divider and a stopped CPU.
        readback(port, check, reader, receipt, report, address=0x76000, size=8)
        if check.read_bytes() != identity:
            raise RuntimeError('Attached sensor differs from the saved backup; write cancelled.')
        try:
            report('[1/3] Writing firmware using the saved backup.')
            state['writeAttempted'] = True
            state['resumedFromBackup'] = True
            save('WRITING')
            writer(reader, snapshot, port, folder, report)
            report('[2/3] Reading back ONCE (512 KiB), keeping the CPU stopped.')
            save('READBACK')
            readback(port, folder / 'after.bin', reader, receipt, report)
            report('[3/3] Comparing firmware, erased tail and ALL preserved bytes.')
            save('COMPARISON')
            after = (folder / 'after.bin').read_bytes()
            verify(before, after, image)
            state.update(afterSha256=digest(after), preservationVerified=True, bootVerified=False)
            state.pop('lastError', None)
            state.pop('failedPhase', None)
            save('VERIFIED')
            report('SUCCESS: firmware and preserved data verified. Power-cycle the sensor to boot.')
        except BaseException as error:
            state.update(failedPhase=state['phase'], lastError=str(error))
            save('FAILED')
            report('STOPPED. Write may have changed flash. Inspect before another write.')
            if state['failedPhase'] == 'READBACK' and isinstance(error, Exception):
                raise RuntimeError('Write was sent, but verification read failed. Resume with --verify-only.') from error
            raise
        finally:
            report('Backup, receipt and logs: ' + str(folder))


def verify_only(port):
    """Resume comparison of the existing write; never call the writer or HALT."""
    state_path = swire.STATE_ROOT / 'zg204zl' / (swire.port_key(port) + '.json')
    with swire.PortGuard(port):
        state = swire.read_json(state_path)
        if state.get('port') != port or state.get('device') != 'ZG-204ZL' or not state.get('writeAttempted'):
            raise RuntimeError('No matching sensor write is recorded for this port.')
        folder = swire.private_output(state['folder'])
        authority = swire.authority_path(port)
        if authority.exists() and swire.read_json(authority)['phase'] not in swire.HALT_READ_PHASES:
            raise RuntimeError('An existing recovery owns this port.')
        firmware = next((f for f in firmware_profiles().values() if f.sha256 == state.get('imageSha256')), None)
        if firmware is None:
            raise RuntimeError('Recorded image is not a supported firmware pin. Verification stopped.')
        image = (folder / firmware.filename).read_bytes()
        if len(image) != firmware.size or digest(image) != firmware.sha256:
            raise RuntimeError('Original image evidence changed; verification stopped.')
        app_only = state.get('verificationScope') == 'application'
        if app_only:
            receipt = swire.read_json(folder / 'preflight.json')
            pin = state.get('preflightSha256')
            if not pin or digest((folder / 'preflight.json').read_bytes()) != pin:
                raise RuntimeError('Original preflight evidence changed; verification stopped.')
        else:
            before = (folder / 'before.bin').read_bytes()
            if len(before) != FLASH_BYTES or digest(before) != state.get('backupSha256'):
                raise RuntimeError('Original backup evidence changed; verification stopped.')
            receipt = swire.read_json(folder / 'before.bin.json')
            if (receipt.get('port') != port or receipt.get('status') != 'READ_SINGLE'
                    or [r.get('sha256') for r in receipt.get('reads', [])] != [digest(before)]):
                raise RuntimeError('Original backup receipt does not match this sensor operation.')
        def report(message):
            print(message, file=sys.stderr, flush=True)
            with (folder / 'progress.log').open('a', encoding='utf-8') as stream:
                stream.write(datetime.datetime.now().isoformat(timespec='seconds') + ' ' + message + '\n')
        output = folder / ('verify-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6] + '.bin')
        reader = Path(swire.ensure_reader(out=report)['reader'])
        report('VERIFICATION ONLY: read existing flash; no erase, programming or CPU reset.')
        report('Keep the same sensor powered and attached.')
        attempt = {'output': str(output), 'status': 'STARTED', 'cpuResetRequested': False, 'flashWriteAttempted': False}
        state.setdefault('verificationAttempts', []).append(attempt)
        def save():
            swire.atomic_json(folder / 'summary.json', state)
            swire.atomic_json(state_path, state)
        save()
        try:
            # With no backup, recheck the recorded sensor identity before a resumed verification.
            if app_only:
                identity = output.with_name(output.stem + '-identity.bin')
                readback(port, identity, reader, receipt, report, address=IDENTITY_ADDRESS, size=8)
                if digest(identity.read_bytes()) != receipt['identitySha256']:
                    raise RuntimeError('Attached sensor differs from the recorded identity.')
            readback(port, output, reader, receipt, report, size=ERASE_END if app_only else FLASH_BYTES)
            after = output.read_bytes()
            if app_only:
                verify_application(after, image)
            else:
                verify(before, after, image)
            attempt['status'] = 'VERIFIED'
            state.update(phase='VERIFIED', afterSha256=digest(after), preservationVerified=not app_only,
                         verifiedReadback=str(output), bootVerified=False)
            save()
            report('SUCCESS: application and erased tail verified.' if app_only else
                   'SUCCESS: firmware, erased tail and all preserved data match.')
            report('The comparison passed. Power-cycle the sensor to boot and check Zigbee pairing/motion.')
        except BaseException as error:
            attempt.update(status='FAILED', error=str(error))
            state['phase'] = 'FAILED'
            save()
            raise
        finally:
            report('Evidence: ' + str(folder))


def qualify_stopped(port):
    """Find a fresh divider without activation or reset, and require HALT."""
    with swire.open_port(port, timeout=0.02, baud=921600) as connection:
        probe = swire.SwireDiagnostic(connection, 921600)
        divider = probe.find_divider()
        controls = [probe.read_register(0x602)[0] for _ in range(2)]
        if controls != [5, 5]:
            raise RuntimeError('CPU is not halted. Re-establish SWire HALT explicitly before recovery.')
        return {'divider': divider, 'cpuControls': controls, 'haltVerified': True,
                'statistics': dict(probe.stats)}


def fresh_recovery(port, *, rewrite=False, reacquire_seconds=None):
    """Explicit application-only recovery of the same saved failed operation.

    No automatic write retry, full-chip erase, lock deletion or MQTT action.
    Activation/HALT is allowed only by explicit reacquire_seconds.
    Verify-only never calls the writer, even when the bytes differ.
    """
    state_path = swire.STATE_ROOT / 'zg204zl' / (swire.port_key(port) + '.json')
    with swire.PortGuard(port):
        state = swire.read_json(state_path)
        if (state.get('device'), state.get('port'), state.get('phase'),
                state.get('verificationScope'), state.get('writeAttempted')) not in {
                ('ZG-204ZL', port, phase, 'application', True)
                for phase in ('FAILED', 'WRITING', 'READBACK', 'COMPARISON')}:
            raise RuntimeError('Fresh recovery requires an unresolved application-only sensor write.')
        folder = swire.private_output(state['folder'])
        if swire.read_json(folder / 'summary.json') != state:
            raise RuntimeError('Saved operation records disagree; inspect before recovery.')
        authority = swire.authority_path(port)
        if authority.exists() and swire.read_json(authority)['phase'] not in swire.HALT_READ_PHASES:
            raise RuntimeError('An existing recovery owns this port.')
        firmware = firmware_profiles().get(state.get('imageVersion'))
        if firmware is None or firmware.sha256 != state.get('imageSha256'):
            raise RuntimeError('Saved firmware pin is unsupported.')
        snapshot = folder / firmware.filename
        image = snapshot.read_bytes()
        if len(image) != firmware.size or len(image) > ERASE_END or digest(image) != firmware.sha256:
            raise RuntimeError('Saved firmware evidence changed.')
        preflight_data = (folder / 'preflight.json').read_bytes()
        if digest(preflight_data) != state.get('preflightSha256'):
            raise RuntimeError('Saved preflight evidence changed.')
        preflight = json.loads(preflight_data)
        identity = (folder / 'identity.bin').read_bytes()
        if (len(identity) != 8 or identity in (b'\x00' * 8, b'\xff' * 8)
                or digest(identity) != preflight.get('identitySha256')):
            raise RuntimeError('Saved sensor identity evidence changed.')
        attempt_dir = folder / ('recovery-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-')
                                + uuid.uuid4().hex[:6])
        attempt_dir.mkdir()
        swire.atomic_json(attempt_dir / 'previous-summary.json', state)
        attempt = {'folder': str(attempt_dir), 'status': 'STARTED',
                   'mode': 'rewrite' if rewrite else 'verify-only',
                   'cpuResetRequested': False, 'flashWriteAttempted': False,
                   'originalFailedPhase': state.get('failedPhase'),
                   'originalError': state.get('lastError')}
        state.setdefault('recoveryAttempts', []).append(attempt)

        def report(message):
            print(message, file=sys.stderr, flush=True)
            with (folder / 'progress.log').open('a', encoding='utf-8') as stream:
                stream.write(datetime.datetime.now().isoformat(timespec='seconds') + ' ' + message + '\n')

        def save(phase=None):
            if phase is not None:
                state['phase'] = phase
            swire.atomic_json(folder / 'summary.json', state)
            swire.atomic_json(state_path, state)

        save()
        try:
            reader = Path(swire.ensure_reader(out=report)['reader'])
            report('RECOVERY REWRITE requested.' if rewrite else
                   'VERIFICATION ONLY: no erase or flash programming.')
            report('Keep the same qualified sensor powered and attached.')
            if reacquire_seconds is not None:
                attempt['activationRequested'] = True
                # pvvx activation toggles RTS (unwired on the qualified setup)
                # and sends stop commands. It does not request CPU run.
                attempt['cpuResetRequested'] = True
                save()
                halt = swire.await_cpu_halted(port, reader, retry_seconds=reacquire_seconds, out=report)
            else:
                halt = qualify_stopped(port)
            receipt = {'haltChecks': [halt]}
            attempt['haltCheck'] = halt
            report(f'Fresh CPU pause confirmed; divider {halt["divider"]}.')
            save()

            def read(name, address, size):
                output = attempt_dir / name
                readback(port, output, reader, receipt, report, address=address, size=size,
                         exact_clock=True)
                data = output.read_bytes()
                if len(data) != size:
                    raise RuntimeError('Recovery read was incomplete.')
                return data

            if read('identity.bin', IDENTITY_ADDRESS, 8) != identity:
                raise RuntimeError('Attached sensor differs from the recorded identity.')
            for address in ALTERNATE_SLOTS:
                require_inactive_header(read(f'header-{address:05x}.bin', address, 32), address)

            if rewrite:
                # Inspect the failed application's first sector twice. Do not
                # require its old header to survive a partial erase/write.
                sample = read('application-sector-first.bin', 0, 0x1000)
                if read('application-sector-second.bin', 0, 0x1000) != sample:
                    raise RuntimeError('Application sector reads differ; recovery write refused.')
                attempt['sampleSha256'] = digest(sample)
                attempt['sampleMatchesCandidate'] = sample == image[:0x1000]
                if read('identity-before-write.bin', IDENTITY_ADDRESS, 8) != identity:
                    raise RuntimeError('Attached sensor changed before recovery write.')
                if digest(snapshot.read_bytes()) != firmware.sha256:
                    raise RuntimeError('Saved firmware changed before recovery write.')
                attempt['flashWriteAttempted'] = True
                save('WRITING')
                report('Writing saved pinned application at 0x00000; erasing only application sectors.')
                writer(reader, snapshot, port, attempt_dir, report, divider=halt['divider'], exact_clock=True)
                save('READBACK')
                halt = qualify_stopped(port)
                receipt = {'haltChecks': [halt]}
                attempt['postWriteHaltCheck'] = halt
                save()
                if read('identity-before-verify.bin', IDENTITY_ADDRESS, 8) != identity:
                    raise RuntimeError('Attached sensor changed after recovery write.')

            after = read('after.bin', 0, ERASE_END)
            if read('identity-after.bin', IDENTITY_ADDRESS, 8) != identity:
                raise RuntimeError('Attached sensor changed during verification.')
            verify_application(after, image)
            attempt.update(status='VERIFIED', afterSha256=digest(after))
            state.update(afterSha256=digest(after), preservationVerified=False, bootVerified=False,
                         verifiedReadback=str(attempt_dir / 'after.bin'))
            state.pop('failedPhase', None)
            state.pop('lastError', None)
            save('VERIFIED')
            report('SUCCESS: application and erased tail verified. CPU still stopped.')
            report('Power-cycle only after disconnecting the programmer, then check actual Zigbee boot.')
        except BaseException as error:
            attempt.update(status='FAILED', error=str(error))
            if attempt['flashWriteAttempted']:
                state.update(failedPhase=state['phase'], lastError=str(error))
            save('FAILED')
            raise
        finally:
            report('Recovery evidence: ' + str(attempt_dir))


def run(port, seconds, version='v0140', image_path=None, *, skip_backup=False, auto_refresh=False):
    from serial.tools import list_ports
    if skip_backup and version != NATIVE_VERSION:
        raise RuntimeError(f'--skip-backup requires --version {NATIVE_VERSION}.')
    firmware = firmware_profiles()[version]
    print(f'ZG-204ZL | {firmware.filename} | {port}', flush=True)
    image = load_firmware(firmware, image_path)
    deadline = time.monotonic() + seconds
    print('Use the same qualified sensor wiring and supply as before. Keep contacts fixed throughout.', flush=True)
    print(f'Waiting up to {seconds} seconds for the USB adapter...', flush=True)
    while port.upper() not in {p.device.upper() for p in list_ports.comports()}:
        if time.monotonic() >= deadline:
            raise RuntimeError(f'{port} did not appear. Check USB/port, then run again.')
        time.sleep(1)
    folder = swire.private_output(RUNS / (datetime.datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:6]))
    folder.mkdir(parents=True)
    def report(message):
        print(message, file=sys.stderr, flush=True)
        with (folder / 'progress.log').open('a', encoding='utf-8') as stream:
            stream.write(datetime.datetime.now().isoformat(timespec='seconds') + ' ' + message + '\n')
    state_path = swire.STATE_ROOT / 'zg204zl' / (swire.port_key(port) + '.json')
    state = {'device': 'ZG-204ZL', 'port': port, 'folder': str(folder), 'imageSha256': firmware.sha256,
             'imageVersion': version,
             'phase': 'PREPARING', 'writeAttempted': False, 'bootVerified': False,
             'verificationScope': 'application' if skip_backup else 'full-flash',
             'backupReadCount': int(not skip_backup), 'verificationReadCount': 1, 'preservationVerified': False}
    def save(phase):
        state['phase'] = phase
        swire.atomic_json(folder / 'summary.json', state)
        swire.atomic_json(state_path, state)
    with swire.PortGuard(port):
        authority = swire.authority_path(port)
        if authority.exists() and swire.read_json(authority)['phase'] not in swire.HALT_READ_PHASES:
            raise RuntimeError('An existing recovery owns this port. Inspect its status before continuing.')
        if state_path.exists():
            previous = swire.read_json(state_path)
            if previous.get('writeAttempted') and previous.get('phase') != 'VERIFIED':
                raise RuntimeError('Previous sensor write requires inspection: ' + previous['folder']
                                   + '. Use --verify-only; for an explicit native recovery rewrite use --recover-write.')
        save('PREPARING')
        try:
            reader = Path(swire.ensure_reader(out=report)['reader'])
            snapshot = folder / firmware.filename
            snapshot.write_bytes(image)
            retry_seconds = max(0, int(deadline - time.monotonic()))
            writer_options = {}
            if skip_backup:
                report('[1/4] Checking board layout and identity (104 bytes total). Full backup skipped.')
                save('LAYOUT_CHECK')
                receipt = preflight_without_backup(port, reader, folder, report, retry_seconds)
                state['preflightSha256'] = digest((folder / 'preflight.json').read_bytes())
                # Requalify before destructive access; the CPU must still be halted.
                halt = qualify_stopped(port)
                receipt = {'haltChecks': [halt]}
                state['preWriteHaltCheck'] = halt
                readback(port, folder / 'identity-before-write.bin', reader, receipt, report,
                         address=IDENTITY_ADDRESS, size=8)
                if (folder / 'identity-before-write.bin').read_bytes() != (folder / 'identity.bin').read_bytes():
                    raise RuntimeError('Attached sensor changed before write.')
                writer_options['divider'] = halt['divider']
            else:
                report('[1/4] Reading your sensor backup ONCE (512 KiB).')
                save('BACKUP')
                swire._read_flash(port, folder / 'before.bin', reader=reader, halt=True,
                                  reads=1, retry_seconds=retry_seconds, out=report)
                before = (folder / 'before.bin').read_bytes()
                if len(before) != FLASH_BYTES:
                    raise RuntimeError('Backup is incomplete; write cancelled.')
                state['backupSha256'] = digest(before)
                if before == b'\xff' * FLASH_BYTES or before == b'\x00' * FLASH_BYTES:
                    raise RuntimeError('Blank-looking backup; inspect wiring before any write.')
                if version != 'v0140':
                    require_candidate_layout(before)
                receipt = swire.read_json(folder / 'before.bin.json')
            if digest(snapshot.read_bytes()) != firmware.sha256:
                raise RuntimeError('Prepared image changed; write cancelled.')
            report('[2/4] Writing firmware at 0x00000; erases only 0x00000..0x1FFFF.')
            state['writeAttempted'] = True
            save('WRITING')
            writer(reader, snapshot, port, folder, report, **writer_options)
            size = ERASE_END if skip_backup else FLASH_BYTES
            report(f'[3/4] Reading back ONCE ({size // 1024} KiB), keeping the CPU stopped.')
            save('READBACK')
            if skip_backup:
                halt = qualify_stopped(port)
                state['postWriteHaltCheck'] = halt
                receipt = {'haltChecks': [halt]}
                save('READBACK')
                readback(port, folder / 'identity-before-verify.bin', reader, receipt, report,
                         address=IDENTITY_ADDRESS, size=8)
                if (folder / 'identity-before-verify.bin').read_bytes() != (folder / 'identity.bin').read_bytes():
                    raise RuntimeError('Attached sensor changed after write.')
            readback(port, folder / 'after.bin', reader, receipt, report, size=size)
            if skip_backup:
                readback(port, folder / 'identity-after-verify.bin', reader, receipt, report,
                         address=IDENTITY_ADDRESS, size=8)
                if (folder / 'identity-after-verify.bin').read_bytes() != (folder / 'identity.bin').read_bytes():
                    raise RuntimeError('Attached sensor changed during verification.')
            save('COMPARISON')
            after = (folder / 'after.bin').read_bytes()
            if skip_backup:
                report('[4/4] Comparing application and erased tail.')
                verify_application(after, image)
            else:
                report('[4/4] Comparing firmware, erased tail and ALL preserved bytes.')
                verify(before, after, image)
            state['afterSha256'] = digest(after)
            state['preservationVerified'] = not skip_backup
            save('VERIFIED')
            report('SUCCESS: application and erased tail verified. CPU is still stopped.' if skip_backup else
                   'SUCCESS: firmware and preserved data verified. CPU is still stopped.')
            if not auto_refresh:
                report('Power-cycle the sensor to boot; then check pairing and motion in Zigbee2MQTT.')
            if version == NATIVE_VERSION and not auto_refresh:
                report('After boot, run --refresh-z2m to update the Zigbee2MQTT identity and binding endpoints.')
        except BaseException as error:
            state['failedPhase'] = state['phase']
            state['lastError'] = str(error)
            save('FAILED')
            report('STOPPED. ' + ('Write may have changed flash. Do not retry or power-cycle until inspected.'
                                  if state['writeAttempted'] else 'No firmware write was attempted.'))
            if state['failedPhase'] == 'READBACK' and isinstance(error, Exception):
                raise RuntimeError('Write was sent, but verification read failed. Resume with --verify-only; '
                                   'do not run the flash operation again. Details are saved in the read receipt.') from error
            raise
        finally:
            report('Receipt and logs: ' + str(folder))
    return folder



def refresh_zigbee2mqtt(port, mqtt_config, *, wait_seconds=0, expected_folder=None):
    """Use the latest verified write and factory identity for the post-boot step."""
    from zg204zl_z2m_refresh import ieee_from_factory, refresh

    state_path = swire.STATE_ROOT / 'zg204zl' / (swire.port_key(port) + '.json')
    with swire.PortGuard(port):
        state = swire.read_json(state_path)
        if (state.get('device'), state.get('port'), state.get('phase'), state.get('imageVersion'),
                state.get('imageSha256'), state.get('writeAttempted')) != (
                'ZG-204ZL', port, 'VERIFIED', NATIVE_VERSION, firmware_profiles()[NATIVE_VERSION].sha256, True):
            raise RuntimeError('An exact verified v0156 flash receipt is required.')
        folder = swire.private_output(state['folder'])
        if expected_folder is not None and folder != expected_folder:
            raise RuntimeError('The latest receipt is for a different flash operation.')
        if swire.read_json(folder / 'summary.json') != state:
            raise RuntimeError('Flash receipts disagree. Inspect before refreshing.')
        if state.get('verificationScope') == 'application':
            preflight = (folder / 'preflight.json').read_bytes()
            factory = (folder / 'identity.bin').read_bytes()
            if (digest(preflight) != state.get('preflightSha256')
                    or digest(factory) != json.loads(preflight).get('identitySha256')):
                raise RuntimeError('Saved factory identity evidence changed.')
        else:
            before = (folder / 'before.bin').read_bytes()
            if len(before) != FLASH_BYTES or digest(before) != state.get('backupSha256'):
                raise RuntimeError('Saved flash backup evidence changed.')
            factory = before[IDENTITY_ADDRESS:IDENTITY_ADDRESS + 8]
        ieee = ieee_from_factory(factory)
    print(f'Zigbee2MQTT target from verified flash receipt: {ieee}', flush=True)
    refresh(mqtt_config, ieee, report=lambda message: print(message, flush=True), wait_seconds=wait_seconds)


def main():
    parser = argparse.ArgumentParser(description='ZG-204ZL-3.0: write and verify over SWire. No automatic restart.')
    parser.add_argument('port', nargs='?', default='COM3', help='adapter COM port (default COM3)')
    parser.add_argument('--seconds', type=int, default=300, help='USB/target connection window, 1..900 seconds')
    parser.add_argument('--version', choices=firmware_profiles(), help='choose a pinned image (default v0140)')
    parser.add_argument('--image', type=Path, help='use a local native file matching the selected firmware pin')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--verify-only', action='store_true',
                      help='read and verify the last write on this port without rewriting or resetting')
    mode.add_argument('--recover-write', action='store_true',
                      help='explicitly rewrite and verify the saved failed application on the same halted sensor')
    parser.add_argument('--fresh-clock', action='store_true',
                        help='compatibility alias: fresh clock is default for app-only verification')
    parser.add_argument('--reacquire', action='store_true',
                        help='explicitly allow activation/HALT and bounded link retries for native recovery')
    parser.add_argument('--native', action='store_true',
                        help='native launcher defaults (v0156, app-only; recovery modes use saved evidence)')
    mode.add_argument('--write-saved', action='store_true',
                      help='resume the last complete backup stopped before writing; then verify once')
    mode.add_argument('--skip-backup', action='store_true',
                      help='v0156 only: inspect 104 bytes of layout and identity, flash, then verify the application')
    mode.add_argument('--refresh-z2m', action='store_true',
                      help='after power-cycle, verify the last v0156 device and refresh its Zigbee2MQTT interview')
    parser.add_argument('--mqtt-config', type=Path, help='private broker YAML or site JSON. For v0156, refresh automatically after flashing.')
    args = parser.parse_args()
    if args.native:
        if args.version is not None or args.image is not None:
            parser.error('--native uses the pinned native image; omit --version and --image.')
        if not (args.verify_only or args.recover_write or args.write_saved or args.refresh_z2m):
            args.version = NATIVE_VERSION
            args.skip_backup = True
        if (args.skip_backup or args.refresh_z2m) and args.mqtt_config is None:
            config = os.environ.get('ZG204ZL_MQTT_CONFIG')
            if config:
                args.mqtt_config = Path(config)
    if args.reacquire and not (args.verify_only or args.recover_write):
        parser.error('--reacquire requires --verify-only or --recover-write.')
    if not 1 <= args.seconds <= 900 or not re.fullmatch(r'COM\d+', args.port, re.I):
        parser.error('use a COM port and --seconds 1..900')
    if args.fresh_clock and not args.verify_only:
        parser.error('--fresh-clock requires --verify-only.')
    if args.recover_write and (args.version is not None or args.image is not None):
        parser.error('--recover-write uses the saved operation. Omit --version and --image.')
    if args.verify_only and (args.version is not None or args.image is not None):
        parser.error('--verify-only uses the saved image. Omit --version and --image.')
    if args.write_saved and (args.version is not None or args.image is not None):
        parser.error('--write-saved uses the saved operation. Omit --verify-only, --version and --image.')
    if args.skip_backup and args.version != NATIVE_VERSION:
        parser.error(f'--skip-backup requires --version {NATIVE_VERSION}.')
    if args.refresh_z2m:
        if args.mqtt_config is None or args.version is not None or args.image is not None:
            parser.error('--refresh-z2m requires --mqtt-config and uses the saved v0156 flash receipt.')
    elif args.mqtt_config is not None and (args.verify_only or args.write_saved or args.recover_write or args.version != NATIVE_VERSION):
        parser.error('--mqtt-config requires --version v0156 for a flash or --refresh-z2m for recovery.')
    try:
        if args.mqtt_config is not None:
            from zg204zl_z2m_refresh import Bridge, POST_BOOT_WAIT_SECONDS
            Bridge(args.mqtt_config)  # Check private profile and dependencies before programming.

        if args.refresh_z2m:
            refresh_zigbee2mqtt(args.port.upper(), args.mqtt_config)
        elif args.write_saved:
            write_saved(args.port.upper())
        elif args.recover_write:
            fresh_recovery(args.port.upper(), rewrite=True,
                           reacquire_seconds=args.seconds if args.reacquire else None)
        elif args.verify_only:
            port = args.port.upper()
            state = swire.read_json(swire.STATE_ROOT / 'zg204zl' / (swire.port_key(port) + '.json'))
            if state.get('verificationScope') == 'application' and state.get('phase') != 'VERIFIED':
                fresh_recovery(port, reacquire_seconds=args.seconds if args.reacquire else None)
            elif args.fresh_clock or args.reacquire:
                raise RuntimeError('Fresh-clock recovery is only for unresolved native application writes.')
            else:
                verify_only(port)
        else:
            folder = run(args.port.upper(), args.seconds, args.version or 'v0140', args.image,
                skip_backup=args.skip_backup, auto_refresh=args.mqtt_config is not None)
            if args.mqtt_config is not None:
                print('Flash verified. Disconnect the programmer, power-cycle the sensor, and briefly tap its button.',
                      flush=True)
                print(f'Waiting up to {POST_BOOT_WAIT_SECONDS} seconds for automatic Zigbee2MQTT refresh.', flush=True)
                try:
                    refresh_zigbee2mqtt(args.port.upper(), args.mqtt_config,
                                        wait_seconds=POST_BOOT_WAIT_SECONDS, expected_folder=folder)
                except (ValueError, RuntimeError, OSError) as error:
                    print(f'Flash verified. Zigbee2MQTT refresh pending: {error}', file=sys.stderr, flush=True)
                    return 3
        return 0
    except KeyboardInterrupt:
        print('\nCancelled. Read the saved summary before another write.', file=sys.stderr)
        return 130
    except Exception as error:
        print('\nERROR: ' + str(error), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())

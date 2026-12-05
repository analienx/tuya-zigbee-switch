"""No hardware access: exercise the launcher's operation and evidence gates."""
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from serial.tools import list_ports

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import flash_zg204zl as launcher


@pytest.fixture
def bench(tmp_path, monkeypatch, request):
    tool = launcher.swire
    monkeypatch.setattr(tool, 'STATE_ROOT', tmp_path / 'state')
    monkeypatch.setattr(launcher, 'RUNS', tmp_path / 'runs')
    monkeypatch.setattr(launcher, 'IMAGE', tmp_path / 'firmware.bin')
    version = getattr(request, 'param', 'v0140')
    real_profiles = launcher.firmware_profiles()
    firmware = real_profiles[version]
    image = bytes(i % 251 for i in range(firmware.size))
    launcher.IMAGE.write_bytes(image)
    real_profiles[version] = firmware._replace(sha256=hashlib.sha256(image).hexdigest())
    monkeypatch.setattr(launcher, 'firmware_profiles', lambda: real_profiles)
    monkeypatch.setattr(list_ports, 'comports', lambda: [SimpleNamespace(device='COM3')])
    monkeypatch.setattr(tool, 'ensure_reader', lambda **_: {'reader': str(tmp_path / 'reader.py')})
    monkeypatch.setattr(launcher, 'confirm_stopped', lambda *_: None)
    before = bytearray((i * 17) % 255 for i in range(launcher.FLASH_BYTES))
    if version != 'v0140':
        before[6:12] = b'\x5d\x02KNLT'
        before[18:22] = b'\x86\x12\x03\x02'
        before[24:28] = (121860).to_bytes(4, 'little')
    before = bytes(before)
    expected = image + b'\xff' * (launcher.ERASE_END - len(image)) + before[launcher.ERASE_END:]
    events = []
    def read(port, output, **kwargs):
        assert kwargs['reads'] == 1
        events.append('backup' if kwargs['halt'] else 'readback')
        data = before if kwargs['halt'] else expected
        output.write_bytes(data)
        tool.atomic_json(output.with_name(output.name + '.json'), {
            'status': 'READ_SINGLE', 'port': port, 'reads': [{'sha256': launcher.digest(data)}],
            'address': 0, 'bytes': launcher.FLASH_BYTES,
            'haltChecks': [{'cpuControls': [5, 5], 'divider': 54}],
        })
    def write(reader, snapshot, port, folder, report):
        events.append('write')
        state = tool.read_json(folder / 'summary.json')
        assert state['phase'] == 'WRITING' and state['writeAttempted']
        assert snapshot.read_bytes() == image
    monkeypatch.setattr(tool, '_read_flash', read)
    monkeypatch.setattr(launcher, 'writer', write)
    return events, before, expected, image


def test_one_backup_and_one_readback_with_full_preservation(bench):
    events, *_ = bench
    launcher.run('COM3', 300)
    assert events == ['backup', 'write', 'readback']
    state = launcher.swire.read_json(next(launcher.RUNS.glob('*/summary.json')))
    assert state['phase'] == 'VERIFIED' and state['preservationVerified']
    assert state['bootVerified'] is False


CUSTOM_VARIANTS = [(version, version) for version in ('v0145', 'v0146', 'v0147', 'v0148')]


@pytest.mark.parametrize('bench,version', CUSTOM_VARIANTS, indirect=['bench'])
@pytest.mark.parametrize('use_cache', [False, True])
def test_candidate_image_selection_and_verify_only_use_the_recorded_pin(bench, version, monkeypatch, use_cache):
    events, *_ = bench
    firmware = launcher.firmware_profiles()[version]
    original = launcher.swire._read_flash
    def fail_after_write(port, output, **kwargs):
        if not kwargs['halt']:
            raise RuntimeError('first readback failed')
        return original(port, output, **kwargs)
    monkeypatch.setattr(launcher.swire, '_read_flash', fail_after_write)
    if use_cache:
        launcher.IMAGE.replace(firmware.cache)
    with pytest.raises(RuntimeError, match='verification read failed'):
        launcher.run('COM3', 300, version, None if use_cache else launcher.IMAGE)
    summary = next(launcher.RUNS.glob('*/summary.json'))
    state = launcher.swire.read_json(summary)
    assert state['imageVersion'] == version and state['imageSha256'] == firmware.sha256
    assert (summary.parent / firmware.filename).is_file()
    monkeypatch.setattr(launcher.swire, '_read_flash', original)
    monkeypatch.setattr(launcher, 'writer', lambda *_: pytest.fail('verification must never write'))
    launcher.verify_only('COM3')
    assert events == ['backup', 'write', 'readback']
    assert launcher.swire.read_json(summary)['phase'] == 'VERIFIED'


@pytest.mark.parametrize('bench,version', CUSTOM_VARIANTS, indirect=['bench'])
@pytest.mark.parametrize('offset', [0, 0x20000, 0x40000])
def test_candidate_refuses_unsupported_or_alternate_boot_layout(bench, version, monkeypatch, offset):
    events, *_ = bench
    original = launcher.swire._read_flash
    def read(port, output, **kwargs):
        original(port, output, **kwargs)
        data = bytearray(output.read_bytes())
        data[offset + 8:offset + 12] = b'KNLT' if offset else b'\x00' * 4
        output.write_bytes(data)
    monkeypatch.setattr(launcher.swire, '_read_flash', read)
    with pytest.raises(RuntimeError, match='Inspect before writing'):
        launcher.run('COM3', 300, version, launcher.IMAGE)
    assert events == ['backup']
    assert not launcher.swire.read_json(next(launcher.RUNS.glob('*/summary.json')))['writeAttempted']

@pytest.mark.parametrize('bench', ['v0148'], indirect=True)
def test_extended_stock_conversion_preserves_original_tail(bench, monkeypatch):
    events, before, _, image = bench
    stock = bytearray(before)
    stock[2:6] = (0x20013001).to_bytes(4, 'little')
    stock[24:28] = (0x200E4).to_bytes(4, 'little')
    # Distinct data above the new erase area must survive the full operation.
    stock[launcher.ERASE_END:launcher.ERASE_END + 228] = bytes(range(228))
    expected = image + b'\xff' * (launcher.ERASE_END - len(image)) + bytes(stock[launcher.ERASE_END:])
    original = launcher.swire._read_flash

    def read(port, output, **kwargs):
        original(port, output, **kwargs)
        output.write_bytes(bytes(stock) if kwargs['halt'] else expected)

    monkeypatch.setattr(launcher.swire, '_read_flash', read)
    launcher.run('COM3', 300, 'v0148', launcher.IMAGE)
    assert events == ['backup', 'write', 'readback']
    summary = launcher.swire.read_json(next(launcher.RUNS.glob('*/summary.json')))
    assert summary['phase'] == 'VERIFIED' and summary['preservationVerified']


@pytest.mark.parametrize('version,size,mfg', [
    (0x20013001, 0x200E5, 0x1286),
    (0x20023001, 0x200E4, 0x1286),
    (0x20013001, 0x200E4, 0x1141),
])
def test_extended_stock_exception_rejects_other_headers(version, size, mfg):
    before = bytearray(b'\xff' * launcher.FLASH_BYTES)
    before[2:6] = version.to_bytes(4, 'little')
    before[6:12] = b'\x5d\x02KNLT'
    before[18:20] = mfg.to_bytes(2, 'little')
    before[20:22] = (0x0203 if mfg == 0x1286 else 0x0232).to_bytes(2, 'little')
    before[24:28] = size.to_bytes(4, 'little')
    with pytest.raises(RuntimeError, match='declared size.*Inspect before writing'):
        launcher.require_candidate_layout(before)


@pytest.fixture
def saved_stop(bench, monkeypatch):
    with monkeypatch.context() as patcher:
        def stop(_):
            raise RuntimeError('layout stop before write')
        patcher.setattr(launcher, 'require_candidate_layout', stop)
        with pytest.raises(RuntimeError, match='layout stop'):
            launcher.run('COM3', 300, 'v0148', launcher.IMAGE)
    events, before, *_ = bench
    original = launcher.swire._read_flash

    def read(port, output, **kwargs):
        assert kwargs['halt'] is False and kwargs['reads'] == 1
        if kwargs.get('size') == 8:
            assert kwargs['address'] == 0x76000
            events.append('identity')
            output.write_bytes(before[0x76000:0x76008])
        else:
            original(port, output, **kwargs)

    monkeypatch.setattr(launcher.swire, '_read_flash', read)
    return next(launcher.RUNS.glob('*/summary.json'))


@pytest.mark.parametrize('bench', ['v0148'], indirect=True)
def test_saved_backup_resumes_write_and_verifies_once(bench, saved_stop):
    events, *_ = bench
    backup = (saved_stop.parent / 'before.bin').read_bytes()
    launcher.write_saved('COM3')
    assert events == ['backup', 'identity', 'write', 'readback']
    assert (saved_stop.parent / 'before.bin').read_bytes() == backup
    state = launcher.swire.read_json(saved_stop)
    assert state['phase'] == 'VERIFIED' and state['resumedFromBackup']
    assert state['backupReadCount'] == 1 and state['verificationReadCount'] == 1
    with pytest.raises(RuntimeError, match='No complete pre-write stop'):
        launcher.write_saved('COM3')


@pytest.mark.parametrize('bench', ['v0148'], indirect=True)
@pytest.mark.parametrize('fault', ['backup', 'receipt', 'target', 'running_cpu'])
def test_saved_backup_rejects_changed_evidence_or_target(bench, saved_stop, monkeypatch, fault):
    events, *_ = bench
    folder = saved_stop.parent
    if fault == 'backup':
        (folder / 'before.bin').write_bytes(b'wrong')
    elif fault == 'receipt':
        path = folder / 'before.bin.json'
        receipt = launcher.swire.read_json(path)
        receipt['port'] = 'COM9'
        launcher.swire.atomic_json(path, receipt)
    elif fault == 'target':
        original = launcher.swire._read_flash
        def other(port, output, **kwargs):
            original(port, output, **kwargs)
            output.write_bytes(b'other-id')
        monkeypatch.setattr(launcher.swire, '_read_flash', other)
    else:
        def running(*_):
            raise RuntimeError('CPU is no longer stopped')
        monkeypatch.setattr(launcher, 'confirm_stopped', running)
    with pytest.raises(RuntimeError):
        launcher.write_saved('COM3')
    assert 'write' not in events and 'readback' not in events
    assert not launcher.swire.read_json(saved_stop)['writeAttempted']


@pytest.mark.parametrize('offset', [8, launcher.IMAGE_BYTES, launcher.ERASE_END, 0x7FFFF])
def test_compare_rejects_each_changed_region(bench, offset):
    _, before, expected, image = bench
    changed = bytearray(expected)
    changed[offset] ^= 1
    with pytest.raises(RuntimeError, match='mismatch'):
        launcher.verify(before, bytes(changed), image)


def test_failed_backup_never_writes(bench, monkeypatch):
    events, *_ = bench
    def fail(*args, **kwargs):
        raise RuntimeError('backup fault')
    monkeypatch.setattr(launcher.swire, '_read_flash', fail)
    with pytest.raises(RuntimeError, match='backup fault'):
        launcher.run('COM3', 300)
    assert events == []
    state = launcher.swire.read_json(next(launcher.RUNS.glob('*/summary.json')))
    assert not state['writeAttempted']


def test_uncertain_write_blocks_another_attempt_even_with_new_output(bench, monkeypatch):
    events, *_ = bench
    def fail(*args):
        events.append('write-failed')
        raise RuntimeError('programmer fault')
    monkeypatch.setattr(launcher, 'writer', fail)
    with pytest.raises(RuntimeError, match='programmer fault'):
        launcher.run('COM3', 300)
    assert events == ['backup', 'write-failed']
    with pytest.raises(RuntimeError, match='Previous sensor write'):
        launcher.run('COM3', 300)
    assert events == ['backup', 'write-failed']


def test_changed_firmware_never_reads_or_writes(bench):
    events, *_ = bench
    launcher.IMAGE.write_bytes(b'wrong image')
    with pytest.raises(RuntimeError, match='hash mismatch'):
        launcher.run('COM3', 300)
    assert events == []


def test_failed_comparison_retains_stop_and_evidence(bench, monkeypatch):
    events, before, _, _ = bench
    original = launcher.swire._read_flash
    def bad(port, output, **kwargs):
        original(port, output, **kwargs)
        if not kwargs['halt']:
            output.write_bytes(before)
    monkeypatch.setattr(launcher.swire, '_read_flash', bad)
    with pytest.raises(RuntimeError, match='mismatch'):
        launcher.run('COM3', 300)
    state = launcher.swire.read_json(next(launcher.RUNS.glob('*/summary.json')))
    assert state['phase'] == 'FAILED' and state['writeAttempted']
    assert Path(state['folder'], 'before.bin').exists()
    assert Path(state['folder'], 'after.bin').exists()


def test_verify_only_recovers_failed_read_without_write_or_halt(bench, monkeypatch):
    events, *_ = bench
    original = launcher.swire._read_flash
    def fail_after_write(port, output, **kwargs):
        if not kwargs['halt']:
            raise RuntimeError('first readback failed')
        return original(port, output, **kwargs)
    monkeypatch.setattr(launcher.swire, '_read_flash', fail_after_write)
    with pytest.raises(RuntimeError, match='verification read failed'):
        launcher.run('COM3', 300)
    assert events == ['backup', 'write']
    monkeypatch.setattr(launcher.swire, '_read_flash', original)
    monkeypatch.setattr(launcher, 'writer', lambda *_: pytest.fail('verification must never write'))
    launcher.verify_only('COM3')
    assert events == ['backup', 'write', 'readback']
    state = launcher.swire.read_json(next(launcher.RUNS.glob('*/summary.json')))
    assert state['phase'] == 'VERIFIED' and state['verificationAttempts'][-1]['status'] == 'VERIFIED'


@pytest.mark.parametrize('fallback', [False, True])
def test_verification_reuses_exact_divider_without_reset_flags(tmp_path, monkeypatch, fallback):
    import subprocess
    commands = []
    monkeypatch.setattr(launcher, 'confirm_stopped', lambda port, divider: commands.append((port, divider)))
    def read(port, output, **kwargs):
        assert kwargs['halt'] is False and kwargs['reads'] == 1
        kwargs['runner']([sys.executable, 'reader.py', '-p', port, 'rf', '0', '0x80000', str(output)])
    def child(command, **kwargs):
        commands.append(command)
        kwargs['log_path'].write_text('SWire speed for CLK 24.0 MHz... ok.\n' if fallback
                                     else launcher.clock_marker(54) + '\n')
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(launcher.swire, '_read_flash', read)
    monkeypatch.setattr(launcher.swire, 'run_reader_with_progress', child)
    arguments = ('COM3', tmp_path / 'after.bin', tmp_path / 'reader.py',
                 {'haltChecks': [{'cpuControls': [5, 5], 'divider': 54}]}, lambda _: None)
    if fallback:
        with pytest.raises(RuntimeError, match='did not confirm'):
            launcher.readback(*arguments)
    else:
        launcher.readback(*arguments)
    assert commands[0] == ('COM3', 54)
    assert commands[1][1:4] == ['-u', '-c', launcher.EXACT_CLOCK_CHILD]
    assert commands[1][5] == '54'
    assert not {'-t', '-r', 'wf', 'we', 'es', 'ea'} & set(commands[1])


def test_existing_recovery_ownership_blocks_sensor(bench):
    events, *_ = bench
    launcher.swire.atomic_json(launcher.swire.authority_path('COM3'), {'phase': 'HELD'})
    with pytest.raises(RuntimeError, match='existing recovery'):
        launcher.run('COM3', 300)
    assert events == []


@pytest.mark.parametrize('exit_code', [0, 1])
def test_real_programmer_child_gets_only_bounded_write_command(tmp_path, monkeypatch, exit_code):
    import json
    reader = tmp_path / 'reader.py'
    reader.write_text('import sys,json,pathlib\n'
                      'pathlib.Path(__file__).with_suffix(".args").write_text(json.dumps(sys.argv[1:]))\n'
                      f'print("Write to 0x000100...", flush=True)\nsys.exit({exit_code})\n')
    monkeypatch.setattr(launcher.swire, 'READER_SHA256', launcher.digest(reader.read_bytes()))
    image = tmp_path / 'image.bin'
    image.write_bytes(b'test')
    if exit_code:
        with pytest.raises(RuntimeError, match='Programmer exited 1'):
            launcher.writer(reader, image, 'COM3', tmp_path, lambda _: None)
    else:
        launcher.writer(reader, image, 'COM3', tmp_path, lambda _: None)
    arguments = json.loads(reader.with_suffix('.args').read_text())
    assert arguments == ['-p', 'COM3', '-b', '921600', 'wf', '0x0', str(image)]
    assert (tmp_path / 'write.log').is_file()


def test_stalled_programmer_child_is_stopped_before_return(tmp_path, monkeypatch):
    import subprocess
    reader = tmp_path / 'reader.py'
    reader.write_text('import time\ntime.sleep(60)\n')
    monkeypatch.setattr(launcher.swire, 'READER_SHA256', launcher.digest(reader.read_bytes()))
    children = []
    original = subprocess.Popen
    def launch(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child
    monkeypatch.setattr(launcher.subprocess, 'Popen', launch)
    ticks = iter(range(0, 10000, 121))
    monkeypatch.setattr(launcher.time, 'monotonic', lambda: next(ticks))
    with pytest.raises(RuntimeError, match='stopped making progress'):
        launcher.writer(reader, tmp_path / 'image.bin', 'COM3', tmp_path, lambda _: None)
    assert len(children) == 1 and children[0].poll() is not None


@pytest.fixture
def application_only(bench, monkeypatch):
    events, before, expected, _ = bench
    monkeypatch.setattr(launcher.swire, 'await_cpu_halted',
                        lambda *_, **kwargs: {'cpuControls': [5, 5], 'divider': 52})
    # Clock can change between preflight, writing and verification.
    clocks = iter([53, 50])
    monkeypatch.setattr(launcher, 'qualify_stopped',
                        lambda port: {'cpuControls': [5, 5], 'divider': next(clocks)})

    def readback(port, output, reader, receipt, report, *, address=0, size=launcher.FLASH_BYTES):
        events.append((address, size))
        memory = expected if 'write' in events else before
        output.write_bytes(memory[address:address + size])

    original_write = launcher.writer

    def write(*args, divider):
        assert divider == 53
        original_write(*args)

    monkeypatch.setattr(launcher, 'readback', readback)
    monkeypatch.setattr(launcher, 'writer', write)
    return events


@pytest.mark.parametrize('bench', ['v0156'], indirect=True)
def test_skip_backup_reads_only_layout_then_verifies_app_once(application_only):
    launcher.run('COM3', 20, 'v0156', launcher.IMAGE, skip_backup=True)
    assert application_only == [(0, 32), (0x20000, 32), (0x40000, 32), (0x76000, 8),
                                (0x76000, 8), 'write', (0x76000, 8),
                                (0, 0x20000), (0x76000, 8)]
    summary = next(launcher.RUNS.glob('*/summary.json'))
    assert not (summary.parent / 'before.bin').exists()
    result = launcher.swire.read_json(summary)
    assert result['phase'] == 'VERIFIED'
    assert result['verificationScope'] == 'application'
    assert result['preWriteHaltCheck']['divider'] == 53
    assert result['postWriteHaltCheck']['divider'] == 50
    assert not result['preservationVerified'] and not result['bootVerified']


@pytest.mark.parametrize('bench', ['v0156'], indirect=True)
@pytest.mark.parametrize('bad_address', [0, 0x20000, 0x40000, 0x76000])
def test_skip_backup_rejects_unsafe_layout(application_only, monkeypatch, bad_address):
    original = launcher.readback

    def readback(*args, address=0, size=launcher.FLASH_BYTES):
        original(*args, address=address, size=size)
        if address == bad_address:
            data = bytearray(args[1].read_bytes())
            if address in (0, 0x76000):
                data = bytearray([0] * size)
            else:
                data[8:12] = b'KNLT'
            args[1].write_bytes(data)

    monkeypatch.setattr(launcher, 'readback', readback)
    with pytest.raises(RuntimeError, match='Inspect before writing'):
        launcher.run('COM3', 20, 'v0156', launcher.IMAGE, skip_backup=True)
    assert 'write' not in application_only


@pytest.mark.parametrize('bench', ['v0156'], indirect=True)
def test_skip_backup_resume_rejects_other_sensor_then_verifies_without_rewrite(application_only, monkeypatch):
    original = launcher.readback

    def readback(*args, address=0, size=launcher.FLASH_BYTES):
        if size == 0x20000:
            raise RuntimeError('first application read failed')
        original(*args, address=address, size=size)

    monkeypatch.setattr(launcher, 'readback', readback)
    with pytest.raises(RuntimeError, match='Resume with --verify-only'):
        launcher.run('COM3', 20, 'v0156', launcher.IMAGE, skip_backup=True)

    def other_sensor(*args, address=0, size=launcher.FLASH_BYTES):
        assert (address, size) == (0x76000, 8)
        args[1].write_bytes(b'different')

    monkeypatch.setattr(launcher, 'readback', other_sensor)
    with pytest.raises(RuntimeError, match='differs from the recorded identity'):
        launcher.verify_only('COM3')

    monkeypatch.setattr(launcher, 'readback', original)
    launcher.verify_only('COM3')
    assert application_only.count('write') == 1
    assert application_only[-2:] == [(0x76000, 8), (0, 0x20000)]
    result = launcher.swire.read_json(next(launcher.RUNS.glob('*/summary.json')))
    assert result['phase'] == 'VERIFIED' and not result['preservationVerified']



@pytest.fixture
def failed_native(bench, monkeypatch):
    """Create the same durable failed-write shape as a real app-only incident."""
    events, before, expected, image = bench
    monkeypatch.setattr(launcher.swire, 'await_cpu_halted',
                        lambda *_, **kwargs: {'cpuControls': [5, 5], 'divider': 50})
    monkeypatch.setattr(launcher, 'qualify_stopped',
                        lambda port: {'cpuControls': [5, 5], 'divider': 50, 'haltVerified': True})
    def preflight_read(port, output, reader, receipt, report, *, address=0, size=launcher.FLASH_BYTES):
        output.write_bytes(before[address:address+size])
    monkeypatch.setattr(launcher, 'readback', preflight_read)
    def fail(*args, **kwargs):
        raise RuntimeError('interrupted write at sector 0x4000')
    monkeypatch.setattr(launcher, 'writer', fail)
    with pytest.raises(RuntimeError, match='interrupted write'):
        launcher.run('COM3', 20, 'v0156', launcher.IMAGE, skip_backup=True)
    summary = next(launcher.RUNS.glob('*/summary.json'))
    original = launcher.swire.read_json(summary)
    # Fresh timing is not representable as integer MHz at 921600 baud.
    monkeypatch.setattr(launcher, 'qualify_stopped',
                        lambda port: {'cpuControls': [5, 5], 'divider': 53, 'haltVerified': True})
    def read(port, output, reader, receipt, report, *, address=0, size=launcher.FLASH_BYTES,
             exact_clock=False):
        assert receipt['haltChecks'][-1]['divider'] == 53
        assert exact_clock
        events.append((address, size))
        output.write_bytes(expected[address:address+size])
    monkeypatch.setattr(launcher, 'readback', read)
    def write(reader, snapshot, port, folder, report, *, divider, exact_clock):
        assert divider == 53 and exact_clock
        assert snapshot.read_bytes() == image
        assert launcher.swire.read_json(summary)['phase'] == 'WRITING'
        events.append('recovery-write')
        (folder / 'write.log').write_text('new attempt')
    monkeypatch.setattr(launcher, 'writer', write)
    return summary, original, events, expected


@pytest.mark.parametrize('bench', ['v0156'], indirect=True)
@pytest.mark.parametrize('rewrite', [False, True])
def test_fresh_recovery_requalifies_and_retains_incident(failed_native, rewrite):
    summary, original, events, _ = failed_native
    launcher.fresh_recovery('COM3', rewrite=rewrite)
    state = launcher.swire.read_json(summary)
    attempt = state['recoveryAttempts'][-1]
    assert attempt['haltCheck']['divider'] == 53
    assert attempt['originalFailedPhase'] == 'WRITING'
    assert attempt['flashWriteAttempted'] == rewrite
    assert attempt['status'] == state['phase'] == 'VERIFIED'
    assert not state['preservationVerified'] and not state['bootVerified']
    assert launcher.swire.read_json(Path(attempt['folder']) / 'previous-summary.json') == original
    assert events.count('recovery-write') == int(rewrite)
    assert events.count((0, launcher.ERASE_END)) == 1
    assert events[-1] == (launcher.IDENTITY_ADDRESS, 8)


@pytest.mark.parametrize('bench', ['v0156'], indirect=True)
@pytest.mark.parametrize('fault', ['identity', 'slot', 'unstable', 'mismatch'])
def test_fresh_recovery_fails_closed(failed_native, monkeypatch, fault):
    summary, _, events, _ = failed_native
    original = launcher.readback
    def read(*args, address=0, size=launcher.FLASH_BYTES, exact_clock=False):
        original(*args, address=address, size=size, exact_clock=exact_clock)
        out = args[1]
        if fault == 'identity' and address == launcher.IDENTITY_ADDRESS:
            out.write_bytes(b'other-id')
        elif fault == 'slot' and address == 0x20000:
            out.write_bytes(b'\0' * 8 + b'KNLT' + b'\0' * 20)
        elif fault == 'unstable' and out.name == 'application-sector-second.bin':
            out.write_bytes(b'\0' * size)
        elif fault == 'mismatch' and size == launcher.ERASE_END:
            out.write_bytes(b'\0' * size)
    monkeypatch.setattr(launcher, 'readback', read)
    with pytest.raises(RuntimeError):
        launcher.fresh_recovery('COM3', rewrite=(fault != 'mismatch'))
    assert 'recovery-write' not in events
    state = launcher.swire.read_json(summary)
    assert state['phase'] == state['recoveryAttempts'][-1]['status'] == 'FAILED'
    assert state['recoveryAttempts'][-1]['flashWriteAttempted'] is False


@pytest.mark.parametrize('mode', ['success', 'bad-clock', 'running-cpu', 'tampered'])
def test_exact_clock_child_gates_destructive_operation(tmp_path, monkeypatch, mode):
    import subprocess
    reader = tmp_path / 'reader.py'
    sentinel = tmp_path / 'operation'
    # Pinned programmer API uses LIST-valued register reads. It must never
    # reach its simulated flash action when qualification fails.
    reader.write_text(
        'from types import SimpleNamespace\n'
        'from pathlib import Path\n'
        'def set_sws_speed(port, clk):\n'
        f'    return clk == 24422400 and {mode != "bad-clock"}\n'
        'def sws_read_data(port, address):\n'
        f'    return [53] if address == 0xB2 else [{0 if mode == "running-cpu" else 5}]\n'
        'def main():\n'
        '    if not set_sws_auto_speed(SimpleNamespace(baudrate=921600)):\n'
        '        raise SystemExit(1)\n'
        f'    Path({str(sentinel)!r}).write_text("sent")\n'
    )
    monkeypatch.setattr(launcher.swire, 'READER_SHA256', launcher.digest(reader.read_bytes()))
    command = launcher.exact_clock_command([sys.executable, str(reader), '-p', 'COM3',
                                             '-b', '921600', 'wf', '0x0', 'image.bin'], 53)
    if mode == 'tampered':
        reader.write_text(reader.read_text() + '\n# changed after pin\n')
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert (result.returncode == 0) == (mode == 'success')
    assert sentinel.exists() == (mode == 'success')
    assert (launcher.clock_marker(53) in result.stdout) == (mode == 'success')


@pytest.mark.parametrize('bench', ['v0156'], indirect=True)
def test_native_verify_cli_uses_fresh_clock_and_explicit_reacquisition(failed_native, monkeypatch):
    summary, _, events, _ = failed_native
    calls = []
    def activate(port, reader, *, retry_seconds, out):
        calls.append((port, retry_seconds))
        return {'divider': 53, 'cpuControls': [5, 5], 'haltVerified': True}
    monkeypatch.setattr(launcher.swire, 'await_cpu_halted', activate)
    monkeypatch.setenv('ZG204ZL_MQTT_CONFIG', 'must-not-open-in-verify.json')
    monkeypatch.setattr(sys, 'argv', ['flash_zg204zl.py', '--native', 'COM3',
                                     '--verify-only', '--reacquire', '--seconds', '42'])
    assert launcher.main() == 0
    assert calls == [('COM3', 42)]
    assert 'recovery-write' not in events
    state = launcher.swire.read_json(summary)
    assert state['phase'] == 'VERIFIED'
    assert state['recoveryAttempts'][-1]['activationRequested']


@pytest.mark.parametrize('bench', ['v0156'], indirect=True)
def test_verify_recovers_crash_in_write_phase(failed_native, monkeypatch):
    summary, _, events, _ = failed_native
    state = launcher.swire.read_json(summary)
    state['phase'] = 'WRITING'
    launcher.swire.atomic_json(summary, state)
    launcher.swire.atomic_json(launcher.swire.STATE_ROOT / 'zg204zl' /
                              (launcher.swire.port_key('COM3') + '.json'), state)
    monkeypatch.setattr(sys, 'argv', ['flash_zg204zl.py', '--native', 'COM3', '--verify-only'])
    assert launcher.main() == 0
    assert 'recovery-write' not in events
    assert launcher.swire.read_json(summary)['phase'] == 'VERIFIED'

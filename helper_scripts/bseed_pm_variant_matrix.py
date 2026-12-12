"""Offline, fail-closed PM Router/Client source and binary verification matrix.

No device access, publication, OTA index changes, relay commands, or flashing.
Run from a Linux toolchain checkout with pytest and the Telink SDK installed.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
from bseed_pm_release import CLIENT, ROUTER, RELEASE_DATE, verify_native_image
from bseed_ota_identity import IdentityError
from bseed_pm_boot import BootFailure, verify_boot

ROOT = Path(__file__).resolve().parents[1]
COMMON_TESTS = ('tests/test_unified_pm_v8.py', 'tests/test_pm_cluster_layout_guard.py',
                'tests/test_bseed_compact_flags.py',
                'tests/test_telink_timer_runtime.py',
                'tests/test_telink_counter_persistence.py',
                'tests/test_telink_router_health.py',
                'tests/test_telink_zdp_lengths.py',
                'tests/test_telink_mgmt_rtg.py',
                'tests/test_bseed_shared_hardening_runtime.py',
                'tests/test_bseed_recovery_core_runtime.py',
                'tests/test_telink_router_recovery_state_runtime.py',
                'tests/test_router_wedge_nvm_integration.py',
                'tests/test_client_recovery_adapter_runtime.py',
                'tests/test_telink_telemetry_hold_runtime.py',
                'tests/test_bseed_client_parent_recovery_runtime.py',
                'tests/test_sdk_owner_rearm_runtime.py',
                'tests/test_bseed_socket_antibrick.py',
                'tests/test_bseed_controlled_reboot.py',
                'tests/test_bseed_energy_restore.py',
                'tests/test_bseed_energy_ota_retention.py',
                'tests/test_telink_nvm_restore.py',
                'tests/test_bseed_emergency_config.py',
                'tests/test_bseed_gate_optimization.py',
                'tests/test_bseed_basic_swbuild_limit.py',
                'tests/test_bseed_release_date.py',
                'tests/test_bseed_release_inputs.py',
                'tests/test_bseed_nonpm_variant_matrix.py',
                'tests/test_bseed_socket_version_policy.py',
                'tests/test_bseed_nonpm_transition.py',
                'tests/test_bseed_pm_telemetry_guard.py',
                'tests/test_bseed_client_ota_poll.py',
                'tests/test_bseed_poll_runtime.py',
                'tests/test_bseed_pm_native_image.py',
                'tests/test_bseed_pm_seal.py',
                'tests/test_pm_legacy_migration_quarantine.py',
                'tests/test_bseed_force_test_wrapper.py',
                'tests/test_telink_pm_attribute_registration.py',
                'tests/test_bseed_pm_shared_contract.py',
                'tests/test_bseed_pm_variant_matrix.py',
                'tests/test_bseed_pm_zcl_read_probe.py',
                'tests/test_bseed_pm_role_audit.py', 'tests/test_bseed_pm_provision.py',
                'tests/test_bseed_pm_fleet_audit.py', 'tests/test_live_bseed_pm_metering.py',
                'tests/test_bseed_pm_ota_recovery_cross_role.py',
                'tests/test_bseed_ota_abort_forensics.py',
                'tests/test_bseed_overload_trip.py',
                'tests/test_bseed_pm_causality_audit.py',
                'tests/test_bseed_incident_storage.py',
                'tests/test_bseed_incident_journal.py',
                'tests/test_bseed_incident_collector.py')
ROLE_TESTS = {'Router': ('tests/test_bseed_pm_v8_release.py',
                         'tests/test_bseed_golden_role_distribution.py'),
              'EndDevice': ('tests/test_bseed_mains_client.py',
                            'tests/test_bseed_client_parent_recovery_runtime.py',
                            'tests/test_bseed_client_role_startup_runtime.py',
                            'tests/test_bseed_mains_client_keepalive.py')}

def run(command, *, env=None):
    result = subprocess.run(command, cwd=ROOT, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        print(result.stdout[-6000:], file=sys.stderr, flush=True)
        raise RuntimeError(f'Verification failed ({result.returncode}): {command}')
    print('PASS', ' '.join(map(str, command)), flush=True)
    return result.stdout


def verify_artifact(path, expected, source_commit):
    def require(condition, reason):
        if not condition:
            raise IdentityError(reason)

    manifest = json.loads((path / 'manifest.json').read_text(encoding='utf8'))
    require(manifest['sourceCommit'] == source_commit, 'build source mismatch')
    require(manifest['sourceDirty'] is False, 'dirty firmware build')
    require(manifest['board'] == expected.get('board', 'OUTLET_BSEED_PM_TS011F'), 'wrong board')
    require(manifest['canonicalConfig'] == expected.get('config', 'b28wrpvx;TS011F-BS-PM;LC3;SB5u;RD2;IB4;M;'), 'wrong pin map')
    require(manifest['swBuildId'] == expected['build'], 'wrong Basic build ID')
    require(manifest['buildDate'] == expected.get('date', RELEASE_DATE), 'wrong pinned release date')
    require(manifest['fileVersion'] == expected['version'], 'wrong file version')
    require(manifest['manufacturerCode'] == 4417, 'wrong manufacturer')
    image_type = manifest.get('imageType', manifest.get('clientImageType'))
    require(image_type == expected['type'], 'variant OTA identity mismatch')
    require(manifest['nvmMigrationsVersion'] >= 1, 'missing NVM schema')
    artifact = path / expected['artifact']
    data = artifact.read_bytes()
    require(10000 < len(data) < 0x80000, 'invalid PM image size')
    require(manifest['artifacts'][artifact.name]['sha256'] == hashlib.sha256(data).hexdigest(), 'manifest hash mismatch')
    require(manifest['otaHeader']['imageType'] == expected['type'], 'manifest header type mismatch')
    require(manifest['otaHeader']['fileVersion'] == expected['version'], 'manifest header version mismatch')
    require(manifest['otaHeader']['totalImageSize'] == len(data), 'manifest header size mismatch')
    integrity = verify_native_image(data, expected)
    return {'role': expected['role'], 'build': expected['build'],
            'imageType': image_type, 'sha256': hashlib.sha256(data).hexdigest(),
            'artifact': str(artifact), **integrity}


def record_linker_symbols(directory):
    objdump = ROOT / 'telink_tools/toolchain/tc32/bin/tc32-elf-objdump'
    elf = ROOT / 'build/telink/tlc_switch.elf'
    symbols = run([objdump, '-t', elf])
    (directory / 'tc32-symbols.txt').write_text(symbols, encoding='utf8')
    (directory / 'tc32-sections.txt').write_text(run([objdump, '-h', elf]), encoding='utf8')


def verify_both_roles_boot(artifacts):
    # Deferred: the host-test job imports this module without the TC32 model.
    from bseed_pm_ota_activation import verify_activation

    failures = []
    for artifact, other in zip(artifacts, artifacts[::-1]):
        ota = Path(artifact['artifact'])
        symbols = ota.with_name('tc32-symbols.txt')
        try:
            artifact['tc32Boot'] = verify_boot(ota, symbols, artifact['sha256'])
            # No bootloader: the next OTA is the only way off this image, so its
            # own activation routine must accept, reject and survive power loss.
            artifact['tc32Activation'] = verify_activation(
                ota, symbols, artifact['sha256'], Path(other['artifact']), other['sha256'])
        except BootFailure as error:
            failures.append(str(error))
    if failures:
        raise BootFailure('\n'.join(failures))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', default=None,
                        help='Build-only artifacts, must be beneath ignored build/')
    parser.add_argument('--source-only', action='store_true',
                        help='Run host tests only; NOT firmware or hardware acceptance')
    args = parser.parse_args(argv)
    root_build = (ROOT / 'build').resolve()
    destination = args.output_dir or ('build/bseed-pm-role-matrix-' +
        dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ') +
        '-' + uuid.uuid4().hex[:8])
    output = (ROOT / destination).resolve()
    if not output.is_relative_to(root_build) or output == root_build:
        parser.error('Output must be under the ignored build directory')
    if output.exists():
        parser.error('Refusing to overwrite previous build/matrix evidence')
    head = run(['git', 'rev-parse', 'HEAD']).strip()
    run(['make', 'stub/build'])
    run(['make', 'stub/build_end_device'])
    tests = list(dict.fromkeys((*COMMON_TESTS, *ROLE_TESTS['Router'],
                                *ROLE_TESTS['EndDevice'])))
    run([sys.executable, '-m', 'pytest', *tests, '-q'])
    result = {'outputDir': str(output), 'sourceCommit': head, 'roles': ['Router', 'EndDevice'],
              'hostTests': 'passed', 'compiledBothRoles': False,
              'hardwareAcceptance': False, 'artifacts': []}
    if args.source_only:
        print(json.dumps(result, indent=2)); return 0
    if run(['git', 'status', '--porcelain']).strip():
        raise RuntimeError('Build matrix requires clean tracked and untracked sources')
    router_env = dict(os.environ, BSEED_PM_CONSOLIDATED='1',
                      BSEED_PM_CONSOLIDATED_OUTPUT=str(output / 'router'))
    run(['bash', 'make_scripts/build_bseed_ts011f_pm_v8.sh'], env=router_env)
    result['artifacts'].append(verify_artifact(output / 'router', ROUTER, head))
    record_linker_symbols(output / 'router')
    run(['bash', 'make_scripts/build_bseed_mains_client.sh', 'pm',
         str(output / 'client')])
    result['artifacts'].append(verify_artifact(output / 'client', CLIENT, head))
    record_linker_symbols(output / 'client')
    if not (result['artifacts'][0]['sha256'] != result['artifacts'][1]['sha256']):
        raise AssertionError()
    # Two independent clean builds per role: manifests alone cannot establish
    # reproducibility, nor catch stale compiler outputs or role contamination.
    repeat_env = dict(os.environ, BSEED_PM_CONSOLIDATED='1',
                     BSEED_PM_CONSOLIDATED_OUTPUT=str(output / 'repeat-router'))
    run(['bash', 'make_scripts/build_bseed_ts011f_pm_v8.sh'], env=repeat_env)
    run(['bash', 'make_scripts/build_bseed_mains_client.sh', 'pm',
         str(output / 'repeat-client')])
    for name, candidate, original in zip(('router', 'client'), (ROUTER, CLIENT), result['artifacts']):
        repeated = verify_artifact(output / ('repeat-' + name), candidate, head)
        if repeated['sha256'] != original['sha256']:
            raise RuntimeError('non-reproducible clean build: ' + name)
    verify_both_roles_boot(result['artifacts'])
    result['reproducedBothRoles'] = True
    result['compiledBothRoles'] = True
    (output / 'ROLE_MATRIX.json').write_text(json.dumps(result, indent=2)+'\n',
                                              encoding='utf8')
    print(json.dumps(result, indent=2)); return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Launcher for a dedicated, opt-in BSEED deployment checkout."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ORIGINS = {
    'https://github.com/analienx/tuya-zigbee-switch',
    'https://github.com/analienx/tuya-zigbee-switch.git',
    'git@github.com:analienx/tuya-zigbee-switch.git',
}


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args],
                                   text=True, timeout=90).strip()


def sync():
    configured = os.environ.get('BSEED_DEPLOYMENT_CHECKOUT')
    if not configured:
        return  # A non-dedicated checkout is never modified.
    if Path(configured).resolve() != ROOT:
        raise ValueError('Run the launcher from the explicitly designated deployment checkout')
    if git('remote', 'get-url', 'origin') not in ORIGINS:
        raise ValueError('Unexpected deployment checkout origin')
    if git('branch', '--show-current') != 'main' or git('status', '--porcelain'):
        raise ValueError('Deployment checkout must be clean and on main')
    git('fetch', '--no-tags', 'origin', 'main')
    git('merge', '--ff-only', 'FETCH_HEAD')


def main():
    if len(sys.argv) < 2 or sys.argv[1] != 'discover':
        print('Usage: bseed discover --group GROUP [--site PRIVATE.json] [--json]', file=sys.stderr)
        return 2
    try:
        sync()
        return subprocess.call([sys.executable, '-u', str(ROOT / 'helper_scripts/bseed_discover.py'),
                                *sys.argv[1:]])
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f'BSEED_LAUNCH_BLOCKED: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

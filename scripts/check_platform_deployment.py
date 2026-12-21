#!/usr/bin/env python3
"""Static deployment-template check; does not claim Linux/systemd host acceptance."""

import configparser
import json
import platform

from ioscoverage.server.deployment import ServerDeploymentConfiguration
from ioscoverage.source_paths import REPOSITORY_ROOT


def main():
    """Validate source examples and the non-destructive Linux stop policy on any host."""
    expected = {
        'macos-ios': ['ios'], 'macos-android': ['android'],
        'macos-mixed': ['ios', 'android'], 'linux-android': ['android'],
    }
    for name, platforms in expected.items():
        path = REPOSITORY_ROOT / 'config' / ('server.' + name + '.example.json')
        document = json.loads(path.read_text())
        if document['schema_version'] != 2 or document['enabled_platforms'] != platforms:
            raise ValueError('deployment example has an unexpected platform selection')
        # The parser is read-only. The example OS rules are exercised separately by tests.
        if name.startswith('linux') == (platform.system() == 'Linux'):
            ServerDeploymentConfiguration.load(path)
    unit = configparser.ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read(REPOSITORY_ROOT / 'deploy/systemd/coverage-server.service')
    service = unit['Service']
    for key, value in {'Type': 'simple', 'KillSignal': 'SIGTERM', 'KillMode': 'mixed',
                       'SendSIGKILL': 'no', 'Restart': 'no', 'UMask': '0077'}.items():
        if service.get(key) != value:
            raise ValueError('systemd template violates explicit lifecycle policy: ' + key)
    if int(service['TimeoutStopSec']) < 60:
        raise ValueError('systemd stop grace is shorter than the application shutdown budget')
    for key in ('WorkingDirectory', 'EnvironmentFile', 'ExecStart', 'ExecStartPre'):
        if not service[key].startswith('/'):
            raise ValueError('systemd template requires an absolute path: ' + key)
    if '--check-config' not in service['ExecStartPre'] or 'server.py' not in service['ExecStart']:
        raise ValueError('systemd must preflight and directly own the foreground server')
    print('Deployment examples and systemd structural policy passed (no Linux host validation).')


if __name__ == '__main__':
    main()

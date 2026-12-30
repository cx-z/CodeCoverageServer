#!/usr/bin/env python3
"""Compatibility entry for the explicit one-time Android classification migration."""

from ioscoverage.cli.migrate_android_measurability import main

if __name__=='__main__':
    raise SystemExit(main())

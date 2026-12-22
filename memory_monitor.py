#!/usr/bin/env python3
"""Compatibility entry for instance-bound memory observation commands."""
from ioscoverage.cli.memory_monitor import main

if __name__ == '__main__':
    raise SystemExit(main())

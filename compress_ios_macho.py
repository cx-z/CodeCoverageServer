#!/usr/bin/env python3
"""Compatibility entry for exact-Build Mach-O filesystem maintenance."""

from ioscoverage.cli.compress_ios_macho import main

if __name__ == '__main__':
    raise SystemExit(main())

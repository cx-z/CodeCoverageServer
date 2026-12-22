"""Pure deployment values. Importing this module never loads native libraries."""

import platform
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class MemoryMonitoringConfiguration:
    enabled: bool = False
    active_interval_ms: int = 1000
    idle_interval_ms: int = 5000
    host_interval_ms: int = 5000
    warning_bytes: int = 2_000_000_000
    limit_bytes: int = 2_500_000_000
    samples_retention_hours: int = 72
    summary_retention_days: int = 30
    samples_quota_bytes: int = 2 * 1024 * 1024 * 1024
    catalog_quota_bytes: int = 256 * 1024 * 1024

    def validate(self):
        values = asdict(self)
        if type(self.enabled) is not bool:
            raise ValueError("memory_monitoring enabled must be a boolean")
        # Reserve at least two 8MiB segments and catalog finishing space.
        bounds = {
            'active_interval_ms': (1000, 60000), 'idle_interval_ms': (5000, 300000),
            'host_interval_ms': (5000, 300000), 'warning_bytes': (1, 1 << 50),
            'limit_bytes': (2, 1 << 50), 'samples_retention_hours': (1, 8760),
            'summary_retention_days': (1, 3650), 'samples_quota_bytes': (32 << 20, 16 << 30),
            'catalog_quota_bytes': (8 << 20, 1 << 30),
        }
        for name, (low, high) in bounds.items():
            value = values[name]
            if type(value) is not int or not low <= value <= high:
                raise ValueError('memory_monitoring {} must be an integer in {}..{}'.format(name, low, high))
        if self.idle_interval_ms < self.active_interval_ms:
            raise ValueError('memory_monitoring idle interval must not be faster than active')
        if self.warning_bytes >= self.limit_bytes:
            raise ValueError('memory_monitoring requires warning_bytes < limit_bytes')
        if self.enabled and platform.system() != 'Darwin':
            raise ValueError('memory_monitoring unsupported on this OS')
        return self

    @classmethod
    def parse(cls, value):
        if type(value) is not dict or 'enabled' not in value or set(value) - set(cls.__dataclass_fields__):
            raise ValueError('memory_monitoring must be an object with enabled and known fields')
        return cls(**value).validate()

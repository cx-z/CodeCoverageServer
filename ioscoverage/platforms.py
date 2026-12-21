"""Fixed deployment capability rules shared by receipt and analysis boundaries."""

import platform


IMPLEMENTED_PLATFORMS = frozenset(("ios", "android"))
OS_PLATFORMS = {"Darwin": IMPLEMENTED_PLATFORMS, "Linux": frozenset(("android",))}


def validated_platforms(values):
    """Freeze an explicit nonempty selection, rejecting unavailable engines and OSes."""
    if not isinstance(values, (list, tuple, frozenset)) or not values:
        raise ValueError("enabled_platforms must be a nonempty list")
    if any(not isinstance(value, str) or value not in IMPLEMENTED_PLATFORMS for value in values):
        raise ValueError("enabled_platforms contains an unimplemented platform (Go is not implemented)")
    if len(set(values)) != len(values):
        raise ValueError("enabled_platforms contains duplicate platforms")
    selected = frozenset(values)
    if not selected <= OS_PLATFORMS.get(platform.system(), frozenset()):
        raise ValueError("enabled_platforms is unsupported on this OS; iOS requires macOS")
    return selected


def validate_registry_platforms(registry, enabled):
    """Refuse contradictory project registration without mutating historical identities."""
    if any(definition.platform not in enabled for definition in registry.projects):
        raise ValueError("registered project platform is not enabled")

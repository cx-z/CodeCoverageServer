"""Locked AGP 8.10.1 intrinsic COPY rules, distinct from a module whitelist."""
import re

# Verified against the cached AGP 8.10.1 JacocoTask.calculateAction source.
# Its R rule really matches every basename starting with R, not only R$ classes.
COPY_RULES = (
    ("agp-8.10.1:R-prefix", r".+?/R\$?.*?\.class"),
    ("agp-8.10.1:Manifest-prefix", r".+?/Manifest\$?.*?\.class"),
    ("agp-8.10.1:BuildConfig", r".+?/BuildConfig.class"),
    ("agp-8.10.1:jacoco-runtime", r"org/jacoco.*"),
    ("agp-8.10.1:junit-listener", r"org/junit/runner/notification/RunListener.*"),
)


def exclusion_reason(name, agp):
    """Returns only a server-owned rule for this supported AGP class stream."""
    if agp != "8.10.1":
        return None
    return next((reason for reason, pattern in COPY_RULES if re.fullmatch(pattern, name + '.class')), None)

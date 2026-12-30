"""Android material contract primitives. Standard library only."""

import re

VERSION = "1.0.0"
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
GIT_SHA_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class MaterialError(ValueError):
    """Stable, input-independent validation failure."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message

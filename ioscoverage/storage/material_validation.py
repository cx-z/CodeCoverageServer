"""Map only expected domain errors. Never expose archive contents."""

from functools import wraps

from ioscoverage.android_materials import MaterialError
from ioscoverage.integrations.git_repository import GitRepositoryError
from .common import CoverageStoreError


def storage_errors(validate):
    @wraps(validate)
    def checked(*args, **kwargs):
        try:
            return validate(*args, **kwargs)
        except (MaterialError, GitRepositoryError) as error:
            raise CoverageStoreError(error.code, error.message) from error
    return checked

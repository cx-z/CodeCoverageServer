"""Translate wire validation failures at the storage boundary."""

from ioscoverage.android_materials import android_apk as contract
from .material_validation import storage_errors

package_identity = storage_errors(contract.package_identity)

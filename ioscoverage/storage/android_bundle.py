"""Translate wire validation failures at the storage boundary."""

from ioscoverage.android_materials import android_bundle as contract
from .material_validation import storage_errors

validate_bundle = storage_errors(contract.validate_bundle)
document = storage_errors(contract.document)
read_archive = storage_errors(contract.read_archive)
digest = contract.digest

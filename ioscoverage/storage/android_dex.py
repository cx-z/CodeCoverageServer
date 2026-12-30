"""Translate wire validation failures at the storage boundary."""

from ioscoverage.android_materials import android_dex as contract
from .material_validation import storage_errors

defined_classes = storage_errors(contract.defined_classes)

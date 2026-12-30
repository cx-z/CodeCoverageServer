"""Translate wire validation failures at the storage boundary."""

from ioscoverage.android_materials import android_class as contract
from .material_validation import storage_errors

class_identity = storage_errors(contract.class_identity)
jacoco_class_id = contract.jacoco_class_id

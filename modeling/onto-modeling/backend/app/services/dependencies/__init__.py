"""Opt-in package dependency primitives; existing projects are unaffected until integrated."""

from .catalog import DependencyCatalog
from .references import (BASE_PATH, LOCK_PATH, base_files, base_writes, dump_lock, load_lock,
                         validate_lock, validate_reference, verify_package_digest)
from .updates import UpdateStore

__all__ = ["DependencyCatalog", "UpdateStore", "BASE_PATH", "LOCK_PATH", "base_files", "base_writes",
           "dump_lock", "load_lock", "validate_lock", "validate_reference", "verify_package_digest"]

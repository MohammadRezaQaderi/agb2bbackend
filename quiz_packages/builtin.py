"""Built-in quiz package providers loaded during application bootstrap."""

from quiz_packages.ag.legacy_v1.runtime import create_runtime_provider as create_ag_v1_runtime
from quiz_packages.ag.legacy_v2 import create_provider as create_ag_provider
from quiz_packages.ag.legacy_v2.runtime import create_runtime_provider as create_ag_v2_runtime
from quiz_packages.psy import (
    create_provider_factories as create_psy_provider_factories,
    create_runtime_provider_factories as create_psy_runtime_provider_factories,
)
from quiz_packages.scl.legacy_v1 import create_provider as create_scl_provider
from quiz_packages.scl.legacy_v1.runtime import create_runtime_provider as create_scl_runtime

BUILTIN_PACKAGE_FACTORIES = (
    create_ag_provider,
    create_scl_provider,
    *create_psy_provider_factories(),
)
BUILTIN_RUNTIME_FACTORIES = (
    create_ag_v1_runtime,  # attempts taken under it are scored by it for good
    create_ag_v2_runtime,
    create_scl_runtime,
    *create_psy_runtime_provider_factories(),
)

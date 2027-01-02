"""A component has a normal printed part's identity, scoped to the exact STL it came from.

The second alias is a stable object name, so a later assembly can find the same component by
the model's content. A replacement STL never inherits an old choice by filename.
"""

import re

from backend.app.schemas.assembly import AssemblyComponent

_COMPONENT_PREFIX = "bd-shell-"


def reserved_component_name(name: str) -> bool:
    return name.strip().lower().startswith(_COMPONENT_PREFIX)


def valid_component_name(name: str) -> bool:
    return bool(
        name.strip() and len(name) <= 100 and not re.search(r"[\x00-\x1f/\\]", name)
    ) and not reserved_component_name(name)


def component_key(digest: str, index: int) -> str:
    return f"{_COMPONENT_PREFIX}{digest}-{index}.stl"


def component_for(part, digest: str | None) -> AssemblyComponent | None:
    if digest:
        for index in range(32):
            if component_key(digest, index) in (part.aliases or []):
                return AssemblyComponent(sha256=digest, index=index, name=part.name[:100])
    return None

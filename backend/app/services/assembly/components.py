"""A component has a normal printed part's identity, scoped to the exact STL it came from.

The second alias is a stable object name, so a later assembly can find the same component by
the model's content. A replacement STL never inherits an old choice by filename.
"""

from backend.app.schemas.assembly import AssemblyComponent


def component_key(digest: str, index: int) -> str:
    return f"bd-shell-{digest}-{index}.stl"


def component_for(part, digest: str | None) -> AssemblyComponent | None:
    if digest:
        for index in range(32):
            if component_key(digest, index) in (part.aliases or []):
                return AssemblyComponent(sha256=digest, index=index, name=part.name[:100])
    return None

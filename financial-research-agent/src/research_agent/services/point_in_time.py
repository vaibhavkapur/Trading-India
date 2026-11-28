"""Point-in-time selection of document revisions.

A document is knowable at ``as_of`` only if it was published at or before that instant. Within a
revision chain the latest knowable revision with readable content is current; earlier ones stay
available as superseded history, and a newer revision whose content is unreadable is surfaced so
that reports can flag it instead of silently using older data.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from ..domain.models import Document


@dataclass
class Selection:
    current: list[Document] = field(default_factory=list)
    superseded: dict[str, list[Document]] = field(default_factory=dict)  # document_id -> newest first
    inaccessible: list[Document] = field(default_factory=list)

    @property
    def current_ids(self) -> list[str]:
        return [d.version_id for d in self.current]


def select_versions(documents: Iterable[Document], as_of: datetime) -> Selection:
    chains: dict[str, list[Document]] = defaultdict(list)
    for document in documents:
        if document.published_at <= as_of:  # enforced here as well as in the storage query
            chains[document.document_id].append(document)
    selection = Selection()
    for document_id in sorted(chains):
        chain = sorted(chains[document_id], key=lambda d: d.revision)
        available = [d for d in chain if d.status == "available"]
        current = available[-1] if available else None
        if current is not None:
            selection.current.append(current)
            earlier = [d for d in reversed(available) if d.revision < current.revision]
            if earlier:
                selection.superseded[document_id] = earlier
        selection.inaccessible.extend(
            d
            for d in chain
            if d.status == "inaccessible" and (current is None or d.revision > current.revision)
        )
    return selection

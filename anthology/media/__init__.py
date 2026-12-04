"""Media collection (PRD MC-1 to MC-12).

`base` defines what a media source provides, each source is one module (today
only `commons`), `rules` judges single files and `pipeline` selects, downloads
and stores them. To add a source, write its module and list it in
`build_sources`; storage, selection and export do not change.
"""

from __future__ import annotations

from .base import Source


def build_sources(client) -> list[Source]:
    """The sources to collect from, most trusted first."""
    from .commons import CommonsSource

    return [CommonsSource(client)]

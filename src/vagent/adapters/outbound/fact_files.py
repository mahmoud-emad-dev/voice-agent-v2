"""Each site's fact book (`facts.json` in its data folder), read again when the file changes."""

from collections.abc import Mapping
from pathlib import Path

import structlog
from pydantic import ValidationError

from vagent.domain.facts import FactBook

logger = structlog.stdlib.get_logger("vagent.catalog")


class FactFiles:
    def __init__(self, paths: Mapping[str, Path]) -> None:
        self._paths = paths

    def stamp(self, site_id: str) -> int | None:
        """Changes whenever the file does; None without one."""
        try:
            return self._paths[site_id].stat().st_mtime_ns
        except KeyError, FileNotFoundError:
            return None

    def read(self, site_id: str) -> FactBook | None:
        """The site's book. A missing or malformed one is no facts, never a stopped catalog."""
        if self.stamp(site_id) is None:
            return None
        try:
            book = FactBook.model_validate_json(self._paths[site_id].read_bytes())
        except OSError, ValidationError:
            logger.exception("fact book not readable", site_id=site_id)
            return None
        if book.site != site_id:
            logger.error("fact book of another site refused", site_id=site_id, book=book.site)
            return None
        return book

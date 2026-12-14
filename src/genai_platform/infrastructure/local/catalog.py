"""ModelCatalog backed by a YAML file that is re-read when its content changes: an edit takes effect
on the next request, no restart. A file that cannot be read or does not validate is ignored and the
last valid catalog stays in force (the first load must succeed)."""

from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path

import yaml

from genai_platform.domain.models import Catalog, CatalogError, parse_catalog

log = logging.getLogger(__name__)


class FileModelCatalog:
    """shortcut: the file is read on every call (a few KB; a hash decides whether to parse), which
    is exact and simple; cache by modification time if the file ever grows or calls become hot."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._digest = ""
        self._catalog = self._read()  # a catalog that never loaded is a deployment error: raise
        self.last_error = ""

    def _read(self) -> Catalog:
        raw = self._path.read_bytes()
        try:
            catalog = parse_catalog(yaml.safe_load(raw))
        except CatalogError:
            raise
        except Exception as error:  # PyYAML constructors and str(huge int) raise arbitrary errors
            raise CatalogError(f"{self._path.name} is not valid YAML: {error}") from error
        self._digest = hashlib.sha256(raw).hexdigest()
        return catalog

    def current(self) -> Catalog:
        with self._lock:
            try:
                raw = self._path.read_bytes()
                if hashlib.sha256(raw).hexdigest() != self._digest:
                    self._catalog = self._read()
                    log.info("model catalog reloaded: version %s", self._catalog.version)
                self.last_error = ""
            except (OSError, CatalogError) as error:
                self.last_error = str(error)
                log.warning("model catalog not reloaded, keeping the last valid one: %s", error)
            return self._catalog

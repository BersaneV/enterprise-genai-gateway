"""ModelCatalog on AWS AppConfig: the catalog is a hosted configuration profile (YAML or JSON), so
deploying a new version changes which model serves a request with no release of the service.

The data-plane session is polled no faster than AppConfig asks (`NextPollIntervalInSeconds`); an
empty payload means "unchanged". A fetch that fails or a version that does not validate leaves
the last valid catalog in force.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import yaml

from genai_platform.domain.models import Catalog, CatalogError, parse_catalog

log = logging.getLogger(__name__)


class AppConfigCatalog:
    def __init__(  # noqa: PLR0913 - the three AppConfig identifiers plus the poll interval and a clock
        self,
        client: Any,
        *,
        application: str,
        environment: str,
        profile: str,
        poll_seconds: int = 30,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._appconfig = client
        self._ids = {
            "ApplicationIdentifier": application,
            "EnvironmentIdentifier": environment,
            "ConfigurationProfileIdentifier": profile,
        }
        self._poll, self._clock = poll_seconds, clock
        self._token: str | None = None
        self._next_poll = 0.0
        self._lock = threading.Lock()
        self._catalog: Catalog | None = None  # loaded by the first request, not at construction

    def _fetch(self) -> None:
        if self._token is None:
            session = self._appconfig.start_configuration_session(
                **self._ids, RequiredMinimumPollIntervalInSeconds=self._poll
            )
            self._token = session["InitialConfigurationToken"]
        token, self._token = self._token, None  # each poll consumes its token, even on failure
        out = self._appconfig.get_latest_configuration(ConfigurationToken=token)
        body = out["Configuration"].read()
        # Only now: a body that could not be read must be asked again from a new session.
        self._token = out["NextPollConfigurationToken"]
        self._next_poll = self._clock() + int(out.get("NextPollIntervalInSeconds", self._poll))
        if body:  # empty: no new version since the last poll
            try:
                self._catalog = parse_catalog(yaml.safe_load(body))
            except CatalogError:
                raise
            except Exception as error:  # PyYAML and str(huge int) raise arbitrary errors
                raise CatalogError(
                    f"AppConfig profile is not valid YAML or JSON: {error}"
                ) from error
            log.info("model catalog from AppConfig: version %s", self._catalog.version)
        elif self._catalog is None:
            raise CatalogError("AppConfig returned no configuration for the first poll")

    def current(self) -> Catalog:
        """The first call must load a catalog (CatalogError otherwise: the API answers 503); later
        failures keep the last valid one."""
        with self._lock:
            if self._clock() >= self._next_poll:
                try:
                    self._fetch()
                except Exception as error:  # any failure keeps the last valid catalog
                    self._next_poll = self._clock() + self._poll
                    if self._catalog is None:
                        raise CatalogError(f"no model catalog could be loaded: {error}") from error
                    log.warning("AppConfig not read, keeping the last valid catalog: %s", error)
            if self._catalog is None:  # polled too soon after a failed first load
                raise CatalogError("no model catalog has been loaded yet")
            return self._catalog

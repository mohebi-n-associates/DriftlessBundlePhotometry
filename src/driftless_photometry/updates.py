"""Check whether a newer DBF release has been published.

The check asks PyPI for the latest released version. It sends nothing about the
operator, the computer, or any recording: only an HTTPS request for the package's
public release list. It runs off the GUI thread and gives up quickly, so an offline
acquisition PC is never held up; a failed check is simply reported as unknown.
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from driftless_photometry import __version__

PYPI_JSON_URL = "https://pypi.org/pypi/driftless-bundle-photometry/json"
RELEASES_URL = "https://github.com/mohebi-n-associates/DriftlessBundlePhotometry/releases/latest"
"""Where operators download the Windows installer."""

UPGRADE_COMMAND = "python -m pip install --upgrade driftless-bundle-photometry"

_RELEASE = re.compile(r"^\s*v?(\d+)\.(\d+)\.(\d+)\s*$")


@dataclass(frozen=True, slots=True)
class UpdateCheck:
    current: str
    latest: str | None
    """The newest published version, or None if the check failed."""
    error: str | None = None

    @property
    def update_available(self) -> bool:
        return self.latest is not None and is_newer(self.latest, self.current)


def release_tuple(version: str) -> tuple[int, int, int] | None:
    """``(major, minor, patch)`` for a plain release such as ``0.4.32``; else None."""

    match = _RELEASE.match(version)
    return None if match is None else (int(match[1]), int(match[2]), int(match[3]))


def is_newer(candidate: str, current: str) -> bool:
    """Whether ``candidate`` is a later plain release than ``current``.

    Development builds and anything not of the form X.Y.Z never count as newer, so an
    unusual version string cannot trigger a false notice.
    """

    new, old = release_tuple(candidate), release_tuple(current)
    return new is not None and old is not None and new > old


def check_for_update(
    *,
    current: str = __version__,
    timeout_s: float = 5.0,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> UpdateCheck:
    """Ask PyPI for the latest release; never raises."""

    request = urllib.request.Request(
        PYPI_JSON_URL,
        headers={"Accept": "application/json", "User-Agent": f"DBF/{current}"},
    )
    try:
        with opener(request, timeout=timeout_s) as response:
            document = json.loads(response.read().decode("utf-8"))
        latest = str(document["info"]["version"])
    except Exception as error:  # offline, proxy, timeout, unexpected reply
        return UpdateCheck(current, None, f"{type(error).__name__}: {error}")
    return UpdateCheck(current, latest)

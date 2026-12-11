import io
import json

import pytest

from driftless_photometry.updates import (
    PYPI_JSON_URL,
    UpdateCheck,
    check_for_update,
    is_newer,
    release_tuple,
)


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(version: str, seen: list | None = None):
    def opener(request, timeout):
        if seen is not None:
            seen.append((request, timeout))
        return _Reply(json.dumps({"info": {"version": version}}).encode())

    return opener


@pytest.mark.parametrize(
    "candidate, current, newer",
    [
        ("0.4.33", "0.4.32", True),
        ("0.5.0", "0.4.40", True),
        ("0.4.10", "0.4.9", True),  # numeric, not text, order
        ("0.4.32", "0.4.32", False),
        ("0.4.31", "0.4.32", False),
        ("0.5.0rc1", "0.4.32", False),  # pre-releases never prompt
        ("0.4.33", "0+unknown", False),  # a source checkout cannot compare
    ],
)
def test_only_a_later_plain_release_counts_as_newer(candidate, current, newer) -> None:
    assert is_newer(candidate, current) is newer


def test_release_tuple_reads_plain_versions_only() -> None:
    assert release_tuple("v1.2.3") == (1, 2, 3)
    assert release_tuple("1.2") is None


def test_check_asks_pypi_and_reports_an_available_update() -> None:
    seen: list = []
    result = check_for_update(current="0.4.32", opener=_opener("0.4.40", seen), timeout_s=3)

    assert result == UpdateCheck("0.4.32", "0.4.40")
    assert result.update_available
    ((request, timeout),) = seen
    assert request.full_url == PYPI_JSON_URL and timeout == 3
    assert request.get_header("User-agent") == "DBF/0.4.32"  # nothing about the user


def test_check_never_raises_when_offline() -> None:
    def offline(request, timeout):
        raise OSError("no route to host")

    result = check_for_update(current="0.4.32", opener=offline)

    assert result.latest is None and not result.update_available
    assert "no route to host" in result.error

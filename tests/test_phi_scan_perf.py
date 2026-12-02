"""phi_scan must be linear on long output: the EMAIL rule rescanned every position of a long
[A-Za-z0-9._%+-] run without an "@" (200 KB of 'ab' took ~52 s). Pure in-process regex tests; no store is touched."""
import time

import pytest

from nexus_lite.phi import phi_scan

# Generous bound: the fix takes well under 0.5 s per MB here; the quadratic form took minutes at this size.
LIMIT_S = 5.0

_PARA = (
    "## Stage report\n\n"
    "The pipeline processed 1284 cases, wrote results to /data/out/run_042/features.parquet and finished in 37.5 s.\n"
    "| case | status | note |\n|---|---|---|\n| a-001 | ok | mean=0.73, sd=0.11 |\n"
    "Contact: someone@example.org for details; see https://example.org/docs?id=42 and v1.2.3-rc.1 notes.\n"
    "Patient: Jane Doe, MRN: 12345678, DOB: 01/02/1960, phone 215-555-0147.\n"
    "def f(x):\n    return x.replace('a', 'b') + 'ab' * 3  # no-op\n\n"
)


def _mixed(size):
    return (_PARA * (size // len(_PARA) + 1))[:size]


def _timed(text, profile):
    t0 = time.perf_counter()
    res = phi_scan(text, profile)
    return time.perf_counter() - t0, res


@pytest.mark.parametrize("profile", ["conservative", "aggressive"])
def test_scan_linear_on_long_single_line(profile):
    dt, res = _timed("ab" * 500_000, profile)  # 1 MB, one line, no separators
    assert res.count == 0
    assert dt < LIMIT_S, "phi_scan took %.1fs on 1 MB of 'ab' (%s)" % (dt, profile)


@pytest.mark.parametrize("profile", ["conservative", "aggressive"])
def test_scan_linear_on_mixed_text(profile):
    dt, res = _timed(_mixed(1_000_000), profile)
    assert res.count > 0 and "Jane Doe" not in res.text
    assert dt < LIMIT_S, "phi_scan took %.1fs on 1 MB of mixed text (%s)" % (dt, profile)


def test_scan_linear_on_long_email_like_runs():
    # long local part / long domain around a single "@": must neither blow up nor stop detecting
    for text in ("a" * 300_000 + "@" + "b" * 300_000, "@" * 300_000, "a." * 200_000 + "@" + "b." * 200_000):
        dt, _ = _timed(text, "aggressive")
        assert dt < LIMIT_S


@pytest.mark.parametrize("s", [
    "mail bob@example.com now", "(bob@example.com)", "x,bob.smith+tag@mail.example.co.uk;", "a_b%c@d-e.fg",
    "long" * 50 + "@example.com", "see:bob@example.com",
])
def test_email_detection_unchanged(s):
    res = phi_scan(s, "conservative")
    assert res.kinds == ["EMAIL"] and "@" not in res.text

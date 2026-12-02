"""The default phi_scan profile is a light last wall: it redacts only certain identifiers and leaves
normal output (numbers, hashes, dates, paths, logs) untouched. `aggressive` stays an explicit opt-in."""
import pytest

from nexus_lite.phi import phi_profile, phi_scan

# (text, kind, fragment that must disappear)
CERTAIN = [
    ("ssn 123-45-6789 on file", "SSN", "123-45-6789"),
    ("mail jane.doe@example.org now", "EMAIL", "jane.doe"),
    ("call (215) 555-0147 now", "PHONE", "555-0147"),
    ("call 215-555-0147 now", "PHONE", "555-0147"),
    ("DOB: 01/02/1960", "DOB", "1960"),
    ("DOB 1960-01-02", "DOB", "1960"),
    ("Date of Birth: January 2, 1960", "DOB", "1960"),
    ("Birth date: 2 Jan 1960", "DOB", "1960"),
    ("D.O.B. 01-02-60", "DOB", "01-02-60"),
    ("Patient: Jane Doe seen today", "NAME", "Jane"),
    ("Patient Name: Jane Marie Doe", "NAME", "Marie"),
    ("Given Name: Jane", "NAME", "Jane"),
    ("Surname: Doe", "NAME", "Doe"),
    ("Last Name: Doe", "NAME", "Doe"),
    ("Patient: DOE, Jane", "NAME", "DOE"),
    ("Patient Name: Doe, Jane Marie", "NAME", "Doe"),
    ("seen by Dr. Smith today", "NAME", "Smith"),
    ("Mr. John Public called", "NAME", "Public"),
    ("Mrs Alvarez-Reyes arrived", "NAME", "Alvarez"),
    ("Ms. Chen left", "NAME", "Chen"),
    ("lives at 123 Main St, town", "ADDRESS", "123 Main"),
    ("742 Evergreen Terrace.", "ADDRESS", "742"),
    ("1600 Pennsylvania Ave", "ADDRESS", "1600"),
    ("55 Oak Park Blvd", "ADDRESS", "55"),
    ("9 Elm Rd", "ADDRESS", "Elm"),
    ("12 Hill Ln", "ADDRESS", "Hill"),
    ("7 Pine Ct", "ADDRESS", "Pine"),
    ("3 Maple Way", "ADDRESS", "Maple"),
]


@pytest.mark.parametrize("text,kind,fragment", CERTAIN)
def test_certain_identifiers_redacted_by_default(text, kind, fragment):
    res = phi_scan(text)
    assert kind in res.kinds, (text, res.text)
    assert fragment not in res.text, (text, res.text)


@pytest.mark.parametrize("text,kind,fragment", CERTAIN)
def test_certain_identifiers_also_redacted_aggressive(text, kind, fragment):
    res = phi_scan(text, "aggressive")
    assert fragment not in res.text, (text, res.text)


NORMAL = [
    "0.12345678901234567 3.141592653589793238 -12.000000000000000001 1.2345678901234567E+20",
    "total rows: 12345678901234567890 and 9007199254740993",
    "sha256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "md5 d41d8cd98f00b204e9800998ecf8427e commit 6c0928b1f2a3c4d5e6f708192a3b4c5d6e7f8091",
    "run 2026-11-29 and 2026-11-29T18:21:03 and 2026-11-29 18:21:03.676",
    "v1.2.3 v10.20.30-rc.1 python 3.8.10 numpy==1.24.3",
    "see /data/out/run_042/features.parquet and ./src/nexus_lite/phi.py:172",
    "MRN: 12345678",
    "Acct: 98765432 and Accession: AB1234567",
    "1,2,3,4\n0.5,1.5,2.5,3.5\n100,200,300,400\n20260101,12345678,87654321,1",
    "x\ty\n1\t2\n3\t4",
    ('Traceback (most recent call last):\n  File "/work/run.py", line 12, in <module>\n    main()\n'
     '  File "/work/run.py", line 8, in main\n    raise ValueError("bad value 42")\nValueError: bad value 42\n'
     "NameError: name 'x' is not defined\n"),
    '{"count": 1284, "mean": 0.73, "ids": [1, 2, 3], "big": 12345678901, "ts": "2026-11-29T18:21:03Z", "ok": true}',
    "elapsed 37.5 s, 1284 cases, sd=0.11, ratio 3/4, 215.555.0147.5",
    "ip 10.0.0.1 mac 00:1a:2b:3c:4d:5e url https://example.org/docs?id=42 vin 1HGCM82633A004352",
    "built 01/02/1950 and Jan 2, 2020",
    # pandas reprs: "Name: <col>, Length: N, dtype: ..." must never read as a labelled name
    "0    31\n1    42\n2    27\n3    55\n4    38\nName: age, Length: 5, dtype: int64",
    "0    0.5\n1    1.5\nName: Score, Length: 2, dtype: float64",
    "0    a\n1    b\nName: Age, Length: 2, dtype: object",
    ("<class 'pandas.core.frame.DataFrame'>\nRangeIndex: 5 entries, 0 to 4\nData columns (total 3 columns):\n"
     " #   Column  Non-Null Count  Dtype  \n---  ------  --------------  -----  \n 0   age     5 non-null      int64  \n"
     " 1   Name    5 non-null      object \n 2   score   5 non-null      float64\ndtypes: float64(1), int64(1), "
     "object(1)\nmemory usage: 248.0+ bytes\n"),
]


@pytest.mark.parametrize("text", NORMAL)
def test_normal_output_untouched_by_default(text):
    res = phi_scan(text)
    assert res.count == 0, (text, res.text)
    assert res.text == text


def test_default_profile_is_conservative(monkeypatch):
    monkeypatch.delenv("NEXUS_PHI_PROFILE", raising=False)
    assert phi_profile() == "conservative"
    assert phi_profile("aggressive") == "aggressive"
    assert phi_profile("conservative") == "conservative"
    monkeypatch.setenv("NEXUS_PHI_PROFILE", "aggressive")
    assert phi_profile() == "aggressive"
    assert phi_scan("MRN: 12345678").count == 1  # env opt-in still works


def test_aggressive_opt_in_keeps_number_rules(monkeypatch):
    monkeypatch.delenv("NEXUS_PHI_PROFILE", raising=False)
    for text in ("count 12345678 rows", "MRN: 12345678", "seen 2026-11-29", "ip 10.0.0.1", "VIN 1HGCM82633A004352",
                 "Name: Jane Doe"):
        assert phi_scan(text).count == 0, text
        assert phi_scan(text, "aggressive").count >= 1, text


def test_light_rules_linear_on_hostile_input():
    import time
    for text in ("Name: " * 50_000, "Dr. " * 50_000, "1 Ab " * 100_000, "Patient: " * 50_000 + "AB" * 100_000, "DOB " * 100_000, "Patient: " + "A" * 300_000):
        t0 = time.perf_counter()
        phi_scan(text)
        assert time.perf_counter() - t0 < 5.0

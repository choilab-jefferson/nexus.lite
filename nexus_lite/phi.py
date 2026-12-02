"""PHI helpers: an opt-in dispatch gate (`phi_gate_error`) and a stdlib text scanner/redactor (`phi_scan`).

Gate: with NEXUS_SENSITIVITY=phi, only local runners may be dispatched. Stateless: reads one env var, no store, no
endpoint probe. Any value other than the exact string ``phi`` leaves behaviour unchanged. A persistent classification
store and endpoint resolution are downstream extensions, not part of nexus.lite.
"""
from __future__ import annotations

import functools
import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple, Union

_LOCAL_SHELLS = {"sh", "bash", "zsh", "dash"}
_PYTHONS = {"python", "python3"}


def phi_gate_error(agent_cmd: Union[str, Sequence[str]]) -> Optional[str]:
    """Return a refusal message if ``agent_cmd`` is not local under PHI, else None."""
    if os.environ.get("NEXUS_SENSITIVITY") != "phi":
        return None
    try:
        argv = list(agent_cmd) if not isinstance(agent_cmd, str) else shlex.split(agent_cmd)
    except ValueError as exc:
        return f"PHI gate: unparseable agent command refused ({exc})"
    if not argv:
        return "PHI gate: empty agent command refused"
    name = os.path.basename(str(argv[0]))
    if name == "ollama":
        if "launch" in argv[1:]:
            return "PHI gate: 'ollama launch' wraps a cloud-capable CLI; refused"
        return None
    if name in _LOCAL_SHELLS or name in _PYTHONS or name == os.path.basename(sys.executable):
        return None
    return f"PHI gate: '{name}' is not a local runner under NEXUS_SENSITIVITY=phi; refused"


# ---------------------------------------------------------------------------------------------------------------
# Text scanner / redactor. Stdlib regex core ported from the Nexus PHI scrubber (the optional
# local-NER layer is not ported). Deterministic, no network.
#
# Design: nexus runs on data that upstream stages (anonymisation, double anonymisation, pre-filtering) already made
# PHI-free, so this is a LIGHT LAST WALL. The default `conservative` profile redacts only what is certain and never
# breaks normal output: SSN (ddd-dd-dddd), email, formatted phone, labelled date of birth, labelled/titled names
# (Patient:, Name:, Mr./Mrs./Ms./Dr. Name, "LAST, First" after a label) and street addresses (number + capitalised
# street name + suffix). No number-only rule is in it. The opt-in `aggressive` profile adds everything else: URL, IP,
# MAC, VIN-like ids, labelled record/account ids, dates, labelled age/ZIP, unlabelled "LAST, First", staff labels,
# two-letter+digit ids and any 7+ digit number (over-redaction accepted there).
# It does NOT catch unlabelled free-text names or anything a regex cannot see: a guard rail, not de-identification.
# ---------------------------------------------------------------------------------------------------------------
# Month names for written-date detection.
_MONTHS = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)"
)

# (regex, KIND, aggressive_only). aggressive_only=False = the light default set. Ordered specific → general; the first span to
# claim a character wins, so a labelled MRN is masked as MRN even though its
# digits would also match a bare-number rule later.
_RULES: List[Tuple[str, str, bool]] = [
    # — contact / network (email is in the light set; URL/IP/MAC are aggressive only) —
    # The lookbehind starts a match only at the beginning of a local-part run; without it every position of a
    # long [A-Za-z0-9._%+-] run without "@" rescans to the end of the run (quadratic).
    (r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", "EMAIL", False),
    (r"https?://[^\s\"'<>]+", "URL", True),
    (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "IP", True),
    (r"\b[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}\b", "MAC", True),

    # — explicit government / record identifiers —
    (r"\b\d{3}-\d{2}-\d{4}\b", "SSN", False),
    # 17-char, no I/O/Q, at least one letter (all-digit runs are numbers), not inside a longer
    # word/number run and not the fraction/exponent tail of a float. Lookarounds are O(1): the run start is
    # anchored by the lookbehind and the letter lookahead is bounded, so the scan stays linear.
    (r"(?<!\w)(?<!\d\.)(?=[0-9]{0,16}[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}(?!\w|\.\d)", "VIN", True),

    # — labelled record / account / plan / license numbers (key: value) —
    # Keywords are case-insensitive (inline (?i:…)); the VALUE stays case-exact.
    (r"\b(?i:MRN|Medical[ ]Record(?:[ ]Number)?|Record[ ]?#|Acct\.?|Account"
     r"(?:[ ]Number|[ ]?#)?|Accession(?:[ ]Number|[ ]?#)?|Encounter|Visit|"
     r"FIN|CSN|Health[ ]Plan|Member(?:[ ]ID)?|Subscriber|Policy|Group[ ]?#|"
     r"Insurance(?:[ ]ID)?|License|Cert(?:ificate)?|DEA|NPI)\s*[:#]\s*"
     r"[A-Za-z0-9][A-Za-z0-9\-]{3,}\b", "RECORD_ID", True),

    # — labelled names — keyword case-insensitive; each NAME token must be
    # Capitalized-then-lowercase ([A-Z][a-z]…) so ALL-CAPS labels like "MRN"
    # are NOT swallowed as part of the name, and plain lowercase code isn't a
    # name. NO global IGNORECASE (that would make [A-Z] match anything).
    # Light set (both profiles): patient-anchored labels (bare "Name:" is aggressive only, pandas prints it),
    # "LAST, First" only after a label, and Mr./Mrs./Ms./Dr. titles.
    (r"\b(?i:Patient(?:[ ]Name)?|Pt\.?(?:[ ]Name)?|Last[ ]Name|First[ ]Name|Given[ ]Name|Surname)[ \t]*:[ \t]*"
     r"[A-Z][a-z][A-Za-z'’.\-]*(?:[ ,]+[A-Z][a-z][A-Za-z'’.\-]*){0,3}", "NAME", False),
    (r"\b(?i:Patient(?:[ ]Name)?|Pt\.?(?:[ ]Name)?|Last[ ]Name|Given[ ]Name|Surname)[ \t]*:[ \t]*"
     r"[A-Z][A-Z'’\-]+,[ ]+[A-Z][a-z][A-Za-z'’.\-]*(?:[ ]+[A-Z][a-z]?[A-Za-z'’.\-]*){0,2}", "NAME", False),
    (r"\b(?:Mr|Mrs|Ms|Dr)\.?[ ]+[A-Z][a-z][A-Za-z'’\-]*(?:[ ]+[A-Z][a-z][A-Za-z'’\-]*){0,2}", "NAME", False),
    # Aggressive only: bare "Name:", staff labels, and an unlabelled "LAST, First [Middle]" (EHR rendering).
    (r"\b(?i:Name|Guarantor|Ordering[ ]Provider|Attending|Physician|Provider|Dr)\s*:\s*"
     r"[A-Z][a-z][A-Za-z'’.\-]*(?:[ ,]+[A-Z][a-z][A-Za-z'’.\-]*){0,3}", "NAME", True),
    # "LAST, First [Middle]" — canonical EHR rendering. Last name ALL-CAPS or
    # Capitalized; given name must be Capitalized-then-lowercase.
    (r"\b(?:[A-Z]{2,}|[A-Z][a-z][A-Za-z'’\-]*),\s+[A-Z][a-z][A-Za-z'’.\-]*"
     r"(?:\s+[A-Z][a-z]?[A-Za-z'’.\-]*){0,2}\b", "NAME", True),

    # — bare dates (aggressive only; a labelled DOB is the light rule below) —
    (r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?\b", "DATE", True),
    (r"\b(?:0?[1-9]|1[0-2])[/\-.](?:0?[1-9]|[12]\d|3[01])[/\-.](?:\d{4}|\d{2})\b",
     "DATE", True),
    (rf"\b(?i:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b", "DATE", True),
    (rf"\b\d{{1,2}}\s+(?i:{_MONTHS})\.?\s+\d{{4}}\b", "DATE", True),

    # — phone / fax —
    # Not part of a longer digit run or of a decimal number (digit/"digit." before, digit/".digit" after).
    (r"(?<!\d)(?<!\d\.)(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}\b(?!\.?\d)", "PHONE", False),

    # — labelled date of birth followed by a full date (light set, both profiles) —
    (rf"\b(?i:DOB|D\.O\.B\.?|Date[ ]of[ ]Birth|Birth[ ]?date)[ \t]*[:\-]?[ \t]*"
     rf"(?:\d{{4}}-\d{{2}}-\d{{2}}(?!\d)|\d{{1,2}}[/\-.]\d{{1,2}}[/\-.](?:\d{{4}}|\d{{2}})(?!\d)|"
     rf"(?i:{_MONTHS})\.?[ ]+\d{{1,2}}(?:st|nd|rd|th)?,?[ ]+\d{{4}}(?!\d)|"
     rf"\d{{1,2}}[ ]+(?i:{_MONTHS})\.?[ ]+\d{{4}}(?!\d))", "DOB", False),

    # — labelled age (>89 is identifying under Safe Harbor; we mask all labelled) —
    (r"\b(?i:Age|DOB|D\.O\.B\.|Birth(?:date)?)\s*:?\s*\d{1,3}(?:[ ]?(?i:yo|y/o|years?))?\b",
     "AGE_DOB", True),

    # — geographic: street address (light set) + ZIP (aggressive only) —
    (r"\b\d{1,6}[ \t]+[A-Z][A-Za-z.]+(?:[ \t]+[A-Z][A-Za-z.]+){0,3}[ \t]+"
     r"(?i:St|Street|Ave|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Ct|Court|"
     r"Way|Pl|Place|Ter|Terrace|Cir|Circle|Hwy|Highway)\.?\b", "ADDRESS", False),
    (r"\b(?i:Zip|Postal)\s*:?\s*\d{5}(?:-\d{4})?\b", "ZIP", True),
    (r"\b\d{5}-\d{4}\b", "ZIP", True),  # bare ZIP+4 — aggressive only

    # — catch-all long alphanumeric identifiers (aggressive: mangles some IDs) —
    (r"\b[A-Z]{2}\d{5,}\b", "ID", True),
    (r"\b\d{7,}\b", "ID", True),  # 7+ bare digits — accession/account-like
]




@dataclass
class PhiScan:
    """Result of `phi_scan`: the redacted text and the kind of each hit (never the matched text)."""
    text: str
    kinds: List[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.kinds)


@functools.lru_cache(maxsize=4)
def _compiled(aggressive: bool):
    # No global IGNORECASE: case matters for name detection (keywords use inline (?i:...) groups).
    return tuple((re.compile(p), kind) for p, kind, aggressive_only in _RULES if aggressive or not aggressive_only)


def phi_profile(profile: Optional[str] = None) -> str:
    """'conservative' (default: the light last wall) or 'aggressive' (opt-in); None reads NEXUS_PHI_PROFILE."""
    p = (profile or os.environ.get("NEXUS_PHI_PROFILE") or "conservative").strip().lower()
    return "aggressive" if p == "aggressive" else "conservative"


def phi_scan(text: str, profile: Optional[str] = None, placeholder: str = "[REDACTED:{kind}]") -> PhiScan:
    """Redact identifier patterns in ``text``. Spans are collected across all rules, earliest-and-longest wins, and
    the text is rewritten once, so placeholders are never re-scanned."""
    if not isinstance(text, str) or not text:
        return PhiScan(text=text if isinstance(text, str) else "")
    spans: List[Tuple[int, int, str]] = []
    for rx, kind in _compiled(phi_profile(profile) == "aggressive"):
        spans.extend((m.start(), m.end(), kind) for m in rx.finditer(text))
    if not spans:
        return PhiScan(text=text)
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    out: List[str] = []
    kinds: List[str] = []
    prev = last_end = 0
    for start, end, kind in spans:
        if start < last_end:
            continue  # overlaps an already-claimed span
        out.append(text[prev:start])
        out.append(placeholder.format(kind=kind))
        kinds.append(kind)
        prev = last_end = end
    out.append(text[prev:])
    return PhiScan(text="".join(out), kinds=kinds)

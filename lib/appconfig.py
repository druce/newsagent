"""Systemwide (non-source) configuration, loaded from config.yaml.

sources.yaml describes *where headlines come from*; config.yaml holds
pipeline-wide operator settings:
- blocked_domains: domains whose articles are dropped at gather time (initial
  URL) and again at download time after redirects resolve (final URL).
- section_seeds: standing section names offered to select's consolidate round
  (daily pipeline and /edition) as a preferred vocabulary. A menu, not an order.
- curation: numbers for choosing an edition's stories (see Curation).

A missing config.yaml is a silent no-op so fresh checkouts and tests run
without one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

from lib.sources import _bare_domain, _candidate_domains


@dataclass(frozen=True)
class Curation:
    """How /newsagent:edition's rounds pick stories."""
    min_rating: float = 1.5  # round 1 hides unchecked stories rated below this
    preselect: int = 50      # stories MMR pre-checks in round 1
    max_items: int = 50      # most stories in the finished issue


@dataclass(frozen=True)
class AppConfig:
    blocked_domains: frozenset[str] = field(default_factory=frozenset)
    section_seeds: tuple[str, ...] = ()
    curation: Curation = field(default_factory=Curation)


def load_app_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load config.yaml. Missing file → defaults; malformed → ValueError."""
    p = Path(path)
    if not p.exists():
        return AppConfig()
    data = yaml.safe_load(p.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{p} must be a YAML mapping")
    raw = data.get("blocked_domains") or []
    if not isinstance(raw, list) or not all(isinstance(d, str) for d in raw):
        raise ValueError(f"{p}: blocked_domains must be a list of domain strings")
    domains = frozenset(_normalize(d) for d in raw if _normalize(d))
    seeds_raw = data.get("section_seeds") or []
    if not isinstance(seeds_raw, list) or not all(isinstance(x, str) for x in seeds_raw):
        raise ValueError(f"{p}: section_seeds must be a list of section names")
    seeds: list[str] = []
    for x in seeds_raw:
        x = x.strip()
        if x and x.lower() not in {s.lower() for s in seeds}:
            seeds.append(x)
    return AppConfig(blocked_domains=domains, section_seeds=tuple(seeds),
                     curation=_curation(data.get("curation"), p))


def _curation(raw: object, p: Path) -> Curation:
    if raw is None:
        return Curation()
    if not isinstance(raw, dict):
        raise ValueError(f"{p}: curation must be a mapping")
    unknown = set(raw) - {f.name for f in fields(Curation)}
    if unknown:
        raise ValueError(f"{p}: unknown curation settings: {sorted(map(str, unknown))}")
    for k, v in raw.items():
        if k == "min_rating":
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        else:
            ok = isinstance(v, int) and not isinstance(v, bool) and v > 0
        if not ok:
            raise ValueError(f"{p}: curation.{k} has a bad value: {v!r}")
    return Curation(**raw)


def _normalize(domain: str) -> str:
    d = domain.strip().lower()
    if d.startswith("www."):
        d = d[4:]
    return d


def url_is_blocked(url: str, blocked: frozenset[str]) -> bool:
    """True if url's domain, or any parent domain, is in blocked.

    Suffix semantics per domain label: 'fool.com' blocks 'www.fool.com'
    and 'm.fool.com' but not 'notfool.com'.
    """
    if not blocked:
        return False
    return any(c in blocked for c in _candidate_domains(_bare_domain(url)))

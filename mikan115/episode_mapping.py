"""Exact episode mapping helpers.

Episode metadata from different providers must never be joined by a title
similarity heuristic.  This module keeps the small amount of deterministic
logic shared by the catalogue and the durable mapping store:

* an explicit provider id pair wins;
* otherwise a season and episode number can be joined only when both sides
  carry the same verified season, and matching air dates are required when
  either side provides a date;
* an unmatched row is retained instead of being silently re-numbered.

The functions are deliberately independent of HTTP and credentials, which
also makes them safe to exercise with offline seed data.
"""

from __future__ import annotations

import datetime
from typing import Any, Iterable


def positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def season_number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def verified_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return None
    return value if len(value) == 10 else None


def normalize(row: dict[str, Any], *, season: int | None = None) -> dict[str, Any] | None:
    """Return a safe episode row, inferring only the already selected season."""
    if not isinstance(row, dict):
        return None
    number = positive_int(row.get("episode_number"))
    if number is None:
        return None
    row_season = season_number(row.get("season_number"))
    if row_season is None and season is not None:
        row_season = season
    if season is not None and row_season != season:
        return None
    value = dict(row)
    value["episode_number"] = number
    if row_season is not None:
        value["season_number"] = row_season
    date = verified_date(value.get("air_date"))
    if date:
        value["air_date"] = date
    elif "air_date" in value:
        value["air_date"] = None
    return value


def _explicit_key(row: dict[str, Any]) -> tuple[str, str] | None:
    """Return a provider-id pair if an upstream mapping made one explicit."""
    bangumi = row.get("bangumi_episode_id") or row.get("subject_episode_id")
    tmdb = row.get("tmdb_episode_id") or row.get("episode_id")
    if bangumi is not None and tmdb is not None and str(bangumi).isdigit() and str(tmdb).isdigit():
        return str(bangumi), str(tmdb)
    return None


def can_join(left: dict[str, Any], right: dict[str, Any], *, season: int | None = None) -> bool:
    """Check a deterministic cross-provider episode relation."""
    left = normalize(left, season=season)
    right = normalize(right, season=season)
    if not left or not right:
        return False
    pair_left, pair_right = _explicit_key(left), _explicit_key(right)
    if pair_left and pair_right:
        return pair_left == pair_right
    left_season, right_season = left.get("season_number"), right.get("season_number")
    if left_season is None or right_season is None or left_season != right_season:
        return False
    if left.get("episode_number") != right.get("episode_number"):
        return False
    left_date, right_date = verified_date(left.get("air_date")), verified_date(right.get("air_date"))
    # Work and season scope alone do not prove episode numbering aligns.
    return bool(left_date and right_date and left_date == right_date)


def merge(primary: Iterable[dict[str, Any]], secondary: Iterable[dict[str, Any]], *, season: int | None = None) -> list[dict[str, Any]]:
    """Merge exact rows, preserving primary fields such as TMDB still paths."""
    first = [row for item in primary if (row := normalize(item, season=season))]
    second = [row for item in secondary if (row := normalize(item, season=season))]
    result = list(first)
    for candidate in second:
        match = next((index for index, existing in enumerate(result) if can_join(existing, candidate, season=season)), None)
        if match is None:
            result.append(candidate)
            continue
        # A non-empty primary value is preferred.  Bangumi text can still fill
        # a missing title/overview without ever replacing a verified image.
        merged = dict(result[match])
        for key, value in candidate.items():
            if key not in merged or merged.get(key) in (None, "", []):
                merged[key] = value
        result[match] = merged
    return sorted(result, key=lambda row: (row.get("episode_number", 0), row.get("air_date") or ""))


def mapping_record(work_id: str, bangumi_subject_id: str, bangumi_episode: dict[str, Any], tmdb: dict[str, Any], *, source: str = "exact", confidence: str = "verified", manual: bool = False) -> dict[str, Any] | None:
    """Build the durable record only for an exact, already-associated pair."""
    bnum = positive_int(bangumi_episode.get("episode_number"))
    tnum = positive_int(tmdb.get("episode_number"))
    tseason = season_number(tmdb.get("season_number"))
    if not work_id or not str(bangumi_subject_id).isdigit() or bnum is None or tnum is None or tseason is None:
        return None
    if bnum != tnum:
        return None
    bdate, tdate = verified_date(bangumi_episode.get("air_date")), verified_date(tmdb.get("air_date"))
    if bdate and tdate and bdate != tdate:
        return None
    return {
        "work_id": str(work_id),
        "bangumi_subject_id": str(bangumi_subject_id),
        "bangumi_episode_id": str(bangumi_episode.get("id") or "") if str(bangumi_episode.get("id") or "").isdigit() else "",
        "bangumi_episode_number": bnum,
        "tmdb_id": str(tmdb.get("tmdb_id") or tmdb.get("series_id") or "") if str(tmdb.get("tmdb_id") or tmdb.get("series_id") or "").isdigit() else "",
        "tmdb_season_number": tseason,
        "tmdb_episode_number": tnum,
        "source": source,
        "confidence": confidence,
        "manual": 1 if manual else 0,
    }

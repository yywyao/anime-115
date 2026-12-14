"""Offline, public-only mapping assistance, separate from legacy cross references.

No model/API is configured or contacted. Ranking is advisory: only an exact
public ID crosswalk plus matching season metadata can authorize a sidecar entry.
Inputs are operator-supplied public snapshots, not live-source verification.
Run ``python tools/public_mapping.py --help`` for the resumable offline workflow.
"""
import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
from urllib.parse import urlsplit


VERSION = 1
SOURCES = {'mikan', 'garden'}
PROVIDERS = {'bangumi', 'anilist', 'mal'}  # TMDB show IDs are not season IDs.
REFERENCE_PREFIXES = (
    'https://raw.githubusercontent.com/bangumi-data/bangumi-data/',
    'https://raw.githubusercontent.com/Rhilip/BangumiExtLinker/',
    'https://raw.githubusercontent.com/Fribb/anime-lists/',
)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(_dump(value).encode('utf-8')).hexdigest()


class PublicEvidence:
    """Explicitly trusted local public snapshots, independent from candidate JSON.

    The operator must independently obtain/review these public snapshots. An
    embedded candidate URL/hash never adds a trusted record. This offline index
    establishes local membership, not authenticity of a remote server.
    """
    def __init__(self, snapshots=()):
        self.records = {}
        revisions = {}
        for url, raw in snapshots:
            if not isinstance(url, str) or not url.startswith(REFERENCE_PREFIXES):
                raise ValueError('Unsupported public snapshot provenance')
            parsed = urlsplit(url)
            if parsed.query or parsed.fragment or parsed.username or parsed.password:
                raise ValueError('Invalid public snapshot provenance')
            if len(raw) > 70 * 1024 * 1024:
                raise ValueError('Public snapshot exceeds size limit')
            payload = json.loads(raw)
            rows = payload if isinstance(payload, list) else payload.get('items', [])
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError('Public snapshot must contain public record rows')
            revisions[url] = hashlib.sha256(raw).hexdigest()
            for row in rows:
                self.records[(url, digest(row))] = row
        self.revision = digest(revisions)


def _id(value):
    return str(value) if re.fullmatch(r'[1-9]\d{0,11}', str(value)) else ''


def _title(value):
    return ''.join(c for c in unicodedata.normalize('NFKC', str(value)).casefold()
                   if unicodedata.category(c)[0] in {'L', 'N'})


def _month(row):
    for field in ('air_date', 'first_air_date', 'start_date', 'begin'):
        value = str(row.get(field) or '')
        if re.match(r'^\d{4}-\d{2}', value):
            try:
                datetime.date(int(value[:4]), int(value[5:7]), 1)
                return value[:7]
            except ValueError:
                pass
    return ''


def _format(row):
    value = str(row.get('format') or row.get('media_type') or '').upper()
    return {'FILM': 'MOVIE', 'TV_SHORT': 'TV_SHORT', 'SERIES': 'TV'}.get(value, value)


def _episodes(row):
    start = row.get('episode_start', (row.get('tmdb_mapping') or {}).get('episode_start', 1))
    end = row.get('episode_end', (row.get('tmdb_mapping') or {}).get('episode_end'))
    count = row.get('total_episodes') or row.get('episode_count') or row.get('season_episode_count')
    try:
        if any(isinstance(value, bool) for value in (start, end, count)):
            return None
        start = int(start)
        end = int(end) if end is not None else start + int(count) - 1
        if 0 < start <= end <= 9999:
            return [start, end]
    except (TypeError, ValueError):
        pass
    return None


def public_projection(row):
    """Allowlist only public identity facts; never persist input payloads wholesale."""
    aliases = row.get('aliases') or []
    if not isinstance(aliases, list):
        aliases = []
    titles = [row.get(field) for field in
              ('title', 'title_zh', 'title_zh_cn', 'title_original', 'title_en', 'name', 'name_cn')]
    titles += aliases
    ids = row.get('provider_ids') or {}
    return {
        'id': str(row.get('canonical_id') or row.get('id') or '')[:200],
        'titles': sorted({_title(value) for value in titles if isinstance(value, str) and value})[:80],
        'month': _month(row), 'year': str(row.get('year') or ''),
        'quarter': str(row.get('release_season') or ''), 'format': _format(row),
        'episodes': _episodes(row),
        'provider_ids': {p: _id(ids.get(p)) for p in sorted(PROVIDERS) if _id(ids.get(p))},
        'tmdb_season': (row.get('tmdb_mapping') or {}).get('season', row.get('tmdb_season')),
    }


def fingerprint(work):
    return digest(public_projection(work))


def existing_mapping(work, source):
    if source == 'mikan':
        return _id(work.get('mikan_id') or work.get('mikanBangumiId'))
    if source == 'garden':
        return _id((work.get('provider_ids') or {}).get('bangumi'))
    return ''


def _source_link(source, ident, value):
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    if source == 'mikan':
        return parsed.netloc in {'mikanani.me', 'mikanime.tv'} and parsed.path == '/Home/Bangumi/' + ident
    return parsed.netloc in {'animes.garden', 'api.animes.garden'} and parsed.path in {
        '/anime/' + ident, '/subject/' + ident, '/resources/subject/' + ident}


def _evidence(work, candidate, evidence_index):
    """Require a checksum-pinned public crosswalk carrying BOTH source and exact work ID.

    A title, a model score, a 'verified' boolean, or an ID copied only onto the
    candidate is insufficient. The operator supplies the independent public row
    and its provenance; this offline command does not attest remote authenticity.
    """
    if not isinstance(evidence_index, PublicEvidence):
        return None
    source, ident = candidate['source'], candidate['source_id']
    for item in candidate.get('evidence') or []:
        if not isinstance(item, dict):
            continue
        record = item.get('record')
        url = item.get('url', '')
        if not isinstance(record, dict) or not isinstance(url, str) or not url.startswith(REFERENCE_PREFIXES):
            continue
        parsed = urlsplit(url)
        if parsed.query or parsed.fragment or parsed.username or parsed.password or len(url) > 1024:
            continue
        if item.get('sha256') != digest(record):
            continue
        if evidence_index.records.get((url, item['sha256'])) != record:
            continue
        if str((record.get('source_ids') or {}).get(source) or '') != ident:
            continue
        ids = record.get('provider_ids') or {}
        if not any(ids.get(p) and str(ids[p]) == value for p, value in work['provider_ids'].items()):
            continue
        if any(ids.get(p) and str(ids[p]) != value for p, value in work['provider_ids'].items()):
            continue
        # Persist only the public proof reference, never arbitrary supplied content.
        return {'url': url, 'sha256': item['sha256']}
    return None


def assess(work, candidates, source, *, evidence_index=None):
    """Rank supplied public candidates; deterministic ranking is the offline AI fallback.

    Candidates: source, source_id, source_url, public work fields, and evidence
    [{url, sha256, record:{provider_ids,source_ids}}]. A local model may suggest
    this input list, but its rank/confidence never bypasses these gates.
    """
    if source not in SOURCES:
        raise ValueError('Unsupported public source')
    projected = public_projection(work)
    if existing_mapping(work, source):
        return {'status': 'existing', 'source_id': existing_mapping(work, source), 'ranked': []}
    if work.get('tmdb_link_conflict') or (work.get('tmdb_mapping') or {}).get('status') == 'multiple_works':
        return {'status': 'pending', 'source_id': '', 'ranked': [], 'reason': 'existing_identity_conflict'}
    ranked = []
    for candidate in candidates:
        if candidate.get('source') != source:
            continue
        ident = _id(candidate.get('source_id'))
        if not ident:
            continue
        row = public_projection(candidate)
        reasons, score = [], 0
        exact_title = bool(set(projected['titles']) & set(row['titles']))
        if exact_title:
            score += 35
        else:
            reasons.append('title_not_exact')
        if not projected['month'] or projected['month'] != row['month']:
            reasons.append('premiere_month_missing_or_different')
        else:
            score += 20
        if not projected['format'] or projected['format'] not in {'TV', 'TV_SHORT', 'OVA', 'ONA', 'MOVIE', 'SPECIAL'} or projected['format'] != row['format']:
            reasons.append('format_missing_or_different')
        else:
            score += 10
        if projected['episodes'] is None or projected['episodes'] != row['episodes']:
            reasons.append('episode_range_missing_or_different')
        else:
            score += 10
        for field in ('tmdb_season', 'quarter', 'year'):
            if projected[field] and row[field] and projected[field] != row[field]:
                reasons.append(field + '_conflict')
        if any(row['provider_ids'].get(p) and row['provider_ids'][p] != ident
               for p, ident in projected['provider_ids'].items()):
            reasons.append('public_id_conflict')
        proof = _evidence(projected, {**candidate, 'source_id': ident}, evidence_index)
        if proof:
            score += 25
        else:
            reasons.append('independent_public_crosswalk_missing')
        if not _source_link(source, ident, candidate.get('source_url')):
            reasons.append('source_link_missing_or_different')
        ranked.append({'source_id': ident, 'score': score, 'reasons': reasons,
                       'proof': proof, 'facts': row})
    ranked.sort(key=lambda row: (-row['score'], row['source_id'], digest(row)))
    # Conflicting duplicates for one source are also ambiguous, never last-write-wins.
    unique = {digest(row): row for row in ranked}
    ranked = list(unique.values())
    accepted = [row for row in ranked if not row['reasons'] and row['score'] == 100]
    plausible = {row['source_id'] for row in ranked
                 if row['score'] >= 75 and not any(reason.endswith('_conflict') for reason in row['reasons'])}
    if len(accepted) == 1 and len(plausible) == 1:
        return {'status': 'accepted', 'source_id': accepted[0]['source_id'], 'ranked': ranked}
    return {'status': 'pending', 'source_id': '', 'ranked': ranked}


class PublicMappingSidecar:
    """Independent SQLite checkpoint; never writes the application catalogue.

    Single offline writer. Readers use mode=ro, including from catalog.py. Missing
    files produce no mapping. No database is created by a readonly lookup.
    """
    def __init__(self, path, *, readonly=True):
        self.path = Path(path).resolve()
        self.readonly = readonly
        self.db = None
        if readonly:
            if self.path.is_file():
                self.db = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=0)
        else:
            self.db = sqlite3.connect(self.path, timeout=0)
            self.db.execute('''CREATE TABLE IF NOT EXISTS public_mappings (
                work_id TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
                input_digest TEXT NOT NULL, status TEXT NOT NULL, source_id TEXT NOT NULL,
                result TEXT NOT NULL, PRIMARY KEY(work_id,source))''')
            self.db.commit()

    def close(self):
        if self.db:
            self.db.close()
            self.db = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def lookup(self, work, source):
        """Return only an ADDITION; caller must retain legacy mapping priority."""
        if (source not in SOURCES or existing_mapping(work, source) or not self.db
                or work.get('tmdb_link_conflict') or (work.get('tmdb_mapping') or {}).get('status') == 'multiple_works'):
            return ''
        try:
            row = self.db.execute('SELECT fingerprint,status,source_id FROM public_mappings WHERE work_id=? AND source=?',
                                  (public_projection(work)['id'], source)).fetchone()
        except sqlite3.DatabaseError:
            return ''
        return _id(row[2]) if row and row[0] == fingerprint(work) and row[1] == 'accepted' else ''

    def process(self, work, candidates, source, *, evidence_index=None):
        if self.readonly:
            raise ValueError('Readonly sidecar')
        wid = public_projection(work)['id']
        if not wid:
            raise ValueError('Public work ID is required')
        stamp = digest({'version': VERSION, 'work': public_projection(work),
                        'existing': existing_mapping(work, source), 'candidates': candidates, 'source': source,
                        'evidence_revision': evidence_index.revision if evidence_index else None})
        old = self.db.execute('SELECT input_digest,status,source_id,result FROM public_mappings WHERE work_id=? AND source=?',
                              (wid, source)).fetchone()
        if old and old[0] == stamp:
            return {**json.loads(old[3]), 'resumed': True}
        result = assess(work, candidates, source, evidence_index=evidence_index)
        # An old accepted identity is immutable. Changed/ambiguous evidence is
        # retained for review and disables lookup instead of silently remapping.
        if old and old[2] and result['source_id'] != old[2]:
            result = {**result, 'status': 'pending', 'source_id': old[2], 'reason': 'existing_sidecar_not_overwritten'}
        # Store only allowlisted public assessment, not the raw candidates/input.
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO public_mappings VALUES(?,?,?,?,?,?,?)',
                            (wid, source, fingerprint(work), stamp, result['status'], result['source_id'], _dump(result)))
        return {**result, 'resumed': False}


def _apply_one(work, sidecar):
    if work.get('tmdb_link_conflict') or (work.get('tmdb_mapping') or {}).get('status') == 'multiple_works':
        return work
    mikan = sidecar.lookup(work, 'mikan') if not (work.get('mikan_id') or work.get('mikanBangumiId')) else ''
    garden = sidecar.lookup(work, 'garden') if not (work.get('provider_ids') or {}).get('bangumi') else ''
    if not mikan and not garden:
        return work
    result = dict(work)
    if mikan:
        result['mikan_id'] = mikan
    if garden:
        result['provider_ids'] = {**(work.get('provider_ids') or {}), 'bangumi': garden}
    return result


def apply_public_mapping(work, path):
    """Read-only optional additions after legacy mapping; fail open for browsing.

    No old value or conflicted identity is overwritten. A corrupt/missing sidecar
    returns the exact input object. One projection/fingerprint is shared by the
    two lookups, so supplementing the first field cannot invalidate the second.
    """
    try:
        with PublicMappingSidecar(path) as sidecar:
            return _apply_one(work, sidecar)
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.DatabaseError):
        return work


def apply_public_mappings(works, path):
    """One zero-wait read-only connection for a complete catalogue batch."""
    rows = list(works)
    try:
        with PublicMappingSidecar(path) as sidecar:
            if not sidecar.db:
                return rows
            return [_apply_one(work, sidecar) for work in rows]
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.DatabaseError):
        return rows

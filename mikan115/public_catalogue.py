"""Conservative, offline catalogue completion from the public bangumi-data feed.

No titles establish identity and no resource/image availability is required.
The normal PublicFeeds updater supplies this data; this module never networks.
"""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import re


JOB = 'public-catalogue:bangumi-data:v1'
FORMATS = {'tv': 'TV', 'tv_short': 'TV_SHORT', 'web': 'ONA', 'ova': 'OVA',
           'movie': 'MOVIE', 'special': 'SPECIAL'}
PROVIDERS = {'bangumi': 'bangumi', 'aniList': 'anilist', 'mal': 'mal'}


def _identifier(value):
    if isinstance(value, bool):return ''
    value = str(value or '')
    return str(int(value)) if re.fullmatch(r'[0-9]{1,15}', value) and int(value) > 0 else ''


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _date(value):
    value = _text(value)[:10]
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):return ''
    try:return datetime.date.fromisoformat(value).isoformat()
    except ValueError:return ''


def _work_ids(work):
    raw = work.get('provider_ids')
    ids = {str(key).lower(): _identifier(value) for key, value in raw.items()} if isinstance(raw, dict) else {}
    match = re.fullmatch(r'public:bangumi:([0-9]+)', str(work.get('id') or ''))
    if match:
        bid = _identifier(match[1])
        if ids.get('bangumi') and ids['bangumi'] != bid:return {}
        ids['bangumi'] = bid
    return {key: value for key, value in ids.items() if value}


def _record(item, first, last):
    if not isinstance(item, dict) or item.get('lang') != 'ja':return None
    media_format = FORMATS.get(_text(item.get('type')))
    date = _date(item.get('begin'))
    title = _text(item.get('title'))
    sites = item.get('sites')
    if not media_format or not date or not first <= int(date[:4]) <= last or not title or not isinstance(sites, list):return None
    values = {}
    for site in sites:
        if not isinstance(site, dict):continue
        provider = PROVIDERS.get(_text(site.get('site')))
        ident = _identifier(site.get('id'))
        if provider and ident:values.setdefault(provider, set()).add(ident)
    if any(len(ids) != 1 for ids in values.values()) or 'bangumi' not in values:return None
    ids = {provider: next(iter(values)) for provider, values in values.items()}
    translations = item.get('titleTranslate')
    translations = translations if isinstance(translations, dict) else {}
    hans = translations.get('zh-Hans') or []
    hans = list(dict.fromkeys(_text(value) for value in (hans if isinstance(hans, list) else [hans]) if _text(value)))
    aliases = [title]
    for names in translations.values():
        aliases.extend(_text(value) for value in (names if isinstance(names, list) else [names]) if _text(value))
    fields = {'title': next(iter(hans), title), 'title_original': title,
              'air_date': date, 'year': int(date[:4]),
              'release_season': ['冬', '春', '夏', '秋'][(int(date[5:7])-1)//3],
              'format': media_format, 'media_type': 'movie' if media_format == 'MOVIE' else 'series',
              'original_language': 'ja'}
    if len(hans) == 1:fields['title_zh_cn'] = hans[0]
    # Language is not production-country evidence. Do not invent JP from lang.
    country = item.get('country_of_origin') or item.get('origin_country')
    countries = country if isinstance(country, list) else [country]
    countries = list(dict.fromkeys(_text(value).upper() for value in countries if _text(value)))
    if countries:
        if any(value not in {'JP', 'JPN', 'JAPAN', '日本'} for value in countries):return None
        fields['origin_country'] = 'JP'
    return {'ids': ids, 'fields': fields, 'aliases': list(dict.fromkeys(aliases))[:80]}


def merge_public_catalogue(works, feed, *, first=2000, last=None, source_version=''):
    """Return changed/new public rows and counts without mutating inputs.

    Only an unambiguous exact BGM ID fills an existing row. An auxiliary ID
    already owned by any other row blocks insertion; it never guesses a bridge.
    Missing, malformed, partial and empty inputs cannot remove existing rows.
    """
    if not isinstance(feed, dict) or not isinstance(feed.get('items'), list):
        raise ValueError('Invalid public catalogue schema')
    if not isinstance(works, list) or any(not isinstance(work, dict) for work in works):
        raise ValueError('Invalid existing catalogue schema')
    last = last if last is not None else datetime.date.today().year + 1
    stats = {'source': 'bangumi-data', 'source_version': source_version, 'input_rows': len(feed['items']),
             'eligible': 0, 'added': 0, 'updated': 0, 'conflicts': 0, 'skipped': 0,
             'before': len(works), 'after': len(works), 'first': first, 'last': last}
    index = {}
    by_work_id = {str(work.get('id')) for work in works if work.get('id')}
    for position, work in enumerate(works):
        for pair in _work_ids(work).items():index.setdefault(pair, set()).add(position)
    records = {}
    for item in feed['items']:
        record = _record(item, first, last)
        if record is None:stats['skipped'] += 1;continue
        stats['eligible'] += 1
        records.setdefault(record['ids']['bangumi'], []).append(record)
    # A provider pointing to two seasons in this feed is not a safe merge key.
    owners = {}
    for bid, rows in records.items():
        for row in rows:
            for pair in row['ids'].items():owners.setdefault(pair, set()).add(bid)
    changed = []
    for bid, rows in records.items():
        record = rows[0]
        if any(row != record for row in rows[1:]) or any(len(owners[pair]) > 1 for pair in record['ids'].items()):
            stats['conflicts'] += 1;continue
        matches = index.get(('bangumi', bid), set())
        if len(matches) > 1:stats['conflicts'] += 1;continue
        if matches:
            position = next(iter(matches));original = works[position]
            old_ids = _work_ids(original)
            if any(old_ids.get(provider) and old_ids[provider] != ident for provider, ident in record['ids'].items()):
                stats['conflicts'] += 1;continue
            facts = record['fields']
            if ((_date(original.get('air_date')) and _date(original['air_date']) != facts['air_date'])
                    or (original.get('year') and str(original['year']) != str(facts['year']))
                    or (original.get('release_season') and original['release_season'] != facts['release_season'])
                    or (original.get('format') and str(original['format']).upper() != facts['format'])
                    or (original.get('media_type') in {'movie', 'series', 'tv'}
                        and (original['media_type'] == 'movie') != (facts['media_type'] == 'movie'))):
                stats['conflicts'] += 1;continue
            out = dict(original)
            filled = []
            for key, value in facts.items():
                if original.get(key) in (None, '', []):out[key] = value;filled.append(key)
            if not filled:continue
            # No existing provider/resource IDs, aliases, dates or ratings replaced.
            evidence = original.get('public_catalogue_evidence')
            evidence = dict(evidence) if isinstance(evidence, dict) else {}
            evidence.update({key: {'source': 'bangumi-data', 'bangumi_id': bid,
                                   'source_version': source_version} for key in filled})
            out['public_catalogue_evidence'] = evidence
            changed.append(out);stats['updated'] += 1
        else:
            wid = 'public:bangumi:' + bid
            if wid in by_work_id or any(index.get(pair) for pair in record['ids'].items()):
                stats['conflicts'] += 1;continue
            out = {'id': wid, 'canonical_id': wid, **record['fields'],
                   'provider_ids': dict(record['ids']), 'aliases': record['aliases'],
                   'public_catalogue_evidence': {key: {'source': 'bangumi-data', 'bangumi_id': bid,
                        'source_version': source_version} for key in record['fields']}}
            changed.append(out);stats['added'] += 1
            by_work_id.add(wid)
    stats['after'] += stats['added']
    return {'changed_works': changed, 'stats': stats}


def apply_public_catalogue(catalog, feed, *, source_version='', first=2000, last=None):
    """Apply a validated cached feed via Catalog's normal persistence boundary."""
    result = merge_public_catalogue(catalog.all_works(), feed, first=first, last=last,
                                    source_version=source_version)
    if result['changed_works']:catalog.save_works(result['changed_works'])
    return result['stats']


def main():
    parser = argparse.ArgumentParser(description='Plan public catalogue completion offline (no network or database access).')
    parser.add_argument('--feed', type=Path, required=True, help='Existing public bgdata.json')
    parser.add_argument('--works', type=Path, help='Optional JSON array of public catalogue rows')
    parser.add_argument('--output', type=Path, required=True, help='New JSON plan file; never overwrite an existing file')
    parser.add_argument('--first', type=int, default=2000)
    parser.add_argument('--last', type=int)
    args = parser.parse_args()
    raw = args.feed.read_bytes()
    works = json.loads(args.works.read_bytes()) if args.works else []
    result = merge_public_catalogue(works, json.loads(raw), first=args.first, last=args.last,
                                    source_version=hashlib.sha256(raw).hexdigest())
    with args.output.open('x', encoding='utf-8') as target:
        json.dump(result, target, ensure_ascii=False, separators=(',', ':'))
    print(json.dumps(result['stats'], ensure_ascii=False))


if __name__ == '__main__':main()

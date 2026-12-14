"""Resumable OFFLINE public mapping review; no network/model/account access.

Inputs are explicit JSON arrays of public work records and public candidates.
Use an independent new sidecar path. Original catalogues are never changed.
Candidate schema is documented by mikan115.public_mapping.assess. Only explicit,
checksum-pinned public crosswalk evidence can accept an unambiguous candidate.
Do not use unreviewed temporary repair libraries as input.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mikan115.public_mapping import PublicEvidence, PublicMappingSidecar


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--works', type=Path, required=True, help='Public works JSON array')
    parser.add_argument('--candidates', type=Path, required=True, help='Public candidates JSON array (optional work_id scopes candidates)')
    parser.add_argument('--sidecar', type=Path, required=True, help='Independent output SQLite path')
    parser.add_argument('--source', choices=('mikan', 'garden', 'all'), default='all')
    parser.add_argument('--limit', type=int, default=100, help='Maximum changed work/source pairs per run; rerun to resume')
    parser.add_argument('--public-snapshot', action='append', default=[], metavar='PUBLIC_URL=LOCAL_FILE',
                        help='Independently obtained public crosswalk snapshot; repeatable. Without this, ranking stays pending.')
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error('--limit must be positive')
    if args.sidecar.resolve() in {args.works.resolve(), args.candidates.resolve()}:
        parser.error('Sidecar must differ from public input paths')
    works = json.loads(args.works.read_text(encoding='utf-8-sig'))
    candidates = json.loads(args.candidates.read_text(encoding='utf-8-sig'))
    if not all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows) for rows in (works, candidates)):
        parser.error('Inputs must be JSON arrays of public records')
    snapshots = []
    for value in args.public_snapshot:
        url, separator, filename = value.partition('=')
        if not separator:
            parser.error('--public-snapshot requires PUBLIC_URL=LOCAL_FILE')
        snapshot = Path(filename)
        if snapshot.resolve() in {args.works.resolve(), args.candidates.resolve(), args.sidecar.resolve()}:
            parser.error('Public snapshot must be independent from candidates, works and sidecar')
        if snapshot.stat().st_size > 70 * 1024 * 1024:
            parser.error('Public snapshot exceeds size limit')
        snapshots.append((url, snapshot.read_bytes()))
    evidence_index = PublicEvidence(snapshots)
    summary = {'accepted': 0, 'pending': 0, 'existing': 0, 'resumed': 0, 'processed': 0}
    with PublicMappingSidecar(args.sidecar, readonly=False) as sidecar:
        for work in works:
            wid = str(work.get('canonical_id') or work.get('id') or '')
            scoped = [row for row in candidates if not row.get('work_id') or row['work_id'] == wid]
            for source in ('mikan', 'garden') if args.source == 'all' else (args.source,):
                result = sidecar.process(work, [row for row in scoped if row.get('source') == source], source,
                                         evidence_index=evidence_index)
                if result['resumed']:
                    summary['resumed'] += 1
                else:
                    summary['processed'] += 1
                    summary[result['status']] += 1
                if summary['processed'] >= args.limit:
                    print(json.dumps(summary, sort_keys=True))
                    return 0
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

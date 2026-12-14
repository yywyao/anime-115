"""Import a checked Bangumi Archive date slice into an explicitly selected data directory."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys
from zipfile import BadZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mikan115.calendar_archive import load_archive
from mikan115.store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--first-day', type=date.fromisoformat, required=True)
    parser.add_argument('--last-day-exclusive', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
        result = load_archive(Store(args.data_dir), args.archive, manifest, args.first_day, args.last_day_exclusive)
    except (BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f'Bangumi 归档导入失败 ({type(error).__name__})\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()

"""Run the standard public workers without starting private transfer workers."""
import argparse
import json
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mikan115.config import Config
from mikan115.server import Application
from mikan115.catalog_background import DAILY_PROGRESS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status','pause','resume','run'))
    parser.add_argument('--seconds', type=int, default=0, help='Zero runs until interrupted')
    parser.add_argument('--only', choices=('all','previews','catalog'), default='all')
    args = parser.parse_args()
    config = Config.from_env()
    if args.seconds < 0 or not (config.data/'mikan115.sqlite').is_file():
        parser.error('Set MIKAN_DATA_DIR to an initialized instance and use nonnegative seconds.')
    if args.action == 'run' and not config.catalog_auto_update:
        parser.error('Catalog auto-update is disabled in this instance.')
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    from mikan115.supervisor import runtime_lock
    home = config.data/'updates'
    home.mkdir(exist_ok=True)
    with runtime_lock(home/'worker.lock'):
        run(config, args, stop)


def run(config, args, stop):
    app = Application(config)
    try:
        cache = app.batch.resource_finder.preview_cache
        if args.action in ('pause','resume'):
            cache.set_paused(args.action=='pause')
        if args.action=='run':
            if args.only!='catalog':
                app.start_public_previews()
            if args.only!='previews':
                app.catalog.start_updates(app.release_calendar.refresh_scheduled)
            stop.wait(args.seconds or None)
        print(json.dumps({'previews':cache.status(),
                          'increment':json.loads(app.store.setting(DAILY_PROGRESS,'{}'))},
                         ensure_ascii=True,sort_keys=True))
    finally:
        app.close()


if __name__ == '__main__':
    main()

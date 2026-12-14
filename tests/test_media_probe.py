import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from mikan115.errors import AppError
from mikan115.media_probe import MediaProbe
from mikan115.store import Store


class _Result:
    returncode = 0
    stdout = json.dumps({'format': {'format_name': 'matroska'}, 'streams': [
        {'codec_type': 'video', 'codec_name': 'h264', 'width': 1920, 'height': 1080, 'bits_per_raw_sample': 10},
        {'codec_type': 'audio', 'codec_name': 'aac', 'channels': 2},
        {'codec_type': 'subtitle', 'codec_name': 'ass', 'tags': {'language': 'jpn', 'title': '日本語'}, 'disposition': {'default': 1, 'forced': 0}},
    ]}).encode()
    stderr = b''


class MediaProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'data')
        self.library = self.root / 'data' / 'library'
        self.library.mkdir()
        self.video = self.library / 'sample.mkv'
        self.video.write_bytes(b'video')
        self.probe = MediaProbe(self.store, self.library)

    def tearDown(self):
        self.temp.cleanup()

    def test_filename_and_measured_streams_are_independent(self):
        from mikan115.library import Library
        Library(self.store,SimpleNamespace())
        with self.store.transaction() as db:
            db.execute("""INSERT INTO library_tasks
                (id,transfer_id,owner_user_id,status,root_path,metadata,expected_episodes,episodes,missing_episodes,created_at,updated_at)
                VALUES ('task','transfer',1,'COMPLETE','','{}','[]','[]','[]',0,0)""")
            db.execute("INSERT INTO library_items VALUES ('item','task','file','Show [720p][CHS].mkv',5,?,'COMPLETE','')",(str(self.video),))
        def read():return self.probe.results('task')['items'][0]
        self.assertEqual((read()['status'],read()['payload']),('UNKNOWN',{}))
        with patch('mikan115.media_probe._run_bounded',return_value=(0,_Result.stdout,_Result.stderr)):
            self.probe.probe_task('task')
        row=read()
        self.assertEqual((row['declared']['resolution'],row['declared']['version']),('720p','chs'))
        self.assertEqual((row['payload']['streams'][0]['height'],row['payload']['streams'][2]['language']),(1080,'jpn'))
        with self.store.transaction() as db:
            db.execute("UPDATE library_items SET target_path='different.mkv' WHERE id='item'")
        self.assertEqual((read()['status'],read()['payload']),('UNKNOWN',{}))

    def test_probe_uses_fixed_local_arguments_and_normalizes_streams(self):
        with patch('mikan115.media_probe._run_bounded', return_value=(0, _Result.stdout, _Result.stderr)) as run:
            result = self.probe.probe(self.video)
        self.assertEqual(result['streams'][0]['width'], 1920)
        self.assertEqual(result['streams'][0]['bit_depth'], 10)
        self.assertEqual(result['streams'][2]['language'], 'jpn')
        self.assertEqual(result['streams'][2]['disposition']['default'], True)
        args = run.call_args.args[0]
        self.assertEqual(args[0], 'ffprobe')
        self.assertIn('-format_whitelist', args)
        self.assertIn('-protocol_whitelist', args)

    def test_probe_rejects_outside_files(self):
        with self.assertRaises(AppError) as error:
            self.probe.probe(self.root / 'outside.mkv')
        self.assertEqual(error.exception.code, 'MEDIA_PROBE_PATH_INVALID')

    def test_status_does_not_execute_or_expose_configuration(self):
        with patch('mikan115.media_probe.shutil.which', return_value='/usr/bin/ffprobe') as which:
            status = self.probe.status()
        which.assert_called_once_with('ffprobe')
        self.assertEqual(status['configured'], True)
        self.assertEqual(status['available'], True)
        self.assertNotIn('path', status)

    def test_probe_maps_process_start_failure_to_provider_error(self):
        with patch('mikan115.media_probe._run_bounded', side_effect=PermissionError):
            with self.assertRaises(AppError) as error:
                self.probe.probe(self.video)
        self.assertEqual(error.exception.code, 'FFPROBE_UNAVAILABLE')

    def test_probe_discards_oversized_output(self):
        with patch('mikan115.media_probe._run_bounded', side_effect=OverflowError):
            with self.assertRaises(AppError) as error:
                self.probe.probe(self.video)
        self.assertEqual(error.exception.code, 'MEDIA_PROBE_OUTPUT_LIMIT')

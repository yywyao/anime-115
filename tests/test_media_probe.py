import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mikan115.errors import AppError
from mikan115.media_probe import MediaProbe
from mikan115.store import Store


class _Result:
    returncode = 0
    stdout = json.dumps({'format': {'format_name': 'matroska'}, 'streams': [
        {'codec_type': 'video', 'codec_name': 'h264', 'width': 1920, 'height': 1080},
        {'codec_type': 'audio', 'codec_name': 'aac', 'channels': 2},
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

    def test_probe_uses_fixed_local_arguments_and_normalizes_streams(self):
        with patch('mikan115.media_probe.subprocess.run', return_value=_Result()) as run:
            result = self.probe.probe(self.video)
        self.assertEqual(result['streams'][0]['width'], 1920)
        args = run.call_args.args[0]
        self.assertEqual(args[0], 'ffprobe')
        self.assertFalse(run.call_args.kwargs['shell'])

    def test_probe_rejects_outside_files(self):
        with self.assertRaises(AppError) as error:
            self.probe.probe(self.root / 'outside.mkv')
        self.assertEqual(error.exception.code, 'MEDIA_PROBE_PATH_INVALID')

"""Boundary and extraction regressions for the verified WAE layout."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
import wave

from icl_tool import _crc16_ansi
from wae_tool import PCM_PROFILE, WaeError, inspect, main, rebuild_sample, unpack_wavs


def sample():
    data = bytearray(4096)
    data[:6] = b'DGUS_2'
    data[12] = 3
    struct.pack_into('>H', data, 13, 2)
    for identifier, pcm in ((1, b'\x01\x00\xff\xff\x00\x00'), (100, b'\x02\x00\x00\x00')):
        struct.pack_into('>II', data, 16 + identifier * 8, len(data), len(pcm))
        data.extend(pcm)
        data.extend(bytes((-len(data)) % 4096))
    struct.pack_into('>I', data, 8, len(data) - 8)
    struct.pack_into('<H', data, 6, _crc16_ansi(data[8:]))
    return bytes(data)


def edited(data, offset, payload):
    result = bytearray(data)
    result[offset:offset + len(payload)] = payload
    struct.pack_into('<H', result, 6, _crc16_ansi(result[8:]))
    return bytes(result)


class WaeTests(unittest.TestCase):
    def test_sparse_count_crc_and_byte_reconstruction(self):
        data = sample()
        info = inspect(data)
        self.assertEqual(info['segment_count'], 2)
        self.assertEqual(info['highest_audio_id'], 100)
        self.assertEqual([row['id'] for row in info['entries']], [1, 100])
        self.assertTrue(info['canonical_4096_layout'])
        self.assertEqual(rebuild_sample(data), data)

    def test_export_wavs_preserves_all_indexed_samples(self):
        data = sample()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'new'
            result = unpack_wavs(data, output, PCM_PROFILE)
            self.assertEqual(result['wav_count'], 2)
            for entry in inspect(data)['entries']:
                with wave.open(str(output / f"{entry['id']:03}.wav"), 'rb') as audio:
                    self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()), (32000, 1, 2))
                    self.assertEqual(audio.readframes(audio.getnframes()), data[entry['offset']:entry['offset'] + entry['length']])
            with self.assertRaises(FileExistsError):
                unpack_wavs(data, output, PCM_PROFILE)

    def test_bad_crc_and_declared_length_fail(self):
        data = sample()
        corrupt = bytearray(data)
        corrupt[-1] ^= 1
        for value in (bytes(corrupt), edited(data, 8, b'\x00\x00\x00\x00')):
            with self.assertRaises(WaeError):
                inspect(value)

    def test_count_is_populated_entries_not_highest_id(self):
        with self.assertRaises(WaeError):
            inspect(edited(sample(), 13, b'\x00\x64'))

    def test_invalid_offsets_lengths_and_overlap_fail(self):
        data = sample()
        for offset, payload in (
            (24, struct.pack('>I', 16)), (24, struct.pack('>I', 4097)),
            (28, struct.pack('>I', 5)), (28, struct.pack('>I', 16384)),
            (16 + 100 * 8, struct.pack('>I', 4096)),
        ):
            with self.subTest(offset=offset, payload=payload):
                with self.assertRaises(WaeError):
                    inspect(edited(data, offset, payload))

    def test_different_magic_type_or_header_profile_fail(self):
        data = sample()
        for offset, value in ((0, b'RIFF'), (12, b'\x04'), (15, b'\x01')):
            with self.assertRaises(WaeError):
                inspect(edited(data, offset, value))

    def test_pcm_export_profile_must_be_explicit(self):
        with self.assertRaises(WaeError):
            unpack_wavs(sample(), 'unused', 'unknown')

    def test_cli_check_is_readonly_and_report_noclobber(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, report = root / '192.wae', root / 'check.json'
            data = sample()
            source.write_bytes(data)
            arguments = ['check', str(source), '--report', str(report)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(arguments), 0)
                raw = report.read_bytes()
                self.assertEqual(main(arguments), 2)
            self.assertEqual(source.read_bytes(), data)
            self.assertEqual(report.read_bytes(), raw)
            self.assertTrue(json.loads(raw)['success'])


if __name__ == '__main__':
    unittest.main()

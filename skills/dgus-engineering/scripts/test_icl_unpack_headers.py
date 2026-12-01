"""Regressions for standard JPEG export from legacy DGUS SOS padding."""
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from PIL import Image

from icl_tool import IclError, _crc16_ansi, _jpeg_layout, _pack, _parse_icl, _unpack, standard_jpeg


class UnpackHeaderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='DGUS-SOS-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        images = self.root / 'source'
        images.mkdir()
        for index in (0, 5):
            Image.new('RGB', (16, 8), (40 + index, 80, 120)).save(images / f'{index:03}.jpg', quality=85)
        self.normal = self.root / 'normal.icl'
        _pack(images, self.normal, None, None, None)
        data = bytearray(self.normal.read_bytes())
        info, _ = _parse_icl(data)
        for entry in info['entries']:
            start = entry['offset'] + 10
            layout = _jpeg_layout(bytes(data[start:start + entry['eoi_offset'] + 2]))
            self.assertGreater(layout['sos_padding'], 0)
            padding_start = start + layout['sos_offset'] + 2 + layout['standard_sos_length']
            data[padding_start:start + layout['header_length']] = bytes(layout['sos_padding'])
        struct.pack_into('<H', data, 6, _crc16_ansi(data[8:]))
        self.legacy = self.root / 'legacy.icl'
        self.legacy.write_bytes(data)

    def unpack(self, source, keep=False):
        output = self.root / ('out-' + source.stem + ('-raw' if keep else ''))
        result = _unpack(source, output, None, False, keep, False, False, False, 3)
        return result, output

    def assert_standard_images(self, source):
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        result, output = self.unpack(source)
        info, _ = _parse_icl(source.read_bytes())
        self.assertEqual(result['images'], 2)
        self.assertEqual(result['restored_headers'], 2)
        self.assertEqual(sorted(path.name for path in output.glob('*.jpg')), ['000.jpg', '005.jpg'])
        for entry in info['entries']:
            exported = (output / f"{entry['icon_id']:03}.jpg").read_bytes()
            layout = _jpeg_layout(exported)
            self.assertEqual(layout['sos_padding'], 0)
            entropy = exported[layout['header_length']:layout['eoi_offset'] + 2]
            self.assertEqual(hashlib.sha256(entropy).hexdigest(), entry['entropy_sha256'])
            with Image.open(io.BytesIO(exported)) as image:
                image.load()
                self.assertEqual(image.size, (16, 8))
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)

    def test_zero_filled_sos_exports_decodable_jpegs(self):
        self.assert_standard_images(self.legacy)

    def test_ff_filled_sos_exports_decodable_jpegs(self):
        self.assert_standard_images(self.normal)

    def test_raw_padding_mode_preserves_embedded_blocks(self):
        result, output = self.unpack(self.legacy, keep=True)
        self.assertEqual(result['restored_headers'], 0)
        data = self.legacy.read_bytes()
        info, _ = _parse_icl(data)
        for entry in info['entries']:
            start = entry['offset'] + 10
            embedded = data[start:start + entry['header_length'] + entry['payload_size']]
            self.assertEqual((output / f"{entry['icon_id']:03}.jpg").read_bytes(), embedded)

    def test_normal_library_round_trip_preserves_manifest_and_encoding(self):
        _, output = self.unpack(self.normal)
        target = self.root / 'repacked.icl'
        _pack(output, target, output / 'manifest.json', None, None)
        self.assertEqual(target.read_bytes(), self.normal.read_bytes())

    def test_bad_crc_is_rejected_before_export(self):
        data = bytearray(self.legacy.read_bytes())
        data[6] ^= 1
        corrupt = self.root / 'corrupt.icl'
        corrupt.write_bytes(data)
        output = self.root / 'bad-output'
        with self.assertRaises(IclError):
            _unpack(corrupt, output, None, False, False, False, False, False, 3)
        self.assertFalse(output.exists())

    def test_standard_jpeg_is_unchanged(self):
        stream = io.BytesIO()
        Image.new('RGB', (8, 8), 'black').save(stream, format='JPEG')
        jpeg = stream.getvalue()
        result, removed = standard_jpeg(jpeg)
        self.assertEqual((result, removed), (jpeg, 0))


if __name__ == '__main__':
    unittest.main()

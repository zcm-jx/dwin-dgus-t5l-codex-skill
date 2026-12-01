"""Regressions for a numeric field that fits its glyphs but violates its cell budget."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from check_numeric_geometry import audit_files, main
from dgus_nrbf import FORMATS, encode_string


def record(object_id, name, members):
    data = b'\x05' + struct.pack('<i', object_id) + encode_string(name) + struct.pack('<i', len(members))
    data += b''.join(encode_string(key) for key, _, _ in members)
    data += bytes(2 if primitive is None else 0 for _, primitive, _ in members)
    data += bytes(primitive for _, primitive, _ in members if primitive is not None) + struct.pack('<i', 1)
    for _, primitive, value in members:
        data += value if primitive is None else struct.pack('<' + FORMATS[primitive], value)
    return data


def numeric_tft(width, *, integers=4, decimals=1, var_type=5, height=14, mirror_width=None):
    right = 104
    x = right - width
    rect = record(6, 'System.Drawing.Rectangle', [('x', 8, x), ('y', 8, 123), ('width', 8, width), ('height', 8, height)])
    draw = record(7, 'System.Drawing.Rectangle', [('x', 8, x), ('y', 8, 123), ('width', 8, width if mirror_width is None else mirror_width), ('height', 8, height)])
    position = record(8, 'BizDraw.ConfigInput.Cpoint', [('X', 14, x), ('Y', 14, 123)])
    config = record(5, 'BizDraw.ConfigShow.DataTextShow', [
        ('Var_Point', 14, 0x1005), ('Lib_Id', 2, 0), ('FontSize', 2, 7),
        ('N_Int', 2, integers), ('N_Dot', 2, decimals), ('VarType', 2, var_type),
        ('V_Len', 2, 0), ('DrawRect', None, draw), ('Var_Position', None, position)])
    shape = record(4, 'BizDraw.Objects.DrawRectangle', [('Rectangle', None, rect), ('ConfigVar', None, config)])
    items = record(2, 'List', [('_items', None, b'\x10' + struct.pack('<ii', 3, 1) + shape), ('_size', 8, 1)])
    doc = record(1, 'BizDraw.Core.Document', [('Items', None, items), ('ImageIndex', 8, 0)])
    library = b'\x0c' + struct.pack('<i', 1) + encode_string('DwinTerminal, Version=7.3.6.0, Culture=neutral')
    return b'\x00' + struct.pack('<iiii', 1, -1, 1, 0) + library + doc + b'\x0bTAIL'


class NumericGeometryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'page.tft'
        font = self.root / '0_Font.bin'
        font.write_bytes(b'font identity fixture')
        self.contract = {'schema': 'dgus-numeric-cell-contract-v1', 'fonts': [
            {'lib_id': 0, 'file': font.name, 'sha256': hashlib.sha256(font.read_bytes()).hexdigest(),
             'cells': {'7': {'width': 7, 'height': 14}}}],
             'sign_columns_by_type': {'0': 1, '5': 0}, 'position_model': 'rectangle_top_left'}

    def check(self, width, **kwargs):
        self.source.write_bytes(numeric_tft(width, **kwargs))
        return audit_files([self.source], self.contract, self.root)

    def test_32_pixel_glyph_fit_does_not_pass_42_pixel_cell_budget(self):
        result = self.check(32)
        self.assertFalse(result['passed'])
        self.assertEqual(result['controls'][0]['expected_width'], 42)
        self.assertEqual(result['controls'][0]['saved_right_edge'], 104)
        self.assertIn('width_does_not_match_cell_budget', result['mismatches'][0]['issues'])

    def test_42_pixel_width_with_same_right_edge_passes(self):
        result = self.check(42)
        self.assertTrue(result['passed'])
        self.assertEqual(result['controls'][0]['saved_rectangle']['x'], 62)

    def test_signed_value_reserves_sign_column(self):
        result = self.check(49, var_type=0)
        self.assertTrue(result['passed'])
        self.assertEqual(result['controls'][0]['columns'], 7)

    def test_integer_without_decimal_has_no_dot_column(self):
        result = self.check(21, integers=3, decimals=0)
        self.assertTrue(result['passed'])
        self.assertEqual(result['controls'][0]['columns'], 3)

    def test_mirrored_rectangle_and_canvas_height(self):
        self.assertFalse(self.check(42, mirror_width=32)['passed'])
        self.assertFalse(self.check(42, height=28)['passed'])

    def test_missing_cell_mapping_and_changed_font_are_detected(self):
        self.contract['fonts'][0]['cells'] = {}
        self.assertTrue(self.check(42)['unverified_controls'])
        (self.root / '0_Font.bin').write_bytes(b'changed resource')
        with self.assertRaises(ValueError):
            self.check(42)

    def test_explicit_padding_and_nonnegative_business_override(self):
        self.contract['overrides'] = [{'page': 0, 'vp': '0x1005', 'sign_columns': 0, 'extra_width_px': 2}]
        self.assertTrue(self.check(44, var_type=0)['passed'])

    def test_cli_reads_source_and_protects_report(self):
        self.check(32)
        config = self.root / 'contract.json'
        config.write_text(json.dumps(self.contract), encoding='utf-8')
        report = self.root / 'report.json'
        original = self.source.read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.source), '--contract', str(config), '--report', str(report)]), 2)
            raw = report.read_bytes()
            self.assertEqual(main([str(self.source), '--contract', str(config), '--report', str(report)]), 2)
        self.assertEqual(report.read_bytes(), raw)
        self.assertEqual(self.source.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()

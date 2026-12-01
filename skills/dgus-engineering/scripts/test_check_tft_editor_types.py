"""Regressions for the read-only editor checker using self-contained NRBF fixtures."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from check_tft_editor_types import PROFILES, check_paths, main
from dgus_nrbf import FORMATS, encode_string


def class_record(object_id, name, members):
    """Encode the small subset of NRBF needed for these saved-document fixtures."""
    header = b'\x05' + struct.pack('<i', object_id) + encode_string(name)
    header += struct.pack('<i', len(members))
    header += b''.join(encode_string(member[0]) for member in members)
    header += bytes(2 if primitive is None else 0 for _, primitive, _ in members)
    header += bytes(primitive for _, primitive, _ in members if primitive is not None)
    header += struct.pack('<i', 1)
    values = []
    for _, primitive, value in members:
        values.append(value if primitive is None else struct.pack('<' + FORMATS[primitive], value))
    return header + b''.join(values)


def document_bytes(class_name, editor_type, base_touch=False, mode_primitive=1,
                   include_mode=True, assembly='7.3.6.0'):
    fields = [('Var_Point', 8, 0x1000), ('Key_Code', 14, 0x1234), ('FEorFD', 1, False)]
    if include_mode:
        fields.append(('BaseTouch', mode_primitive, base_touch))
    config = class_record(5, class_name, fields)
    shape = class_record(4, 'BizDraw.Objects.DrawRectangle', [
        ('f13Type', 8, editor_type), ('ConfigVar', None, config)])
    array = b'\x10' + struct.pack('<ii', 3, 1) + shape
    items = class_record(2, 'System.Collections.Generic.List`1', [
        ('_items', None, array), ('_size', 8, 1)])
    document = class_record(1, 'BizDraw.Core.Document', [
        ('Items', None, items), ('ImageIndex', 8, 342)])
    library = b'\x0c' + struct.pack('<i', 1)
    library += encode_string('DwinTerminal, Version=' + assembly + ', Culture=neutral')
    return b'\x00' + struct.pack('<iiii', 1, -1, 1, 0) + library + document + b'\x0bTAIL'


class EditorTypeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.source = Path(self.directory.name) / 'page.tft'

    def check(self, editor_type, base_touch=False, **kwargs):
        self.source.write_bytes(document_bytes(
            'BizDraw.ConfigInput.KeyCodeReturn', editor_type, base_touch, **kwargs))
        return check_paths([self.source], PROFILES['v7647'])

    def test_basic_touch_uses_six(self):
        result = self.check(6, True)
        self.assertTrue(result['passed_known_mappings'])
        self.assertEqual(result['checked_key_modes'], {'basic_touch': 1, 'key_code_return': 0})

    def test_business_key_return_uses_seven(self):
        result = self.check(7, False)
        self.assertTrue(result['passed_known_mappings'])
        self.assertEqual(result['checked_key_modes'], {'basic_touch': 0, 'key_code_return': 1})

    def test_business_key_with_basic_editor_fails(self):
        result = self.check(6, False)
        self.assertFalse(result['passed_known_mappings'])
        mismatch = result['mismatches'][0]
        self.assertEqual(mismatch['expected_f13Type'], 7)
        self.assertEqual(mismatch['actual_f13Type'], 6)
        self.assertIs(mismatch['BaseTouch'], False)
        self.assertEqual(mismatch['vp'], 0x1000)

    def test_basic_touch_with_return_editor_fails(self):
        result = self.check(7, True)
        self.assertFalse(result['passed_known_mappings'])
        self.assertEqual(result['mismatches'][0]['expected_f13Type'], 6)

    def test_missing_mode_fails(self):
        result = self.check(6, include_mode=False)
        self.assertFalse(result['passed_known_mappings'])
        self.assertEqual(result['errors'][0]['reason'], 'invalid_or_missing_base_touch')

    def test_integer_mode_is_not_accepted_as_boolean(self):
        result = self.check(6, 1, mode_primitive=8)
        self.assertFalse(result['passed_known_mappings'])
        self.assertEqual(result['errors'][0]['reason'], 'invalid_or_missing_base_touch')

    def test_unverified_assembly_fails(self):
        result = self.check(7, assembly='7.3.5.0')
        self.assertFalse(result['passed_known_mappings'])
        self.assertEqual(result['errors'][0]['reason'], 'unverified_assembly_version')

    def test_existing_display_mappings(self):
        for class_name, expected in (
            ('BizDraw.ConfigShow.IconShow', 100),
            ('BizDraw.ConfigShow.DataTextShow', 106),
        ):
            for editor_type in (expected, 6):
                with self.subTest(class_name=class_name, editor_type=editor_type):
                    self.source.write_bytes(document_bytes(class_name, editor_type))
                    result = check_paths([self.source], PROFILES['v7647'])
                    self.assertEqual(result['passed_known_mappings'], editor_type == expected)

    def test_unknown_class_stays_uncovered(self):
        self.source.write_bytes(document_bytes('BizDraw.ConfigInput.Unknown', 6))
        result = check_paths([self.source], PROFILES['v7647'])
        self.assertFalse(result['passed_known_mappings'])
        self.assertEqual(result['unchecked_classes'], {'BizDraw.ConfigInput.Unknown': 1})

    def test_cli_reports_mismatch_and_preserves_source(self):
        self.check(6, False)
        before = hashlib.sha256(self.source.read_bytes()).hexdigest()
        report_path = self.source.with_suffix('.json')
        with contextlib.redirect_stdout(io.StringIO()):
            code = main([str(self.source), '--profile', 'v7647', '--report', str(report_path)])
        self.assertEqual(code, 2)
        report = json.loads(report_path.read_text(encoding='utf-8'))
        self.assertEqual(report['mismatches'][0]['expected_f13Type'], 7)
        self.assertFalse(report['runtime_records_checked'])
        self.assertFalse(report['generated_13_14'])
        self.assertFalse(report['editor_ui_tested'])
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), before)

    def test_cli_success_and_existing_report_protection(self):
        self.check(7, False)
        report_path = self.source.with_suffix('.json')
        arguments = [str(self.source), '--profile', 'v7647', '--report', str(report_path)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(arguments), 0)
            before = report_path.read_bytes()
            self.assertEqual(main(arguments), 2)
        self.assertEqual(report_path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()

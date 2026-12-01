"""Read-only numeric cell-grid geometry checks, independent of glyph advances."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

from check_tft_editor_types import active_items, source_paths
from dgus_nrbf import Object, Stream, member_name


def integer(value, name, lower=0, upper=65535):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f'Invalid {name}: {value!r}')
    return value


def identifier(value):
    parsed = int(value, 0) if isinstance(value, str) else value
    return integer(parsed, 'identifier')


def rectangle(stream, value):
    obj = stream.resolve(value)
    if not isinstance(obj, Object) or obj.info.name != 'System.Drawing.Rectangle':
        raise ValueError('Expected a saved System.Drawing.Rectangle')
    fields = {member_name(key): stream.scalar(slot) for key, slot in obj.fields.items()}
    return {key: integer(fields[key], key, -65535) for key in ('x', 'y', 'width', 'height')}


def contract_models(contract, root):
    if contract.get('schema') != 'dgus-numeric-cell-contract-v1':
        raise ValueError('Unsupported numeric cell contract schema')
    models = {}
    verified_fonts = []
    libraries = set()
    for font in contract['fonts']:
        library = integer(font['lib_id'], 'lib_id', upper=255)
        if library in libraries:
            raise ValueError('Declare one current font resource per library ID')
        libraries.add(library)
        path = Path(font['file'])
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if sha != font['sha256']:
            raise ValueError('Font resource SHA256 differs from the declared contract: ' + str(path))
        verified_fonts.append({'lib_id': library, 'file': str(path), 'sha256': sha})
        for size, cell in font['cells'].items():
            key = library, integer(int(size), 'font size', upper=255)
            if key in models:
                raise ValueError('Duplicate font/cell mapping')
            models[key] = {'width': integer(cell['width'], 'cell width', 1),
                           'height': integer(cell['height'], 'cell height', 1)}
    signs = {int(key): integer(value, 'sign columns', upper=1)
             for key, value in contract['sign_columns_by_type'].items()}
    overrides = {}
    for row in contract.get('overrides', []):
        key = identifier(row['page']), identifier(row['vp'])
        if key in overrides:
            raise ValueError('Duplicate page/VP override')
        overrides[key] = row
    position_model = contract.get('position_model')
    if position_model not in (None, 'rectangle_top_left'):
        raise ValueError('Unknown position model')
    return models, signs, overrides, verified_fonts


def audit_files(paths, contract, root):
    root = Path(root).resolve()
    models, signs, overrides, fonts = contract_models(contract, root)
    rows, errors, unverified, files = [], [], [], []
    total = 0
    for path in paths:
        path = Path(path).resolve()
        raw = path.read_bytes()
        files.append({'file': str(path), 'sha256': hashlib.sha256(raw).hexdigest()})
        stream = Stream(raw)
        versions = {text.split('Version=')[1].split(',')[0] for text in stream.libraries.values()
                    if text.startswith('DwinTerminal,') and 'Version=' in text}
        if versions != {'7.3.6.0'}:
            errors.append({'file': str(path), 'reason': 'unverified_assembly', 'versions': sorted(versions)})
            continue
        document = stream.objects[stream.root_id]
        page = stream.scalar(document.fields['ImageIndex'])
        for shape in active_items(stream, document):
            config = stream.resolve(shape.fields['ConfigVar'])
            if not isinstance(config, Object) or config.info.name != 'BizDraw.ConfigShow.DataTextShow':
                continue
            total += 1
            fields = {key: stream.scalar(value) for key, value in config.fields.items()}
            vp = fields['Var_Point']
            context = {'file': str(path), 'page': page, 'vp': vp, 'object_id': shape.object_id,
                       'name': fields.get('Var_Name', '')}
            cell = models.get((fields['Lib_Id'], fields['FontSize']))
            override = overrides.get((page, vp), {})
            sign = override.get('sign_columns', signs.get(fields['VarType']))
            if cell is None or sign is None:
                unverified.append({**context, 'reason': 'missing_cell_or_sign_mapping',
                                   'lib_id': fields['Lib_Id'], 'font_size': fields['FontSize'],
                                   'var_type': fields['VarType']})
                continue
            if fields.get('V_Len', 0) and 'extra_width_px' not in override:
                unverified.append({**context, 'reason': 'inline_unit_requires_explicit_extra_width'})
                continue
            sign = integer(sign, 'sign columns', upper=1)
            integers = integer(fields['N_Int'], 'integer digits', upper=20)
            decimals = integer(fields['N_Dot'], 'decimal digits', upper=20)
            columns = integers + decimals + int(decimals > 0) + sign
            extra = integer(override.get('extra_width_px', 0), 'extra width')
            expected_width = cell['width'] * columns + extra
            expected_height = cell['height']
            saved = rectangle(stream, shape.fields['Rectangle'])
            mirrored = rectangle(stream, config.fields['DrawRect'])
            issues = []
            if saved['width'] != expected_width:
                issues.append('width_does_not_match_cell_budget')
            if saved['height'] != expected_height:
                issues.append('height_does_not_match_cell_canvas')
            if saved != mirrored:
                issues.append('editor_rectangle_and_config_drawrect_differ')
            position_checked = contract.get('position_model') == 'rectangle_top_left'
            if position_checked:
                position = fields['Var_Position']
                if not isinstance(position, Object):
                    raise ValueError('Expected Var_Position point object')
                point = {key: stream.scalar(value) for key, value in position.fields.items()}
                if (point['X'], point['Y']) != (saved['x'], saved['y']):
                    issues.append('saved_position_does_not_match_declared_top_left_model')
            rows.append({**context, 'lib_id': fields['Lib_Id'], 'font_size': fields['FontSize'],
                         'var_type': fields['VarType'], 'cell_width': cell['width'], 'cell_height': cell['height'],
                         'integer_digits': integers, 'decimal_digits': decimals, 'sign_columns': sign,
                         'columns': columns, 'nominal_width': cell['width'] * columns, 'extra_width_px': extra,
                         'expected_width': expected_width, 'expected_height': expected_height,
                         'saved_rectangle': saved, 'saved_right_edge': saved['x'] + saved['width'],
                         'position_model_checked': position_checked, 'issues': issues})
        if hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(raw).digest():
            raise ValueError('TFT changed during the read-only check')
    mismatches = [row for row in rows if row['issues']]
    for font in fonts:
        if hashlib.sha256(Path(font['file']).read_bytes()).hexdigest() != font['sha256']:
            raise ValueError('Font resource changed during geometry inspection')
    if total == 0:
        errors.append({'reason': 'no_numeric_controls_in_supported_files'})
    return {'success': True, 'passed': not errors and not unverified and not mismatches,
            'numeric_controls': total, 'checked_controls': len(rows), 'unverified_controls': unverified,
            'mismatches': mismatches, 'errors': errors, 'controls': rows, 'fonts': fonts, 'files': files,
            'source_modified': False, 'geometry_basis': 'declared_nominal_character_cells',
            'glyph_advance_checked': False, 'font_format_compatibility_checked': False,
            'screen_bounds_checked': False,
            'runtime_layout_verified': False, 'hardware_tested': False, 'generated_13_14': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--contract', type=Path, required=True)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.report and (args.report.exists() or not args.report.parent.is_dir()):
            raise ValueError('Report must be a new file in an existing directory')
        source = args.source.resolve()
        root = source if source.is_dir() else source.parent
        if source.suffix.lower() == '.tft' and root.name.lower() == 'tft':
            root = root.parent
        contract = json.loads(args.contract.read_text(encoding='utf-8-sig'))
        result = audit_files(source_paths(source), contract, root)
        if args.report:
            with args.report.open('x', encoding='utf-8') as output:
                json.dump(result, output, ensure_ascii=False, indent=2)
        print(json.dumps({key: value for key, value in result.items() if key not in ('controls', 'fonts')}, ensure_ascii=False))
        return 0 if result['passed'] else 2
    except (ValueError, TypeError, KeyError, OSError) as error:
        print(json.dumps({'success': False, 'error': str(error), 'source_modified': False}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

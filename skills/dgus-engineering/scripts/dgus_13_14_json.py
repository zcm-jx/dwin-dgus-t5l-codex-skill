#!/usr/bin/env python3
"""Sparse JSON <-> T5L DGUS II 13TouchFile/14ShowFile converter."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


class DgusError(ValueError):
    pass


TOUCH_TERMINATOR = b"\xFF\xFF"
TOUCH_LENGTHS = {
    0x00: 64,
    0x01: 32,
    0x02: 32,
    0x03: 32,
    0x05: 32,
    0x06: 64,
    0x08: 48,
    0x09: 32,
    0x0A: 32,
    0x0B: 32,
    0x0C: 32,
    0x0D: 32,
}
TOUCH_NAMES = {
    0x00: "variable_input",
    0x01: "popup_menu",
    0x02: "increment_adjust",
    0x03: "drag_adjust",
    0x05: "key_return",
    0x06: "text_input",
    0x08: "press_state_return",
    0x09: "rotate_adjust",
    0x0A: "swipe_adjust",
    0x0B: "swipe_page",
    0x0C: "sliding_icon_select",
    0x0D: "bit_button",
}

SHOW_HEADER_SIZE = 0x4000
SHOW_PAGE_COUNT = 4092
SHOW_RECORD_SIZE = 32
SHOW_TRAILER_SIZE = 32
SHOW_DEFAULT_LEN_DSC = {
    0x00: 0x000A,
    0x03: 0x0009,
    0x10: 0x000D,
    0x11: 0x000D,
    0x16: 0x000D,
    0x25: 0x0008,
    0x26: 0x0005,
}
SHOW_NAMES = {
    0x00: "icon_variable",
    0x03: "art_word_variable",
    0x10: "data_variable",
    0x11: "text_display_grayscale",
    0x16: "type_16",
    0x25: "qr_code",
    0x26: "type_26",
}


class FieldDef:
    def __init__(self, name: str, offset: int, size: int, default: Optional[int] = None) -> None:
        self.name = name
        self.offset = offset
        self.size = size
        self.default = default


TOUCH_COMMON_FIELDS = (
    FieldDef("xs", 2, 2, 0),
    FieldDef("ys", 4, 2, 0),
    FieldDef("xe", 6, 2, 0),
    FieldDef("ye", 8, 2, 0),
    FieldDef("pic_next", 10, 2, 0xFF00),
    FieldDef("pic_on", 12, 2, 0xFF00),
)
TOUCH_EXTENSION_FIELDS: Dict[int, Tuple[FieldDef, ...]] = {
    0x00: (
        FieldDef("vp", 17, 2, 0), FieldDef("v_type", 19, 1, 0), FieldDef("n_int", 20, 1, 0),
        FieldDef("n_dot", 21, 1, 0), FieldDef("input_x", 22, 2, 0), FieldDef("input_y", 24, 2, 0),
        FieldDef("color", 26, 2, 0), FieldDef("lib_id", 28, 1, 0), FieldDef("font_hor", 29, 1, 0),
        FieldDef("cursor_color", 30, 1, 0), FieldDef("hide_en", 31, 1, 0), FieldDef("kb_source", 33, 1, 0),
        FieldDef("pic_kb", 34, 2, 0), FieldDef("kb_xs", 36, 2, 0), FieldDef("kb_ys", 38, 2, 0),
        FieldDef("kb_xe", 40, 2, 0), FieldDef("kb_ye", 42, 2, 0), FieldDef("kb_pos_x", 44, 2, 0),
        FieldDef("kb_pos_y", 46, 2, 0), FieldDef("limits_en", 49, 1, 0), FieldDef("v_min", 50, 4, 0),
        FieldDef("v_max", 54, 4, 0), FieldDef("return_set", 58, 1, 0), FieldDef("return_vp", 59, 2, 0),
        FieldDef("return_data", 61, 2, 0), FieldDef("layer_gamma", 63, 1, 0),
    ),
    0x02: (
        FieldDef("vp", 17, 2, 0), FieldDef("vp_mode", 19, 1, 0), FieldDef("adj_mode", 20, 1, 0),
        FieldDef("return_mode", 21, 1, 0), FieldDef("adj_step", 22, 2, 0), FieldDef("v_min", 24, 2, 0),
        FieldDef("v_max", 26, 2, 0), FieldDef("key_mode", 28, 1, 0),
    ),
    0x03: (
        FieldDef("vp", 17, 2, 0), FieldDef("adj_mode", 19, 1, 0), FieldDef("adj_xs", 20, 2, 0),
        FieldDef("adj_ys", 22, 2, 0), FieldDef("adj_xe", 24, 2, 0), FieldDef("adj_ye", 26, 2, 0),
        FieldDef("v_begin", 28, 2, 0), FieldDef("v_end", 30, 2, 0),
    ),
    0x05: (
        FieldDef("vp", 17, 2, 0), FieldDef("vp_mode", 19, 1, 0), FieldDef("key_code", 20, 2, 0),
        FieldDef("hold_time", 22, 1, 0),
    ),
    0x06: (
        FieldDef("vp", 17, 2, 0), FieldDef("vp_len_max", 19, 1, 0), FieldDef("scan_mode", 20, 1, 0),
        FieldDef("lib_id", 21, 1, 0), FieldDef("font_hor", 22, 1, 0), FieldDef("font_ver", 23, 1, 0),
        FieldDef("cursor_color", 24, 1, 0), FieldDef("color", 25, 2, 0), FieldDef("scan_area_start_x", 27, 2, 0),
        FieldDef("scan_area_start_y", 29, 2, 0), FieldDef("scan_return_mode", 31, 1, 0),
        FieldDef("scan_area_end_x", 33, 2, 0), FieldDef("scan_area_end_y", 35, 2, 0), FieldDef("kb_source", 37, 1, 0),
        FieldDef("pic_kb", 38, 2, 0), FieldDef("kb_xs", 40, 2, 0), FieldDef("kb_ys", 42, 2, 0),
        FieldDef("kb_xe", 44, 2, 0), FieldDef("kb_ye", 46, 2, 0), FieldDef("kb_pos_x", 49, 2, 0),
        FieldDef("kb_pos_y", 51, 2, 0), FieldDef("display_en", 53, 1, 0), FieldDef("layer_gamma", 54, 1, 0),
    ),
}


def _parse_number(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise DgusError(f"{label} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text, 0 if text.lower().startswith("0x") else 10)
        except ValueError as exc:
            raise DgusError(f"invalid {label}: {value}") from exc
    raise DgusError(f"{label} must be an integer or 0x-prefixed string")


def _hex(value: int, size: int) -> str:
    return f"0x{value:0{size * 2}X}"


def _read_be(data: bytes, offset: int, size: int) -> int:
    if offset < 0 or offset + size > len(data):
        raise DgusError(f"read outside record at offset 0x{offset:X}")
    return int.from_bytes(data[offset:offset + size], "big")


def _write_be(data: bytearray, offset: int, size: int, value: int, label: str) -> None:
    if value < 0 or value >= 1 << (8 * size):
        raise DgusError(f"{label} does not fit in {size} byte(s): {value}")
    if offset < 0 or offset + size > len(data):
        raise DgusError(f"write outside record at offset 0x{offset:X}")
    data[offset:offset + size] = value.to_bytes(size, "big")


def _hex_bytes(value: Any, label: str) -> bytes:
    if not isinstance(value, str):
        raise DgusError(f"{label} must be a hex string")
    text = value.strip().replace(" ", "")
    if text.lower().startswith("0x"):
        text = text[2:]
    if len(text) % 2 or any(ch not in "0123456789abcdefABCDEF" for ch in text):
        raise DgusError(f"{label} must contain an even number of hex digits")
    try:
        return bytes.fromhex(text)
    except ValueError as exc:
        raise DgusError(f"invalid hex data in {label}") from exc


def _ranges(actual: bytes, baseline: bytes, base_offset: int = 0) -> List[Dict[str, str]]:
    if len(actual) != len(baseline):
        raise DgusError("internal diff length mismatch")
    result: List[Dict[str, str]] = []
    pos = 0
    while pos < len(actual):
        if actual[pos] == baseline[pos]:
            pos += 1
            continue
        start = pos
        while pos < len(actual) and actual[pos] != baseline[pos]:
            pos += 1
        result.append({"offset": _hex(base_offset + start, 2), "data": actual[start:pos].hex().upper()})
    return result


def _apply_ranges(data: bytearray, ranges: Any, label: str, base_offset: int = 0) -> None:
    if ranges is None:
        return
    if not isinstance(ranges, list):
        raise DgusError(f"{label} must be a list")
    for index, item in enumerate(ranges):
        if not isinstance(item, dict) or "offset" not in item or "data" not in item:
            raise DgusError(f"{label}[{index}] must contain offset and data")
        offset = _parse_number(item["offset"], f"{label}[{index}].offset") + base_offset
        blob = _hex_bytes(item["data"], f"{label}[{index}].data")
        if offset < 0 or offset + len(blob) > len(data):
            raise DgusError(f"{label}[{index}] is outside target bytes")
        data[offset:offset + len(blob)] = blob


def _touch_length(tp_code: int, unknown_function_length: Optional[int] = None) -> int:
    high = (tp_code >> 8) & 0xFF
    low = tp_code & 0xFF
    if high not in (0xFE, 0xFD):
        return 16
    if low in TOUCH_LENGTHS:
        return TOUCH_LENGTHS[low]
    if unknown_function_length is not None:
        if unknown_function_length < 16:
            raise DgusError("unknown function record length must be at least 16")
        return unknown_function_length
    raise DgusError(f"unsupported 13 function code 0x{tp_code:04X}; provide --unknown-function-length")


def _touch_defaults(length: int, tp_code: int) -> bytearray:
    result = bytearray(length)
    low = tp_code & 0xFF
    no_page = 0xFFFF if low == 0x0C else 0xFF00
    result[10:12] = no_page.to_bytes(2, "big")
    result[12:14] = no_page.to_bytes(2, "big")
    high = (tp_code >> 8) & 0xFF
    if high in (0xFE, 0xFD):
        marker_offsets = {0x00: (16, 32, 48), 0x06: (16, 32, 48), 0x08: (16, 24, 32)}.get(low, (16,))
        for offset in marker_offsets:
            if offset < length:
                result[offset] = 0xFE
    return result


def _touch_fields(tp_code: int) -> Tuple[FieldDef, ...]:
    if ((tp_code >> 8) & 0xFF) not in (0xFE, 0xFD):
        return TOUCH_COMMON_FIELDS
    return TOUCH_COMMON_FIELDS + TOUCH_EXTENSION_FIELDS.get(tp_code & 0xFF, ())


def _record_fields(record: bytes, baseline: bytes, fields: Tuple[FieldDef, ...]) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for field in fields:
        default = field.default if field.default is not None else _read_be(baseline, field.offset, field.size)
        actual = _read_be(record, field.offset, field.size)
        if actual != default:
            result[field.name] = _hex(actual, field.size)
    return result


def _apply_record_fields(record: bytearray, fields: Any, defs: Tuple[FieldDef, ...], label: str) -> None:
    if fields is None:
        return
    if not isinstance(fields, dict):
        raise DgusError(f"{label} must be an object")
    by_name = {item.name: item for item in defs}
    for name, value in fields.items():
        if name not in by_name:
            raise DgusError(f"unknown {label} field: {name}")
        field = by_name[name]
        _write_be(record, field.offset, field.size, _parse_number(value, f"{label}.{name}"), f"{label}.{name}")


def _build_touch_record(item: Dict[str, Any]) -> bytes:
    page_id = _parse_number(item.get("page_id", 0), "page_id")
    tp_code = _parse_number(item.get("tp_code", 0), "tp_code")
    explicit_length = _parse_number(item["record_length"], "record_length") if "record_length" in item else None
    unknown_length = explicit_length if ((tp_code >> 8) & 0xFF) in (0xFE, 0xFD) and (tp_code & 0xFF) not in TOUCH_LENGTHS else None
    length = _touch_length(tp_code, unknown_length)
    if explicit_length is not None and explicit_length != length:
        raise DgusError(f"record_length does not match TP_Code 0x{tp_code:04X}")
    result = _touch_defaults(length, tp_code)
    _write_be(result, 0, 2, page_id, "page_id")
    _write_be(result, 14, 2, tp_code, "tp_code")
    _apply_record_fields(result, item.get("fields"), _touch_fields(tp_code), "13 record")
    _apply_ranges(result, item.get("byte_overrides"), "13 record byte_overrides")
    return bytes(result)


def _touch_record_json(record: bytes) -> Dict[str, Any]:
    page_id = _read_be(record, 0, 2)
    tp_code = _read_be(record, 14, 2)
    baseline = _touch_defaults(len(record), tp_code)
    fields = _record_fields(record, baseline, _touch_fields(tp_code))
    item: Dict[str, Any] = {
        "page_id": _hex(page_id, 2),
        "tp_code": _hex(tp_code, 2),
        "record_length": len(record),
        "kind": (TOUCH_NAMES.get(tp_code & 0xFF, "normal_key") if (tp_code >> 8) in (0xFE, 0xFD) else "normal_key"),
    }
    if fields:
        item["fields"] = fields
    candidate = _build_touch_record(item)
    overrides = _ranges(record, candidate)
    if overrides:
        item["byte_overrides"] = overrides
    return item


def _parse_touch(data: bytes, source: Path, unknown_function_length: Optional[int]) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    pos = 0
    while pos < len(data):
        if len(data) - pos == 2 and data[pos:pos + 2] == TOUCH_TERMINATOR:
            pos += 2
            break
        if pos + 16 > len(data):
            raise DgusError(f"13 file has truncated record at 0x{pos:X}")
        tp_code = _read_be(data, pos + 14, 2)
        length = _touch_length(tp_code, unknown_function_length)
        if pos + length > len(data):
            raise DgusError(f"13 record at 0x{pos:X} exceeds file length")
        records.append(_touch_record_json(data[pos:pos + length]))
        pos += length
    if pos != len(data):
        raise DgusError(f"13 file has unexpected trailing bytes at 0x{pos:X}")
    return {
        "schema_version": 1,
        "format": "DGUS_13_TOUCH",
        "source_file": str(source),
        "records": records,
    }


def _show_defaults(type_code: int) -> bytearray:
    result = bytearray(SHOW_RECORD_SIZE)
    result[0] = 0x5A
    result[2:4] = b"\xFF\xFF"
    _write_be(result, 4, 2, SHOW_DEFAULT_LEN_DSC.get(type_code, 0), "len_dsc")
    return result


def _show_fields() -> Tuple[FieldDef, ...]:
    return (
        FieldDef("priority", 0, 1, 0x5A),
        FieldDef("sp", 2, 2, 0xFFFF),
        FieldDef("len_dsc", 4, 2, None),
        FieldDef("vp", 6, 2, 0),
    )


def _show_record_json(record: bytes) -> Dict[str, Any]:
    type_code = record[1]
    baseline = _show_defaults(type_code)
    fields: Dict[str, str] = {}
    for field in _show_fields():
        default = SHOW_DEFAULT_LEN_DSC.get(type_code, 0) if field.name == "len_dsc" else field.default
        actual = _read_be(record, field.offset, field.size)
        if actual != default:
            fields[field.name] = _hex(actual, field.size)
    item: Dict[str, Any] = {"type": _hex(type_code, 1), "kind": SHOW_NAMES.get(type_code, f"type_{type_code:02X}")}
    if fields:
        item["fields"] = fields
    candidate = _build_show_record(item)
    overrides = _ranges(record, candidate)
    if overrides:
        item["byte_overrides"] = overrides
    return item


def _build_show_record(item: Dict[str, Any]) -> bytes:
    type_code = _parse_number(item.get("type", 0), "type")
    if type_code < 0 or type_code > 0xFF:
        raise DgusError("14 record type must be 0..255")
    result = _show_defaults(type_code)
    result[1] = type_code
    defs = _show_fields()
    fields = item.get("fields")
    if fields is not None:
        if not isinstance(fields, dict):
            raise DgusError("14 record fields must be an object")
        by_name = {field.name: field for field in defs}
        for name, value in fields.items():
            if name not in by_name:
                raise DgusError(f"unknown 14 record field: {name}")
            field = by_name[name]
            _write_be(result, field.offset, field.size, _parse_number(value, f"14 record.{name}"), f"14 record.{name}")
    _apply_ranges(result, item.get("byte_overrides"), "14 record byte_overrides")
    return bytes(result)


def _read_u24_be(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 3 > len(data):
        raise DgusError("page index points outside the file")
    return int.from_bytes(data[offset:offset + 3], "big")


def _write_u24_be(data: bytearray, offset: int, value: int, label: str) -> None:
    if value < 0 or value > 0xFFFFFF:
        raise DgusError(f"{label} does not fit in 3 bytes")
    data[offset:offset + 3] = value.to_bytes(3, "big")


def _parse_show(data: bytes, source: Path) -> Dict[str, Any]:
    if len(data) < SHOW_HEADER_SIZE + SHOW_TRAILER_SIZE:
        raise DgusError("14 file is shorter than the fixed 0x4000-byte header")
    if data[0] != 0x14 or data[1:7] != b"DGUS_2" or data[7] != 0x10:
        raise DgusError("14 file header is not File_ID=14, Sys_ID=DGUS_2, Page_Mode=10")
    page_max = _read_be(data, 8, 2)
    pages: Dict[str, List[Dict[str, Any]]] = {}
    data_end = SHOW_HEADER_SIZE
    for page in range(SHOW_PAGE_COUNT):
        index_offset = 0x10 + page * 4
        count = data[index_offset]
        pointer = _read_u24_be(data, index_offset + 1)
        if count == 0:
            continue
        if page > page_max:
            raise DgusError(f"page {page} has records but Page_ID_Max is {page_max}")
        if pointer < SHOW_HEADER_SIZE or pointer + count * SHOW_RECORD_SIZE > len(data):
            raise DgusError(f"page {page} variable data is outside the file")
        page_items: List[Dict[str, Any]] = []
        for index in range(count):
            record_offset = pointer + index * SHOW_RECORD_SIZE
            record = data[record_offset:record_offset + SHOW_RECORD_SIZE]
            page_items.append(_show_record_json(record))
            data_end = max(data_end, record_offset + SHOW_RECORD_SIZE)
        pages[_hex(page, 2)] = page_items

    result: Dict[str, Any] = {
        "schema_version": 1,
        "format": "DGUS_14_SHOW",
        "source_file": str(source),
        "header": {"page_id_max": _hex(page_max, 2)},
        "pages": pages,
    }
    if data[0] != 0x14:
        result["header"]["file_id"] = _hex(data[0], 1)
    if data[1:7] != b"DGUS_2":
        result["header"]["sys_id"] = data[1:7].decode("latin1")
    if data[7] != 0x10:
        result["header"]["page_mode"] = _hex(data[7], 1)

    default_header = bytearray(16)
    default_header[0] = 0x14
    default_header[1:7] = b"DGUS_2"
    default_header[7] = 0x10
    default_header[8:10] = data[8:10]
    header_overrides = _ranges(data[:16], bytes(default_header))
    if header_overrides:
        result["header"]["byte_overrides"] = header_overrides

    trailer = data[data_end:]
    if trailer != b"\x00" * SHOW_TRAILER_SIZE:
        result["trailer"] = {"data": trailer.hex().upper()}
    return result


def _page_key(value: Any) -> int:
    return _parse_number(value, "page id")


def _generate_show(document: Dict[str, Any]) -> bytes:
    if document.get("format") != "DGUS_14_SHOW":
        raise DgusError("JSON format must be DGUS_14_SHOW")
    header = document.get("header", {})
    if not isinstance(header, dict):
        raise DgusError("header must be an object")
    pages_obj = document.get("pages", {})
    if not isinstance(pages_obj, dict):
        raise DgusError("pages must be an object")
    page_lists: Dict[int, List[Any]] = {}
    for key, records in pages_obj.items():
        page = _page_key(key)
        if page < 0 or page >= SHOW_PAGE_COUNT:
            raise DgusError(f"page id out of range 0..4091: {page}")
        if not isinstance(records, list):
            raise DgusError(f"page {key} records must be a list")
        page_lists[page] = records
    explicit_max = header.get("page_id_max")
    page_max = _parse_number(explicit_max, "page_id_max") if explicit_max is not None else max(page_lists, default=0)
    if page_max < 0 or page_max >= SHOW_PAGE_COUNT:
        raise DgusError("page_id_max must be in range 0..4091")
    if page_lists and max(page_lists) > page_max:
        raise DgusError("a page in pages is greater than page_id_max")

    result = bytearray(SHOW_HEADER_SIZE)
    result[0] = _parse_number(header.get("file_id", 0x14), "file_id")
    sys_id = header.get("sys_id", "DGUS_2")
    if not isinstance(sys_id, str) or len(sys_id) != 6:
        raise DgusError("sys_id must be a 6-character string")
    result[1:7] = sys_id.encode("latin1")
    result[7] = _parse_number(header.get("page_mode", 0x10), "page_mode")
    _write_be(result, 8, 2, page_max, "page_id_max")
    _apply_ranges(result, header.get("byte_overrides"), "header byte_overrides")

    records_data = bytearray()
    cursor = SHOW_HEADER_SIZE
    for page in range(SHOW_PAGE_COUNT):
        records = page_lists.get(page, [])
        if len(records) > 0xFF:
            raise DgusError(f"page {page} contains more than 255 records")
        index_offset = 0x10 + page * 4
        result[index_offset] = len(records)
        _write_u24_be(result, index_offset + 1, cursor, f"page {page} pointer")
        for index, item in enumerate(records):
            if not isinstance(item, dict):
                raise DgusError(f"page {page} record {index} must be an object")
            records_data.extend(_build_show_record(item))
            cursor += SHOW_RECORD_SIZE
    result.extend(records_data)

    trailer_obj = document.get("trailer")
    if trailer_obj is None:
        result.extend(b"\x00" * SHOW_TRAILER_SIZE)
    elif isinstance(trailer_obj, dict) and "data" in trailer_obj:
        result.extend(_hex_bytes(trailer_obj["data"], "trailer.data"))
    else:
        raise DgusError("trailer must contain a data hex string")
    return bytes(result)


def _generate_touch(document: Dict[str, Any]) -> bytes:
    if document.get("format") != "DGUS_13_TOUCH":
        raise DgusError("JSON format must be DGUS_13_TOUCH")
    records = document.get("records", [])
    if not isinstance(records, list):
        raise DgusError("records must be a list")
    result = bytearray()
    for index, item in enumerate(records):
        if not isinstance(item, dict):
            raise DgusError(f"13 record {index} must be an object")
        result.extend(_build_touch_record(item))
    result.extend(TOUCH_TERMINATOR)
    return bytes(result)


def _load_json(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DgusError(f"cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise DgusError("JSON root must be an object")
    return value


def _write_json(path: Path, value: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_binary(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise DgusError(f"cannot read {path}: {exc}") from exc


def _write_binary(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        raise DgusError(f"cannot write {path}: {exc}") from exc


def _record_count(document: Dict[str, Any], kind: str) -> int:
    if kind == "13":
        return len(document.get("records", []))
    return sum(len(items) for items in document.get("pages", {}).values())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="T5L DGUS II 13/14 BIN sparse JSON converter")
    sub = parser.add_subparsers(dest="command", required=True)

    parse = sub.add_parser("parse", help="BIN -> sparse JSON")
    parse.add_argument("kind", choices=("13", "14"))
    parse.add_argument("input_file", type=Path)
    parse.add_argument("output_json", type=Path)
    parse.add_argument("--unknown-function-length", type=int, help="13 fallback length for undocumented FE/FD function codes")

    generate = sub.add_parser("generate", help="sparse JSON -> BIN")
    generate.add_argument("kind", choices=("13", "14"))
    generate.add_argument("input_json", type=Path)
    generate.add_argument("output_file", type=Path)

    check = sub.add_parser("check", help="validate a BIN")
    check.add_argument("kind", choices=("13", "14"))
    check.add_argument("input_file", type=Path)
    check.add_argument("--unknown-function-length", type=int)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "parse":
            data = _read_binary(args.input_file)
            document = _parse_touch(data, args.input_file, args.unknown_function_length) if args.kind == "13" else _parse_show(data, args.input_file)
            _write_json(args.output_json, document)
            print(f"parsed {args.kind} file: {_record_count(document, args.kind)} records -> {args.output_json}")
            return 0
        if args.command == "generate":
            document = _load_json(args.input_json)
            data = _generate_touch(document) if args.kind == "13" else _generate_show(document)
            _write_binary(args.output_file, data)
            print(f"generated {args.kind} file: {len(data)} bytes -> {args.output_file}")
            return 0
        data = _read_binary(args.input_file)
        document = _parse_touch(data, args.input_file, args.unknown_function_length) if args.kind == "13" else _parse_show(data, args.input_file)
        print(json.dumps({"valid": True, "kind": args.kind, "bytes": len(data), "records": _record_count(document, args.kind)}, ensure_ascii=False, indent=2))
        return 0
    except (DgusError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

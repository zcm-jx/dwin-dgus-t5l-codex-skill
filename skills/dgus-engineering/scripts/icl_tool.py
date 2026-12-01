#!/usr/bin/env python3
"""Pack, unpack and validate DGUS_3 JPEG ICL files.

The implementation intentionally uses only Python's standard library so it can
run on the Windows Python bundled with the Codex workspace as well as a normal
Python 3 installation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


MAGIC = b"DGUS_3"
FILE_TYPE = 0x04
FIXED_HEADER_SIZE = 0x10
DESCRIPTOR_SIZE = 10
MAX_ID = 0xFFFF
MAX_JPEG_HEADER_LENGTH = 0x8000
JPEG_HEADER_WARNING_BYTES = 4096  # Advisory, not a universal panel limit.


class IclError(ValueError):
    """A malformed or unsupported ICL/JPEG input."""


@dataclass
class PackEntry:
    icon_id: int
    source: Path
    width: int
    height: int
    header_length: int
    payload_size: int
    block: bytes
    metadata: Optional[Dict[str, Any]] = None


def _number(value: str) -> int:
    value = value.strip()
    try:
        return int(value, 0 if value.lower().startswith("0x") else 10)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {value}") from exc


def _crc16_ansi(data: bytes, init: int = 0xFFFF) -> int:
    """DGUS ANSI CRC-16, reflected polynomial 0xA001."""
    crc = init & 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def _issue(warnings: List[str], strict: bool, message: str) -> None:
    if strict:
        raise IclError(message)
    warnings.append(message)


def _header_segments(jpeg: bytes) -> List[Dict[str, Any]]:
    """Walk actual marker lengths; FFDA/FFD9 inside EXIF/ICC are not markers."""
    if not jpeg.startswith(b'\xFF\xD8'):
        raise IclError('JPEG does not start with FF D8 (SOI)')
    segments: List[Dict[str, Any]] = []
    pos = 2
    while pos < len(jpeg):
        start = pos
        if jpeg[pos] != 0xFF:
            raise IclError(f'JPEG marker expected at 0x{pos:X}')
        while pos < len(jpeg) and jpeg[pos] == 0xFF:
            pos += 1
        if pos >= len(jpeg):
            break
        marker_offset, marker = pos - 1, jpeg[pos]
        pos += 1
        if marker in (0x00, 0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            raise IclError(f'unexpected JPEG marker FF{marker:02X} before SOS')
        if pos + 2 > len(jpeg):
            raise IclError('JPEG marker length is truncated')
        length = int.from_bytes(jpeg[pos:pos + 2], 'big')
        end = pos + length
        if length < 2 or end > len(jpeg):
            raise IclError(f'JPEG marker FF{marker:02X} length is invalid')
        segments.append({'marker': marker, 'start': start, 'marker_offset': marker_offset,
                         'length_offset': pos, 'length': length, 'end': end,
                         'payload': jpeg[pos + 2:end]})
        if marker == 0xDA:
            return segments
        pos = end
    raise IclError('JPEG SOS marker FF DA was not found')


def _jpeg_layout(jpeg: bytes, allow_zero_sos_padding: bool = False) -> Dict[str, Any]:
    segments = _header_segments(jpeg)
    frames = [s for s in segments if s['marker'] in
              (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF)]
    if len(frames) != 1 or frames[0]['marker'] != 0xC0:
        raise IclError('DGUS packing requires one Baseline SOF0 JPEG frame; progressive/multiscan input is not recompressed automatically')
    frame = frames[0]['payload']
    if len(frame) < 6 or frame[0] != 8 or frame[5] not in (1, 3) or len(frame) != 6 + 3 * frame[5]:
        raise IclError('JPEG SOF0 must be 8-bit grayscale or three-component color')
    height, width = int.from_bytes(frame[1:3], 'big'), int.from_bytes(frame[3:5], 'big')
    if not width or not height:
        raise IclError('JPEG dimensions cannot be zero')
    quantization, huffman = set(), set()
    for segment in segments:
        marker, table = segment['marker'], segment['payload']
        if marker == 0xDD and len(table) != 2:
            raise IclError('JPEG DRI length is invalid')
        cursor = 0
        if marker == 0xDB:
            while cursor < len(table):
                identity = table[cursor]
                if identity >> 4 or identity & 15 > 3 or cursor + 65 > len(table):
                    raise IclError('Baseline JPEG quantization table is invalid')
                quantization.add(identity & 15);cursor += 65
        elif marker == 0xC4:
            while cursor < len(table):
                if cursor + 17 > len(table):raise IclError('JPEG Huffman table is truncated')
                identity = table[cursor];symbols = sum(table[cursor + 1:cursor + 17])
                if identity >> 4 > 1 or identity & 15 > 3 or symbols > 256 or cursor + 17 + symbols > len(table):
                    raise IclError('JPEG Huffman table bounds/type are invalid')
                huffman.add((identity >> 4, identity & 15));cursor += 17 + symbols
    for index in range(frame[5]):
        factor, table_id = frame[7 + 3 * index:9 + 3 * index]
        if not 1 <= factor >> 4 <= 4 or not 1 <= factor & 15 <= 4 or table_id not in quantization:
            raise IclError('JPEG sampling factors or quantization-table reference is invalid')
    sos = segments[-1]
    payload = sos['payload']
    if not payload or payload[0] != frame[5]:
        raise IclError('Baseline JPEG must have a single interleaved SOS for all components')
    expected = 6 + 2 * payload[0]
    extra = sos['length'] - expected
    allowed = (0x00, 0xFF) if allow_zero_sos_padding else (0xFF,)
    if not 0 <= extra <= 3 or any(v not in allowed for v in payload[expected - 2:]):
        raise IclError('JPEG SOS has invalid DGUS alignment padding')
    if payload[expected - 5:expected - 2] != b'\x00\x3F\x00':
        raise IclError('JPEG SOS is not Baseline sequential encoding')
    if len({frame[6 + 3 * i] for i in range(frame[5])}) != frame[5]:
        raise IclError('JPEG SOF component IDs are duplicated')
    if {payload[1 + 2 * i] for i in range(payload[0])} != {frame[6 + 3 * i] for i in range(frame[5])}:
        raise IclError('JPEG SOS/SOF component IDs do not match')
    for index in range(payload[0]):
        selectors = payload[2 + 2 * index]
        if (0, selectors >> 4) not in huffman or (1, selectors & 15) not in huffman:
            raise IclError('JPEG SOS references missing Huffman tables')
    pos = sos['end']
    while pos < len(jpeg):
        marker_offset = jpeg.find(b'\xFF', pos)
        if marker_offset < 0:
            break
        end = marker_offset + 1
        while end < len(jpeg) and jpeg[end] == 0xFF:
            end += 1
        if end >= len(jpeg):
            break
        marker = jpeg[end]
        if marker == 0x00 or 0xD0 <= marker <= 0xD7:
            pos = end + 1
            continue
        if marker == 0xD9:
            return {'segments': segments, 'width': width, 'height': height,
                    'components': frame[5], 'header_length': sos['end'],
                    'sos_offset': sos['marker_offset'], 'sos_length': sos['length'],
                    'standard_sos_length': expected, 'sos_padding': extra,
                    'eoi_offset': end - 1, 'eoi_end': end + 1}
        raise IclError(f'unexpected JPEG scan marker FF{marker:02X}; multiple scans are not supported')
    raise IclError('JPEG EOI marker FF D9 was not found in the entropy stream')


def clean_jpeg_for_icl(jpeg: bytes) -> Tuple[bytes, Dict[str, Any]]:
    """Remove metadata without decoding/re-encoding or changing compressed scans.

    Keep canonical JFIF (no thumbnail) and Adobe color-transform hints: deleting
    those indiscriminately can change decoded colors. Remove other APPn/COM,
    restore standard SOS length, and drop bytes after the first real EOI.
    """
    layout = _jpeg_layout(jpeg, allow_zero_sos_padding=True)
    result = bytearray(b'\xFF\xD8')
    removed: List[Dict[str, Any]] = []
    preserved: List[str] = []
    for segment in layout['segments']:
        marker, payload = segment['marker'], segment['payload']
        raw = jpeg[segment['start']:segment['end']]
        if marker == 0xDA:
            result.extend(jpeg[segment['start']:segment['length_offset']])
            length = layout['standard_sos_length']
            result.extend(length.to_bytes(2, 'big'))
            result.extend(payload[:length - 2])
        elif marker == 0xE0 and payload.startswith(b'JFIF\x00'):
            if len(payload) < 14 or len(payload) != 14 + 3 * payload[12] * payload[13]:
                raise IclError('malformed JFIF APP0 thumbnail bounds')
            canonical = payload[:12] + b'\x00\x00'
            result.extend(b'\xFF\xE0\x00\x10' + canonical)
            preserved.append('JFIF color/density header (thumbnail removed)')
            if len(payload) > 14:
                removed.append({'marker': 'FFE0', 'kind': 'JFIF thumbnail', 'bytes': len(payload) - 14})
        elif marker == 0xEE and payload.startswith(b'Adobe'):
            if len(payload) < 12 or payload[11] not in (0, 1, 2):
                raise IclError('malformed Adobe APP14 color-transform hint')
            result.extend(b'\xFF\xEE\x00\x0E' + payload[:12])
            preserved.append('Adobe color-transform hint')
            if len(payload) > 12:
                removed.append({'marker': 'FFEE', 'kind': 'Adobe trailing application data', 'bytes': len(payload) - 12})
        elif 0xE0 <= marker <= 0xEF or marker == 0xFE:
            kind = ('EXIF' if payload.startswith(b'Exif\x00\x00') else
                    'ICC' if payload.startswith(b'ICC_PROFILE\x00') else
                    'XMP' if b'adobe.com/x' in payload[:80] else
                    'COM' if marker == 0xFE else 'APP metadata')
            removed.append({'marker': f'FF{marker:02X}', 'kind': kind, 'bytes': len(raw)})
        else:
            result.extend(raw)
    entropy = jpeg[layout['header_length']:layout['eoi_end']]
    result.extend(entropy)
    cleaned = bytes(result)
    check = _jpeg_layout(cleaned)
    if cleaned[check['header_length']:check['eoi_end']] != entropy or (check['width'], check['height']) != (layout['width'], layout['height']):
        raise IclError('lossless JPEG metadata cleanup changed dimensions or entropy data')
    return cleaned, {'source_bytes': len(jpeg), 'clean_bytes': len(cleaned),
        'source_header_length': layout['header_length'], 'clean_header_length': check['header_length'],
        'removed_segments': removed, 'preserved_hints': preserved,
        'removed_segment_bytes': sum(s['bytes'] for s in removed),
        'removed_trailing_bytes': len(jpeg) - layout['eoi_end'],
        'restored_sos_padding': layout['sos_padding'],
        'entropy_sha256': hashlib.sha256(entropy).hexdigest(), 'reencoded': False}


def _find_sos(jpeg: bytes) -> Tuple[int, int, int]:
    """Return (SOS marker offset, header end offset, SOS segment length)."""
    segment = _header_segments(jpeg)[-1]
    return segment['marker_offset'], segment['end'], segment['length']


def standard_jpeg(jpeg: bytes) -> Tuple[bytes, int]:
    """Restore a standard SOS header, preserving all entropy-coded image bytes."""
    marker, end, length = _find_sos(jpeg)
    components = jpeg[marker + 4]
    if not 1 <= components <= 4:
        raise IclError('JPEG SOS component count is invalid')
    standard_length = 6 + 2 * components
    if length == standard_length:
        return jpeg, 0
    padding = length - standard_length
    extra = jpeg[marker + 2 + standard_length:end]
    if not 1 <= padding <= 3 or any(value not in (0x00, 0xFF) for value in extra):
        raise IclError('JPEG SOS contains unsupported alignment data')
    result = (jpeg[:marker + 2] + standard_length.to_bytes(2, 'big')
              + jpeg[marker + 4:marker + 2 + standard_length] + jpeg[end:])
    return result, padding


def _jpeg_dimensions(jpeg: bytes) -> Tuple[int, int]:
    """Return (width, height) from a JPEG SOF marker."""
    if not jpeg.startswith(b"\xFF\xD8"):
        raise IclError("JPEG does not start with FF D8 (SOI)")

    sof_markers = set(range(0xC0, 0xC4))
    sof_markers.update(range(0xC5, 0xC8))
    sof_markers.update(range(0xC9, 0xCC))
    sof_markers.update(range(0xCD, 0xD0))

    pos = 2
    while pos < len(jpeg):
        if jpeg[pos] != 0xFF:
            pos += 1
            continue
        while pos < len(jpeg) and jpeg[pos] == 0xFF:
            pos += 1
        if pos >= len(jpeg):
            break
        marker = jpeg[pos]
        pos += 1
        if marker == 0xDA:
            break
        if marker == 0xD9 or marker == 0xD8 or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            continue
        if pos + 2 > len(jpeg):
            break
        segment_length = struct.unpack_from(">H", jpeg, pos)[0]
        if segment_length < 2 or pos + segment_length > len(jpeg):
            raise IclError(f"JPEG marker FF{marker:02X} segment length is invalid")
        if marker in sof_markers:
            if segment_length < 7:
                raise IclError("JPEG SOF segment is too short")
            height = struct.unpack_from(">H", jpeg, pos + 3)[0]
            width = struct.unpack_from(">H", jpeg, pos + 5)[0]
            if width == 0 or height == 0:
                raise IclError("JPEG dimensions cannot be zero")
            return width, height
        pos += segment_length

    raise IclError("JPEG SOF marker was not found")


def _last_eoi(jpeg: bytes) -> int:
    return _jpeg_layout(jpeg, allow_zero_sos_padding=True)['eoi_offset']


def _parse_sos_pad_byte(value: Any) -> int:
    if isinstance(value, int):
        if value in (0x00, 0xFF):
            return value
        raise IclError(f"unsupported sos_pad_byte: 0x{value:02X} (expected 0x00 or 0xFF)")
    s = str(value).strip().lower()
    if s in ("0", "00", "0x0", "0x00"):
        return 0x00
    if s in ("255", "ff", "0xff"):
        return 0xFF
    raise IclError(f"unsupported sos_pad_byte: {value!r} (expected 00/0x00 or ff/0xFF)")


def _align_jpeg_header(jpeg: bytes, pad_byte: int = 0x00) -> Tuple[bytes, int]:
    """Align descriptor + JPEG header to 4-byte boundary (factory DGUS Tool pads SOS with 0x00)."""
    marker_pos, header_end, sos_length = _find_sos(jpeg)
    pad = (-(DESCRIPTOR_SIZE + header_end)) % 4
    if pad == 0:
        return jpeg, header_end

    if sos_length + pad > 0xFFFF:
        raise IclError("JPEG SOS length cannot be increased for 4-byte alignment")
    if pad_byte not in (0x00, 0xFF):
        raise IclError(f"unsupported SOS pad byte 0x{pad_byte:02X}; expected 0x00 or 0xFF")

    result = bytearray(jpeg)
    struct.pack_into(">H", result, marker_pos + 2, sos_length + pad)
    result[header_end:header_end] = bytes([pad_byte]) * pad
    return bytes(result), header_end + pad


def _numeric_image_files(directory: Path) -> Dict[int, Path]:
    if not directory.is_dir():
        raise IclError(f"input directory does not exist: {directory}")

    files: Dict[int, Path] = {}
    for path in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file() or path.suffix.lower() not in {".jpg", ".jpeg"}:
            continue
        if not path.stem.isdecimal():
            raise IclError(f"JPEG filename must be a decimal icon ID: {path.name}")
        icon_id = int(path.stem, 10)
        if icon_id > MAX_ID:
            raise IclError(f"icon ID out of range 0..65535: {path.name}")
        if icon_id in files:
            raise IclError(f"duplicate icon ID {icon_id}: {files[icon_id].name} and {path.name}")
        files[icon_id] = path

    if not files:
        raise IclError(f"no .jpg/.jpeg files found in {directory}")
    return files


def _manifest_values(path: Optional[Path]) -> Dict[str, Any]:
    if path is None:
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise IclError(f"cannot read manifest {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise IclError(f"invalid manifest JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise IclError("manifest root must be a JSON object")
    return value


def _prepare_pack_entry(icon_id: int, source: Path, sos_pad_byte: int = 0x00) -> PackEntry:
    try:
        jpeg = source.read_bytes()
    except OSError as exc:
        raise IclError(f"cannot read {source}: {exc}") from exc

    jpeg, metadata = clean_jpeg_for_icl(jpeg)
    width, height = _jpeg_dimensions(jpeg)
    jpeg, header_length = _align_jpeg_header(jpeg, pad_byte=sos_pad_byte)
    if header_length > MAX_JPEG_HEADER_LENGTH:
        raise IclError(f"JPEG header is larger than 0x8000: {source.name}")

    payload = jpeg[header_length:]
    extra_pad = (-(len(payload) + 8)) % 4
    payload += b"\x00" * (8 + extra_pad)
    payload_size = len(payload)
    if payload_size > 0xFFFFFFFF:
        raise IclError(f"JPEG data is too large for ICL: {source.name}")

    descriptor = struct.pack(">HHHI", width, height, header_length, payload_size)
    block = descriptor + jpeg[:header_length] + payload
    if len(block) % 4 != 0:
        raise IclError(f"internal error: unaligned ICL block for {source.name}")
    metadata['packed_header_length'] = header_length
    return PackEntry(icon_id, source, width, height, header_length, payload_size, block, metadata)


def _pack(
    input_dir: Path,
    output_file: Path,
    manifest_path: Optional[Path],
    max_id_arg: Optional[int],
    encryption_arg: Optional[int],
    sos_pad_byte_arg: Optional[str] = None,
) -> Dict[str, Any]:
    images = _numeric_image_files(input_dir)
    manifest = _manifest_values(manifest_path)

    manifest_max = manifest.get("max_id", manifest.get("icon_id_max"))
    if manifest_max is not None:
        manifest_max = int(manifest_max)
    max_id = max_id_arg if max_id_arg is not None else (manifest_max if manifest_max is not None else max(images))
    if max_id < 0 or max_id > MAX_ID:
        raise IclError("ICON_ID_MAX must be in range 0..65535")
    if max(images) > max_id:
        raise IclError("input image ID is greater than ICON_ID_MAX")

    manifest_encryption = manifest.get("encryption", manifest.get("encryption_flag", 0))
    encryption = encryption_arg if encryption_arg is not None else int(manifest_encryption or 0)
    if encryption < 0 or encryption > 0xFF:
        raise IclError("encryption flag must be in range 0..255")
    if encryption != 0:
        raise IclError("non-zero encryption flags are not supported; use --encryption 0 only after confirming the source is not encrypted")

    if sos_pad_byte_arg is not None:
        sos_pad_byte = _parse_sos_pad_byte(sos_pad_byte_arg)
    elif manifest.get("sos_pad_byte") is not None:
        sos_pad_byte = _parse_sos_pad_byte(manifest["sos_pad_byte"])
    else:
        sos_pad_byte = 0x00

    entries = [_prepare_pack_entry(icon_id, images[icon_id], sos_pad_byte=sos_pad_byte) for icon_id in sorted(images)]
    data_start = FIXED_HEADER_SIZE + 4 * (max_id + 1)
    result = bytearray(data_start)
    result[:6] = MAGIC
    result[12] = FILE_TYPE
    index_mode = manifest.get("index_mode", "max_id")
    if index_mode not in ("max_id", "count"):
        raise IclError("manifest index_mode must be max_id or count")
    header_id = max_id + 1 if index_mode == "count" else max_id
    if header_id > MAX_ID:
        raise IclError("legacy count-mode header cannot represent 65536 index entries")
    struct.pack_into(">H", result, 13, header_id)
    result[15] = encryption

    pointers = [0] * (max_id + 1)
    for entry in entries:
        if len(result) % 4 != 0:
            raise IclError("internal error: data area is not 4-byte aligned")
        pointers[entry.icon_id] = len(result)
        result.extend(entry.block)

    for icon_id, offset in enumerate(pointers):
        struct.pack_into(">I", result, 0x10 + icon_id * 4, offset)
    struct.pack_into(">I", result, 8, len(result) - 8)
    struct.pack_into("<H", result, 6, _crc16_ansi(bytes(result[8:])))

    verified, structural_warnings = _parse_icl(bytes(result))
    if structural_warnings:
        raise IclError('generated ICL failed strict validation: ' + '; '.join(structural_warnings))
    for entry, checked in zip(entries, verified['entries']):
        if checked['icon_id'] != entry.icon_id or checked['header_length'] != entry.header_length:
            raise IclError('generated ICL index/descriptor verification failed')

    try:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_bytes(result)
    except OSError as exc:
        raise IclError(f"cannot write {output_file}: {exc}") from exc

    return {
        "file": str(output_file),
        "bytes": len(result),
        "max_id": max_id,
        "images": len(entries),
        "sos_pad_byte": sos_pad_byte,
        "crc": verified['crc']['computed'],
        "metadata_cleanup": [{"icon_id": e.icon_id, **(e.metadata or {})} for e in entries],
        "advisories": verified.get('advisories', []),
        "strict_validation": True,
    }


def _parse_icl(
    data: bytes,
    verify_crc: bool = True,
    verify_length: bool = True,
    strict: bool = True,
) -> Tuple[Dict[str, Any], List[str]]:
    warnings: List[str] = []
    advisories: List[str] = []
    if len(data) < FIXED_HEADER_SIZE:
        raise IclError("file is shorter than the ICL fixed header")
    if data[:6] != MAGIC:
        raise IclError(f"invalid magic: {data[:6]!r}")
    if len(data) % 4:
        _issue(warnings, strict, 'ICL total length is not 4-byte aligned')

    stored_crc = struct.unpack_from("<H", data, 6)[0]
    declared_length = struct.unpack_from(">I", data, 8)[0]
    actual_length = len(data) - 8
    if declared_length != actual_length:
        message = f"Data_length mismatch: header 0x{declared_length:X}, actual 0x{actual_length:X}"
        if verify_length:
            raise IclError(message)
        warnings.append(message)

    computed_crc = _crc16_ansi(data[8:])
    crc_ok = stored_crc == computed_crc
    if not crc_ok:
        message = f"CRC mismatch: stored 0x{stored_crc:04X}, computed 0x{computed_crc:04X}"
        if verify_crc:
            raise IclError(message)
        warnings.append(message)

    file_type = data[12]
    if file_type != FILE_TYPE:
        raise IclError(f"unsupported ICL file type 0x{file_type:02X}; expected 0x04")
    max_id = struct.unpack_from(">H", data, 13)[0]
    encryption = data[15]
    if encryption:
        raise IclError('encrypted JPEG blocks cannot be strictly inspected or repacked')
    table_end = FIXED_HEADER_SIZE + 4 * (max_id + 1)
    if table_end > len(data):
        raise IclError("ICON_ID_MAX makes the index table extend past the file")

    pointers = [struct.unpack_from(">I", data, 0x10 + icon_id * 4)[0] for icon_id in range(max_id + 1)]
    header_id = max_id
    index_mode = "max_id"
    # Some older DGUS libraries store the index count rather than maximum ID.
    # Accept that layout only when the first data block starts exactly at its
    # alternative table boundary; subsequent descriptor/bounds checks still run.
    offsets = [pointer for pointer in pointers if pointer]
    if max_id > 0 and offsets and min(offsets) == table_end - 4:
        index_mode = "count"
        pointers = pointers[:-1]
        max_id -= 1
        table_end -= 4
    nonzero = [(icon_id, offset) for icon_id, offset in enumerate(pointers) if offset]
    seen_offsets = set()
    for icon_id, offset in nonzero:
        if offset in seen_offsets:
            raise IclError(f"duplicate index offset 0x{offset:X} (icon {icon_id})")
        seen_offsets.add(offset)
        if offset < table_end:
            raise IclError(f"icon {icon_id} points inside the header/index table: 0x{offset:X}")
        if offset % 4 != 0:
            _issue(warnings, strict, f"icon {icon_id} offset is not 4-byte aligned: 0x{offset:X}")
        if offset + DESCRIPTOR_SIZE > len(data):
            raise IclError(f"icon {icon_id} descriptor is outside the file")

    parsed: List[Dict[str, Any]] = []
    intervals: List[Tuple[int, int, int]] = []
    sos_pad_bytes_seen: set[int] = set()
    ff_sos_icons: List[int] = []
    for icon_id, offset in nonzero:
        width, height, header_length, payload_size = struct.unpack_from(">HHHI", data, offset)
        if header_length == 0 or header_length > MAX_JPEG_HEADER_LENGTH:
            _issue(warnings, strict, f"icon {icon_id} has invalid JPEG header length 0x{header_length:X}")
        if (DESCRIPTOR_SIZE + header_length) % 4 != 0:
            _issue(warnings, strict, f"icon {icon_id} descriptor + JPEG header is not 4-byte aligned")
        if payload_size % 4 != 0:
            _issue(warnings, strict, f"icon {icon_id} JPEG data length is not 4-byte aligned")

        jpeg_start = offset + DESCRIPTOR_SIZE
        block_end = jpeg_start + header_length + payload_size
        if block_end > len(data):
            raise IclError(f"icon {icon_id} JPEG block is outside the file")
        jpeg = data[jpeg_start:block_end]
        if not jpeg.startswith(b"\xFF\xD8"):
            raise IclError(f"icon {icon_id} JPEG does not start with FF D8")

        layout = _jpeg_layout(jpeg, allow_zero_sos_padding=True)
        entry_sos_pad_byte: Optional[int] = None
        if layout['sos_padding']:
            pad_vals = set(layout['segments'][-1]['payload'][layout['standard_sos_length'] - 2:])
            sos_pad_bytes_seen.update(pad_vals)
            if len(pad_vals) == 1:
                entry_sos_pad_byte = next(iter(pad_vals))
            if 0xFF in pad_vals:
                ff_sos_icons.append(icon_id)
        calculated_header_length = layout['header_length']
        if calculated_header_length != header_length:
            _issue(warnings, strict, f"icon {icon_id} JPEG header length mismatch: descriptor 0x{header_length:X}, calculated 0x{calculated_header_length:X}")

        eoi = layout['eoi_offset']
        if eoi + 2 > len(jpeg):
            raise IclError(f"icon {icon_id} JPEG EOI is outside its block")
        trailing = jpeg[eoi + 2:]
        if len(trailing) < 8:
            _issue(warnings, strict, f"icon {icon_id} has fewer than 8 bytes after JPEG EOI")
        if trailing and any(byte != 0 for byte in trailing):
            _issue(warnings, strict, f"icon {icon_id} has non-zero bytes after JPEG EOI")

        jpeg_width, jpeg_height = _jpeg_dimensions(jpeg)
        if (jpeg_width, jpeg_height) != (width, height):
            _issue(warnings, strict, f"icon {icon_id} dimensions mismatch: descriptor {width}x{height}, JPEG {jpeg_width}x{jpeg_height}")

        metadata_markers = [f"FF{s['marker']:02X}" for s in layout['segments']
                            if (0xE1 <= s['marker'] <= 0xEF and not
                                (s['marker'] == 0xEE and s['payload'].startswith(b'Adobe')))
                            or s['marker'] == 0xFE
                            or (s['marker'] == 0xE0 and not s['payload'].startswith(b'JFIF\x00'))]
        if metadata_markers:
            advisories.append(f"icon {icon_id} contains application metadata ({','.join(metadata_markers)}); structural validity does not guarantee panel compatibility")
        if header_length > JPEG_HEADER_WARNING_BYTES:
            advisories.append(f"icon {icon_id} JPEG header is {header_length} bytes; exceeds advisory threshold {JPEG_HEADER_WARNING_BYTES}, verify the target panel (not a universal hardware limit)")

        intervals.append((offset, block_end, icon_id))
        parsed.append({
            "icon_id": icon_id,
            "offset": offset,
            "width": width,
            "height": height,
            "header_length": header_length,
            "payload_size": payload_size,
            "jpeg_size_with_padding": len(jpeg),
            "eoi_offset": eoi,
            "padding_bytes": len(trailing),
            "sos_pad_byte": entry_sos_pad_byte,
            "metadata_markers": metadata_markers,
            "entropy_sha256": hashlib.sha256(jpeg[layout['header_length']:layout['eoi_end']]).hexdigest(),
        })

    intervals.sort()
    if intervals and intervals[0][0] > table_end:
        warnings.append(f'gap of {intervals[0][0] - table_end} bytes before the first JPEG block')
    for (_, previous_end, previous_id), (next_start, _, next_id) in zip(intervals, intervals[1:]):
        if next_start < previous_end:
            raise IclError(f"icon blocks overlap: {previous_id} and {next_id}")
        if next_start > previous_end:
            warnings.append(f"gap of {next_start - previous_end} bytes between icon {previous_id} and {next_id}")
    last_end = intervals[-1][1] if intervals else table_end
    if last_end != len(data):
        warnings.append(f'{len(data) - last_end} unindexed bytes after the last JPEG block')

    parsed.sort(key=lambda item: item["icon_id"])
    if ff_sos_icons:
        sample = ",".join(str(i) for i in ff_sos_icons[:5]) + ("..." if len(ff_sos_icons) > 5 else "")
        advisories.append(f'{len(ff_sos_icons)} icon(s) use 0xFF SOS padding (IDs: {sample}); real DWIN DGUS Tool factory ICLs typically use 0x00 (repack with --sos-pad-byte 00 if target panel has icon glitches)')
    detected_sos_pad_byte: Optional[int] = None
    if len(sos_pad_bytes_seen) == 1:
        detected_sos_pad_byte = next(iter(sos_pad_bytes_seen))
    elif 0x00 in sos_pad_bytes_seen:
        detected_sos_pad_byte = 0x00
    info: Dict[str, Any] = {
        "format": "DGUS_3 ICL",
        "type": file_type,
        "max_id": max_id,
        "header_icon_id_value": header_id,
        "index_mode": index_mode,
        "encryption": encryption,
        "sos_pad_byte": detected_sos_pad_byte if detected_sos_pad_byte is not None else 0x00,
        "sos_pad_bytes_seen": sorted(f"0x{b:02X}" for b in sos_pad_bytes_seen),
        "bytes": len(data),
        "data_length": declared_length,
        "crc": {
            "stored": stored_crc,
            "computed": computed_crc,
            "ok": crc_ok,
        },
        "index_table_end": table_end,
        "entries": parsed,
        "advisories": advisories,
    }
    return info, warnings


def _manifest_from_info(info: Dict[str, Any], source_file: Path) -> Dict[str, Any]:
    result = dict(info)
    result["source_file"] = str(source_file)
    return result


def _unpack(
    input_file: Path,
    output_dir: Path,
    manifest_path: Optional[Path],
    no_manifest: bool,
    keep_padding: bool,
    ignore_crc: bool,
    ignore_length: bool,
    lenient: bool,
    digits: int,
) -> Dict[str, Any]:
    try:
        data = input_file.read_bytes()
    except OSError as exc:
        raise IclError(f"cannot read {input_file}: {exc}") from exc
    info, warnings = _parse_icl(
        data,
        verify_crc=not ignore_crc,
        verify_length=not ignore_length,
        strict=not lenient,
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    width = max(digits, len(str(info["max_id"])))
    restored_headers = 0

    for entry in info["entries"]:
        offset = entry["offset"]
        jpeg_start = offset + DESCRIPTOR_SIZE
        jpeg_end = jpeg_start + entry["header_length"] + entry["payload_size"]
        jpeg = data[jpeg_start:jpeg_end]
        if keep_padding:
            output, removed = jpeg, 0
        else:
            output, removed = standard_jpeg(jpeg[: entry["eoi_offset"] + 2])
        restored_headers += bool(removed)
        entry['sos_padding_removed'] = removed
        entry['exported_jpeg_bytes'] = len(output)
        filename = f"{entry['icon_id']:0{width}d}.jpg"
        (output_dir / filename).write_bytes(output)

    if not no_manifest:
        manifest_file = manifest_path or (output_dir / "manifest.json")
        manifest_file.parent.mkdir(parents=True, exist_ok=True)
        manifest_file.write_text(
            json.dumps(_manifest_from_info(info, input_file), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return {"file": str(input_file), "output_dir": str(output_dir), "images": len(info["entries"]),
            "restored_headers": restored_headers, "warnings": warnings, "info": info}


def _check(input_file: Path, ignore_crc: bool, ignore_length: bool, lenient: bool) -> Dict[str, Any]:
    try:
        data = input_file.read_bytes()
    except OSError as exc:
        raise IclError(f"cannot read {input_file}: {exc}") from exc
    info, warnings = _parse_icl(
        data,
        verify_crc=not ignore_crc,
        verify_length=not ignore_length,
        strict=not lenient,
    )
    return {"file": str(input_file), "valid": not warnings, "warnings": warnings,
            "advisories": info['advisories'], "hardware_compatibility_verified": False, "info": info}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pack, unpack and validate DGUS_3 JPEG ICL files")
    sub = parser.add_subparsers(dest="command", required=True)

    pack = sub.add_parser("pack", help="pack numeric .jpg/.jpeg files into an ICL")
    pack.add_argument("input_dir", type=Path)
    pack.add_argument("output_file", type=Path)
    pack.add_argument("--manifest", type=Path, help="manifest from unpack; preserves max_id and empty IDs")
    pack.add_argument("--max-id", type=_number, help="override ICON_ID_MAX")
    pack.add_argument("--encryption", type=_number, help="encryption marker; only 0 is supported")
    pack.add_argument("--sos-pad-byte", choices=["00", "ff", "0x00", "0xFF", "0xff", "0", "255"],
                      help="byte used to 4-byte align SOS header (default: preserve manifest or 0x00 to match factory DGUS Tool)")

    unpack = sub.add_parser("unpack", help="validate and extract JPEGs from an ICL")
    unpack.add_argument("input_file", type=Path)
    unpack.add_argument("output_dir", type=Path)
    unpack.add_argument("--manifest", type=Path, help="manifest output path; default is output_dir/manifest.json")
    unpack.add_argument("--no-manifest", action="store_true")
    unpack.add_argument("--keep-padding", action="store_true", help="keep embedded ICL SOS alignment and post-EOI padding")
    unpack.add_argument("--ignore-crc", action="store_true")
    unpack.add_argument("--ignore-length", action="store_true")
    unpack.add_argument("--lenient", action="store_true", help="report format inconsistencies as warnings")
    unpack.add_argument("--digits", type=int, default=3, help="minimum zero-padded filename width")

    check = sub.add_parser("check", help="validate an ICL without extracting files")
    check.add_argument("input_file", type=Path)
    check.add_argument("--ignore-crc", action="store_true")
    check.add_argument("--ignore-length", action="store_true")
    check.add_argument("--lenient", action="store_true")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "pack":
            result = _pack(args.input_dir, args.output_file, args.manifest, args.max_id, args.encryption, args.sos_pad_byte)
            print(f"packed {result['images']} images -> {result['file']} ({result['bytes']} bytes), max_id={result['max_id']}, sos_pad=0x{result['sos_pad_byte']:02X}, crc=0x{result['crc']:04X}")
            for row in result['metadata_cleanup']:
                if row['removed_segments']:
                    print(f"metadata cleaned: image {row['icon_id']}, removed {row['removed_segment_bytes']} bytes; no JPEG re-encoding", file=sys.stderr)
            for warning in result['advisories']:
                print('warning: ' + warning, file=sys.stderr)
            return 0
        if args.command == "unpack":
            if args.digits < 1:
                raise IclError("--digits must be at least 1")
            result = _unpack(args.input_file, args.output_dir, args.manifest, args.no_manifest, args.keep_padding, args.ignore_crc, args.ignore_length, args.lenient, args.digits)
            print(f"unpacked {result['images']} images -> {result['output_dir']}")
            for warning in result["warnings"]:
                print(f"warning: {warning}", file=sys.stderr)
            return 0
        result = _check(args.input_file, args.ignore_crc, args.ignore_length, args.lenient)
        info = result["info"]
        print(json.dumps({
            "file": result["file"],
            "valid": result["valid"],
            "warnings": result["warnings"],
            "advisories": result['advisories'],
            "hardware_compatibility_verified": False,
            "bytes": info["bytes"],
            "max_id": info["max_id"],
            "images": len(info["entries"]),
            "sos_pad_byte": f"0x{info['sos_pad_byte']:02X}",
            "sos_pad_bytes_seen": info["sos_pad_bytes_seen"],
            "crc": info["crc"],
        }, ensure_ascii=False, indent=2))
        return 0 if result["valid"] else 2
    except (IclError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

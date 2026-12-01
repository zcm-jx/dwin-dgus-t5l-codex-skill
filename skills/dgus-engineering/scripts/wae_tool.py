"""Inspect the verified DGUS_2/type03 WAE layout and explicitly export PCM as WAV."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
from pathlib import Path
import re
import struct
import sys
import wave

from icl_tool import _crc16_ansi

BLOCK_SIZE = 0x1000
TABLE_START = 0x10
TABLE_COUNT = 256
TABLE_END = TABLE_START + TABLE_COUNT * 8
PCM_PROFILE = 's16le-32k-mono'


class WaeError(ValueError):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inspect(data):
    if len(data) < BLOCK_SIZE or data[:6] != b'DGUS_2':
        raise WaeError('Expected a DGUS_2 WAE with at least a 4096-byte header')
    if data[12] != 3:
        raise WaeError('Unsupported resource type, expected type03 WAE')
    if data[15] != 0:
        raise WaeError('Header byte 0x0F differs from the verified zero-valued profile')
    declared = struct.unpack_from('>I', data, 8)[0]
    if declared != len(data) - 8:
        raise WaeError('Data_length differs from file length minus 8')
    stored = struct.unpack_from('<H', data, 6)[0]
    actual = _crc16_ansi(data[8:])
    if stored != actual:
        raise WaeError('CRC16 mismatch')
    count = struct.unpack_from('>H', data, 13)[0]
    entries = []
    warnings = []
    for identifier in range(TABLE_COUNT):
        offset, size = struct.unpack_from('>II', data, TABLE_START + identifier * 8)
        if offset == size == 0:
            continue
        if offset < BLOCK_SIZE or offset % BLOCK_SIZE or size < 2 or size % 2:
            raise WaeError(f'Invalid block offset or 16-bit segment length at audio ID {identifier}')
        if offset + size > len(data):
            raise WaeError(f'Audio ID {identifier} extends beyond the file')
        payload = data[offset:offset + size]
        entries.append({'id': identifier, 'offset': offset, 'length': size,
                        'payload_sha256': sha(payload), 'sample_words': size // 2,
                        'last_word_hex': payload[-2:].hex()})
    if count != len(entries):
        raise WaeError('Header count differs from populated index count')
    cursor = BLOCK_SIZE
    alignment_bytes = 0
    canonical = len(data) % BLOCK_SIZE == 0
    for entry in sorted(entries, key=lambda row: row['offset']):
        start, end = entry['offset'], entry['offset'] + entry['length']
        if start < cursor:
            raise WaeError('Audio segment indexes overlap')
        if start != (cursor + BLOCK_SIZE - 1) // BLOCK_SIZE * BLOCK_SIZE:
            canonical = False
        gap = data[cursor:start]
        alignment_bytes += len(gap)
        if any(gap):
            warnings.append(f"Nonzero inter-segment bytes before audio ID {entry['id']}")
        cursor = end
    trailing = data[cursor:]
    alignment_bytes += len(trailing)
    if any(trailing):
        warnings.append('Nonzero bytes follow the last indexed audio segment')
    if len(data) != (cursor + BLOCK_SIZE - 1) // BLOCK_SIZE * BLOCK_SIZE:
        canonical = False
    reserved_zero = not any(data[TABLE_END:BLOCK_SIZE])
    if not reserved_zero:
        warnings.append('Reserved header region 0x810..0xFFF contains nonzero bytes')
    return {'format': 'DGUS_2/type03 WAE', 'bytes': len(data), 'data_length': declared,
            'file_sha256': sha(data), 'crc': {'stored': stored, 'computed': actual, 'ok': True},
            'segment_count': count, 'highest_audio_id': max((row['id'] for row in entries), default=None),
            'index_count': TABLE_COUNT, 'reserved_zero': reserved_zero,
            'canonical_4096_layout': canonical, 'alignment_bytes': alignment_bytes,
            'entries': entries, 'warnings': warnings,
            'sample_rate_encoded_in_verified_header': False, 'source_modified': False}


def rebuild_sample(data):
    """Reconstruct only the verified canonical layout to cross-check byte semantics."""
    info = inspect(data)
    if not info['canonical_4096_layout'] or not info['reserved_zero'] or info['warnings']:
        raise WaeError('Sample is outside the canonical layout used for byte reconstruction')
    result = bytearray(BLOCK_SIZE)
    result[:6] = b'DGUS_2'
    result[12] = 3
    struct.pack_into('>H', result, 13, info['segment_count'])
    for entry in sorted(info['entries'], key=lambda row: row['offset']):
        offset = len(result)
        struct.pack_into('>II', result, TABLE_START + entry['id'] * 8, offset, entry['length'])
        result.extend(data[entry['offset']:entry['offset'] + entry['length']])
        result.extend(bytes((-len(result)) % BLOCK_SIZE))
    struct.pack_into('>I', result, 8, len(result) - 8)
    struct.pack_into('<H', result, 6, _crc16_ansi(result[8:]))
    return bytes(result)


def compare_wavs(data, directory):
    info = inspect(data)
    by_id = {}
    for path in Path(directory).iterdir():
        if not path.is_file() or path.suffix.lower() != '.wav':
            continue
        match = re.match(r'^(\d{1,3})(?=$|[_\- ])', path.stem)
        if match:
            identifier = int(match[1])
            if identifier in by_id:
                raise WaeError('Duplicate source WAV audio ID ' + str(identifier))
            by_id[identifier] = path
    rows = []
    for entry in info['entries']:
        path = by_id.get(entry['id'])
        if path is None:
            rows.append({'id': entry['id'], 'source_wav_found': False})
            continue
        with wave.open(str(path), 'rb') as source:
            params = source.getparams()
            pcm = source.readframes(params.nframes)
        raw = data[entry['offset']:entry['offset'] + entry['length']]
        row = {'id': entry['id'], 'source': str(path), 'source_wav_found': True,
               'source_wav_sha256': sha(path.read_bytes()), 'source_pcm_sha256': sha(pcm),
               'channels': params.nchannels, 'sample_width': params.sampwidth, 'rate': params.framerate,
               'source_pcm_bytes': len(pcm), 'wae_payload_bytes': len(raw),
               'exact_payload_match': raw == pcm, 'length_difference': len(raw) - len(pcm)}
        if (params.nchannels, params.sampwidth, params.framerate, params.comptype) == (1, 2, 32000, 'NONE') and len(raw) == len(pcm) + 2:
            original = [value[0] for value in struct.iter_unpack('<h', pcm)]
            packed = [value[0] for value in struct.iter_unpack('<h', raw[:-2])]
            differences = [i for i, (a, b) in enumerate(zip(original, packed)) if a != b]
            errors = []
            for i, (a, b) in enumerate(zip(original[:160], packed[:160])):
                predicted = a * (i + 1) / 160
                rounded = math.floor(predicted + 0.5) if predicted >= 0 else math.ceil(predicted - 0.5)
                errors.append(abs(rounded - b))
            row.update(extra_tail_word_hex=raw[-2:].hex(),
                       equal_after_first_160_samples=raw[320:-2] == pcm[320:],
                       differing_samples=len(differences),
                       last_differing_sample=max(differences, default=None),
                       linear_160_sample_fade_max_rounding_error=max(errors, default=0))
        rows.append(row)
    return {'source_directory': str(Path(directory).resolve()), 'comparisons': rows,
            'matched_ids': sum(row['source_wav_found'] for row in rows)}


def unpack_wavs(data, output, profile):
    if profile != PCM_PROFILE:
        raise WaeError('WAV export requires an explicit verified PCM profile')
    info = inspect(data)
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.mkdir()
    created = []
    try:
        for entry in info['entries']:
            pcm = data[entry['offset']:entry['offset'] + entry['length']]
            stream = io.BytesIO()
            with wave.open(stream, 'wb') as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(32000)
                audio.writeframes(pcm)
            path = output / f"{entry['id']:03}.wav"
            with path.open('xb') as target:
                created.append(path)
                target.write(stream.getvalue())
            with wave.open(str(path), 'rb') as verified:
                if verified.readframes(verified.getnframes()) != pcm:
                    raise WaeError('Exported WAV sample payload changed')
    except BaseException:
        for path in reversed(created):
            path.unlink()
        output.rmdir()
        raise
    return {'output': str(output), 'wav_count': len(created), 'pcm_profile': profile,
            'payload_bytes_preserved': True, 'source_modified': False}


def write_report(path, report):
    path = Path(path)
    if not path.parent.is_dir():
        raise WaeError('Report parent directory must already exist')
    with path.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('check', 'unpack'):
        command = commands.add_parser(name)
        command.add_argument('source', type=Path)
        command.add_argument('--report', type=Path)
        if name == 'check':
            command.add_argument('--wav-dir', type=Path)
        else:
            command.add_argument('output', type=Path)
            command.add_argument('--profile', required=True, choices=[PCM_PROFILE])
    args = parser.parse_args(argv)
    try:
        if args.report and (args.report.exists() or not args.report.parent.is_dir()):
            raise WaeError('Report must be a new file in an existing directory')
        data = args.source.read_bytes()
        result = {'success': True, 'source': str(args.source.resolve()), 'info': inspect(data)}
        if args.command == 'check' and args.wav_dir:
            result['source_wavs'] = compare_wavs(data, args.wav_dir)
        if args.command == 'unpack':
            result['export'] = unpack_wavs(data, args.output, args.profile)
        if sha(args.source.read_bytes()) != result['info']['file_sha256']:
            raise WaeError('Source file changed during inspection')
        if args.report:
            write_report(args.report, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, struct.error, wave.Error) as error:
        print(json.dumps({'success': False, 'error': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

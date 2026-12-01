"""Loss-minimizing DGUS ICL renumbering, preview, backup and undo.

Only declared NRBF resource members and two documented CFG resource bytes are
edited. No BinaryFormatter, no DLL loading, no 13/14 generation or replacement.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import struct
import tempfile
from typing import Callable
import uuid

from dgus_nrbf import Array, FORMATS, NrbfError, Object, Stream, Value, encode_string, member_name


class RenameError(ValueError):
    pass


RESOURCE_NAME = re.compile(r'^(\d{1,3})(?!\d)([^\r\n]*)\.icl$', re.IGNORECASE)
NUMBER_PREFIX = re.compile(r'^(\d{1,3})(?=[^0-9]|$)')
BACKUP_DIR = '_icl_rename_backups'
LOCK_NAME = '.dgus-icl-rename.lock'
NOR_SLOT_BYTES = 256 * 1024
OTHER_RESOURCES = {'.bin', '.hzk', '.dzk', '.gtf', '.wae', '.uic', '.lib'}
FILE_FIELDS = {'icofilename', 'iclfilename', 'icofilename0', 'icofilename1', 'icofilename2'}
LIB_FIELDS = {'iconlib', 'icolib', 'icllib', 'iconlib0', 'iconlib1', 'iconlib2', 'iconlibid'}
IGNORED_TEXT_FIELDS = {'dataconfig', 'ftdesc', 'varms', 'name', 'varname', 'desc'}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def checked_path(root: Path, relative: str) -> Path:
    relative_path = Path(relative)
    if relative_path.is_absolute() or PureWindowsPath(relative).is_absolute() or '..' in relative_path.parts:
        raise RenameError('拒绝访问工程以外的路径：' + relative)
    candidate = root / relative_path
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise RenameError('路径超出工程目录：' + relative)
    current = candidate
    while current != root:
        if _is_link(current):
            raise RenameError('不处理符号链接或目录联接：' + str(current))
        current = current.parent
    return candidate


def project_root(value: str | Path) -> Path:
    selected = Path(value).expanduser().absolute()
    if selected.is_file() and selected.suffix.lower() == '.hmi':
        selected = selected.parent
    elif selected.name.lower() in ('dwin_set', 'tft'):
        selected = selected.parent
    if _is_link(selected):
        raise RenameError('工程根目录不能是符号链接或目录联接。')
    root = selected.resolve()
    if not root.is_dir() or not (root / 'DWIN_SET').is_dir() or not (root / 'TFT').is_dir():
        raise RenameError('请选择含有 HMI、TFT 和 DWIN_SET 的 DGUS 工程文件夹。')
    if not any(p.suffix.lower() == '.hmi' for p in root.iterdir() if p.is_file()):
        raise RenameError('工程根目录未找到 .hmi 文件。')
    checked_path(root, 'DWIN_SET')
    checked_path(root, 'TFT')
    return root


def tft_paths(root: Path) -> list[Path]:
    paths = [p for p in root.iterdir() if p.is_file() and p.suffix.lower() == '.tft']
    for folder, dirs, files in os.walk(root / 'TFT', followlinks=False):
        for name in dirs:
            checked_path(root, str((Path(folder) / name).relative_to(root)))
        paths.extend(Path(folder) / name for name in files if Path(name).suffix.lower() == '.tft')
    for path in paths:
        checked_path(root, str(path.relative_to(root)))
    return sorted(paths, key=lambda p: str(p.relative_to(root)).casefold())


def tracked_paths(root: Path) -> list[Path]:
    paths = tft_paths(root)
    paths.extend(p for p in root.iterdir() if p.is_file() and p.suffix.lower() == '.hmi')
    paths.extend(p for p in (root / 'DWIN_SET').iterdir() if p.is_file())
    for path in paths:
        checked_path(root, str(path.relative_to(root)))
    return sorted(set(paths), key=lambda p: str(p.relative_to(root)).casefold())


def snapshot(root: Path, notify: Callable[[str], None] | None = None) -> dict[str, str]:
    result = {}
    for path in tracked_paths(root):
        if notify:
            notify('检查：' + str(path.relative_to(root)))
        result[path.relative_to(root).as_posix()] = file_digest(path)
    return result


def _resource_id(name: str) -> int | None:
    matched = RESOURCE_NAME.fullmatch(PureWindowsPath(name).name)
    return int(matched.group(1)) if matched else None


def _field_state(stream: Stream) -> dict[tuple[int, str], object]:
    result = {}
    for oid, obj in stream.objects.items():
        if isinstance(obj, Object):
            result[oid, '#class'] = (obj.info.name, tuple(obj.info.names), repr(obj.info.types), obj.info.library)
        elif isinstance(obj, Array):
            result[oid, '#array'] = (obj.lengths, obj.primitive, obj.raw)
    for oid, name, value in stream.all_slots():
        resolved = stream.resolve(value)
        if isinstance(resolved, Value):
            result[oid, name] = (resolved.kind, resolved.primitive, resolved.value)
        else:
            result[oid, name] = ('object-reference', resolved.object_id)
    return result


def resource_members(stream: Stream):
    for obj in stream.objects.values():
        if not isinstance(obj, Object) or not obj.info.name.startswith('BizDraw.'):
            continue
        for name, value in obj.fields.items():
            normalized = member_name(name)
            scalar = stream.scalar(value)
            if normalized in FILE_FIELDS and isinstance(scalar, str):
                yield obj, name, value, 'filename', scalar
            elif normalized in LIB_FIELDS and isinstance(scalar, int) and not isinstance(scalar, bool):
                yield obj, name, value, 'library', scalar


def patch_tft(data: bytes, mapping: dict[int, tuple[str, str, int]]) -> tuple[bytes, list[dict]]:
    stream = Stream(data)
    changes: list[dict] = []
    targets: list[tuple[Object, str, Value, object, object]] = []
    for obj, name, value, kind, old in resource_members(stream):
        old_id = _resource_id(old) if kind == 'filename' else old
        if old_id not in mapping:
            continue
        source_name, target_name, new_id = mapping[old_id]
        if kind == 'filename':
            # Keep a directory prefix when present; update the actual target basename.
            slash = max(old.rfind('/'), old.rfind('\\'))
            new = old[:slash+1] + target_name
        else:
            new = new_id
        if old == new:
            continue
        targets.append((obj, name, value, old, new))
        changes.append({'object_id': obj.object_id, 'type': obj.info.name, 'field': name,
                        'before': old, 'after': new})
    # Unknown ICL-looking resource fields must not be silently left stale.
    for obj in stream.objects.values():
        if not isinstance(obj, Object) or not obj.info.name.startswith('BizDraw.'):
            continue
        for name, slot in obj.fields.items():
            value = stream.scalar(slot)
            if (isinstance(value, str) and _resource_id(value) in mapping
                    and member_name(name) not in FILE_FIELDS | IGNORED_TEXT_FIELDS):
                raise RenameError(f'未识别的 ICL 引用字段 {obj.info.name}.{name}，停止以免遗漏。')
    if not targets:
        return data, []
    for obj in stream.objects.values():
        if not isinstance(obj, Object):
            continue
        fields = {member_name(k): stream.scalar(v) for k, v in obj.fields.items()}
        name, number = fields.get('icofilename'), fields.get('iconlib')
        if isinstance(name, str) and _resource_id(name) in mapping and isinstance(number, int):
            if _resource_id(name) != number:
                raise RenameError(f'原控件的库文件名与库号不一致：{obj.info.name}，{name} / {number}；请先核对。')
    patches: dict[tuple[int, int], bytes] = {}
    string_targets: dict[int, list[tuple[Object, str, Value, str]]] = defaultdict(list)
    for obj, name, slot, old, new in targets:
        resolved = stream.resolve(slot)
        if isinstance(new, str):
            if not isinstance(resolved, Value) or resolved.kind != 'string':
                raise RenameError('ICL 文件名不是字符串记录。')
            string_targets[resolved.start].append((obj, name, slot, new))
        else:
            if not isinstance(resolved, Value) or resolved.kind != 'primitive' or resolved.primitive not in FORMATS:
                raise RenameError('无法安全定位 ICL 数字库号。')
            try:
                patches[resolved.start, resolved.end] = struct.pack('<'+FORMATS[resolved.primitive], new)
            except (struct.error, OverflowError) as error:
                raise RenameError('目标库号超出原字段范围。') from error
    # CLR's ObjectManager uses the magnitude of negative value-type IDs too.
    # A new positive ID must not alias one of those inline object identities.
    new_object_id = max([0] + [abs(oid) for oid in stream.objects]) + 1
    for start, selected in string_targets.items():
        definition = next(v for v in stream.strings if v.start == start)
        uses = [(oid, name, value) for oid, name, value in stream.all_slots() if stream.resolve(value) is definition]
        selected_keys = {(obj.object_id, name) for obj, name, _, _ in selected}
        all_selected = all((oid, name) in selected_keys for oid, name, _ in uses)
        new_values = {new for _, _, _, new in selected}
        if all_selected and len(new_values) == 1:
            patches[definition.start+5, definition.end] = encode_string(next(iter(new_values)))
        else:
            # Inline new definitions: CLR 2.0 ISerializable string members cannot
            # always resolve a reference to a string defined after their object.
            # If the original definition belongs to a selected member, keep its
            # ID there and give non-resource users inline copies of the old text.
            definition_selected = any(slot.start == definition.start for _, _, slot, _ in selected)
            if definition_selected and len(new_values) != 1:
                raise RenameError('共享资源字符串要求互不相同的目标值，停止修改。')
            replacements = []
            if definition_selected:
                patches[definition.start+5, definition.end] = encode_string(next(iter(new_values)))
                replacements = [(slot, definition.value) for oid, name, slot in uses if (oid, name) not in selected_keys]
            else:
                replacements = [(slot, new) for _, _, slot, new in selected]
            for slot, new in replacements:
                if new_object_id >= 2**31:
                    raise RenameError('对象 ID 超出范围。')
                patches[slot.start, slot.end] = b'\x06' + struct.pack('<i', new_object_id) + encode_string(new)
                new_object_id += 1
    cursor, out = 0, bytearray()
    for (start, end), payload in sorted(patches.items()):
        if start < cursor:
            raise RenameError('目标字段字节区域重叠，停止修改。')
        out.extend(data[cursor:start]); out.extend(payload); cursor = end
    out.extend(data[cursor:])
    proposal = bytes(out)
    checked = Stream(proposal)
    before_state, after_state = _field_state(stream), _field_state(checked)
    expected = dict(before_state)
    for obj, name, _, _, new in targets:
        old_state = expected[obj.object_id, name]
        expected[obj.object_id, name] = (old_state[0], old_state[1], new)
    if expected != after_state or stream.libraries != checked.libraries or stream.tail != checked.tail:
        raise RenameError('修改后控件语义或原始尾部校验失败。')
    return proposal, changes


@dataclass
class FileChange:
    relative: str
    before: bytes
    after: bytes
    details: list[dict] = field(default_factory=list)


@dataclass
class Plan:
    root: Path
    renames: list[dict]
    files: list[FileChange]
    before: dict[str, str]
    scanned_tft: int
    warnings: list[str] = field(default_factory=list)
    action: str = 'rename'
    resource_kind: str = 'icl'

    @property
    def backup_dir(self) -> str:
        return '_font_rename_backups' if self.resource_kind == 'font' else BACKUP_DIR

    def report(self) -> dict:
        return {'success': True, 'mode': 'preview', 'project': str(self.root), 'action': self.action, 'resource_kind': self.resource_kind,
                'mapping': self.renames, 'scanned_tft': self.scanned_tft,
                'changed_tft': sum(c.relative.lower().endswith('.tft') for c in self.files),
                'changed_cfg': sum(c.relative.lower().endswith('.cfg') for c in self.files),
                'changed_members': sum(len(c.details) for c in self.files),
                'changes': [{'file': c.relative, 'before_sha256': digest(c.before), 'after_sha256': digest(c.after),
                             'details': c.details} for c in self.files],
                'warnings': self.warnings, 'bin_files_modified': False,
                'next_step': '重新打开/加载 DGUS 工程，并在软件中重新生成 13/14 后再下载。'}


def scan_project(value: str | Path, notify: Callable[[str], None] | None = None) -> dict:
    root = project_root(value)
    libraries, ids = [], {}
    for path in sorted((root / 'DWIN_SET').iterdir(), key=lambda p: p.name.casefold()):
        if not path.is_file() or path.suffix.lower() != '.icl':
            continue
        checked_path(root, path.relative_to(root).as_posix())
        library_id = _resource_id(path.name)
        if library_id is None or not 0 <= library_id <= 255:
            raise RenameError('ICL 文件名必须以 0–255 十进制库号开头：'+path.name)
        if library_id in ids:
            raise RenameError(f'库号 {library_id} 有多个 ICL 文件：{ids[library_id]}、{path.name}')
        ids[library_id] = path.name
        libraries.append({'name': path.name, 'id': library_id, 'bytes': path.stat().st_size,
                          'nor_slots': max(1, (path.stat().st_size+NOR_SLOT_BYTES-1)//NOR_SLOT_BYTES), 'references': 0})
    if not libraries:
        raise RenameError('DWIN_SET 中未找到 ICL 图库。')
    counts = Counter()
    sources = tft_paths(root)
    for path in sources:
        if notify:
            notify('扫描 TFT：'+path.relative_to(root).as_posix())
        try:
            stream = Stream(path.read_bytes())
            for _, _, _, kind, content in resource_members(stream):
                if kind == 'filename':
                    library_id = _resource_id(content)
                    if library_id is not None:
                        counts[library_id] += 1
        except NrbfError as error:
            raise RenameError(path.relative_to(root).as_posix()+': '+str(error)) from error
    for lib in libraries:
        lib['references'] = counts[lib['id']]
    return {'success': True, 'mode': 'scan', 'project': str(root), 'libraries': libraries,
            'scanned_tft': len(sources), 'unresolved_library_ids': sorted(set(counts)-set(ids))}


def parse_mapping(text: str) -> dict[int, int]:
    mappings = {}
    for part in re.split(r'[,;\n，；]+', text.strip()):
        if not part.strip():
            continue
        match = re.fullmatch(r'\s*(\d{1,3})(?:\.icl)?\s*(?:=|->|→|:)\s*(\d{1,3})(?:\.icl)?\s*', part, re.IGNORECASE)
        if not match:
            raise RenameError('映射格式示例：192=16,193=32,194=64；编号均为十进制。')
        old, new = map(int, match.groups())
        if old in mappings:
            raise RenameError('重复的源库号：'+str(old))
        if not 0 <= old <= 255 or not 16 <= new <= 255:
            raise RenameError('源库号范围 0–255，目标 ICL 库号范围 16–255。')
        mappings[old] = new
    return mappings


def _other_resource_slots(root: Path) -> list[tuple[int, int, str]]:
    slots = []
    for path in (root / 'DWIN_SET').iterdir():
        if not path.is_file() or path.suffix.lower() not in OTHER_RESOURCES:
            continue
        matched = NUMBER_PREFIX.match(path.name)
        if matched:
            begin = int(matched.group(1))
            end = begin + max(1, (path.stat().st_size+NOR_SLOT_BYTES-1)//NOR_SLOT_BYTES)
            slots.append((begin, end, path.name))
    return slots


def auto_mapping(info: dict, start: int = 32) -> dict[int, int]:
    """Conservative NOR 256-KiB allocation; NAND IDs require manual planning."""
    if not 16 <= start < 192:
        raise RenameError('NOR 自动预排起始编号范围为 16–191；NAND/特殊布局请手动指定。')
    root = project_root(info['project'])
    occupied = _other_resource_slots(root)
    mapping, cursor = {}, start
    for lib in sorted(info['libraries'], key=lambda l: l['id']):
        while True:
            end = cursor+lib['nor_slots']
            hit = next((slot for slot in occupied if cursor < slot[1] and slot[0] < end), None)
            if hit:
                cursor = hit[1]
                continue
            if end > 192:
                raise RenameError('自动预排超出 NOR 编号区间；请手动规划资源分区。')
            break
        mapping[lib['id']] = cursor
        occupied.append((cursor, end, lib['name']))
        cursor = end
    return mapping


def build_plan(value: str | Path, mapping: dict[int, int], notify: Callable[[str], None] | None = None) -> Plan:
    root = project_root(value)
    info = scan_project(root, notify)
    available = {lib['id']: lib for lib in info['libraries']}
    if any(old not in available for old in mapping):
        raise RenameError('映射包含工程中不存在的 ICL 库号。')
    for old, new in mapping.items():
        if isinstance(old, bool) or isinstance(new, bool) or not isinstance(old, int) or not isinstance(new, int) or not 0 <= old <= 255 or not 16 <= new <= 255:
            raise RenameError('源库号范围 0–255，目标 ICL 库号范围 16–255。')
    effective = {old: new for old, new in mapping.items() if old != new}
    if not effective:
        raise RenameError('没有实际改号；请填写不同的目标库号。')
    final_ids = [mapping.get(lib['id'], lib['id']) for lib in info['libraries']]
    if len(set(final_ids)) != len(final_ids):
        raise RenameError('目标库号重复，或目标编号被未移动的 ICL 占用。')
    before = snapshot(root, notify)
    renames, icl_mapping = [], {}
    for old, new in sorted(effective.items()):
        source = available[old]['name']
        suffix = RESOURCE_NAME.fullmatch(source).group(2)
        target = f'{new}{suffix}{Path(source).suffix}'
        old_relative, new_relative = 'DWIN_SET/'+source, 'DWIN_SET/'+target
        if (root / new_relative).exists() and new_relative.casefold() not in {'dwin_set/'+available[n]['name'].casefold() for n in effective}:
            raise RenameError('目标文件已存在：'+target)
        renames.append({'old_id': old, 'new_id': new, 'source': old_relative, 'target': new_relative,
                        'sha256': before[old_relative], 'bytes': available[old]['bytes']})
        icl_mapping[old] = (source, target, new)
    warnings = []
    # Detect obvious burn-slot conflicts instead of assuming a file name is free.
    intervals = []
    for lib in info['libraries']:
        begin = mapping.get(lib['id'], lib['id'])
        intervals.append((begin, begin+lib['nor_slots'], lib['name'], lib['id'] in effective))
    occupied = _other_resource_slots(root)
    for begin, end, name, changed in intervals:
        if not changed:
            continue
        if begin >= 192:
            warnings.append(f'{name} 目标编号 {begin} 属高编号区域；请确认目标屏 NAND/Flash 布局。')
            continue
        if end > 192:
            raise RenameError(f'{name} 按 256KiB NOR 槽位估算超出编号 191；请核对硬件布局。')
        for a, b, other in occupied:
            if begin < b and a < end:
                raise RenameError(f'{name} 的目标 NOR 槽位 [{begin},{end}) 与 {other} 冲突。')
        for a, b, other, _ in intervals:
            if other != name and a < 192 and begin < b and a < end:
                raise RenameError(f'{name} 的目标 NOR 槽位与 {other} 重叠。')
    files = []
    for path in tft_paths(root):
        relative = path.relative_to(root).as_posix()
        original = path.read_bytes()
        try:
            proposal, details = patch_tft(original, icl_mapping)
        except (NrbfError, RenameError) as error:
            raise RenameError(relative+': '+str(error)) from error
        if proposal != original:
            files.append(FileChange(relative, original, proposal, details))
            tail = Stream(original).tail
            if any(source.encode('utf-8') in tail for source, _, _ in icl_mapping.values()):
                warnings.append(f'{relative}：对象流后 {len(tail)} 字节含旧库名字样，属于未解析尾部，原样保留；不作为当前控件引用改写。')
    for path in (root / 'DWIN_SET').iterdir():
        if not path.is_file() or path.suffix.lower() != '.cfg' or not path.name.upper().startswith('T5LCFG'):
            continue
        original = path.read_bytes()
        if not original.startswith(b'T5LC1') or len(original) < 9:
            raise RenameError('无法识别 T5LCFG，未修改：'+path.name)
        proposal, details = bytearray(original), []
        offsets = [8]
        if len(original) > 0x33 and original[0x32] == 0x5A:
            offsets.append(0x33)
        for offset in offsets:
            if original[offset] in effective:
                proposal[offset] = effective[original[offset]]
                details.append({'field': '背景 ICL 库号' if offset == 8 else '替换背景 ICL 库号',
                                'offset': offset, 'before': original[offset], 'after': proposal[offset]})
        if details:
            files.append(FileChange(path.relative_to(root).as_posix(), original, bytes(proposal), details))
    # The plan must correspond to exactly one stable snapshot, not a moving project.
    if snapshot(root) != before:
        raise RenameError('扫描期间工程被修改，请关闭 DGUS 后重新预览。')
    warnings.append('库号决定烧录位置；NOR 槽位检查不代替目标屏容量/分区校验。ICL 内容及图片编号不变。')
    return Plan(root, renames, files, before, len(tft_paths(root)), warnings)


def _write_json(path: Path, value: dict) -> None:
    raw = json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
    _atomic_write(path, raw)


def _atomic_write(path: Path, data: bytes, expected: str | None = None) -> None:
    descriptor, temporary_name = tempfile.mkstemp(prefix='.icl-rename-', suffix='.tmp', dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(data); output.flush(); os.fsync(output.fileno())
        if expected is not None and (not path.exists() or file_digest(path) != expected):
            raise RenameError('写入前文件已变化：'+str(path))
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _rename(source: Path, target: Path) -> None:
    if target.exists() or target.is_symlink():
        raise RenameError('改名目标已出现，停止：'+str(target))
    if os.name == 'nt':
        os.rename(source, target)  # Windows refuses overwriting an existing target.
    else:
        os.link(source, target)  # Atomic no-replace semantics for test/non-Windows use.
        source.unlink()


def apply_plan(plan: Plan, notify: Callable[[str], None] | None = None,
               _checkpoint: Callable[[str], None] | None = None) -> dict:
    notify = notify or (lambda _: None)
    checkpoint = _checkpoint or (lambda _: None)
    root = project_root(plan.root)
    lock = root / LOCK_NAME
    try:
        lock_stream = lock.open('x', encoding='ascii')
    except FileExistsError as error:
        raise RenameError('工程有改号锁文件。确认无任务运行后，再人工处理 '+str(lock)) from error
    backup = None
    moved: list[tuple[Path, Path, Path, str]] = []
    written: list[FileChange] = []
    try:
        lock_stream.write(f'pid={os.getpid()}\n');lock_stream.flush()
        if snapshot(root) != plan.before:
            raise RenameError('工程已在预览后变化，请重新预览；没有修改任何源文件。')
        backup_base = checked_path(root, plan.backup_dir)
        backup_base.mkdir(exist_ok=True)
        backup = backup_base / (datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8])
        backup.mkdir()
        originals = backup / 'originals';originals.mkdir()
        saved = set()
        for relative in [item['source'] for item in plan.renames]+[c.relative for c in plan.files]:
            if relative in saved:
                continue
            source = checked_path(root, relative)
            destination = checked_path(originals, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            notify('备份：'+relative)
            shutil.copy2(source, destination)
            if file_digest(destination) != plan.before[relative]:
                raise RenameError('备份哈希校验失败：'+relative)
            saved.add(relative)
        manifest = {'schema': 'dgus-'+plan.resource_kind+'-rename-backup-v1', 'project': str(root), 'action': plan.action,
                    'created_utc': datetime.now(timezone.utc).isoformat(), 'status': 'prepared',
                    'renames': plan.renames,
                    'files': [{'path': c.relative, 'before_sha256': digest(c.before), 'after_sha256': digest(c.after)} for c in plan.files]}
        manifest_path = backup / 'manifest.json'
        _write_json(manifest_path, manifest)
        checkpoint('backup')
        if snapshot(root) != plan.before:
            raise RenameError('备份期间工程被修改，取消执行。')
        # Two-phase moves handle simultaneous swaps/chains without a cascade.
        for item in plan.renames:
            source, target = checked_path(root, item['source']), checked_path(root, item['target'])
            stage = source.parent / ('.icl-rename-'+uuid.uuid4().hex+'.stage')
            if file_digest(source) != item['sha256']:
                raise RenameError('资源文件在执行前发生变化。')
            _rename(source, stage);moved.append((source, target, stage, item['sha256']))
        checkpoint('staged')
        for index, (source, target, stage, sha) in enumerate(moved):
            notify('改名：'+source.name+' → '+target.name)
            _rename(stage, target)
            checkpoint('rename:'+str(index))
        for index, change in enumerate(plan.files):
            notify('更新：'+change.relative)
            _atomic_write(checked_path(root, change.relative), change.after, digest(change.before))
            written.append(change)
            checkpoint('write:'+str(index))
        expected = dict(plan.before)
        for item in plan.renames:
            expected.pop(item['source'])
        for item in plan.renames:
            expected[item['target']] = item['sha256']
        for change in plan.files:
            expected[change.relative] = digest(change.after)
        if snapshot(root) != expected:
            raise RenameError('修改后全工程受保护文件校验不一致。')
        checkpoint('verified')
        manifest['status'] = 'applied'
        _write_json(manifest_path, manifest)
        result = plan.report()
        result.update(mode='applied', backup=str(backup), manifest=str(manifest_path),
                      protected_files_unchanged=True)
        result[plan.resource_kind+'_content_sha256_unchanged'] = True
        _write_json(backup / 'report.json', result)
        return result
    except BaseException as error:
        failures = []
        for change in reversed(written):
            try:
                _atomic_write(checked_path(root, change.relative), change.before, digest(change.after))
            except Exception as rollback_error:
                failures.append(str(rollback_error))
        # Stage every surviving renamed ICL before restoring any original name.
        recovery = []
        for source, target, stage, sha in moved:
            current = stage if stage.exists() else target
            try:
                if not current.exists() or file_digest(current) != sha:
                    raise RenameError('无法确定待恢复 ICL：'+str(current))
                temporary = source.parent / ('.icl-rollback-'+uuid.uuid4().hex+'.stage')
                _rename(current, temporary);recovery.append((temporary, source))
            except Exception as rollback_error:
                failures.append(str(rollback_error))
        for temporary, source in recovery:
            try:
                _rename(temporary, source)
            except Exception as rollback_error:
                failures.append(str(rollback_error))
        if backup and (backup / 'manifest.json').exists():
            try:
                manifest['status'] = 'rollback_incomplete' if failures else 'rolled_back'
                manifest['error'] = str(error);manifest['rollback_errors'] = failures
                _write_json(backup / 'manifest.json', manifest)
            except Exception as manifest_error:
                failures.append(str(manifest_error))
        detail = '；备份：'+str(backup) if backup else ''
        if failures:
            raise RenameError('操作失败且回滚未完成，请勿生成/烧录，检查备份和冲突：'+str(error)+detail+'；'+'；'.join(failures)) from error
        raise RenameError('操作未完成；已恢复本次改动（如有）：'+str(error)+detail) from error
    finally:
        lock_stream.close()
        lock.unlink(missing_ok=True)


def restore_plan(value: str | Path, manifest_path: str | Path, resource_kind: str = 'icl') -> Plan:
    if resource_kind not in ('icl','font'):
        raise RenameError('不支持的资源类型。')
    root = project_root(value)
    manifest_path = Path(manifest_path).resolve()
    base = checked_path(root, '_font_rename_backups' if resource_kind == 'font' else BACKUP_DIR)
    if not manifest_path.is_relative_to(base) or manifest_path.name != 'manifest.json':
        raise RenameError('请选择当前工程备份目录内的 manifest.json。')
    checked_path(root, manifest_path.relative_to(root).as_posix())
    content = json.loads(manifest_path.read_text(encoding='utf-8'))
    if content.get('schema') != 'dgus-'+resource_kind+'-rename-backup-v1' or Path(content.get('project', '')).resolve() != root or content.get('status') != 'applied':
        raise RenameError('备份不属于当前工程，或该备份没有成功应用。')
    before = snapshot(root)
    originals = manifest_path.parent / 'originals'
    reverse, files, seen = [], [], set()
    source_names = {item['target'] for item in content['renames']}
    for item in content['renames']:
        source, target = item['source'], item['target']
        for name in (source, target):
            suffix = Path(name).suffix.lower()
            if Path(name).parent.as_posix() != 'DWIN_SET' or (suffix != '.icl' if resource_kind == 'icl' else suffix not in ('.bin','.hzk','.dzk','.gtf')):
                raise RenameError('备份包含不允许的资源路径。')
            if resource_kind == 'font':
                from dgus_font_rename import font_file_id
                if font_file_id(Path(name).name) is None:
                    raise RenameError('备份中存在系统资源而非字库。')
            checked_path(root, name)
        if target in seen:
            raise RenameError('备份改名表重复。')
        seen.add(target)
        if before.get(target) != item['sha256'] or file_digest(checked_path(originals, source)) != item['sha256']:
            raise RenameError('当前 ICL 或备份内容已改变，拒绝覆盖：'+target)
        if source not in source_names and (root / source).exists():
            raise RenameError('原文件名已被占用：'+source)
        reverse.append({'old_id': item['new_id'], 'new_id': item['old_id'], 'source': target,
                        'target': source, 'sha256': item['sha256'], 'bytes': item['bytes']})
    for item in content['files']:
        name = item['path']
        path = checked_path(root, name)
        allowed = (path.suffix.lower() == '.tft' and (path.parent == root or path.is_relative_to(root / 'TFT')))
        allowed |= resource_kind == 'icl' and path.parent == root / 'DWIN_SET' and path.name.upper().startswith('T5LCFG') and path.suffix.lower() == '.cfg'
        if not allowed or name in seen:
            raise RenameError('备份包含不允许或重复的工程路径。')
        seen.add(name)
        old_bytes = checked_path(originals, name).read_bytes()
        if digest(old_bytes) != item['before_sha256'] or before.get(name) != item['after_sha256']:
            raise RenameError('源文件或备份在改号后有新修改，拒绝覆盖：'+name)
        files.append(FileChange(name, path.read_bytes(), old_bytes, [{'field': '恢复原始备份字节'}]))
    return Plan(root, reverse, files, before, len(tft_paths(root)),
                ['恢复后仍需在 DGUS 中重新生成 13/14；不会覆盖现有 BIN。'], 'restore', resource_kind)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    ap = argparse.ArgumentParser(description='DGUS ICL transactional renumbering CLI (scan/preview/apply/restore).')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_scan = sub.add_parser('scan', help='Scan ICL libraries and TFT references')
    p_scan.add_argument('project', help='DGUS project directory or DWprj.hmi')

    p_prev = sub.add_parser('preview', help='Preview ICL renumbering plan without modifying files')
    p_prev.add_argument('project', help='DGUS project directory or DWprj.hmi')
    p_prev.add_argument('mapping', help='Mapping like "33=45" or "32=36,33=45"')

    p_apply = sub.add_parser('apply', help='Apply ICL renumbering atomically with backup')
    p_apply.add_argument('project', help='DGUS project directory or DWprj.hmi')
    p_apply.add_argument('mapping', help='Mapping like "33=45" or "32=36,33=45"')

    p_rest = sub.add_parser('restore', help='Restore project from backup manifest.json')
    p_rest.add_argument('project', help='DGUS project directory or DWprj.hmi')
    p_rest.add_argument('manifest', help='Path to backup manifest.json')

    args = ap.parse_args(argv)
    try:
        if args.cmd == 'scan':
            res = scan_project(args.project)
        elif args.cmd == 'preview':
            res = build_plan(args.project, parse_mapping(args.mapping)).report()
        elif args.cmd == 'apply':
            res = apply_plan(build_plan(args.project, parse_mapping(args.mapping)))
        else:
            res = apply_plan(restore_plan(args.project, args.manifest, resource_kind='icl'))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except (RenameError, NrbfError, OSError, ValueError) as exc:
        print(json.dumps({'success': False, 'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

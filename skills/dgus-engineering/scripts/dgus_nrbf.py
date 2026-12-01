"""Bounded, non-instantiating NRBF reader with exact byte spans.

Reads MS-NRBF data only; never loads .NET assemblies or executes constructors.
Original record bytes and the arbitrary post-MessageEnd tail remain available.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import struct


class NrbfError(ValueError):
    pass


@dataclass
class Value:
    kind: str
    start: int
    end: int
    value: object = None
    primitive: int | None = None


@dataclass
class ClassInfo:
    name: str
    names: list[str]
    types: list[tuple[int, object]]
    library: int | None


@dataclass
class Object:
    object_id: int
    info: ClassInfo
    fields: dict[str, Value] = field(default_factory=dict)


@dataclass
class Array:
    object_id: int
    lengths: list[int]
    items: list[Value] = field(default_factory=list)
    raw: bytes | None = None
    primitive: int | None = None


FORMATS = {1: '?', 2: 'B', 6: 'd', 7: 'h', 8: 'i', 9: 'q', 10: 'b',
           11: 'f', 12: 'q', 13: 'Q', 14: 'H', 15: 'I', 16: 'Q'}


def encode_string(text: str) -> bytes:
    raw = text.encode('utf-8')
    n, prefix = len(raw), bytearray()
    while n >= 128:
        prefix.append((n & 127) | 128)
        n >>= 7
    prefix.append(n)
    return bytes(prefix) + raw


def member_name(name: str) -> str:
    if name.startswith('<') and '>k__BackingField' in name:
        name = name[1:name.index('>')]
    return name.lstrip('_').replace('_', '').lower()


class Stream:
    MAX_BYTES = 64 * 1024 * 1024
    MAX_ITEMS = 500_000
    MAX_DEPTH = 128

    def __init__(self, data: bytes):
        if not 18 <= len(data) <= self.MAX_BYTES:
            raise NrbfError('TFT 长度不在支持范围内（18 字节至 64 MiB）。')
        self.data, self.pos = data, 0
        self.objects: dict[int, Object | Array | Value] = {}
        self.metadata: dict[int, ClassInfo] = {}
        self.libraries: dict[int, str] = {}
        self.strings: list[Value] = []
        self.references: list[int] = []
        self.depth = 0
        self.records = 0
        if self.u8() != 0:
            raise NrbfError('不是受支持的 .NET NRBF TFT 源文件。')
        self.root_id = self.i32()
        self.header_id = self.i32()
        if (self.i32(), self.i32()) != (1, 0):
            raise NrbfError('不支持的 NRBF 版本。')
        while True:
            result = self.record()
            if result.kind == 'end':
                self.end_start = result.start
                self.stream_end = result.end
                break
            if result.kind in ('nullrun', 'null'):
                raise NrbfError('对象流顶层包含无效空记录。')
        if self.root_id not in self.objects:
            raise NrbfError('NRBF 根对象缺失。')
        if not isinstance(self.objects[self.root_id], Object):
            raise NrbfError('TFT 根对象不是文档。')
        if self.objects[self.root_id].info.name != 'BizDraw.Core.Document':
            raise NrbfError('TFT 根对象不是已识别的 BizDraw.Core.Document。')
        if any(ref not in self.objects for ref in self.references):
            raise NrbfError('NRBF 存在未定义的对象引用。')
        self.tail = data[self.stream_end:]

    def take(self, length: int) -> bytes:
        if length < 0 or self.pos + length > len(self.data):
            raise NrbfError(f'NRBF 数据截断，位置 0x{self.pos:X}。')
        start = self.pos
        self.pos += length
        return self.data[start:self.pos]

    def u8(self) -> int:
        return self.take(1)[0]

    def i32(self) -> int:
        return struct.unpack('<i', self.take(4))[0]

    def count(self, name: str) -> int:
        value = self.i32()
        if not 0 <= value <= self.MAX_ITEMS:
            raise NrbfError(f'NRBF {name} 数量超出限制。')
        return value

    def string(self) -> str:
        length = 0
        for i in range(5):
            byte = self.u8()
            if i == 4 and byte > 7:
                raise NrbfError('无效的 7-bit 字符串长度。')
            length |= (byte & 127) << (7*i)
            if not byte & 128:
                try:
                    return self.take(length).decode('utf-8')
                except UnicodeError as error:
                    raise NrbfError('NRBF 字符串不是合法 UTF-8。') from error
        raise NrbfError('字符串长度字段过长。')

    def add(self, object_id: int, obj: Object | Array | Value) -> None:
        if object_id == 0 or object_id in self.objects:
            raise NrbfError(f'重复或无效的对象 ID: {object_id}。')
        if len(self.objects) >= self.MAX_ITEMS:
            raise NrbfError('对象数量超过限制。')
        self.objects[object_id] = obj

    def primitive(self, primitive: int) -> Value:
        start = self.pos
        if primitive in FORMATS:
            fmt = '<' + FORMATS[primitive]
            value = struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]
        elif primitive == 5:  # Decimal is encoded as an invariant string.
            value = self.string()
        elif primitive == 3:
            first = self.u8()
            size = 1 if first < 0x80 else (2 if 0xC2 <= first < 0xE0 else (3 if 0xE0 <= first < 0xF0 else 0))
            if not size:
                raise NrbfError('不支持的 Char 编码。')
            try:
                value = (bytes([first]) + self.take(size-1)).decode('utf-8')
            except UnicodeError as error:
                raise NrbfError('无效的 Char 编码。') from error
        else:
            raise NrbfError(f'不支持的 PrimitiveType: {primitive}。')
        return Value('primitive', start, self.pos, value, primitive)

    def type_info(self, binary_type: int) -> object:
        if binary_type in (0, 7):
            return self.u8()
        if binary_type == 3:
            return self.string()
        if binary_type == 4:
            return self.string(), self.i32()
        if binary_type in (1, 2, 5, 6):
            return None
        raise NrbfError(f'不支持的 BinaryType: {binary_type}。')

    def next_value(self) -> Value:
        while True:
            value = self.record()
            if value.kind != 'library':
                if value.kind in ('header', 'end'):
                    raise NrbfError('成员中出现无效的流边界记录。')
                return value

    def read_fields(self, obj: Object) -> None:
        for name, (binary_type, detail) in zip(obj.info.names, obj.info.types):
            value = self.primitive(detail) if binary_type == 0 else self.next_value()
            if value.kind == 'nullrun':
                raise NrbfError('类成员中出现无效空数组记录。')
            obj.fields[name] = value

    def read_items(self, obj: Array, count: int, binary_type: int, detail: object) -> None:
        if binary_type == 0 and detail in FORMATS:
            obj.primitive = detail
            obj.raw = self.take(count * struct.calcsize('<' + FORMATS[detail]))
            return
        while len(obj.items) < count:
            value = self.primitive(detail) if binary_type == 0 else self.next_value()
            if value.kind == 'nullrun':
                run = value.value
                if not 1 <= run <= count - len(obj.items):
                    raise NrbfError('无效的数组空元素数量。')
                obj.items.extend(Value('null', value.start, value.end) for _ in range(run))
            else:
                obj.items.append(value)

    def record(self) -> Value:
        self.records += 1
        if self.records > self.MAX_ITEMS or self.depth >= self.MAX_DEPTH:
            raise NrbfError('NRBF 记录过多或嵌套过深。')
        self.depth += 1
        try:
            start, kind = self.pos, self.u8()
            if kind == 12:
                library_id = self.i32()
                if library_id in self.libraries:
                    raise NrbfError('重复的库定义。')
                self.libraries[library_id] = self.string()
                return Value('library', start, self.pos, library_id)
            if kind in (4, 5):
                object_id, name, count = self.i32(), self.string(), self.count('成员')
                names = [self.string() for _ in range(count)]
                if len(set(names)) != len(names):
                    raise NrbfError('重复的成员名称。')
                binary_types = list(self.take(count))
                details = [self.type_info(t) for t in binary_types]
                library = self.i32() if kind == 5 else None
                info = ClassInfo(name, names, list(zip(binary_types, details)), library)
                self.metadata[object_id] = info
                obj = Object(object_id, info)
                self.add(object_id, obj)
                self.read_fields(obj)
                return Value('object', start, self.pos, object_id)
            if kind == 1:
                object_id, metadata_id = self.i32(), self.i32()
                if metadata_id not in self.metadata:
                    raise NrbfError('类元数据引用缺失。')
                obj = Object(object_id, self.metadata[metadata_id])
                self.add(object_id, obj)
                self.read_fields(obj)
                return Value('object', start, self.pos, object_id)
            if kind == 6:
                object_id = self.i32()
                value = Value('string', start, 0, None)
                value.value = self.string()
                value.end = self.pos
                self.add(object_id, value)
                self.strings.append(value)
                return value
            if kind == 9:
                ref = self.i32()
                self.references.append(ref)
                return Value('ref', start, self.pos, ref)
            if kind == 8:
                return self.primitive(self.u8())
            if kind == 10:
                return Value('null', start, self.pos)
            if kind in (13, 14):
                count = self.u8() if kind == 13 else self.count('空元素')
                return Value('nullrun', start, self.pos, count)
            if kind in (15, 16, 17):
                object_id, count = self.i32(), self.count('数组元素')
                obj = Array(object_id, [count])
                self.add(object_id, obj)
                binary_type, detail = (0, self.u8()) if kind == 15 else (2 if kind == 16 else 1, None)
                self.read_items(obj, count, binary_type, detail)
                return Value('array', start, self.pos, object_id)
            if kind == 7:
                object_id, array_type, rank = self.i32(), self.u8(), self.count('数组维度')
                if array_type > 5 or not 1 <= rank <= 32:
                    raise NrbfError('不支持的数组维度或类型。')
                lengths = [self.count('数组长度') for _ in range(rank)]
                if array_type >= 3:
                    for _ in range(rank):
                        self.i32()
                count = math.prod(lengths)
                if count > self.MAX_ITEMS:
                    raise NrbfError('数组元素过多。')
                binary_type = self.u8()
                detail = self.type_info(binary_type)
                obj = Array(object_id, lengths)
                self.add(object_id, obj)
                self.read_items(obj, count, binary_type, detail)
                return Value('array', start, self.pos, object_id)
            if kind == 11:
                return Value('end', start, self.pos)
            raise NrbfError(f'不支持或损坏的 NRBF 记录类型 {kind}，位置 0x{start:X}；未修改文件。')
        finally:
            self.depth -= 1

    def resolve(self, value: Value) -> Value | Object | Array:
        if value.kind in ('ref', 'object', 'array'):
            return self.objects[value.value]
        return value

    def scalar(self, value: Value) -> object:
        resolved = self.resolve(value)
        return resolved.value if isinstance(resolved, Value) else resolved

    def all_slots(self):
        for object_id, obj in self.objects.items():
            if isinstance(obj, Object):
                for name, value in obj.fields.items():
                    yield object_id, name, value
            elif isinstance(obj, Array):
                for index, value in enumerate(obj.items):
                    yield object_id, f'[{index}]', value

"""Font file renumbering and typed TFT font-reference patches (no glyph edits)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import struct

import dgus_icl_rename as transaction
from dgus_icl_rename import (FileChange, Plan, RenameError, apply_plan, checked_path,
                             digest, file_digest, project_root, snapshot, tft_paths)
from dgus_nrbf import FORMATS, NrbfError, Object, Stream, Value, member_name

BACKUP_DIR = '_font_rename_backups'
FONT_EXTENSIONS = {'.bin','.hzk','.dzk','.gtf'}
RESERVED_IDS = set(range(12,23))
NAME = re.compile(r'^(\d{1,3})(?!\d)([^\r\n]*)(\.(?:bin|hzk|dzk|gtf))$',re.I)
RESOURCES = FONT_EXTENSIONS | {'.icl','.wae'}
SLOT_BYTES = 256*1024
# Field meaning is bound to the actual class, not just its spelling.
FIELDS = {
    'BizDraw.ConfigShow.TextShow': {'font0id','font1id'},
    'BizDraw.ConfigShow.ScrTextShow': {'font0id','font1id'},
    'BizDraw.ConfigShow.ListingShow': {'font0id','font1id'},
    'BizDraw.ConfigShow.TextShowII': {'fontid'},
    'BizDraw.ConfigShow.Roller_character': {'fontid','libid'},
    'BizDraw.ConfigShow.GTFShow': {'gftid','gtfid'},  # V7.647 calls its GTF file slot GFT_ID.
    'BizDraw.ConfigShow.DataTextShow': {'libid'},
    'BizDraw.ConfigShow.TimeDisplay': {'libid'},
    'BizDraw.ConfigShow.RtcTextShow': {'libid'},
    'BizDraw.ConfigShow.Data_Window': {'libid'},
    'BizDraw.ConfigShow.AuxiliaryDisplay': {'libid'},
    'BizDraw.ConfigInput.VarInput': {'libid'},
    'BizDraw.ConfigInput.TextInput': {'libid'},
    'BizDraw.ConfigInput.RtcInput': {'libid'},
    'BizDraw.ConfigInput.GBKInput': {'libgbk1','libgbk2'},
}
KNOWN_NON_FONT = {'fontheight','fontwidth','fontsize','fontxdot','fontydot','fonthor','fontver',
                  'font0xdots','font0ydots','font1xdots','font1ydots','fontset0','fontset01','fontset1',
                  'font1','font2','font3','font4','fontscale1','fontscale2'}


def font_file_id(name: str) -> int | None:
    match=NAME.fullmatch(name)
    if not match:
        return None
    result=int(match.group(1))
    return result if 0<=result<=255 and result not in RESERVED_IDS else None


def _font_fields(stream: Stream, mapping: dict[int,int] | None = None):
    for obj in stream.objects.values():
        if not isinstance(obj,Object) or not obj.info.name.startswith('BizDraw.'):
            continue
        allowed=FIELDS.get(obj.info.name,set())
        for name,slot in obj.fields.items():
            normalized=member_name(name)
            scalar=stream.scalar(slot)
            if normalized in allowed:
                if not isinstance(scalar,int) or isinstance(scalar,bool):
                    raise RenameError('字库 ID 类型不明确：'+obj.info.name+'.'+name)
                yield obj,name,slot,scalar
            elif mapping and isinstance(scalar,int) and scalar in mapping:
                suspicious=normalized in {'libid','fontid','font0id','font1id','gtfid','gftid','libgbk1','libgbk2','fontlib'}
                # TextShowII's Font0/1 are inactive editor helpers; GTF Font_ID is a glyph index.
                ignored=(obj.info.name=='BizDraw.ConfigShow.TextShowII' and normalized in {'font0id','font1id'})
                ignored|=(obj.info.name=='BizDraw.ConfigShow.GTFShow' and normalized=='fontid')
                if suspicious and not ignored:
                    raise RenameError(f'未确认的字库 ID 字段 {obj.info.name}.{name}，停止以免漏改或误改。')


def patch_tft(data: bytes,mapping: dict[int,int]) -> tuple[bytes,list[dict]]:
    stream=Stream(data);out=bytearray(data);details=[]
    expected=transaction._field_state(stream)
    if 0 in mapping:
        for obj,name,_,value in _font_fields(stream):
            if value==0 and obj.info.name not in ('BizDraw.ConfigShow.TextShowII','BizDraw.ConfigShow.Roller_character'):
                raise RenameError('0 号被默认 ASCII/录入机制使用，不能安全自动迁移；请保留 0 号或先在 DGUS 中确认字库机制。')
        if any(isinstance(o,Object) and o.info.name=='BizDraw.ConfigInput.GBKInput' for o in stream.objects.values()):
            raise RenameError('GBK 录入包含隐式 0 号 ASCII 依赖，不能自动迁移 0 号。')
    for obj,name,slot,old in _font_fields(stream,mapping):
        if old not in mapping or mapping[old]==old:
            continue
        value=stream.resolve(slot)
        if not isinstance(value,Value) or value.kind!='primitive' or value.primitive not in FORMATS:
            raise RenameError('无法安全定位字库字段：'+obj.info.name+'.'+name)
        new=mapping[old]
        packed=struct.pack('<'+FORMATS[value.primitive],new)
        if len(packed)!=value.end-value.start:
            raise RenameError('字库字段字节数不一致。')
        out[value.start:value.end]=packed
        prior=expected[obj.object_id,name]
        expected[obj.object_id,name]=(prior[0],prior[1],new)
        details.append({'object_id':obj.object_id,'type':obj.info.name,'field':name,'before':old,'after':new})
    proposal=bytes(out);loaded=Stream(proposal)
    if expected!=transaction._field_state(loaded) or stream.tail!=loaded.tail or stream.libraries!=loaded.libraries:
        raise RenameError('字库迁移后的非目标字段/尾部校验失败。')
    return proposal,details


def _files(root: Path) -> list[dict]:
    result=[];ids={}
    for path in sorted((root/'DWIN_SET').iterdir(),key=lambda p:p.name.casefold()):
        if not path.is_file():
            continue
        identifier=font_file_id(path.name)
        if identifier is None:
            continue
        checked_path(root,path.relative_to(root).as_posix())
        if identifier in ids:
            raise RenameError(f'字库编号 {identifier} 重复：{ids[identifier]}、{path.name}')
        ids[identifier]=path.name
        result.append({'name':path.name,'id':identifier,'bytes':path.stat().st_size,
                       'nor_slots':max(1,(path.stat().st_size+SLOT_BYTES-1)//SLOT_BYTES),'references':0})
    return result


def scan_project(value: str | Path,notify=None) -> dict:
    root=project_root(value);fonts=_files(root);counts=Counter();sources=tft_paths(root)
    if not fonts:
        raise RenameError('未找到带数字编号的 BIN/HZK/DZK/GTF 字库（12–22 系统编号自动排除）。')
    for path in sources:
        if notify:notify('扫描字库引用：'+path.relative_to(root).as_posix())
        try:
            s=Stream(path.read_bytes())
            for _,_,_,identifier in _font_fields(s):counts[identifier]+=1
        except (NrbfError,RenameError) as error:
            raise RenameError(path.relative_to(root).as_posix()+': '+str(error)) from error
    for font in fonts:font['references']=counts[font['id']]
    known={font['id'] for font in fonts}
    return {'success':True,'mode':'scan','project':str(root),'resource_kind':'font','libraries':fonts,
            'scanned_tft':len(sources),'unresolved_library_ids':sorted(set(counts)-known),
            'warnings':['字库文件按扩展名及编号识别；非字库但按数字命名的 BIN 请不要选择。0 号和输入法有特殊约束。']}


def parse_mapping(text: str) -> dict[int,int]:
    result={}
    for segment in re.split(r'[,;\n，；]+',text.strip()):
        if not segment.strip():continue
        match=re.fullmatch(r'\s*(\d{1,3})\s*(?:=|->|→|:)\s*(\d{1,3})\s*',segment)
        if not match:raise RenameError('字库映射示例：23=24,56=64；全部为十进制编号。')
        old,new=map(int,match.groups())
        if old in result:raise RenameError('重复的源字库编号：'+str(old))
        if not 0<=old<=255 or old in RESERVED_IDS or not 23<=new<=255:
            raise RenameError('源字库编号 0–255（12–22 系统编号除外），目标范围 23–255。默认 0 号不可随意迁移。')
        result[old]=new
    return result


def _intervals(root: Path,fonts: list[dict],mapping: dict[int,int]) -> list[tuple[int,int,str,bool]]:
    paths={font['name']:font for font in fonts};result=[]
    for path in (root/'DWIN_SET').iterdir():
        if not path.is_file() or path.suffix.lower() not in RESOURCES:continue
        matched=re.match(r'^(\d{1,3})(?!\d)',path.name)
        if not matched:continue
        old=int(matched.group(1));is_font=path.name in paths
        start=mapping.get(old,old) if is_font else old
        result.append((start,start+max(1,(path.stat().st_size+SLOT_BYTES-1)//SLOT_BYTES),path.name,is_font and old in mapping))
    return result


def auto_mapping(info: dict,start: int=23) -> dict[int,int]:
    if not 23<=start<192:raise RenameError('NOR 预排起始字库号范围 23–191。')
    root=project_root(info['project']);fonts=info['libraries']
    occupied=[v for v in _intervals(root,fonts,{}) if font_file_id(v[2]) is None or v[0]==0]
    result={};cursor=start
    for font in sorted(fonts,key=lambda f:f['id']):
        if font['id']==0:
            result[0]=0;continue
        while True:
            end=cursor+font['nor_slots'];hit=next((v for v in occupied if cursor<v[1] and v[0]<end),None)
            if hit:cursor=hit[1];continue
            if end>192:raise RenameError('NOR 预排空间不足，请核对 Flash 分区后手工安排。')
            break
        result[font['id']]=cursor;occupied.append((cursor,end,font['name'],True));cursor=end
    return result


def build_plan(value: str | Path,mapping: dict[int,int],notify=None) -> Plan:
    root=project_root(value);info=scan_project(root,notify);fonts={f['id']:f for f in info['libraries']}
    if any(old not in fonts for old in mapping):raise RenameError('映射包含不存在或不允许迁移的字库。')
    for old,new in mapping.items():
        if isinstance(old,bool) or isinstance(new,bool) or not isinstance(old,int) or not isinstance(new,int) or not 0<=old<=255 or old in RESERVED_IDS or not (23<=new<=255 or old==new==0):
            raise RenameError('源字库编号无效，或目标在系统/默认字库保留区。')
    effective={old:new for old,new in mapping.items() if old!=new}
    if not effective:raise RenameError('没有实际字库改号。')
    final=[mapping.get(f['id'],f['id']) for f in info['libraries']]
    if len(set(final))!=len(final):raise RenameError('目标字库号重复，或被未移动字库占用。')
    warnings=list(info['warnings']);before=snapshot(root,notify);renames=[]
    if 0 in effective:
        zero=(root/'DWIN_SET'/fonts[0]['name']).read_bytes()
        if not (zero.startswith(b'DGUS_2') and len(zero)>12 and zero[12]==2):
            raise RenameError('默认 0 号 ASCII 字库不可自动迁移；仅已确认的灰度 0 号且无隐式依赖时才可改号。')
        warnings.append('正在迁移灰度 0 号字库；目标屏仍需保留可用的默认 ASCII 字库，实屏核对。')
    intervals=_intervals(root,info['libraries'],effective)
    for a,b,name,changed in intervals:
        if not changed:continue
        if a>=192:
            warnings.append(f'{name} 的目标在高编号区，需确认 NAND/Flash 布局。');continue
        if b>192:raise RenameError('目标字库按 NOR 槽位计算超出 191。')
        for x,y,other,_ in intervals:
            if other!=name and a<y and x<b:raise RenameError(f'{name} 目标 NOR 槽位与 {other} 冲突。')
    source_names={fonts[old]['name'].casefold() for old in effective}
    for old,new in sorted(effective.items()):
        source=fonts[old]['name'];match=NAME.fullmatch(source);target=str(new)+match.group(2)+match.group(3)
        if (root/'DWIN_SET'/target).exists() and target.casefold() not in source_names:raise RenameError('目标字库文件已存在：'+target)
        rel='DWIN_SET/'+source
        renames.append({'old_id':old,'new_id':new,'source':rel,'target':'DWIN_SET/'+target,
                        'sha256':before[rel],'bytes':fonts[old]['bytes']})
    changes=[]
    for path in tft_paths(root):
        original=path.read_bytes()
        try:proposal,details=patch_tft(original,effective)
        except (RenameError,NrbfError) as error:raise RenameError(path.relative_to(root).as_posix()+': '+str(error)) from error
        if proposal!=original:changes.append(FileChange(path.relative_to(root).as_posix(),original,proposal,details))
    if snapshot(root)!=before:raise RenameError('扫描期间工程变化，请关闭 DGUS 后重新预览。')
    warnings.append('仅改字库文件编号和识别的 TFT 字库 ID；字形、编码、字号、布局、ICL、CFG、13/14/22 和固件不变。')
    return Plan(root,renames,changes,before,len(tft_paths(root)),warnings,'rename','font')


def restore_plan(value: str | Path,manifest_path: str | Path) -> Plan:
    return transaction.restore_plan(value,manifest_path,resource_kind='font')


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    import sys

    ap = argparse.ArgumentParser(description='DGUS font transactional renumbering CLI (scan/preview/apply/restore).')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_scan = sub.add_parser('scan', help='Scan font files and TFT font references')
    p_scan.add_argument('project', help='DGUS project directory or DWprj.hmi')

    p_prev = sub.add_parser('preview', help='Preview font renumbering plan without modifying files')
    p_prev.add_argument('project', help='DGUS project directory or DWprj.hmi')
    p_prev.add_argument('mapping', help='Mapping like "24=28" or "24=28,33=40"')

    p_apply = sub.add_parser('apply', help='Apply font renumbering atomically with backup')
    p_apply.add_argument('project', help='DGUS project directory or DWprj.hmi')
    p_apply.add_argument('mapping', help='Mapping like "24=28" or "24=28,33=40"')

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
            res = apply_plan(restore_plan(args.project, args.manifest))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except (RenameError, NrbfError, OSError, ValueError) as exc:
        print(json.dumps({'success': False, 'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

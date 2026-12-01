"""Read-only, version-bounded DGUS editor-discriminator checks (no .NET)."""
from pathlib import Path
import argparse
import configparser
import hashlib
import json
import re
from dgus_nrbf import Stream,Object,Array

PROFILES={'v7647':{'assembly':'7.3.6.0','types':{
    'BizDraw.ConfigShow.IconShow':100,
    'BizDraw.ConfigShow.DataTextShow':106,
},'key_return_types':{True:6,False:7}}}
KEY_RETURN_CLASS = 'BizDraw.ConfigInput.KeyCodeReturn'

def obj(stream,value):
    if not isinstance(value,Object):value=stream.resolve(value)
    if not isinstance(value,Object):raise ValueError('Expected an NRBF object')
    return value

def active_items(stream,document):
    items=obj(stream,document.fields['Items'])
    sizes=[k for k in items.fields if k.endswith('_size')]
    arrays=[k for k in items.fields if k.endswith('_items')]
    if len(sizes)!=1 or len(arrays)!=1:raise ValueError('Unknown Items representation')
    count=stream.scalar(items.fields[sizes[0]])
    array=stream.resolve(items.fields[arrays[0]])
    if not isinstance(array,Array) or not isinstance(count,int) or not 0<=count<=len(array.items):raise ValueError('Invalid active control list')
    return [obj(stream,v) for v in array.items[:count]]

def source_paths(source):
    source=Path(source).resolve()
    if source.is_dir():
        entries=[p for p in source.glob('*.hmi') if p.is_file()]
        if len(entries)!=1:raise ValueError('Expected one real .hmi project file')
        source=entries[0]
    if not source.is_file():raise ValueError('Source does not exist')
    if source.suffix.lower()=='.tft':return [source]
    if source.suffix.lower()!='.hmi':raise ValueError('Source must be HMI/TFT/project directory')
    data=source.read_bytes()
    try:text=data.decode('utf-8-sig')
    except UnicodeDecodeError:text=data.decode('gb18030')
    ini=configparser.ConfigParser(interpolation=None);ini.read_string(text)
    if not ini.has_section('IMG'):raise ValueError('HMI has no IMG section')
    folder=(source.parent/'TFT').resolve();paths=[]
    for key,name in ini.items('IMG'):
        if not key.isdecimal():raise ValueError('Invalid HMI page ID')
        path=(folder/(name+'.tft')).resolve()
        if not path.is_relative_to(folder) or not path.is_file():raise ValueError('Missing or escaping formal TFT: '+name)
        if path in paths:raise ValueError('Duplicate formal TFT mapping')
        paths.append(path)
    return paths

def check_paths(paths,profile):
    errors=[];mismatches=[];unchecked={};checked=0;total=0;files=[]
    known_classes = list(profile['types']) + [KEY_RETURN_CLASS]
    checked_key_modes = {'basic_touch': 0, 'key_code_return': 0}
    for path in paths:
        data=path.read_bytes();stream=Stream(data)
        document=obj(stream,stream.objects[stream.root_id])
        if document.info.name!='BizDraw.Core.Document':raise ValueError('Not a DGUS Document: '+str(path))
        versions=set()
        for library in stream.libraries.values():
            match=re.match(r'DwinTerminal,\s*Version=([^,]+)',library)
            if match:versions.add(match.group(1))
        page=stream.scalar(document.fields['ImageIndex'])
        rows=active_items(stream,document);total+=len(rows)
        files.append({'file':str(path),'sha256':hashlib.sha256(data).hexdigest(),'page':page,'controls':len(rows)})
        if versions!={profile['assembly']}:
            errors.append({'file':str(path),'reason':'unverified_assembly_version','found':sorted(versions),'expected':profile['assembly']})
            continue
        for item in rows:
            config=obj(stream,item.fields['ConfigVar']);name=config.info.name
            if name not in known_classes:
                unchecked[name]=unchecked.get(name,0)+1
                continue
            checked += 1
            base_touch = None
            if name == KEY_RETURN_CLASS:
                mode_field = config.fields.get('BaseTouch')
                base_touch = stream.scalar(mode_field) if mode_field is not None else None
                if type(base_touch) is not bool:
                    errors.append({'file': str(path), 'page': page, 'object_id': item.object_id,
                        'config_class': name, 'reason': 'invalid_or_missing_base_touch',
                        'actual_BaseTouch': base_touch})
                    continue
                expected = profile['key_return_types'][base_touch]
                mode = 'basic_touch' if base_touch else 'key_code_return'
                checked_key_modes[mode] += 1
            else:
                expected = profile['types'][name]
            actual=stream.scalar(item.fields['f13Type'])
            if actual!=expected:
                mismatch = {'file':str(path),'page':page,'object_id':item.object_id,'config_class':name,
                    'actual_f13Type':actual,'expected_f13Type':expected,
                    'vp':stream.scalar(config.fields['Var_Point']) if 'Var_Point' in config.fields else None}
                if name == KEY_RETURN_CLASS:
                    mismatch['BaseTouch'] = base_touch
                    mismatch['mode'] = mode
                mismatches.append(mismatch)
    if not checked and not errors:errors.append({'reason':'no_supported_controls','known_classes':known_classes})
    passed=not errors and not mismatches
    return {'profile':'v7647','assembly_version':profile['assembly'],'passed_known_mappings':passed,
        'coverage':'selected_classes_only','known_classes':known_classes,
        'file_count':len(files),'total_active_controls':total,'checked_controls':checked,'unchecked_classes':unchecked,
        'checked_key_modes':checked_key_modes,'runtime_records_checked':False,
        'mismatches':mismatches,'errors':errors,'files':files,'source_modified':False,
        'dotnet_objects_instantiated':False,'editor_ui_tested':False,'generated_13_14':False}

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('--profile',required=True,choices=PROFILES)
    parser.add_argument('--report',type=Path)
    args=parser.parse_args(argv)
    try:
        if args.report and (args.report.exists() or not args.report.parent.is_dir()):raise ValueError('Report must be a new file in an existing directory')
        report=check_paths(source_paths(args.source),PROFILES[args.profile])
        if args.report:
            with args.report.open('x',encoding='utf-8') as f:json.dump(report,f,ensure_ascii=False,indent=2)
        summary={k:v for k,v in report.items() if k not in ('files','known_classes')}
        print(json.dumps(summary,ensure_ascii=False))
        return 0 if report['passed_known_mappings'] else 2
    except (ValueError,KeyError,TypeError,OSError,UnicodeError) as error:
        print(json.dumps({'success':False,'error':str(error),'source_modified':False,'editor_ui_tested':False},ensure_ascii=False))
        return 2

if __name__=='__main__':raise SystemExit(main())

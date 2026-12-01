"""Windows desktop UI + unattended CLI for safe DGUS 字库 library renumbering."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

if getattr(sys, 'frozen', False):
    # Tcl treats forward-slash paths consistently across Windows builds.
    for _variable in ('TCL_LIBRARY','TK_LIBRARY'):
        if _variable in os.environ:
            os.environ[_variable]=os.environ[_variable].replace('\\','/')

from dgus_font_rename import (BACKUP_DIR, Plan, RenameError, apply_plan, auto_mapping,
                             build_plan, parse_mapping, restore_plan, scan_project)


class Application:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title('DGUS 字库 批量改号与引用同步')
        root.geometry('1080x790');root.minsize(900, 650)
        self.project = tk.StringVar()
        self.start_id = tk.StringVar(value='23')
        self.closed = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value='选择工程文件夹或 DWprj.hmi，先扫描，再填写目标库号。')
        self.info: dict | None = None
        self.plan: Plan | None = None
        self.busy = False
        self.events: queue.Queue = queue.Queue()
        self.editor: tk.Entry | None = None
        outer = ttk.Frame(root, padding=14);outer.pack(fill='both', expand=True)
        ttk.Label(outer, text='字库 批量改号', font=('Microsoft YaHei UI', 18, 'bold')).pack(anchor='w')
        ttk.Label(outer, text='同步根 TFT 和全部页面的字库 ID；字号、编码、单行布局、ICL、CFG、13/14 保持不变。').pack(anchor='w', pady=(4, 10))
        pathrow = ttk.Frame(outer);pathrow.pack(fill='x')
        ttk.Label(pathrow, text='DGUS 工程：').pack(side='left')
        self.path_entry = ttk.Entry(pathrow, textvariable=self.project);self.path_entry.pack(side='left', fill='x', expand=True)
        self.browse_button = ttk.Button(pathrow, text='选择文件夹', command=self.browse);self.browse_button.pack(side='left', padx=(8, 0))
        self.scan_button = ttk.Button(pathrow, text='扫描工程', command=self.scan);self.scan_button.pack(side='left', padx=(8, 0))
        actions = ttk.Frame(outer);actions.pack(fill='x', pady=10)
        ttk.Label(actions, text='双击“目标库号”修改；保持原编号表示不修改。').pack(side='left')
        self.paste_button = ttk.Button(actions, text='粘贴批量映射', command=self.paste);self.paste_button.pack(side='right')
        self.auto_button = ttk.Button(actions, text='按 NOR 槽位预排', command=self.auto);self.auto_button.pack(side='right', padx=8)
        self.start_entry = ttk.Entry(actions, textvariable=self.start_id, width=5);self.start_entry.pack(side='right')
        ttk.Label(actions, text='起始号：').pack(side='right')
        area = ttk.Frame(outer);area.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(area, columns=('name', 'old', 'new', 'size', 'slots', 'refs'), show='headings', height=10)
        for name, title, width in [('name','字库 文件',260),('old','原库号',80),('new','目标库号',100),
                                   ('size','文件大小',130),('slots','NOR 槽位数',100),('refs','TFT 有效引用数',150)]:
            self.tree.heading(name, text=title);self.tree.column(name, width=width, anchor='w' if name=='name' else 'center')
        scroll = ttk.Scrollbar(area, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side='left', fill='both', expand=True);scroll.pack(side='right', fill='y')
        self.tree.bind('<Double-1>', self.edit_cell)
        ttk.Label(outer, text='字库按 256KiB/槽避让；预排保留 0 号。12–22 系统编号不可改；默认 ASCII/输入法的 0 号有特殊限制。', foreground='#666666').pack(anchor='w', pady=(8, 0))
        ttk.Label(outer, text='修改预览 / 操作日志').pack(anchor='w', pady=(10, 3))
        log_frame = ttk.Frame(outer);log_frame.pack(fill='both', expand=True)
        self.log_widget = tk.Text(log_frame, height=10, wrap='word', font=('Microsoft YaHei UI', 9), state='disabled')
        log_scroll = ttk.Scrollbar(log_frame, command=self.log_widget.yview)
        self.log_widget.configure(yscrollcommand=log_scroll.set)
        self.log_widget.pack(side='left', fill='both', expand=True);log_scroll.pack(side='right', fill='y')
        self.close_check = ttk.Checkbutton(outer, text='我已关闭此工程的 DGUS 编辑器，避免内存旧页面覆盖修改。工具会先建立完整的本次备份。', variable=self.closed)
        self.close_check.pack(anchor='w', pady=10)
        footer = ttk.Frame(outer);footer.pack(fill='x')
        self.preview_button = ttk.Button(footer, text='1. 预览全部修改', command=self.preview);self.preview_button.pack(side='left')
        self.apply_button = ttk.Button(footer, text='2. 备份并执行', command=self.apply, state='disabled');self.apply_button.pack(side='left', padx=10)
        self.undo_button = ttk.Button(footer, text='从备份撤销', command=self.undo);self.undo_button.pack(side='left')
        self.progress = ttk.Progressbar(footer, mode='indeterminate', length=130);self.progress.pack(side='right')
        ttk.Label(outer, textvariable=self.status, wraplength=1000).pack(anchor='w', pady=(9, 0))
        self.project.trace_add('write', self.project_changed)
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after(80, self.poll)

    def invalidate(self):
        self.plan = None
        if hasattr(self, 'apply_button'):
            self.apply_button.configure(state='disabled')

    def project_changed(self, *_):
        self.invalidate();self.info=None;self.closed.set(False)
        for item in self.tree.get_children():
            self.tree.delete(item)

    def log(self, text: str):
        self.log_widget.configure(state='normal');self.log_widget.insert('end', text+'\n')
        self.log_widget.see('end');self.log_widget.configure(state='disabled')

    def browse(self):
        selected = filedialog.askdirectory(title='选择 DGUS 工程（含 .hmi、TFT、DWIN_SET）')
        if selected:
            self.project.set(selected)

    def run(self, name, worker, done):
        if self.busy:
            return
        self.busy = True;self.progress.start(12)
        for widget in (self.path_entry,self.browse_button,self.scan_button,self.paste_button,self.auto_button,
                       self.start_entry,self.preview_button,self.apply_button,self.undo_button,self.close_check):
            widget.configure(state='disabled')
        self.status.set(name)
        def work():
            try:
                result = worker(lambda text: self.events.put(('progress',text)))
                self.events.put(('done', done, result))
            except Exception as error:
                self.events.put(('error',str(error)))
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event[0] == 'progress':
                self.status.set(event[1])
            else:
                self.busy=False;self.progress.stop()
                for widget in (self.path_entry,self.browse_button,self.scan_button,self.paste_button,self.auto_button,
                               self.start_entry,self.preview_button,self.undo_button,self.close_check):
                    widget.configure(state='normal')
                if event[0] == 'error':
                    self.invalidate();self.log('错误：'+event[1]);self.status.set('操作未完成，请查看日志。')
                    messagebox.showerror('操作未完成', event[1], parent=self.root)
                else:
                    event[1](event[2])
                self.apply_button.configure(state='normal' if self.plan else 'disabled')
        self.root.after(80,self.poll)

    def scan(self):
        self.invalidate()
        selected=self.project.get()
        def done(info):
            self.info=info
            for item in self.tree.get_children():
                self.tree.delete(item)
            for lib in info['libraries']:
                self.tree.insert('', 'end', iid=str(lib['id']), values=(lib['name'],lib['id'],lib['id'],f"{lib['bytes']/1024:.1f} KiB",lib['nor_slots'],lib['references']))
            self.log(f"扫描完成：{len(info['libraries'])} 个 字库，{info['scanned_tft']} 个 TFT（含根文件）。")
            if info['unresolved_library_ids']:
                self.log('注意：已有 TFT 引用了当前 DWIN_SET 不存在的库号：'+str(info['unresolved_library_ids']))
            for warning in info.get('warnings',[]):
                self.log('提示：'+warning)
            self.status.set('扫描完成。双击目标库号或粘贴批量映射，然后预览。')
        self.run('扫描全部 TFT…', lambda progress: scan_project(selected,progress), done)

    def edit_cell(self,event):
        if self.busy or self.tree.identify_column(event.x) != '#3':
            return
        row=self.tree.identify_row(event.y)
        if not row:
            return
        if self.editor:
            self.editor.destroy()
        bounds=self.tree.bbox(row,'new')
        if not bounds:
            return
        entry=ttk.Entry(self.tree);self.editor=entry
        entry.insert(0,self.tree.set(row,'new'));entry.place(x=bounds[0],y=bounds[1],width=bounds[2],height=bounds[3])
        entry.focus_set();entry.select_range(0,'end')
        def commit(_=None):
            if self.editor is not entry:
                return
            value=entry.get().strip();self.editor=None;entry.destroy()
            if not value.isdecimal() or not 23<=int(value)<=255:
                messagebox.showerror('库号无效','目标 字库 库号应为十进制 23–255。',parent=self.root)
                return
            self.tree.set(row,'new',str(int(value)));self.invalidate()
        entry.bind('<Return>',commit);entry.bind('<FocusOut>',commit)
        def cancel(_):
            if self.editor is entry:
                self.editor=None
            entry.destroy()
        entry.bind('<Escape>',cancel)

    def paste(self):
        if not self.info:
            messagebox.showinfo('先扫描','请先扫描工程。',parent=self.root);return
        text=simpledialog.askstring('批量映射','填写十进制映射，例如：23=24,56=64\n未填写的库号保持不变。',parent=self.root)
        if text is None:
            return
        try:
            mapping=parse_mapping(text)
            known={int(row) for row in self.tree.get_children()}
            if not set(mapping)<=known:
                raise RenameError('映射包含当前扫描结果中不存在的库号。')
            for old,new in mapping.items():
                self.tree.set(str(old),'new',new)
            self.invalidate()
        except Exception as error:
            messagebox.showerror('映射无效',str(error),parent=self.root)

    def auto(self):
        if not self.info:
            messagebox.showinfo('先扫描','请先扫描工程。',parent=self.root);return
        try:
            mapping=auto_mapping(self.info,int(self.start_id.get()))
            for old,new in mapping.items():
                self.tree.set(str(old),'new',new)
            self.invalidate();self.log('已按 NOR 槽位填入建议编号，尚未修改文件；请核对目标屏容量后预览。')
        except Exception as error:
            messagebox.showerror('预排失败',str(error),parent=self.root)

    def preview(self):
        if self.editor:
            self.root.focus_set();self.root.update_idletasks()
        if not self.info:
            messagebox.showinfo('先扫描','请先扫描工程。',parent=self.root);return
        try:
            mapping={int(row):int(self.tree.set(row,'new')) for row in self.tree.get_children() if int(row)!=int(self.tree.set(row,'new'))}
        except ValueError:
            messagebox.showerror('库号无效','请检查目标库号。',parent=self.root);return
        selected=self.project.get();self.invalidate()
        def done(plan):
            self.plan=plan;report=plan.report()
            self.log('\n—— 只读预览：尚未修改文件 ——')
            for rename in plan.renames:
                self.log(rename['source']+' → '+rename['target'])
            for change in plan.files:
                self.log(f'{change.relative}：{len(change.details)} 个字段')
                for detail in change.details[:3]:
                    self.log(f"  {detail['field']}: {detail.get('before','')} → {detail.get('after','')}")
            for warning in plan.warnings:
                self.log('提示：'+warning)
            self.log(f"共 {len(plan.renames)} 个 字库、{report['changed_tft']} 个 TFT、{report['changed_cfg']} 个 CFG。13/14 不变。")
            self.status.set('预览完成。关闭 DGUS 后勾选确认，再点击“备份并执行”。')
        self.run('生成安全改号预览…',lambda progress:build_plan(selected,mapping,progress),done)

    def apply(self):
        if not self.plan:
            return
        if not self.closed.get():
            messagebox.showwarning('请关闭 DGUS','先关闭此工程的 DGUS 编辑器，再勾选确认。',parent=self.root);return
        plan=self.plan
        if not messagebox.askyesno('确认批量改号',f'工程：{plan.root}\n\n将改名 {len(plan.renames)} 个 字库，更新 {len(plan.files)} 个工程/配置文件。\n执行前自动备份，字库 内容不变，不修改 13/14。\n\n已核对 Flash 容量与编号安排，继续？',parent=self.root):
            return
        self.invalidate()
        self.run('备份并执行…',lambda progress:apply_plan(plan,progress),self.applied)

    def applied(self,result):
        self.info=None;self.plan=None
        self.log('\n完成。备份：'+result['backup'])
        self.log('字库 内容哈希不变，其他受保护文件校验通过。'+result['next_step'])
        self.status.set('完成；请重新加载 DGUS 工程，在软件中生成 13/14。')
        messagebox.showinfo('处理完成',result['next_step']+'\n\n备份：'+result['backup'],parent=self.root)

    def undo(self):
        if not self.closed.get():
            messagebox.showwarning('请关闭 DGUS','恢复前请关闭 DGUS 并勾选确认。',parent=self.root);return
        manifest=filedialog.askopenfilename(title='选择本工程的改号备份 manifest.json',initialdir=str(Path(self.project.get())/BACKUP_DIR),filetypes=[('备份清单','manifest.json')])
        if not manifest:
            return
        try:
            plan=restore_plan(self.project.get(),manifest)
        except Exception as error:
            messagebox.showerror('不能恢复',str(error),parent=self.root);return
        if not messagebox.askyesno('确认撤销','只恢复这次备份涉及的 字库 名称和源文件。\n若源文件已有新修改则拒绝覆盖；13/14 保持不变。\n\n继续？',parent=self.root):
            return
        self.invalidate();self.run('恢复本次备份…',lambda progress:apply_plan(plan,progress),self.applied)

    def close(self):
        if self.busy:
            messagebox.showinfo('任务进行中','请等待当前检查或改号完成后再退出。',parent=self.root);return
        self.root.destroy()


def main() -> int:
    parser=argparse.ArgumentParser(description='DGUS 字库 批量改号并同步 TFT 字库 ID；默认只预览。')
    parser.add_argument('--project',type=Path)
    parser.add_argument('--map',dest='mapping',help='十进制映射，如 23=24,56=64')
    parser.add_argument('--scan',action='store_true')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--confirm-closed',action='store_true',help='确认已关闭 DGUS 编辑器')
    parser.add_argument('--restore',type=Path,help='当前工程备份中的 manifest.json；不加 --apply 仅预览')
    parser.add_argument('--report',type=Path,help='新 JSON 报告路径；不覆盖已有文件')
    parser.add_argument('--check-ui',action='store_true',help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.report and (args.report.exists() or args.report.suffix.lower()!='.json' or not args.report.parent.is_dir()):
        if sys.stderr:
            print('--report 必须是已有目录中的新 .json 文件，不能覆盖。',file=sys.stderr)
        return 2
    result=None;code=0
    try:
        if args.check_ui:
            root=tk.Tk();root.withdraw();app=Application(root);root.update_idletasks()
            result={'success':True,'mode':'check-ui','title':root.title(),'columns':list(app.tree['columns'])};root.destroy()
        elif args.project:
            if args.apply and not args.confirm_closed:
                raise RenameError('执行修改必须加 --confirm-closed，确认已关闭 DGUS 编辑器。')
            if args.scan:
                if args.apply or args.mapping or args.restore:
                    raise RenameError('--scan 不能与修改参数组合。')
                result=scan_project(args.project)
            else:
                if bool(args.restore)==bool(args.mapping):
                    raise RenameError('请选择 --map 或 --restore 之一；--map 默认只预览。')
                plan=restore_plan(args.project,args.restore) if args.restore else build_plan(args.project,parse_mapping(args.mapping))
                result=apply_plan(plan) if args.apply else plan.report()
        elif any((args.mapping,args.scan,args.apply,args.restore)):
            raise RenameError('缺少 --project 工程目录。')
        else:
            root=tk.Tk();Application(root);root.mainloop();return 0
    except Exception as error:
        code=2;result={'success':False,'error':str(error),'bin_files_modified':False}
        if args.check_ui:
            directory=Path(os.environ.get('TCL_LIBRARY',''))
            result['ui_diagnostics']={'tcl_directory':str(directory),'init_exists':(directory/'init.tcl').is_file(),
                                      'directory_exists':directory.is_dir(),
                                      'directory_entries':[p.name for p in directory.iterdir()][:30] if directory.is_dir() else []}
    if args.report:
        try:
            with args.report.open('x',encoding='utf-8') as output:
                json.dump(result,output,ensure_ascii=False,indent=2)
        except OSError as error:
            if sys.stderr:
                print('报告写入失败：'+str(error),file=sys.stderr)
            return 2
    if sys.stdout:
        print(json.dumps(result,ensure_ascii=False,indent=2))
    return code


if __name__=='__main__':
    raise SystemExit(main())

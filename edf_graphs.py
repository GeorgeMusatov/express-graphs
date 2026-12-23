import sys
if __name__=='__main__' and len(sys.argv)>2 and sys.argv[1]=='--fit-worker':
    from fit_jobs import run_file_job
    run_file_job(sys.argv[2])
    raise SystemExit(0)

import re, math, json, base64, subprocess, tempfile, os, gzip, hashlib, tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from ui_layout import ScrollablePage, InterfaceScale, fit_to_screen, ProgressAction
import matplotlib.pyplot as plt
from matplotlib.figure import Figure
from matplotlib.ticker import MultipleLocator
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.lines import Line2D
from matplotlib.legend_handler import HandlerTuple
from plot_styles import legend_name,sample_color,folder_tag

NUM=r"[-+]?\d+(?:[.,]\d+)?(?:[Ee][-+]?\d+)?"
def nums(s): return [float(x.replace(',','.')) for x in re.findall(NUM,s)]
def channel_one(path):
    path=Path(path)
    match=re.search(r'Ch_(\d+)(?=\D|$)',path.name,re.IGNORECASE)
    if not match or int(match.group(1))==1:return path
    name=path.name[:match.start(1)]+'1'+path.name[match.end(1):]
    candidate=path.with_name(name)
    if candidate.is_file():return candidate
    return next((p for p in path.parent.iterdir() if p.name.casefold()==name.casefold()),None)

def edf_records(path):
    dp=[]; dz=[]
    for line in Path(path).read_text(encoding='latin-1',errors='replace').splitlines():
        v=nums(line[2:]); tag=line[:2].lower()
        if tag=='dp' and len(v)>=2: dp.append(v[:3])
        if tag=='dz' and len(v)>=3: dz.append(v[:3])
    return dp,dz

def measurement_type(path,dp,dz):
    tokens=re.split(r'[_\s]+',Path(path).stem.upper())
    if any(t in tokens for t in ('OCV','RES')):return 'other'
    if dz:
        frequencies=[r[0] for r in dz]
        if len(frequencies)<2 or math.isclose(min(frequencies),max(frequencies),rel_tol=1e-6,abs_tol=1e-12):return 'other'
        return 'impedance'
    if dp and any(t in tokens for t in ('VAX','ВАХ')):return 'vax'
    return 'other'

def read_measurement(path):
    if Path(path).suffix.lower()!='.dta':
        kind,rows=read_edf(path)
        return kind,rows,impedance_current(path) if kind=='impedance' else None
    from statistics import median
    lines=Path(path).read_text(encoding='latin1').splitlines()
    tables={}
    tag=''
    for i,line in enumerate(lines):
        fields=line.strip().upper().split()
        if len(fields)<2:continue
        if fields[0]=='TAG':tag=fields[1]
        if fields[1]=='TABLE':tables[fields[0]]=i
    table=next((k for k in ('ZCURVE','CURVE','OCVCURVE') if k in tables),None)
    if not table:raise ValueError('Не найдена таблица измерений DTA.')
    i=tables[table]
    columns=lines[i+1].lower().split()
    time='time' if 'time' in columns else 't'
    if table=='ZCURVE':
        kind='impedance';keys=['freq','zreal','zimag','idc']
    elif table=='OCVCURVE':
        kind='other';keys=[time,'vf']
    elif tag=='CORPOT' or 'OCV' in Path(path).stem.upper().split('_'):
        kind='ocv';keys=[time,'vf']
    elif 'im' in columns:
        kind='other' if tag=='LSV' and 'EVAX' in Path(path).stem.upper().split('_') else 'vax'
        keys=[time,'vf','im']
    else:raise ValueError('Неизвестный тип таблицы DTA.')
    if not set(keys)<=set(columns):raise ValueError('В DTA отсутствуют столбцы '+', '.join(sorted(set(keys)-set(columns))))
    indices=[columns.index(k) for k in keys]
    rows=[];currents=[]
    for n,line in enumerate(lines[i+3:],i+4):
        fields=line.strip().split('\t')
        if not fields[0].isdigit():
            if line.strip():break
            continue
        try:
            row=[float(fields[j].replace(',','.')) for j in indices]
            if not all(map(math.isfinite,row)):raise ValueError
        except (ValueError,IndexError):raise ValueError(f'Некорректная строка DTA {n}.')
        if kind=='impedance':
            currents.append(row.pop())
            row[2]*=-1
        rows.append(row)
    if not rows:raise ValueError('Пустая таблица DTA.')
    if kind=='impedance' and len({r[0] for r in rows})<2:kind='other'
    return kind,rows,round(-median(currents)) if kind=='impedance' else None

def read_edf(path):
    dp,dz=edf_records(path)
    kind=measurement_type(path,dp,dz)
    if kind=='impedance':return kind,dz
    if kind=='vax':
        source=channel_one(path)
        if source is None:raise ValueError('Для ВАХ требуется файл Ch_1 того же измерения в этой папке.')
        if source.resolve()!=Path(path).resolve():
            reference,_=edf_records(source)
            if len(reference)!=len(dp) or any(len(r)<3 for r in reference+dp):
                raise ValueError('Число точек ВАХ не совпадает с Ch_1. Автоматическая подстановка тока невозможна.')
            # Синхронные каналы: сохраняем время и напряжение своего канала.
            dp=[[r[0],r[1],ref[2]] for r,ref in zip(dp,reference)]
        if any(len(r)<3 for r in dp):raise ValueError('В ВАХ отсутствует третья колонка тока.')
        return kind,dp
    return 'other',dz or dp
def impedance_current(path):
    path=Path(path)
    # Каналы одного измерения наследуют ток от Ch_1.
    match=re.search(r'Ch_(\d+)(?=\D|$)',path.name,re.IGNORECASE)
    if match and int(match.group(1))!=1:
        reference=path.name[:match.start(1)]+'1'+path.name[match.end(1):]
        candidate=path.with_name(reference)
        if not candidate.is_file():
            candidate=next((p for p in path.parent.iterdir() if p.name.casefold()==reference.casefold()),candidate)
        if candidate.is_file():path=candidate
    lines=Path(path).read_text(encoding='latin-1',errors='replace').splitlines()
    fields=lines[29].split() if len(lines)>29 else []
    if len(fields)!=4:
        raise ValueError('В 30-й строке IMP ожидаются 4 столбца с током в последнем.')
    return round(-float(fields[3].replace(',','.')))
def deriv(x,y):
    out=[]
    for i in range(len(x)):
        j=1 if i==0 else i-1 if i==len(x)-1 else i+1
        out.append((y[j]-y[i])/(x[j]-x[i]) if x[j]!=x[i] else float('nan'))
    return out

class App:
    def __init__(self,root):
        self.root=root; self.data=[]; self.vars=[]; self.loaded_paths=set(); self.source_paths={};self.imp_currents={};self.inductance={}
        self.closing=False
        root.protocol('WM_DELETE_WINDOW',self.close)
        self.fit_results={};self.fit_excluded={};self.fit_settings={};self.fit_window=None
        self.ndat_sources={};self.ndat_catalog={};self.import_window=None
        self.subtract_l=tk.BooleanVar(value=True)
        self.export_raw=tk.BooleanVar(value=True);self.export_corrected=tk.BooleanVar(value=True)
        self.export_all=tk.BooleanVar(value=True)
        self.folder_areas={}
        self.axis_settings={}
        self.saved_graphs={}
        self.sample_colors={}
        self.curve_colors={}
        self.legend_labels={}
        self.parameter_views=[];self.impedance_plot_refreshers=[]
        self.interface_scale=InterfaceScale(root)
        menu=tk.Menu(root);processing=tk.Menu(menu,tearoff=False)
        session=tk.Menu(menu,tearoff=False)
        session.add_command(label='Сохранить сеанс…',command=self.save_session)
        session.add_command(label='Открыть сеанс…',command=self.load_session)
        session.add_command(label='Сохранённые графики…',command=self.show_saved_graphs)
        menu.add_cascade(label='Файл',menu=session)
        import_menu=tk.Menu(menu,tearoff=False)
        import_menu.add_command(label='EDF и DTA — выбрать файлы…',command=self.choose)
        import_menu.add_separator()
        import_menu.add_command(label='NDAT — добавить файлы…',command=self.import_ndat_files)
        import_menu.add_command(label='NDAT — импорт папки с подпапками…',command=self.import_ndat_folder)
        import_menu.add_command(label='NDAT — связать напряжение и ток…',command=self.open_ndat_import)
        import_menu.add_separator()
        import_menu.add_command(label='Очистить список файлов',command=self.clear)
        menu.add_cascade(label='Импорт',menu=import_menu)
        export_menu=tk.Menu(menu,tearoff=False)
        export_menu.add_command(label='Создать проект Origin…',command=self.export_origin)
        export_menu.add_checkbutton(label='Все ВАХ и IMP, включая неотмеченные',variable=self.export_all)
        export_menu.add_separator()
        export_menu.add_checkbutton(label='Графики без вычитания L',variable=self.export_raw)
        export_menu.add_checkbutton(label='Графики с вычитанием L',variable=self.export_corrected)
        menu.add_cascade(label='Экспорт',menu=export_menu)
        processing.add_command(label='Fitting и вычитание L…',command=self.open_fitting)
        menu.add_cascade(label='Обработка',menu=processing)
        self.interface_scale.menu(menu);root.configure(menu=menu)
        style=ttk.Style(root)
        style.configure('Treeview',rowheight=28,font='AppBodyFont')
        style.configure('Treeview.Heading',font='AppHeadingFont')
        style.configure('TButton',padding=(9,5))
        root.title('Экспресс графики v 3.62');fit_to_screen(root,1180,720)
        self.page=ScrollablePage(root);host=self.page.content
        top=tk.Frame(host,padx=8,pady=3); top.pack(fill='x')
        self.status=tk.Label(top,text='Добавьте файлы через меню «Импорт»'); self.status.pack(side='left',padx=8)
        self.area_var=tk.StringVar(value='16')
        self.box=tk.LabelFrame(host,text='Выберите кривые для отображения'); self.box.pack(fill='x',padx=8,pady=5)
        self.list_visible=True
        self.toggle_button=tk.Button(self.box,text='Скрыть список файлов',command=self.toggle_list)
        self.toggle_button.pack(anchor='w',padx=4,pady=2)
        searchbar=ttk.Frame(self.box,padding=(6,3));searchbar.pack(fill='x')
        ttk.Label(searchbar,text='Поиск файлов:').pack(side='left')
        self.search_var=tk.StringVar()
        ttk.Entry(searchbar,textvariable=self.search_var,width=38).pack(side='left',padx=8)
        ttk.Label(searchbar,text='Галочка — включить в график. Выделение строк — групповые действия.').pack(side='left',padx=6)
        self.search_var.trace_add('write',lambda *args:self.refresh_tables())
        list_frame=tk.Frame(self.box); list_frame.pack(fill='x',padx=4,pady=(0,4))
        self.imp_groups={'imp':tk.BooleanVar(value=True),'loaded':tk.BooleanVar(value=False)}
        self.group_lists={}
        list_frame.columnconfigure(0,weight=1);list_frame.columnconfigure(1,weight=2)
        self.vax_notebook=ttk.Notebook(list_frame);self.vax_notebook.grid(row=0,column=0,sticky='nsew')
        right_area=ttk.Frame(list_frame);right_area.grid(row=0,column=1,sticky='nsew',padx=(6,0))
        actions=ttk.Frame(right_area,padding=(4,0,4,4));actions.pack(fill='x')
        self.quick_fit_button=ProgressAction(actions,text='Быстрый фит всех IMP',command=self.quick_fit);self.quick_fit_button.pack(side='left',padx=(0,6))
        ttk.Button(actions,text='Фит / вычитание L',command=self.open_fitting).pack(side='left')
        ttk.Button(actions,text='Параметры фита',command=self.show_fit_parameters).pack(side='left',padx=6)
        ttk.Checkbutton(right_area,text='Вычитать L во всех IMP с найденными параметрами',variable=self.subtract_l,command=self.on_subtract_l_changed).pack(anchor='w',padx=4,pady=4)
        notebook=ttk.Notebook(right_area);notebook.pack(fill='both',expand=True)
        self.notebook=notebook;self.group_regions={};self.group_titles={}
        for key,title in [('vax','VAX · EDF / DTA'),('ndat','VAX · NDAT'),('imp','IMP'),('loaded','IMP под током'),('other','Другие')]:
            if key in ('vax','ndat'):
                region=ttk.Frame(self.vax_notebook,padding=4);self.vax_notebook.add(region,text=title)
            else:
                region=ttk.Frame(notebook,padding=4);notebook.add(region,text=title)
            self.group_regions[key]=region;self.group_titles[key]=title
            if key=='ndat':
                ttk.Button(region,text='Связать вольтметр и нагрузку…',command=self.open_ndat_import).pack(anchor='w',pady=4)
                ttk.Label(region,text='Готовые ВАХ для построения',foreground='#526173').pack(anchor='w',pady=(0,3))
            if key in self.imp_groups:
                tk.Checkbutton(region,text='Строить эту группу',variable=self.imp_groups[key],command=lambda k=key:self.select_imp_group(k)).pack(anchor='w')
            if key=='other':ttk.Button(region,text='Показать OCV из DTA',command=self.show_ocv).pack(anchor='w',pady=4)
            tools=tk.Frame(region);tools.pack(fill='x')
            ttk.Button(tools,text='Выбрать все',command=lambda k=key:self.mark_group(k,True)).pack(side='left',padx=2,pady=3)
            ttk.Button(tools,text='Снять выбор',command=lambda k=key:self.mark_group(k,False)).pack(side='left',padx=2,pady=3)
            ttk.Button(tools,text='Подпись легенды…',command=lambda k=key:self.edit_file_labels(k)).pack(side='left',padx=2,pady=3)
            ttk.Button(tools,text='Удалить выделенные',command=lambda k=key:self.remove_highlighted(k)).pack(side='right',padx=2,pady=3)
            viewport=tk.Frame(region);viewport.pack(fill='both',expand=True)
            viewport.columnconfigure(0,weight=1);viewport.rowconfigure(0,weight=1)
            table=ttk.Treeview(viewport,columns=('use','file','channel','current','fit','applied'),show='headings',height=9,selectmode='extended')
            for col,title,width in [('use','✓',36),('file','Файл',240 if key=='vax' else 300),('channel','Канал',60),('current','Ток, А',66),('fit','Фит',85),('applied','L вычтена',90)]:
                table.heading(col,text=title);table.column(col,width=width,minwidth=width if col!='file' else 150,stretch=col=='file',anchor='w' if col=='file' else 'center')
            if key in ('vax','ndat','other'):table.configure(displaycolumns=('use','file','channel'))
            if key=='ndat':table.heading('channel',text='Канал / тип');table.column('channel',width=105)
            table.tag_configure('even',background='#f0f4f8')
            table.bind('<Button-1>',lambda e,t=table:self.table_click(e,t))
            scroll=ttk.Scrollbar(viewport,orient='vertical',command=table.yview)
            horizontal=ttk.Scrollbar(viewport,orient='horizontal',command=table.xview)
            table.configure(yscrollcommand=scroll.set,xscrollcommand=horizontal.set)
            table.grid(row=0,column=0,sticky='nsew');scroll.grid(row=0,column=1,sticky='ns');horizontal.grid(row=1,column=0,sticky='ew')
            self.group_lists[key]=table
        # Source records stay available for sessions and pairing, outside the curve list.
        self.sources_visible=False
        region=self.group_regions['ndat']
        self.sources_toggle=ttk.Button(region,text='▸ Исходники NDAT (0)',command=self.toggle_sources)
        self.sources_toggle.pack(fill='x',pady=(5,0))
        self.sources_panel=ttk.LabelFrame(region,text='Исходные файлы приборов',padding=5)
        ttk.Label(self.sources_panel,text='Файлы остаются на своих местах. Здесь можно управлять списком импорта.',wraplength=390).pack(anchor='w')
        source_actions=ttk.Frame(self.sources_panel);source_actions.pack(fill='x',pady=3)
        ttk.Button(source_actions,text='Выделить исходники',command=lambda:self.mark_group('sources',True)).pack(side='left')
        ttk.Button(source_actions,text='Убрать из списка',command=lambda:self.remove_highlighted('sources')).pack(side='right')
        viewport=ttk.Frame(self.sources_panel);viewport.pack(fill='both',expand=True)
        viewport.columnconfigure(0,weight=1);viewport.rowconfigure(0,weight=1)
        self.sources_table=ttk.Treeview(viewport,columns=('file','device','path'),show='headings',height=4,selectmode='extended')
        for col,title,width in [('file','Файл',270),('device','Прибор',100),('path','Расположение',400)]:
            self.sources_table.heading(col,text=title);self.sources_table.column(col,width=width,minwidth=60,stretch=col=='file')
        self.sources_table.tag_configure('even',background='#f0f4f8')
        self.sources_table.grid(row=0,column=0,sticky='nsew')
        sy=ttk.Scrollbar(viewport,orient='vertical',command=self.sources_table.yview);sy.grid(row=0,column=1,sticky='ns')
        sx=ttk.Scrollbar(viewport,orient='horizontal',command=self.sources_table.xview);sx.grid(row=1,column=0,sticky='ew')
        self.sources_table.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
        self.group_lists['sources']=self.sources_table
        self.file_frame=list_frame
        self.area_bar=ttk.Frame(host,padding=(10,5));self.area_bar.pack(fill='x')
        ttk.Label(self.area_bar,text='Площадь по умолчанию, см²:').pack(side='left')
        self.area_entry=ttk.Entry(self.area_bar,textvariable=self.area_var,width=8);self.area_entry.pack(side='left',padx=6)
        self.area_button=ttk.Button(self.area_bar,text='По папкам…',command=self.edit_areas)
        self.area_button.pack(side='left',padx=4)
        settings=tk.Frame(host); settings.pack(fill='x',padx=8,pady=5)
        vf=tk.LabelFrame(settings,text='ВАХ'); vf.pack(side='left',fill='both',expand=True,padx=(0,5))
        self.right_mode=tk.StringVar(value='none')
        self.specific_vax=tk.BooleanVar(value=False)
        tk.Label(vf,text='Основная левая ось: E(I), В').pack(anchor='w')
        tk.Checkbutton(vf,text='Удельные характеристики',variable=self.specific_vax).pack(anchor='w')
        tk.Label(vf,text='Правая ось:').pack(side='left')
        for t,v in [('нет','none'),('P, Вт','power'),('Ω','resistance')]: tk.Radiobutton(vf,text=t,variable=self.right_mode,value=v).pack(side='left')
        tk.Button(vf,text='Показать график ВАХ',command=self.show_vax).pack(anchor='w',pady=5)
        smoothing=ttk.Frame(vf);smoothing.pack(fill='x',pady=3)
        self.smooth_resistance=tk.BooleanVar(value=True);self.smooth_window=tk.StringVar(value='7')
        ttk.Checkbutton(smoothing,text='Сглаживать Ω',variable=self.smooth_resistance).pack(side='left')
        ttk.Label(smoothing,text='Точек окна:').pack(side='left',padx=4)
        ttk.Spinbox(smoothing,textvariable=self.smooth_window,values=(3,5,7,9,11,15,21,31),width=4).pack(side='left')
        iz=tk.LabelFrame(settings,text='Импеданс Z'); iz.pack(side='left',fill='both',expand=True,padx=(5,0))
        self.re=tk.BooleanVar(value=True); self.im=tk.BooleanVar(value=True)
        self.specific_imp=tk.BooleanVar(value=False)
        tk.Checkbutton(iz,text='Удельный импеданс Z·S, мОм·см²',variable=self.specific_imp).pack(anchor='w')
        tk.Checkbutton(iz,text='−Im(Z) — левая ось Боде',variable=self.im).pack(anchor='w')
        tk.Checkbutton(iz,text='Re(Z) — правая ось Боде',variable=self.re).pack(anchor='w')
        tk.Button(iz,text='Показать Найквист',command=lambda:self.show_z('nyquist')).pack(side='left',pady=5)
        tk.Button(iz,text='Показать Боде',command=lambda:self.show_z('bode')).pack(side='left',padx=5,pady=5)
        tk.Label(host,text='ВАХ: ток I (А), потенциал E (В), мощность P (Вт), дифференциальное сопротивление (Ω). Импеданс: F (Гц), Re(Z) и −Im(Z) (мОм).').pack(anchor='w',padx=10,pady=8)
        self.interface_scale.apply(100)
    def choose(self):
        fs=filedialog.askopenfilenames(title='Выберите EDF и DTA',filetypes=[('EDF и DTA',('*.edf','*.dta')),('DTA','*.dta'),('EDF','*.edf'),('Все файлы','*.*')])
        if not fs:return
        for f in fs:
            if f in self.loaded_paths: continue
            try:
                name=Path(f).name
                if name in self.source_paths:
                    name+=' ['+Path(f).parent.name+']'
                    if name in self.source_paths:name+=' '+hashlib.sha256(str(Path(f).resolve()).encode()).hexdigest()[:8]
                kind,data,current=read_measurement(f)
                if kind=='impedance':self.imp_currents[name]=current
                self.data.append((name,kind,data))
            except Exception as e:messagebox.showerror('Ошибка чтения',f'{Path(f).name}: {e}',parent=self.root)
            else:self.loaded_paths.add(f);self.source_paths[name]=f
        self.rebuild(); self.status.config(text=f'Загружено файлов: {len(self.data)}')
    def import_ndat_files(self):
        paths=filedialog.askopenfilenames(parent=self.root,title='Добавить NDAT: вольтметр и нагрузка',filetypes=[('Файлы приборов NGI','*.ndat'),('Все файлы','*.*')])
        if paths:self.open_ndat_import(paths)
    def import_ndat_folder(self):
        folder=filedialog.askdirectory(parent=self.root,title='Папка с NDAT: HELZXV3, NGISoftware или другая (с подпапками)')
        if folder:
            paths=sorted(str(p) for p in Path(folder).rglob('*') if p.is_file() and p.suffix.lower()=='.ndat')
            if paths:self.open_ndat_import(paths)
            else:messagebox.showinfo('Импорт','В папке не найдены файлы NDAT.',parent=self.root)
    def open_ndat_import(self,paths=()):
        from ndat_window import NdatImportWindow
        if self.import_window is None or not self.import_window.win.winfo_exists():self.import_window=NdatImportWindow(self)
        self.import_window.win.deiconify();self.import_window.win.lift()
        if paths:self.import_window.add_paths(paths)
    def register_ndat(self,info,rebuild=True):
        path=str(Path(info.path).resolve())
        self.ndat_catalog[path]=info
        if not any(d[1]=='ndat_source' and self.source_paths.get(d[0])==path for d in self.data):
            name=Path(path).name
            if any(d[0]==name for d in self.data):name+=' ['+hashlib.sha256(path.encode()).hexdigest()[:6]+']'
            self.data.append((name,'ndat_source',[]));self.source_paths[name]=path;self.loaded_paths.add(path)
        if rebuild:self.rebuild();self.vax_notebook.select(self.group_regions['ndat'])
    def add_ndat_curve(self,result,rebuild=True):
        name=result['name']
        if any(d[0]==name for d in self.data):return False
        self.ndat_sources[name]=result['recipe'];self.data.append((name,'vax',result['rows']))
        self.source_paths[name]=result['recipe']['voltage']
        if rebuild:self.rebuild();self.vax_notebook.select(self.group_regions['ndat'])
        return True
    def active_vax_group(self):
        return 'ndat' if self.vax_notebook.select()==str(self.group_regions['ndat']) else 'vax'
    def toggle_sources(self):
        self.sources_visible=not self.sources_visible
        if self.sources_visible:self.sources_panel.pack(fill='both',expand=True,pady=(4,0))
        else:self.sources_panel.pack_forget()
        self.update_source_count()
    def update_source_count(self):
        count=sum(d[1]=='ndat_source' for d in self.data)
        self.sources_toggle.configure(text=f'{"▾" if self.sources_visible else "▸"} Исходники NDAT ({count})')
    def close(self):
        if self.closing:return
        self.closing=True
        if self.fit_window is not None and self.fit_window.win.winfo_exists():
            try:self.fit_window.close()
            except tk.TclError:pass
        if self.import_window is not None and self.import_window.win.winfo_exists():self.import_window.close()
        # All charts belong to this Tk interpreter; no hidden pyplot Tk roots.
        for callback in self.root.tk.call('after','info'):
            try:self.root.tk.call('after','cancel',callback)
            except tk.TclError:pass
        self.impedance_plot_refreshers.clear();self.parameter_views.clear()
        plt.close('all')
        self.root.quit();self.root.destroy()
    def rebuild(self):
        for name,kind,rows in self.data:
            if kind in ('vax','impedance'):sample_color(self,name)
        previous={id(d):v for d,v in zip(self.data,self.vars)}
        self.vars=[previous[id(item)] if id(item) in previous else tk.BooleanVar(value=item[1]!='ndat_source') for item in self.data]
        self.refresh_tables()
        for key,title in self.group_titles.items():
            count=sum(self.file_group(d)==key for d in self.data)
            if key in ('vax','ndat'):self.vax_notebook.tab(self.group_regions[key],text=f'{title} ({count})')
            else:self.notebook.tab(self.group_regions[key],text=f'{title} ({count})')
        self.update_source_count()
    def refresh_tables(self):
        self.refresh_inductance()
        query=self.search_var.get().strip().casefold()
        for table in self.group_lists.values():
            children=table.get_children()
            if children:table.delete(*children)
        for index,(item,var) in enumerate(zip(self.data,self.vars)):
            name,kind,_=item
            if query and query not in name.casefold():continue
            table=self.group_lists[self.file_group(item)]
            channel=re.search(r'Ch_(\d+)',name,re.IGNORECASE)
            info=self.ndat_catalog.get(self.source_paths.get(name,'')) if kind=='ndat_source' else None
            if kind=='ndat_source':
                table.insert('', 'end',iid=str(index),values=(name,('Вольтметр' if info.role=='voltage' else 'Нагрузка') if info else '—',self.source_paths.get(name,'')),tags=('even',) if len(table.get_children())%2==0 else ())
                continue
            result=self.fit_results.get(name)
            tags=(folder_tag(self,table,name),)+(('even',) if len(table.get_children())%2==0 else ())
            table.insert('', 'end',iid=str(index),values=('—' if kind=='ndat_source' else '☑' if var.get() else '☐',name,('Вольтметр' if info.role=='voltage' else 'Нагрузка') if info else channel.group(1) if channel else '—',self.imp_currents.get(name,'—'),
                ('Проверить' if result['warnings'] else 'Готов') if result else '—',
                ('Да' if not result or self.inductance[name]['params']==result['params'] else 'Прежняя L') if name in self.inductance else 'Нет' if result else '—'),tags=tags)
    def show_fit_parameters(self):
        from impedance_fit import ParameterTable
        win=tk.Toplevel(self.root);win.title('Таблица параметров фита');fit_to_screen(win,1250,520)
        table=ParameterTable(win,self);table.pack(fill='both',expand=True)
        menu=tk.Menu(win);files=tk.Menu(menu,tearoff=False);export=tk.Menu(menu,tearoff=False)
        files.add_command(label='Сохранить сеанс…',command=self.save_session)
        export.add_command(label='Таблица параметров CSV…',command=table.save_csv)
        menu.add_cascade(label='Файл',menu=files);menu.add_cascade(label='Экспорт',menu=export);win.configure(menu=menu)
        self.interface_scale.apply_widgets(win)
        self.parameter_views.append(table)
    def refresh_fit_views(self):
        self.refresh_inductance()
        self.refresh_tables()
        self.parameter_views=[view for view in self.parameter_views if view.winfo_exists()]
        for view in self.parameter_views:view.refresh()
    def fitted_result(self,name):
        result=self.fit_results.get(name) or self.inductance.get(name)
        if result and result.get('has_l',True) and result.get('params') and math.isfinite(float(result['params'][0])):return result
        return None
    def refresh_inductance(self):
        self.inductance={name:dict(result) for name,kind,rows in self.data if kind=='impedance'
            and self.subtract_l.get() and (result:=self.fitted_result(name)) is not None}
    def on_subtract_l_changed(self):
        self.fit_settings['auto_apply']=self.subtract_l.get()
        self.refresh_fit_views();self.refresh_impedance_plots()
        if self.fit_window is not None and self.fit_window.win.winfo_exists():self.fit_window.parameter_table.refresh()
        self.status.config(text='Вычитание L '+('включено для всех IMP с результатом fitting.' if self.subtract_l.get() else 'выключено для всех IMP.'))
    def refresh_impedance_plots(self):
        self.impedance_plot_refreshers=[(win,refresh) for win,refresh in self.impedance_plot_refreshers if win.winfo_exists()]
        for win,refresh in self.impedance_plot_refreshers:refresh()
    def undo_inductance(self,names=None,all_files=False):
        self.subtract_l.set(False);self.on_subtract_l_changed()
    def table_click(self,event,table):
        row=table.identify_row(event.y)
        if row and table.identify_column(event.x)=='#1':
            if self.data[int(row)][1]=='ndat_source':return 'break'
            var=self.vars[int(row)];var.set(not var.get())
            table.set(row,'use','☑' if var.get() else '☐')
            return 'break'
    def remove_highlighted(self,key):
        indices=sorted((int(i) for i in self.group_lists[key].selection()),reverse=True)
        for index in indices:
            name=self.data[index][0]
            path=self.source_paths.pop(name,None)
            if self.data[index][1]=='ndat_source' and path:self.ndat_catalog.pop(path,None)
            if path and path not in self.source_paths.values():self.loaded_paths.discard(path)
            self.ndat_sources.pop(name,None)
            self.legend_labels.pop(name,None)
            self.imp_currents.pop(name,None)
            self.inductance.pop(name,None)
            self.fit_results.pop(name,None);self.fit_excluded.pop(name,None)
            self.data.pop(index);self.vars.pop(index)
        self.rebuild();self.status.config(text=f'Загружено файлов: {len(self.data)}')
    def mark_group(self,key,value):
        for item,var in zip(self.data,self.vars):
            if self.file_group(item)==key and item[1]!='ndat_source':var.set(value)
        self.refresh_tables()
        table=self.group_lists[key]
        if value:table.selection_set(table.get_children())
        else:table.selection_remove(table.selection())
        if key=='ndat':
            count=sum(v.get() and d[1]=='vax' and self.file_group(d)==key for d,v in zip(self.data,self.vars))
            self.status.config(text=f'NDAT: выделено строк {len(table.selection())}; ВАХ для построения: {count}.'+(' Сначала свяжите вольтметр и нагрузку кнопкой над списком.' if value and not count else ''))
    def file_group(self,item):
        if item[1]=='ndat_source':return 'sources'
        if item[0] in self.ndat_sources:return 'ndat'
        if item[1] in ('other','ocv'):return 'other'
        return 'vax' if item[1]=='vax' else ('loaded' if self.imp_currents.get(item[0],0)!=0 else 'imp')
    def select_imp_group(self,key):
        if self.imp_groups[key].get():self.imp_groups['loaded' if key=='imp' else 'imp'].set(False)
    def enabled_file(self,item):
        key=self.file_group(item)
        if item[1]=='ndat_source':return False
        return (key in ('vax','ndat') and key==self.active_vax_group()) or (key in self.imp_groups and self.imp_groups[key].get())
    def remove_file(self,name):
        for i,item in enumerate(self.data):
            if item[0]==name:
                self.data.pop(i);self.vars.pop(i);break
        path=self.source_paths.pop(name,None)
        if path and path not in self.source_paths.values():self.loaded_paths.discard(path)
        self.imp_currents.pop(name,None)
        self.inductance.pop(name,None)
        self.fit_results.pop(name,None);self.fit_excluded.pop(name,None)
        self.ndat_sources.pop(name,None)
        self.legend_labels.pop(name,None)
        self.rebuild();self.status.config(text=f'Загружено файлов: {len(self.data)}')
    def toggle_list(self):
        if self.list_visible:
            self.file_frame.pack_forget();self.toggle_button.config(text='Показать список файлов');self.list_visible=False
        else:
            self.file_frame.pack(fill='x',padx=4,pady=(0,4));self.toggle_button.config(text='Скрыть список файлов');self.list_visible=True
    def clear(self):
        self.folder_areas.clear();self.area_button.configure(text='По папкам…')
        self.legend_labels={}
        self.sample_colors={}
        self.curve_colors={}
        if self.import_window is not None:self.import_window.close();self.import_window=None
        if self.sources_visible:self.toggle_sources()
        self.ndat_sources={};self.ndat_catalog={}
        if self.fit_window is not None:self.fit_window.close();self.fit_window=None
        self.fit_results={};self.fit_excluded={};self.fit_settings={}
        self.axis_settings={}
        self.saved_graphs={}
        self.data=[];self.vars=[];self.loaded_paths=set();self.source_paths={};self.imp_currents={};self.inductance={};self.rebuild()
        self.refresh_fit_views()
        if not self.list_visible:
            self.file_frame.pack(fill='x',padx=4,pady=(0,4));self.toggle_button.config(text='Скрыть список файлов');self.list_visible=True
        self.status.config(text='Добавьте файлы через меню «Импорт»')
    def selected(self,kind):return [(d,v) for d,v in zip(self.data,self.vars) if v.get() and d[1]==kind and self.enabled_file(d)]
    def open_fitting(self):
        if self.fit_window is not None and self.fit_window.win.winfo_exists():
            self.fit_window.win.deiconify();self.fit_window.win.lift();return
        from impedance_fit import FitWindow
        window=FitWindow(self)
        if hasattr(window,'win'):self.fit_window=window
    def quick_fit(self):
        if self.fit_window is not None and self.fit_window.busy:return
        if self.fit_window is not None:self.fit_window.close()
        self.open_fitting()
        if self.fit_window is not None:
            self.fit_window.win.withdraw();self.fit_window.run(auto=True)
    def set_fit_progress(self,done,total,busy,cancelled=False):
        if busy:
            if not self.quick_fit_button.running:self.quick_fit_button.start(total)
            self.quick_fit_button.advance(done)
            self.status.config(text=f'Fitting: обработано {done} из {total}. Можно продолжать работу.')
        else:
            self.quick_fit_button.advance(done);self.quick_fit_button.finish(cancelled)
            self.status.config(text=f'Fitting {"остановлен" if cancelled else "завершён"}: {done} из {total}.')
    def save_session(self):
        if self.fit_window is not None and self.fit_window.win.winfo_exists():self.fit_window.persist()
        target=filedialog.asksaveasfilename(parent=self.root,title='Сохранить сеанс',defaultextension='.egsession',filetypes=[('Сеанс Экспресс графики','*.egsession')])
        if not target:return
        try:
            self.write_session(target)
            self.status.config(text=f'Сеанс сохранён: {Path(target).stat().st_size/1024:.1f} КБ')
        except Exception as exc:messagebox.showerror('Сохранение сеанса',str(exc),parent=self.root)
    def write_session(self,target):
        base=Path(target).resolve().parent
        files=[]
        for item,var in zip(self.data,self.vars):
            name=item[0];source=self.source_paths.get(name)
            if not source:raise ValueError(f'Нет пути к исходному файлу: {name}')
            path=Path(source).resolve()
            files.append({'name':name,'kind':item[1],'path':os.path.relpath(path,base),'absolute':str(path),'selected':var.get(),
                'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
            folder=self.folder_key(name)
            if folder in self.folder_areas:files[-1]['area_override']=self.folder_areas[folder]
            if name in self.ndat_sources:
                recipe=self.ndat_sources[name];load=Path(recipe['load']).resolve()
                files[-1]['ndat_recipe']=recipe
                files[-1]['load_source']={'path':os.path.relpath(load,base),'absolute':str(load),
                    'sha256':hashlib.sha256(load.read_bytes()).hexdigest()}
                continue
            reference=None if path.suffix.lower()=='.dta' else channel_one(path)
            if item[1] in ('vax','impedance') and reference is not None and reference.resolve()!=path:
                files[-1]['reference']={'path':os.path.relpath(reference.resolve(),base),'sha256':hashlib.sha256(reference.read_bytes()).hexdigest()}
        payload={'format':'express-graphs-session','version':1,'files':files,
            'settings':{'area':self.area_var.get(),'right_mode':self.right_mode.get(),'specific_vax':self.specific_vax.get(),
                'vax_group':self.active_vax_group(),'specific_imp':self.specific_imp.get(),'re':self.re.get(),'im':self.im.get(),'subtract_l':self.subtract_l.get(),'export_raw':self.export_raw.get(),'export_corrected':self.export_corrected.get(),'smooth_resistance':self.smooth_resistance.get(),'smooth_window':self.smooth_window.get(),'interface_scale':self.interface_scale.percent.get(),'imp_group':'loaded' if self.imp_groups['loaded'].get() else 'imp' if self.imp_groups['imp'].get() else None},
            'legend_labels':self.legend_labels,'curve_colors':self.curve_colors,'sample_colors':self.sample_colors,'saved_graphs':self.saved_graphs,'fit_results':self.fit_results,'fit_excluded':self.fit_excluded,'fit_settings':self.fit_settings,'inductance':self.inductance,'axis_settings':self.axis_settings}
        def clean(x):
            if isinstance(x,float) and not math.isfinite(x):return None
            if isinstance(x,dict):return {k:clean(v) for k,v in x.items()}
            if isinstance(x,(list,tuple)):return [clean(v) for v in x]
            return x
        with gzip.open(target,'wt',encoding='utf-8',compresslevel=9) as stream:
            json.dump(clean(payload),stream,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    def load_session(self):
        target=filedialog.askopenfilename(parent=self.root,title='Открыть сеанс',filetypes=[('Сеанс Экспресс графики','*.egsession')])
        if not target:return
        try:
            if self.data and not messagebox.askyesno('Открыть сеанс','Заменить текущий список и настройки сохранённым сеансом?',parent=self.root):return
            missing=self.read_session(target)
            if missing:messagebox.showwarning('Сеанс открыт частично','Не найдены или изменены исходные файлы:\n'+'\n'.join(missing)+'\n\nВерните исходные файлы на прежнее место и откройте сеанс заново.',parent=self.root)
        except Exception as exc:messagebox.showerror('Открытие сеанса',str(exc),parent=self.root)
    def read_session(self,target):
        with gzip.open(target,'rt',encoding='utf-8') as stream:payload=json.loads(stream.read(30_000_000))
        if payload.get('format')!='express-graphs-session' or payload.get('version')!=1:raise ValueError('Неизвестный формат сеанса.')
        prepared=[];missing=[];base=Path(target).resolve().parent
        ndat_sources={};ndat_catalog={}
        for saved in payload['files']:
            path=base/saved['path']
            if not path.is_file():path=Path(saved['absolute'])
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=saved['sha256']:
                missing.append(path.name);continue
            if saved.get('reference'):
                reference=channel_one(path)
                if reference is None or hashlib.sha256(reference.read_bytes()).hexdigest()!=saved['reference']['sha256']:
                    missing.append(path.name+' (исходный Ch_1 изменён или отсутствует)');continue
            try:
                name=saved.get('name',path.name)
                if saved.get('ndat_recipe'):
                    from ndat_import import restore,inspect_recording
                    dependency=saved['load_source'];load=base/dependency['path']
                    if not load.is_file():load=Path(dependency['absolute'])
                    if not load.is_file() or hashlib.sha256(load.read_bytes()).hexdigest()!=dependency['sha256']:
                        raise ValueError('Исходник нагрузки изменён или отсутствует: '+load.name)
                    recipe={**saved['ndat_recipe'],'voltage':str(path.resolve()),'load':str(load.resolve())}
                    rows=restore(recipe);kind='vax';current=None;ndat_sources[name]=recipe
                    for source in (path,load):ndat_catalog[str(source.resolve())]=inspect_recording(source)
                elif saved.get('kind')=='ndat_source':
                    from ndat_import import inspect_recording
                    ndat_catalog[str(path.resolve())]=inspect_recording(path)
                    kind='ndat_source';rows=[];current=None
                else:
                    kind,rows,current=read_measurement(path)
                prepared.append((path,name,kind,rows,current,saved['selected']))
            except Exception as exc:missing.append(path.name+': '+str(exc))
        if payload['files'] and not prepared and not payload.get('saved_graphs'):raise ValueError('Исходные файлы сеанса не найдены или изменены. Текущая работа сохранена в окне.')
        self.clear()
        self.ndat_sources=ndat_sources;self.ndat_catalog=ndat_catalog
        overrides={s.get('name'):s['area_override'] for s in payload['files'] if 'area_override' in s}
        for path,name,kind,rows,current,checked in prepared:
            self.data.append((name,kind,rows));self.vars.append(tk.BooleanVar(value=checked))
            self.source_paths[name]=str(path);self.loaded_paths.add(str(path))
            if name in overrides:self.folder_areas[self.folder_key(name)]=self.parse_area(overrides[name])
            if current is not None:self.imp_currents[name]=current
        settings=payload['settings']
        self.area_caption()
        self.smooth_resistance.set(settings.get('smooth_resistance',True));self.smooth_window.set(settings.get('smooth_window','7'))
        self.interface_scale.apply(settings.get('interface_scale',100))
        for name in ('area','right_mode','specific_vax','specific_imp','re','im'):
            getattr(self,'area_var' if name=='area' else name).set(settings[name])
        for key,var in self.imp_groups.items():var.set(key==settings['imp_group'])
        names={d[0] for d in self.data}
        self.fit_results={k:v for k,v in payload.get('fit_results',{}).items() if k in names}
        self.inductance={k:v for k,v in payload.get('inductance',{}).items() if k in names}
        for result in list(self.fit_results.values())+list(self.inductance.values()):
            result['errors']=[float('nan') if v is None else v for v in result.get('errors',[None]*8)]
        self.fit_excluded={k:v for k,v in payload.get('fit_excluded',{}).items() if k in names}
        self.fit_settings=payload.get('fit_settings',{})
        self.subtract_l.set(settings.get('subtract_l',self.fit_settings.get('auto_apply',True)))
        self.export_raw.set(settings.get('export_raw',True));self.export_corrected.set(settings.get('export_corrected',True))
        self.axis_settings=payload.get('axis_settings',{})
        self.saved_graphs=payload.get('saved_graphs',{})
        self.sample_colors=payload.get('sample_colors',{})
        self.curve_colors=payload.get('curve_colors',{})
        self.legend_labels=payload.get('legend_labels',{})
        self.rebuild();self.vax_notebook.select(self.group_regions.get(settings.get('vax_group','vax'),self.group_regions['vax']))
        self.refresh_fit_views();self.status.config(text=f'Сеанс открыт: {len(self.data)} файлов')
        return missing
    def impedance_rows(self,name,rows,correct=None):
        if not (self.subtract_l.get() if correct is None else correct):return rows
        result=self.fitted_result(name)
        if result is None:return rows
        from impedance_fit import subtract_l
        return subtract_l(rows,result['params'][0])
    def resistance(self,x,y):
        from signal_math import differential_resistance
        try:window=max(3,min(101,int(self.smooth_window.get())))
        except ValueError:window=7
        return differential_resistance(x,y,window if self.smooth_resistance.get() else 0)
    def folder_key(self,name):
        path=self.source_paths.get(name)
        return str(Path(path).resolve().parent) if path else None
    @staticmethod
    def parse_area(text):
        value=float(str(text).replace(',','.'))
        if not math.isfinite(value) or value<=0:raise ValueError()
        return value
    def area_for(self,name,default):
        return self.folder_areas.get(self.folder_key(name),default)
    def area_caption(self):
        n=len(self.folder_areas)
        self.area_button.configure(text=f'По папкам… ({n})' if n else 'По папкам…')
    def edit_areas(self):
        folders={}
        for name,kind,_ in self.data:
            path=self.folder_key(name)
            if path and kind in ('vax','impedance'):folders[path]=folders.get(path,0)+1
        if not folders:
            messagebox.showinfo('Площадь','Сначала добавьте измерения.',parent=self.root);return
        win=tk.Toplevel(self.root);win.title('Рабочая площадь по папкам');fit_to_screen(win,780,430)
        ttk.Label(win,text=f'Пустое поле — общая площадь ({self.area_var.get()} см²). Для NDAT используется папка вольтметра.',padding=8).pack(anchor='w')
        bar=ttk.Frame(win,padding=6);bar.pack(side='bottom',fill='x')
        page=ScrollablePage(win);host=page.content;host.columnconfigure(0,weight=1)
        fields={}
        for j,title in enumerate(('Папка измерений','Записей','Площадь, см²')):
            ttk.Label(host,text=title,font='AppHeadingFont').grid(row=0,column=j,sticky='w',padx=8)
        for i,path in enumerate(sorted(folders,key=str.casefold),1):
            ttk.Label(host,text=path,wraplength=490).grid(row=i,column=0,sticky='w',padx=8,pady=5)
            ttk.Label(host,text=str(folders[path])).grid(row=i,column=1)
            entry=ttk.Entry(host,width=12);entry.insert(0,str(self.folder_areas.get(path,'')))
            entry.grid(row=i,column=2,padx=8,pady=4);fields[path]=entry
        def apply():
            values={}
            for path,entry in fields.items():
                if not entry.get().strip():continue
                try:values[path]=self.parse_area(entry.get())
                except ValueError:
                    messagebox.showerror('Площадь',f'Введите положительную площадь для папки {path}',parent=win);entry.focus_set();return
            self.folder_areas=values;self.area_caption();win.destroy()
            default=self.area()
            if default is None:return
            for child in self.root.winfo_children():
                chart=getattr(child,'controller',None)
                if chart and chart.specific:
                    chart.area=default;chart.update()
        ttk.Button(bar,text='Применить',command=apply).pack(side='right')
        ttk.Button(bar,text='Сбросить все',command=lambda:[v.delete(0,'end') for v in fields.values()]).pack(side='left')
        win.transient(self.root);win.grab_set()
    def area(self):
        try:
            return self.parse_area(self.area_var.get())
        except ValueError:
            messagebox.showerror('Неверная площадь','Введите положительную площадь образца в см².',parent=self.root)
            return None
    def origin_payload(self,rows,area,target):
        payload={'project':target,'area':area,'right_mode':self.right_mode.get(),'bode_re':self.re.get(),'bode_im':self.im.get(),
            'export_raw':self.export_raw.get(),'export_corrected':self.export_corrected.get(),'files':[]}
        for name,kind,data in rows:
            area=self.area_for(name,payload['area'])
            raw=[[float(v) for v in r] for r in data]
            item={'name':name,'legend_name':self.legend_labels.get(name,legend_name(name,self.source_paths.get(name))),'color':sample_color(self,name),'kind':kind,'source_path':self.source_paths.get(name,'')}
            item['area']=area;item['loaded']=self.imp_currents.get(name,0)!=0
            if kind=='vax':
                i=[-r[2] for r in raw];e=[r[1] for r in raw]
                j=[v/area for v in i]
                p=[u*v for u,v in zip(i,e)]
                pd=[u*v for u,v in zip(j,e)]
                omega=self.resistance(i,e)
                rho=self.resistance(j,e)
                item['table']=[[i[k],e[k],p[k],omega[k],j[k],pd[k],rho[k]] for k in range(len(i))]
            else:
                item['table']=[[r[0],r[1]*1000,r[2]*1000,r[1]*area*1000,r[2]*area*1000] for r in raw]
                result=self.fitted_result(name);item['has_correction']=result is not None
                if result is not None:
                    corrected=self.impedance_rows(name,raw,correct=True)
                    item['l']=result['params'][0]
                    for row,(_,re,im) in zip(item['table'],corrected):row.extend([re*1000,im*1000,re*area*1000,im*area*1000])
            payload['files'].append(item)
        def auto_bounds(values, bottom_zero=False):
            return list(self.data_bounds(values,zero_min=bottom_zero))
        vax_tables=[f['table'] for f in payload['files'] if f['kind']=='vax']
        payload['axis']={}
        if vax_tables:
            for key,xcol,pcol,rcol in [('vax',0,2,3),('vaxs',4,5,6)]:
                xs=[r[xcol] for table in vax_tables for r in table]
                ps=[r[pcol] for table in vax_tables for r in table]
                rs=[r[rcol] for table in vax_tables for r in table]
                payload['axis'][key]={'x':[0,self.next_tick(max(xs))],
                    'power':auto_bounds(ps,True),'resistance':auto_bounds(rs)}
                if any(f['name'] in self.ndat_sources for f in payload['files'] if f['kind']=='vax'):
                    payload['axis'][key]['voltage']=auto_bounds([r[1] for table in vax_tables for r in table])
        for loaded in (False,True):
            subset=[f for f in payload['files'] if f['kind']=='impedance' and f['loaded']==loaded]
            imp_tables=[f['table'] for f in subset]
            corrected_tables=[f['table'] for f in subset if f.get('has_correction')]
            for key,recol,imcol,tables in [('imp',1,2,imp_tables),('imps',3,4,imp_tables),('imp_l',5,6,corrected_tables),('imps_l',7,8,corrected_tables)]:
                if tables:
                    re_values=[r[recol] for table in tables for r in table]
                    im_values=[r[imcol] for table in tables for r in table]
                    nyq_max=self.next_tick(max(re_values+im_values))
                    nyq_step=self.nice_step(nyq_max)
                    nyq_bottom=min(0,math.floor(min(im_values)/nyq_step)*nyq_step)
                    nyq_span=self.next_tick(max(max(re_values),max(im_values)-nyq_bottom))
                    payload['axis'][key+('_load' if loaded else '')]={'re':auto_bounds(re_values),'im':auto_bounds(im_values),
                        'nyq':[0,nyq_span],'nyqy':[nyq_bottom,nyq_bottom+nyq_span],'step':self.nice_step(nyq_span)}
        imp_tables=[f for f in payload['files'] if f['kind']=='impedance']
        corrected_tables=[f for f in imp_tables if f.get('has_correction')]
        payload['missing_l']=[f['name'] for f in payload['files'] if f['kind']=='impedance' and not f.get('has_correction')]
        if imp_tables and not payload['export_raw'] and not payload['export_corrected']:
            raise ValueError('В меню «Экспорт» включите хотя бы один вариант графиков IMP.')
        if imp_tables and payload['export_corrected'] and not corrected_tables and not payload['export_raw'] and not vax_tables:
            raise ValueError('Для экспорта с вычитанием L сначала выполните fitting. Найденных L нет.')
        return payload

    def show_saved_graphs(self):
        from graph_views import library
        library(self)
    def export_rows(self):
        return [d for d,v in zip(self.data,self.vars) if d[1] in ('vax','impedance') and (self.export_all.get() or v.get())]
    def export_origin(self,view=None):
        rows=self.export_rows() if view is None else []
        if not rows and not self.saved_graphs and view is None:
            messagebox.showinfo('Нет файлов','Добавьте ВАХ или IMP либо проверьте выбор файлов для экспорта.',parent=self.root);return
        area=self.area() if rows and view is None else 1
        if area is None:return
        target=filedialog.asksaveasfilename(parent=self.root,title='Сохранить проект Origin',defaultextension='.opju',filetypes=[('Origin Project','*.opju'),('Все файлы','*.*')])
        if not target:return
        target=str(Path(target).resolve())
        try:
            payload=self.origin_payload(rows if view is None else [],area,target)
            payload['views']=[view] if view is not None else list(self.saved_graphs.values())
        except ValueError as exc:
            messagebox.showerror('Экспорт',str(exc),parent=self.root);return
        if payload['export_corrected'] and payload['missing_l']:
            messagebox.showwarning('Для части IMP нет L','Графики с вычитанием L будут построены только для файлов с fitting. Без найденной L:\n'+'\n'.join(payload['missing_l'][:12]),parent=self.root)
        export_tmp=tempfile.TemporaryDirectory(prefix='express_origin_')
        data_file=Path(export_tmp.name)/'data.json'
        try:
            data_file.write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8')
            ps=r'''
$ErrorActionPreference = 'Stop'
$bookColors=@{}
$data = Get-Content -LiteralPath '__DATA__' -Raw -Encoding UTF8 | ConvertFrom-Json
$project = '__PROJECT__'
$o = New-Object -ComObject Origin.Application
try {
$o.Visible = $true
$o.NewProject()
function LT([string]$s) { [void]$o.Execute($s) }
$programPath = [string]$o.LTStr('system.path.program$')
$singleTemplate = Join-Path $programPath 'ORIGIN.OTP'
$doubleTemplate = Join-Path $programPath 'DOUBLEY.OTP'
function LTSafe([string]$s) { return ($s -replace '"','\"') }
function OriginCd([string]$folder) {
    $path='/' + (($folder -replace '\\','/').Trim('/'))
    if($path -eq '/') { LT('pe_cd path:="/";') }
    else { LT(('pe_cd path:="' + $path + '";')) }
}
function SetPageLongName([string]$page,[string]$name) {
    $long=LTSafe $name
    LT(('win -a '+$page+'; page.longname$="'+$long+'"; page.title=1;'))
}
function ClearAxisTitles([string]$graph,[int]$layer) {
    LT(('win -a '+$graph+'; page.active='+$layer+'; label -r xb; label -r xt; label -r yl; label -r yr;'))
}
function SetColumn([string]$page,[int]$column,[string]$longName,[string]$unit,[int]$type) {
    $ln=LTSafe $longName;$un=LTSafe $unit
    LT(('win -a '+$page+'; wks.col'+$column+'.lname$="'+$ln+'"; wks.col'+$column+'.unit$="'+$un+'"; wks.col'+$column+'.type='+$type+';'))
}
function MakeBook([string]$folder,[string]$shortName,[string]$longName,[string]$kind,$rows) {
    OriginCd $folder
    $page=$o.CreatePage(2,$shortName,'origin')
    SetPageLongName $page $longName
    if($rows.Count -gt 0) {
        $ncols=$rows[0].Count
        LT(('win -a '+$page+'; wks.ncols='+$ncols+';'))
        for($j=0;$j -lt $ncols;$j++) {
            $column=@()
            foreach($r in $rows) { $column += [double]$r[$j] }
            [void]$o.PutWorksheet($page,$column,0,$j)
        }
    }
    if($kind -eq 'vax') {
        SetColumn $page 1 'I' 'А' 4
        SetColumn $page 2 'E' 'В' 1
        SetColumn $page 3 'P' 'Вт' 1
        SetColumn $page 4 'Ω' 'Ом' 1
        SetColumn $page 5 'j' 'А/см²' 4
        SetColumn $page 6 'P' 'Вт/см²' 1
        SetColumn $page 7 'Ω' 'Ом·см²' 1
    } else {
        SetColumn $page 1 'F' 'Гц' 4
        SetColumn $page 2 'Re(Z)' 'мОм' 1
        SetColumn $page 3 '−Im(Z)' 'мОм' 1
        SetColumn $page 4 'Re(Z)' 'мОм·см²' 1
        SetColumn $page 5 '−Im(Z)' 'мОм·см²' 1
        if($ncols -ge 9) {
            SetColumn $page 6 'Re(Z), L вычтена' 'мОм' 1
            SetColumn $page 7 '−Im(Z), L вычтена' 'мОм' 1
            SetColumn $page 8 'Re(Z), L вычтена' 'мОм·см²' 1
            SetColumn $page 9 '−Im(Z), L вычтена' 'мОм·см²' 1
        }
    }
    return $page
}
function Plot([string]$graph,[string]$book,[string]$xy,[int]$layer,[int]$plotType,[int]$color,[bool]$dashed) {
    LT(('plotxy iy:=['+$book+']1!'+$xy+' plot:='+$plotType+' color:='+$color+' ogl:=['+$graph+']'+$layer+'!;'))
    LT(('win -a '+$graph+'; page.active='+$layer+'; layer -c; layer.plot=count; set %C -w 1000;'))
    if($dashed) { LT('set %C -d 1;') }
    $hex=[string]$bookColors[$book]
    if($hex){
        $hex=$hex.TrimStart('#');$red=[Convert]::ToInt32($hex.Substring(0,2),16);$green=[Convert]::ToInt32($hex.Substring(2,2),16);$blue=[Convert]::ToInt32($hex.Substring(4,2),16)
        LT(('set %C -c color('+$red+','+$green+','+$blue+');'))
    }
}
function SetLegend([string]$graph,[array]$items,[string]$kind,[bool]$hasRight,[string]$leftTitle,[string]$rightTitle) {
    LT(('win -a '+$graph+'; page.active=1; label -r legend;'))
    if($hasRight) { LT(('win -a '+$graph+'; page.active=2; label -r legend;')) }
    $lines=@()
    if($hasRight) { $lines += ($leftTitle+"`t"+$rightTitle+"`t") } else { $lines += ($leftTitle+"`t") }
    for($i=0;$i -lt $items.Count;$i++) {
        $n=$i+1;$name=LTSafe ([string]$items[$i].name)
        if($hasRight) { $lines += ('\l(1.'+$n+')'+"`t"+'\l(2.'+$n+')'+"`t"+$name) }
        else { $lines += ('\l(1.'+$n+')'+"`t"+$name) }
    }
    $text=LTSafe ($lines -join '\n')
    LT(('win -a '+$graph+'; page.active=1; label -sa -n legend "'+$text+'";'))
}
function MakeGraph([string]$folder,[string]$shortName,[string]$longName,[array]$items,[string]$kind,[bool]$specific,[string]$vaxRightMode='none',[bool]$withoutL=$false,[string]$suffix='') {
    OriginCd $folder
    $hasRight=(($kind -eq 'vax' -and $vaxRightMode -ne 'none') -or ($kind -eq 'bode' -and $data.bode_re))
    $template=if($hasRight){$doubleTemplate}else{$singleTemplate}
    $g=$o.CreatePage(3,$shortName,$template)
    SetPageLongName $g $longName
    ClearAxisTitles $g 1
    if($hasRight) { ClearAxisTitles $g 2 }
    $colors=@(1,2,3,4,5,6,8,9,10,12,13,14)
    for($fileIndex=0;$fileIndex -lt $items.Count;$fileIndex++) {
        $f=$items[$fileIndex]
        $book=$f.book
        $color=$colors[$fileIndex % $colors.Count]
        if($kind -eq 'vax') {
            $x=1;$p=3;$r=4
            if($specific) {$x=5;$p=6;$r=7}
            Plot $g $book (('('+$x+',2)')) 1 202 $color $false
            if($vaxRightMode -eq 'power') { Plot $g $book (('('+$x+','+$p+')')) 2 200 $color $true }
            if($vaxRightMode -eq 'resistance') { Plot $g $book (('('+$x+','+$r+')')) 2 200 $color $true }
        }
        if($kind -eq 'nyquist') {
            $x=2;$y=3;if($specific){$x=4;$y=5};if($withoutL){$x+=4;$y+=4};Plot $g $book (('('+$x+','+$y+')')) 1 202 $color $false
        }
        if($kind -eq 'bode') {
            $re=2;$im=3;if($specific){$re=4;$im=5}
            if($withoutL){$re+=4;$im+=4}
            if($data.bode_im) { Plot $g $book (('(1,'+$im+')')) 1 200 $color $false }
            if($data.bode_re) { Plot $g $book (('(1,'+$re+')')) 2 200 $color $true }
        }
    }
    $unit=if($specific){'мОм·см²'}else{'мОм'}
    if($kind -eq 'vax') {
        $xTitle=if($specific){'j, А/см²'}else{'I, А'}
        $axisKey=if($specific){'vaxs'}else{'vax'}
        $ab=$data.axis.$axisKey;$xFrom=[double]$ab.x[0];$xTo=[double]$ab.x[1]
        $vmin=0.6; $vmax=1.15
        if($data.axis.$axisKey.voltage) { $vmin=$data.axis.$axisKey.voltage[0]; $vmax=$data.axis.$axisKey.voltage[1] }
        LT(('win -a '+$g+'; page.active=1; layer.x.from='+$xFrom+'; layer.x.to='+$xTo+'; layer.x.rescale=1; layer.y.from='+$vmin+'; layer.y.to='+$vmax+'; layer.y.rescale=1; layer.x.showAxes=1; layer.x.showLabels=1; layer.y.showAxes=1; layer.y.showLabels=1; label -xb ('+$xTitle+'); xb.rotate=0; label -yl (E, В); yl.rotate=90;'))
        $rightTitle=''
        if($hasRight) {
            if($vaxRightMode -eq 'power') { $rightTitle=if($specific){'P, Вт/см²'}else{'P, Вт'} }
            else { $rightTitle=if($specific){'Ω, Ом·см²'}else{'Ω, Ом'} }
            $yb=if($vaxRightMode -eq 'power'){$ab.power}else{$ab.resistance}
            $yFrom=[double]$yb[0];$yTo=[double]$yb[1]
            LT(('win -a '+$g+'; page.active=2; layer.x.from='+$xFrom+'; layer.x.to='+$xTo+'; layer.x.rescale=1; layer.y.from='+$yFrom+'; layer.y.to='+$yTo+'; layer.y.rescale=1; layer.x.showAxes=0; layer.x.showLabels=0; layer.y.showAxes=2; layer.y.showLabels=2; layer2.y2.thickness=layer1.y.thickness; layer2.tickW=layer1.tickW; label -yr ('+$rightTitle+'); yr.rotate=270;'))
        }
        $rightLegendTitle=if($vaxRightMode -eq 'power'){'P'}else{'Ω'}
        SetLegend $g $items $kind $hasRight 'U' $rightLegendTitle
    }
    if($kind -eq 'nyquist') {
        $axisKey=if($specific){'imps'}else{'imp'};if($withoutL){$axisKey+='_l'};$axisKey+=$suffix;$nb=$data.axis.$axisKey.nyq
        $nFrom=[double]$nb[0];$nTo=[double]$nb[1];$yb=$data.axis.$axisKey.nyqy
        $nyFrom=[double]$yb[0];$nyTo=[double]$yb[1];$nStep=[double]$data.axis.$axisKey.step
        LT(('win -a '+$g+'; page.active=1; layer.unit=2; layer.width=layer.height; layer.x.from='+$nFrom+'; layer.x.to='+$nTo+'; layer.x.inc='+$nStep+'; layer.x.rescale=1; layer.y.from='+$nyFrom+'; layer.y.to='+$nyTo+'; layer.y.inc='+$nStep+'; layer.y.rescale=1; layer.x.showAxes=1; layer.x.showLabels=1; layer.y.showAxes=1; layer.y.showLabels=1; label -xb (Re(Z), '+$unit+'); xb.rotate=0; label -yl (−Im(Z), '+$unit+'); yl.rotate=90;'))
        SetLegend $g $items $kind $false 'Z' ''
    }
    if($kind -eq 'bode') {
        $axisKey=if($specific){'imps'}else{'imp'};if($withoutL){$axisKey+='_l'};$axisKey+=$suffix;$ab=$data.axis.$axisKey
        $imFrom=[double]$ab.im[0];$imTo=[double]$ab.im[1];$reFrom=[double]$ab.re[0];$reTo=[double]$ab.re[1]
        if($data.bode_im) {
            LT(('win -a '+$g+'; page.active=1; layer.x.type=2; layer.x.from=0.1; layer.x.to=50000; layer.x.rescale=1; layer.y.from='+$imFrom+'; layer.y.to='+$imTo+'; layer.y.rescale=1; layer.x.showAxes=1; layer.x.showLabels=1; layer.y.showAxes=1; layer.y.showLabels=1; label -xb (F, Гц); xb.rotate=0; label -yl (−Im(Z), '+$unit+'); yl.rotate=90;'))
        } else {
            LT(('win -a '+$g+'; page.active=1; layer.x.type=2; layer.x.from=0.1; layer.x.to=50000; layer.x.rescale=1; layer.x.showAxes=1; layer.x.showLabels=1; layer.y.showAxes=0; layer.y.showLabels=0; label -xb (F, Гц); xb.rotate=0;'))
        }
        if($hasRight) {
            LT(('win -a '+$g+'; page.active=2; layer.x.type=2; layer.x.from=0.1; layer.x.to=50000; layer.x.rescale=1; layer.y.from='+$reFrom+'; layer.y.to='+$reTo+'; layer.y.rescale=1; layer.x.showAxes=0; layer.x.showLabels=0; layer.y.showAxes=2; layer.y.showLabels=2; layer2.y2.thickness=layer1.y.thickness; layer2.tickW=layer1.tickW; label -yr (Re(Z), '+$unit+'); yr.rotate=270;'))
        }
        $leftLegend=if($data.bode_im){'−Im(Z)'}else{'F'}
        $rightLegend=if($data.bode_re){'Re(Z)'}else{''}
        SetLegend $g $items $kind $hasRight $leftLegend $rightLegend
    }
}
OriginCd ''
LT('pe_mkdir folder:="Файлы" chk:=1; pe_mkdir folder:="ВАХ" chk:=1; pe_mkdir folder:="IMP" chk:=1; pe_mkdir folder:="IMP удельный" chk:=1;')
OriginCd 'ВАХ'
LT('pe_mkdir folder:="ВАХ" chk:=1; pe_mkdir folder:="ВАХ удельные" chk:=1;')
foreach($folder in @('IMP','IMP удельный')) {
    OriginCd $folder
    if($data.export_raw) { LT('pe_mkdir folder:="Без вычитания L" chk:=1;') }
    if($data.export_corrected) { LT('pe_mkdir folder:="С вычитанием L" chk:=1;') }
}
OriginCd ''
$vax=@();$imp=@();$impL=@();$loaded=@();$loadedL=@();$index=0
foreach($f in $data.files) {
    $index++
    $short=('D{0:D3}' -f $index)
    $src=MakeBook 'Файлы' $short ([string]$f.name) ([string]$f.kind) $f.table
    $bookColors[$src]=[string]$f.color
    $fullName=[string]$f.name
    $baseName=[IO.Path]::GetFileNameWithoutExtension($fullName)
    $nameParts=$baseName -split '_'
    $legendName=if($f.legend_name){[string]$f.legend_name}elseif($nameParts.Count -gt 2 -and $nameParts[1]){$nameParts[1]}else{$baseName}
    $entry=[PSCustomObject]@{book=$src;name=$legendName}
    if($f.kind -eq 'vax') {$vax+=$entry} elseif($f.loaded) {$loaded+=$entry;if($f.has_correction){$loadedL+=$entry}} else {$imp+=$entry;if($f.has_correction){$impL+=$entry}}
}
if($vax.Count -gt 0) {
    MakeGraph 'ВАХ/ВАХ' 'G_VAX_P' 'ВАХ P' $vax 'vax' $false 'power'
    MakeGraph 'ВАХ/ВАХ' 'G_VAX_R' 'ВАХ Ω' $vax 'vax' $false 'resistance'
    MakeGraph 'ВАХ/ВАХ удельные' 'G_VAXS_P' 'ВАХ удельные P' $vax 'vax' $true 'power'
    MakeGraph 'ВАХ/ВАХ удельные' 'G_VAXS_R' 'ВАХ удельные Ω' $vax 'vax' $true 'resistance'
}
if($imp.Count -gt 0 -and $data.export_raw) {
    MakeGraph 'IMP/Без вычитания L' 'G_IMP_NYQ' 'IMP Найквист без вычитания L' $imp 'nyquist' $false
    MakeGraph 'IMP/Без вычитания L' 'G_IMP_BODE' 'IMP Bode без вычитания L' $imp 'bode' $false
    MakeGraph 'IMP удельный/Без вычитания L' 'G_IMPS_NYQ' 'IMP удельный Найквист без вычитания L' $imp 'nyquist' $true
    MakeGraph 'IMP удельный/Без вычитания L' 'G_IMPS_BODE' 'IMP удельный Bode без вычитания L' $imp 'bode' $true
}
if($impL.Count -gt 0 -and $data.export_corrected) {
    MakeGraph 'IMP/С вычитанием L' 'G_IMP_NYQ_L' 'IMP Найквист с вычитанием L' $impL 'nyquist' $false 'none' $true
    MakeGraph 'IMP/С вычитанием L' 'G_IMP_BODE_L' 'IMP Bode с вычитанием L' $impL 'bode' $false 'none' $true
    MakeGraph 'IMP удельный/С вычитанием L' 'G_IMPS_NYQ_L' 'IMP удельный Найквист с вычитанием L' $impL 'nyquist' $true 'none' $true
    MakeGraph 'IMP удельный/С вычитанием L' 'G_IMPS_BODE_L' 'IMP удельный Bode с вычитанием L' $impL 'bode' $true 'none' $true
}
if($loaded.Count -gt 0 -and $data.export_raw) {
    MakeGraph 'IMP/Без вычитания L' 'T_IMP_NYQ' 'IMP под током Найквист без вычитания L' $loaded 'nyquist' $false 'none' $false '_load'
    MakeGraph 'IMP/Без вычитания L' 'T_IMP_BODE' 'IMP под током Bode без вычитания L' $loaded 'bode' $false 'none' $false '_load'
    MakeGraph 'IMP удельный/Без вычитания L' 'T_IMPS_NYQ' 'IMP под током удельный Найквист без вычитания L' $loaded 'nyquist' $true 'none' $false '_load'
    MakeGraph 'IMP удельный/Без вычитания L' 'T_IMPS_BODE' 'IMP под током удельный Bode без вычитания L' $loaded 'bode' $true 'none' $false '_load'
}
if($loadedL.Count -gt 0 -and $data.export_corrected) {
    MakeGraph 'IMP/С вычитанием L' 'T_IMP_NYQ_L' 'IMP под током Найквист с вычитанием L' $loadedL 'nyquist' $false 'none' $true '_load'
    MakeGraph 'IMP/С вычитанием L' 'T_IMP_BODE_L' 'IMP под током Bode с вычитанием L' $loadedL 'bode' $false 'none' $true '_load'
    MakeGraph 'IMP удельный/С вычитанием L' 'T_IMPS_NYQ_L' 'IMP под током удельный Найквист с вычитанием L' $loadedL 'nyquist' $true 'none' $true '_load'
    MakeGraph 'IMP удельный/С вычитанием L' 'T_IMPS_BODE_L' 'IMP под током удельный Bode с вычитанием L' $loadedL 'bode' $true 'none' $true '_load'
}
# Frozen views have their own data and independent panels; never regenerate them from current settings.
function ViewAxis([string]$g,[int]$index,$state,$bounds,[bool]$right,[double]$left,[double]$width,[string]$kind) {
    $xf=[double]$bounds.x[0];$xt=[double]$bounds.x[1];$yf=[double]$bounds.y[0];$yt=[double]$bounds.y[1]
    $xs=if($state.xscale -eq 'log'){2}else{1};$ys=if($state.yscale -eq 'log'){2}else{1}
    $show=if(-not $state.visible){0}elseif($right){2}else{1}
    $xshow=if($right){0}else{1}
    LT(('win -a '+$g+'; page.active='+$index+'; layer.link=0; layer.unit=1; layer.left='+$left+'; layer.top=12; layer.width='+$width+'; layer.height=72; label -r legend;'))
    ClearAxisTitles $g $index
    LT(('layer.x.type='+$xs+'; layer.y.type='+$ys+'; layer.x.from='+$xf+'; layer.x.to='+$xt+'; layer.y.from='+$yf+'; layer.y.to='+$yt+'; layer.x.rescale=1; layer.y.rescale=1; layer.x.showAxes='+$xshow+'; layer.x.showLabels='+$xshow+'; layer.y.showAxes='+$show+'; layer.y.showLabels='+$show+';'))
    $xl=LTSafe ([string]$state.xlabel);$yl=LTSafe ([string]$state.ylabel)
    if(-not $right) { LT(('label -xb ('+$xl+'); xb.rotate=0;')) }
    if($state.visible) {
        if($right){ LT(('label -yr ('+$yl+'); yr.rotate=270; layer.y2.thickness=layer1.y.thickness;')) }
        else { LT(('label -yl ('+$yl+'); yl.rotate=90;')) }
    }
    if($kind -eq 'nyquist') {
        $ratio=($xt-$xf)/($yt-$yf)
        $inc=[double]$bounds.step
        LT(('layer.x.inc='+$inc+'; layer.y.inc='+$inc+';'))
        LT(('layer.unit=2; double vw=layer.width; double vh=layer.height; if(vw/vh>'+$ratio+') layer.width=vh*'+$ratio+'; else layer.height=vw/'+$ratio+';'))
    }
    foreach($coordinate in @('x','y')) {
        $major=$bounds.major.$coordinate
        if($null -ne $major){LT(('layer.'+$coordinate+'.inc='+[double]$major+';'))}
        $minor=$bounds.minor.$coordinate
        if($null -ne $minor){LT(('layer.'+$coordinate+'.minorTicks='+[int]$minor+';'))}
    }
}
if($data.views.Count -gt 0) {
    OriginCd ''; LT('pe_mkdir folder:="Сохранённые графики" chk:=1;')
    $vi=0
    foreach($view in $data.views) {
        $vi++;OriginCd 'Сохранённые графики';$viewItems=@()
        $g=$o.CreatePage(3,('SV'+$vi),$singleTemplate);SetPageLongName $g ([string]$view.name)
        $states=@($view.left);if($null -ne $view.right){$states+=@($view.right)}
        $panels=if($null -ne $view.zoom -and -not $view.zoom.collapsed){2}else{1};$layers=$states.Count*$panels
        for($li=1;$li -lt $layers;$li++){LT(('win -a '+$g+'; layer -n;'))}
        for($side=0;$side -lt $states.Count;$side++) {
            $state=$states[$side];$refs=@();$ni=0
            foreach($line in $state.lines) {
                $ni++;OriginCd 'Сохранённые графики'
                $book=$o.CreatePage(2,('V'+$vi+'S'+$side+'L'+$ni),'origin')
                SetPageLongName $book ([string]$line.source)
                LT(('win -a '+$book+'; wks.ncols=2;'))
                $xx=[double[]]@($line.x | ForEach-Object {if($null -eq $_){[double]::NaN}else{[double]$_}})
                $yy=[double[]]@($line.y | ForEach-Object {if($null -eq $_){[double]::NaN}else{[double]$_}})
                [void]$o.PutWorksheet($book,$xx,0,0);[void]$o.PutWorksheet($book,$yy,0,1)
                SetColumn $book 1 ([string]$state.xlabel) '' 4;SetColumn $book 2 ([string]$state.ylabel) '' 1
                $refs+=@([PSCustomObject]@{book=$book;line=$line})
                if($side -eq 0){$viewItems+=@([PSCustomObject]@{book=$book;name=[string]$line.label})}
            }
            for($panel=0;$panel -lt $panels;$panel++) {
                $li=1+$side+$panel*$states.Count
                $bounds=[PSCustomObject]@{x=$state.x;y=$state.y;step=$state.step;minor=$state.minor;major=$state.major}
                if($panel -eq 1){
                    $bounds.x=$view.zoom.x;$bounds.y=if($side -eq 0){$view.zoom.y}else{$view.zoom.right};$bounds.step=$view.zoom.step
                    $settings=$view.zoom.minor
                    $mx=if($null -ne $settings.zoom_x){$settings.zoom_x}else{$state.minor.x}
                    $my=if($side -eq 0){if($null -ne $settings.zoom_y){$settings.zoom_y}else{$state.minor.y}}else{if($null -ne $settings.zoom_right){$settings.zoom_right}else{$state.minor.y}}
                    $bounds.minor=[PSCustomObject]@{x=$mx;y=$my}
                    $mx=if($null -ne $view.zoom.major.zoom_x){$view.zoom.major.zoom_x}else{$state.major.x}
                    $my=if($side -eq 0){$view.zoom.major.zoom_y}else{$view.zoom.major.zoom_right}
                    $bounds.major=[PSCustomObject]@{x=$mx;y=$my}
                }
                foreach($ref in $refs) {
                    $line=$ref.line;$type=if($line.marker -and $line.marker -ne 'None'){202}else{200}
                    Plot $g $ref.book '(1,2)' $li $type 1 ($line.dash -ne '-')
                    $hex=([string]$line.color).TrimStart('#');$red=[Convert]::ToInt32($hex.Substring(0,2),16);$green=[Convert]::ToInt32($hex.Substring(2,2),16);$blue=[Convert]::ToInt32($hex.Substring(4,2),16)
                    LT(('set %C -c color('+$red+','+$green+','+$blue+'); set %C -w '+([double]$line.width*500)+';'))
                }
                $left=if($panels -eq 1){12}elseif($panel -eq 0){9}else{63}
                $width=if($panels -eq 1){70}else{29}
                ViewAxis $g $li $state $bounds ($side -eq 1) $left $width ([string]$view.kind)
                if($panel -eq 0 -and $side -eq 0){
                    $legend=@();$n=0;foreach($ref in $refs){$n++;$legend+=('\l('+$n+') '+[string]$ref.line.label)}
                    $text=LTSafe ($legend -join '\n');LT(('label -sa -n legend "'+$text+'";'))
                }
            }
        }
    }
}
# Rebuild the saved VAX table legend using both axes.
foreach($viewIndex in 0..($data.views.Count-1)) {
    if($data.views.Count -eq 0){break}
    $view=$data.views[$viewIndex]
    if($view.kind -eq 'vax' -and $null -ne $view.right){
        $items=@($view.left.lines | ForEach-Object {[PSCustomObject]@{name=[string]$_.label}})
        $rightTitle=([string]$view.right.ylabel -split ',')[0]
        SetLegend ('SV'+($viewIndex+1)) $items 'vax' $true 'U' $rightTitle
    }
}
[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($project)) | Out-Null
[void]$o.Run()
[void]$o.Save($project)
function FindProject() {
    $candidates=@($project,[IO.Path]::ChangeExtension($project,'.opj'),($project+'.opju'),($project+'.opj'))
    foreach($p in $candidates) { if(Test-Path -LiteralPath $p) { return $p } }
    return $null
}
$found=$null
for($i=0;$i -lt 60 -and $null -eq $found;$i++) { Start-Sleep -Milliseconds 500; $found=FindProject }
if(-not $found) { throw ('Origin не создал файл проекта по адресу: ' + $project) }
Write-Output ('SAVED=' + $found)
} finally {
    try { $o.CanClose = $true; [void]$o.Exit() } catch {}
}
'''
            ps=ps.replace('__DATA__',str(data_file).replace("'","''")).replace('__PROJECT__',target.replace("'","''"))
            script_file=Path(export_tmp.name)/'export.ps1'
            script_file.write_text(ps,encoding='utf-8-sig')
            result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(script_file)],capture_output=True,text=True,timeout=180)
            if result.returncode!=0: raise RuntimeError(result.stderr.strip() or result.stdout.strip() or 'Origin не смог создать проект')
            requested_path=Path(target).resolve()
            candidates=[requested_path,requested_path.with_suffix('.opj'),Path(str(requested_path)+'.opju'),Path(str(requested_path)+'.opj')]
            project_path=next((p for p in candidates if p.exists()),None)
            if project_path is None:
                saved_lines=[line[6:].strip() for line in result.stdout.splitlines() if line.startswith('SAVED=')]
                if saved_lines: project_path=Path(saved_lines[-1])
            if project_path is None or not project_path.exists():
                raise RuntimeError('Origin сообщил об успешном сохранении, но файл не найден.\nПроверьте, что папка доступна для записи.')
            os.startfile(str(project_path.parent))
            messagebox.showinfo('Экспорт завершён',f'Проект Origin создан:\n{project_path}\n\nПапка с файлом открыта.',parent=self.root)
        except Exception as exc:
            messagebox.showerror('Ошибка экспорта в Origin',str(exc),parent=self.root)
        finally:
            try:data_file.unlink()
            except OSError:pass
            export_tmp.cleanup()
    def edit_file_labels(self,key):
        from tkinter import simpledialog
        indices=[int(i) for i in self.group_lists[key].selection()]
        if not indices:
            messagebox.showinfo('Подписи','Выделите строки файлов в списке.',parent=self.root);return
        for i in indices:
            name=self.data[i][0]
            default='' if name in self.ndat_sources and name not in self.legend_labels else self.legend_labels.get(name,legend_name(name,self.source_paths.get(name)))
            label=simpledialog.askstring('Подпись легенды',name,initialvalue=default,parent=self.root)
            if label is None:break
            if label.strip():self.legend_labels[name]=label.strip()
    def show_ocv(self):
        selected=[(name,rows) for (name,kind,rows),v in zip(self.data,self.vars) if kind=='ocv' and v.get()]
        if not selected:return messagebox.showinfo('OCV','Отметьте файлы OCV формата DTA.',parent=self.root)
        fig=Figure(figsize=(9,6),layout='constrained');ax=fig.subplots()
        for name,rows in selected:
            line,=ax.plot(*zip(*rows),label=self.legend_labels.get(name,legend_name(name,self.source_paths.get(name))))
            line._sample=name
        ax.set(xlabel='Время, с',ylabel='E, В');ax.grid(alpha=.25);ax.legend(fontsize=8)
        win=self.open_figure(fig,ax,axis_key='ocv')
        from graph_views import GraphTools
        win.graph_tools=GraphTools(self,win,fig,ax,None,'ocv')
        return win
    def show_vax(self):
        from live_plot import LivePlot
        return LivePlot(self,'vax')
    def show_z(self,mode):
        from live_plot import LivePlot
        return LivePlot(self,mode)
    def nice_bounds(self,low,high,log=False):
        if not math.isfinite(low) or not math.isfinite(high):return 0,1
        if low>high:low,high=high,low
        if low==high:
            pad=abs(low)*.05 if low else 1
            low-=pad;high+=pad
        if log:
            low=max(low,1e-12); high=max(high,low*10)
            return 10**(math.floor(math.log10(low))-1),10**math.ceil(math.log10(high))
        step=self.nice_step(high-low); lo=math.floor(low/step)*step; hi=math.ceil(high/step)*step
        if high>0 and hi<=high: hi+=step
        return lo,hi
    def data_bounds(self,values,zero_min=False):
        values=[float(v) for v in values if math.isfinite(float(v))]
        if not values:return 0,1
        low,high=min(values),max(values)
        span=high-low if high!=low else max(abs(high)*.1,1e-12)
        lo=low-.05*span;hi=high+.05*span
        if low>=0:lo=max(0,lo)
        if zero_min:lo=0
        return self.nice_bounds(lo,hi)
    def nice_step(self,span):
        span=max(abs(span),1e-12);step=10**math.floor(math.log10(span/5));q=(span/5)/step
        return (1 if q<1.5 else 2 if q<3.5 else 5 if q<7.5 else 10)*step
    def next_tick(self,value):
        step=self.nice_step(value);return (math.floor(value/step)+1)*step
    def fmt(self,value):
        if abs(value)>=100:return f'{value:.0f}'
        if abs(value)>=1:return f'{value:.3f}'.rstrip('0').rstrip('.')
        return f'{value:.4f}'.rstrip('0').rstrip('.')
    def open_figure(self,fig,ax,right_ax=None,y_left_default=None,x_default=None,axis_key=None):
        key=axis_key or getattr(self,'current_figure_key','graph');saved=self.axis_settings.get(key,{})
        win=tk.Toplevel(self.root);win.title('Настройка осей графика');fit_to_screen(win,1320,820)
        page=ScrollablePage(win);host=page.content
        panel=tk.Frame(host,padx=6,pady=4);panel.pack(fill='x')
        def add(label,value):
            tk.Label(panel,text=label).pack(side='left',padx=(5,2));e=tk.Entry(panel,width=10);e.insert(0,self.fmt(value));e.pack(side='left',padx=2);return e
        fig.canvas.draw();xmin,xmax=x_default if x_default else self.nice_bounds(*ax.get_xlim(),log=ax.get_xscale()=='log')
        ymin,ymax=y_left_default if y_left_default else self.nice_bounds(*ax.get_ylim(),log=ax.get_yscale()=='log')
        xmin,xmax=saved.get('x',[xmin,xmax]);ymin,ymax=saved.get('y',[ymin,ymax])
        ax.set_xlim(xmin,xmax);ax.set_ylim(ymin,ymax)
        ex1=add('X min',xmin);ex2=add('X max',xmax);ey1=add('Y слева min',ymin);ey2=add('Y слева max',ymax)
        er1=er2=None
        if right_ax is not None:
            rmin,rmax=right_ax.get_ylim();er1=add('Y справа min',rmin);er2=add('Y справа max',rmax)
            if 'right' in saved:
                rmin,rmax=saved['right'];right_ax.set_ylim(rmin,rmax)
                er1.delete(0,'end');er1.insert(0,str(rmin));er2.delete(0,'end');er2.insert(0,str(rmax))
        def apply_limits():
            try:
                ax.set_xlim(float(ex1.get().replace(',','.')),float(ex2.get().replace(',','.')));ax.set_ylim(float(ey1.get().replace(',','.')),float(ey2.get().replace(',','.')))
                if right_ax is not None:right_ax.set_ylim(float(er1.get().replace(',','.')),float(er2.get().replace(',','.')))
                self.axis_settings.setdefault(key,{}).update({'x':list(ax.get_xlim()),'y':list(ax.get_ylim())})
                if right_ax is not None:self.axis_settings[key]['right']=list(right_ax.get_ylim())
                if hasattr(win,'graph_tools'):win.graph_tools.apply_minor_settings()
                fig.canvas.draw_idle()
            except ValueError:messagebox.showerror('Ошибка','Введите числовые минимальные и максимальные значения.',parent=win)
        tk.Button(panel,text='Применить',command=apply_limits).pack(side='left',padx=8)
        body=ttk.Panedwindow(host,orient='horizontal');body.pack(fill='both',expand=True)
        plot_frame=ttk.Frame(body);body.add(plot_frame,weight=4)
        figure_controls=ttk.Frame(plot_frame);figure_controls.pack(fill='x')
        viewport=tk.Canvas(plot_frame,highlightthickness=0,width=1,height=1)
        horizontal=ttk.Scrollbar(plot_frame,orient='horizontal',command=viewport.xview)
        horizontal.pack(side='bottom',fill='x');viewport.pack(fill='both',expand=True)
        viewport.configure(xscrollcommand=horizontal.set)
        canvas=FigureCanvasTkAgg(fig,master=viewport);canvas.draw()
        plot_widget=canvas.get_tk_widget()
        item=viewport.create_window(0,0,anchor='nw',window=plot_widget)
        win.plot_min_width=0;win.plot_viewport=viewport
        def resize_plot(event=None):
            if not viewport.winfo_exists():return
            width=max(viewport.winfo_width(),win.plot_min_width)
            height=max(1,viewport.winfo_height())
            viewport.itemconfigure(item,width=width,height=height)
            viewport.configure(scrollregion=(0,0,width,height))
        def set_plot_width(width):
            win.plot_min_width=int(width);resize_plot()
            if not width:viewport.xview_moveto(0)
        viewport.bind('<Configure>',resize_plot)
        win.set_plot_width=set_plot_width
        def close_figure():
            if canvas._idle_draw_id:
                try:canvas.get_tk_widget().after_cancel(canvas._idle_draw_id)
                except tk.TclError:pass
                canvas._idle_draw_id=None
            self.impedance_plot_refreshers=[(w,refresh) for w,refresh in self.impedance_plot_refreshers if w is not win]
            win.destroy();fig.clear()
        win.protocol('WM_DELETE_WINDOW',close_figure)
        def sync_axis_entries():
            for entry,value in zip((ex1,ex2,ey1,ey2),(*ax.get_xlim(),*ax.get_ylim())):
                entry.delete(0,'end');entry.insert(0,self.fmt(value))
            if right_ax is not None:
                for entry,value in zip((er1,er2),right_ax.get_ylim()):entry.delete(0,'end');entry.insert(0,self.fmt(value))
        win.sync_axis_entries=sync_axis_entries
        win.plot_host=host
        win.plot_body=body;win.figure_controls=figure_controls
        return win
if __name__=='__main__':
    root=tk.Tk();App(root);root.mainloop()

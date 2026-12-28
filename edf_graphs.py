import sys
if __name__=='__main__' and len(sys.argv)>2 and sys.argv[1]=='--fit-worker':
    from fit_jobs import run_file_job
    run_file_job(sys.argv[2])
    raise SystemExit(0)

import re, math, json, base64, os, gzip, hashlib, tkinter as tk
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

def edf_records(path,with_times=False):
    dp=[]; dz=[]
    pending=False
    for line in Path(path).read_text(encoding='latin-1',errors='replace').splitlines():
        tag=line[:2].lower()
        if pending and tag=='te':
            fields=line[2:].split()
            try:stamp=float(fields[0].replace(',','.'))
            except (ValueError,IndexError):stamp=None
            if stamp is not None and math.isfinite(stamp):dz[-1].append(stamp)
        pending=False
        if tag not in ('dp','dz'):continue
        v=nums(line[2:])
        if tag=='dp' and len(v)>=2: dp.append(v[:3])
        if tag=='dz' and len(v)>=3:
            dz.append(v[:3])
            pending=with_times
    return dp,dz

def impedance_type(rows):
    frequencies=[r[0] for r in rows]
    return 'fixed' if math.isclose(min(frequencies),max(frequencies),rel_tol=1e-6,abs_tol=1e-12) else 'impedance'

def measurement_type(path,dp,dz):
    tokens=re.split(r'[_\s]+',Path(path).stem.upper())
    if dz:return impedance_type(dz)
    if dp and 'OCV' in tokens:return 'ocv'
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
        kind='impedance';keys=['freq','zreal','zimag']
        if 'idc' in columns:keys.append('idc')
    elif table=='OCVCURVE':
        kind='ocv';keys=[time,'vf']
    elif tag=='CORPOT' or 'OCV' in Path(path).stem.upper().split('_'):
        kind='ocv';keys=[time,'vf']
    elif 'im' in columns:
        kind='other' if tag=='LSV' and 'EVAX' in Path(path).stem.upper().split('_') else 'vax'
        keys=[time,'vf','im']
    else:raise ValueError('Неизвестный тип таблицы DTA.')
    if not set(keys)<=set(columns):raise ValueError('В DTA отсутствуют столбцы '+', '.join(sorted(set(keys)-set(columns))))
    indices=[columns.index(k) for k in keys]
    rows=[];currents=[];times=[]
    time_col=columns.index(time) if time in columns else None
    units=lines[i+2].lstrip('\t').split('\t')
    time_unit=units[time_col].strip().lower() if time_col is not None and time_col<len(units) else ''
    seconds={'s':1,'sec':1,'ms':.001,'min':60,'h':3600,'':1}.get(time_unit)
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
            try:stamp=float(fields[time_col].replace(',','.'))*seconds
            except (IndexError,ValueError,TypeError):stamp=None
            times.append(stamp)
            if 'idc' in keys:currents.append(row.pop())
            row[2]*=-1
        rows.append(row)
    if not rows:raise ValueError('Пустая таблица DTA.')
    if kind=='impedance':kind=impedance_type(rows)
    if kind=='fixed':
        for row,stamp in zip(rows,times):
            if stamp is not None and math.isfinite(stamp):row.append(stamp)
    return kind,rows,round(-median(currents or [0])) if kind=='impedance' else None

def read_edf(path):
    dp,dz=edf_records(path,with_times=True)
    kind=measurement_type(path,dp,dz)
    if kind=='fixed':return kind,dz
    if kind=='impedance':return kind,[r[:3] for r in dz]
    if kind=='ocv':return kind,dp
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

from origin_export import AxisBounds, OriginExport, build_payload

class App(AxisBounds):
    def __init__(self,root):
        self.root=root; self.data=[]; self.vars=[]; self.loaded_paths=set(); self.source_paths={};self.imp_currents={};self.inductance={}
        self.closing=False
        self.origin_export=None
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
        advanced=tk.Menu(menu,tearoff=False)
        advanced.add_command(label='График по столбцам…',command=self.show_columns)
        menu.add_cascade(label='Расширенный режим',menu=advanced)
        self.interface_scale.menu(menu);root.configure(menu=menu)
        style=ttk.Style(root)
        style.configure('Treeview',rowheight=28,font='AppBodyFont')
        style.configure('Treeview.Heading',font='AppHeadingFont')
        style.configure('TButton',padding=(9,5))
        root.title('Экспресс графики v 4.01');fit_to_screen(root,1180,720)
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
        for key,title in [('vax','VAX · EDF / DTA'),('ndat','VAX · NDAT'),('imp','IMP'),('loaded','IMP под током'),('ocv','OCV'),('fixed','IMP · 1 частота'),('other','Другие')]:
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
            if key=='ocv':ttk.Button(region,text='Показать E(t)',command=self.show_ocv).pack(anchor='w',pady=4)
            if key=='fixed':
                bar=ttk.Frame(region);bar.pack(fill='x',pady=4)
                ttk.Button(bar,text='Показать Re(t)',command=lambda:self.show_fixed()).pack(side='left')
                ttk.Button(bar,text='Re по номеру точки',command=lambda:self.show_fixed(True)).pack(side='left',padx=5)
                ttk.Label(region,text='Время прибора в секундах · Re(Z) в мОм',foreground='#435670').pack(anchor='w')
            if key=='other':ttk.Button(region,text='График по столбцам…',command=lambda:self.show_columns('other')).pack(anchor='w',pady=4)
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
            if key not in self.imp_groups:table.configure(displaycolumns=('use','file','channel'))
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
        if self.origin_export:
            if messagebox.askyesno('Экспорт в Origin','Отменить экспорт и закрыть программу?',parent=self.root):
                self.origin_export.cancel(close_app=True)
            return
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
        counts=dict.fromkeys(self.group_lists.values(),0)
        for index,(item,var) in enumerate(zip(self.data,self.vars)):
            name,kind,_=item
            if query and query not in name.casefold():continue
            table=self.group_lists[self.file_group(item)]
            even=('even',) if counts[table]%2==0 else ()
            counts[table]+=1
            channel=re.search(r'Ch_(\d+)',name,re.IGNORECASE)
            info=self.ndat_catalog.get(self.source_paths.get(name,'')) if kind=='ndat_source' else None
            if kind=='ndat_source':
                table.insert('', 'end',iid=str(index),values=(name,('Вольтметр' if info.role=='voltage' else 'Нагрузка') if info else '—',self.source_paths.get(name,'')),tags=even)
                continue
            result=self.fit_results.get(name)
            tags=(folder_tag(self,table,name),)+even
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
        table=self.group_lists[key]
        if key!='sources':
            for row in table.get_children():
                table.set(row,'use','☑' if value else '☐')
        if value:table.selection_set(table.get_children())
        else:table.selection_remove(table.selection())
        if key=='ndat':
            count=sum(v.get() and d[1]=='vax' and self.file_group(d)==key for d,v in zip(self.data,self.vars))
            self.status.config(text=f'NDAT: выделено строк {len(table.selection())}; ВАХ для построения: {count}.'+(' Сначала свяжите вольтметр и нагрузку кнопкой над списком.' if value and not count else ''))
    def file_group(self,item):
        if item[1]=='ndat_source':return 'sources'
        if item[0] in self.ndat_sources:return 'ndat'
        if item[1] in ('other','ocv','fixed'):return item[1]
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
    def export_snapshot(self,rows,area,target):
        payload={'project':target,'area':area,'right_mode':self.right_mode.get(),'bode_re':self.re.get(),'bode_im':self.im.get(),
            'export_raw':self.export_raw.get(),'export_corrected':self.export_corrected.get(),'files':[]}
        try:window=max(3,min(101,int(self.smooth_window.get())))
        except ValueError:window=7
        payload['window']=window if self.smooth_resistance.get() else 0
        payload['missing_l']=[]
        for name,kind,data in rows:
            area=self.area_for(name,payload['area'])
            item={'name':name,'legend_name':self.legend_labels.get(name,legend_name(name,self.source_paths.get(name))),'color':sample_color(self,name),'kind':kind,'source_path':self.source_paths.get(name,'')}
            item['area']=area;item['loaded']=self.imp_currents.get(name,0)!=0
            item['rows']=data
            item['ndat']=name in self.ndat_sources
            if kind=='impedance':
                result=self.fitted_result(name)
                item['has_correction']=result is not None
                if result is None:payload['missing_l'].append(name)
                else:item['l']=float(result['params'][0])
            payload['files'].append(item)
        return payload

    def origin_payload(self,rows,area,target):
        payload=build_payload(self.export_snapshot(rows,area,target))
        for item in payload['files']:item['table']=item['table'].tolist()
        return payload

    def show_saved_graphs(self):
        from graph_views import library
        library(self)
    def export_rows(self):
        return [d for d,v in zip(self.data,self.vars) if d[1] in ('vax','impedance') and (self.export_all.get() or v.get())]
    def export_origin(self,view=None):
        if self.origin_export:
            self.origin_export.show()
            return
        rows=self.export_rows() if view is None else []
        if not rows and not self.saved_graphs and view is None:
            messagebox.showinfo('Нет файлов','Добавьте ВАХ или IMP либо проверьте выбор файлов для экспорта.',parent=self.root);return
        area=self.area() if rows and view is None else 1
        if area is None:return
        target=filedialog.asksaveasfilename(parent=self.root,title='Сохранить проект Origin',defaultextension='.opju',filetypes=[('Origin Project','*.opju'),('Все файлы','*.*')])
        if not target:return
        target=str(Path(target).resolve())
        try:
            payload=self.export_snapshot(rows,area,target)
            payload['views']=[view] if view is not None else list(self.saved_graphs.values())
        except ValueError as exc:
            messagebox.showerror('Экспорт',str(exc),parent=self.root);return
        if payload['export_corrected'] and payload['missing_l']:
            messagebox.showwarning('Для части IMP нет L','Графики с вычитанием L будут построены только для файлов с fitting. Без найденной L:\n'+'\n'.join(payload['missing_l'][:12]),parent=self.root)
        self.origin_export=OriginExport(self,payload)
        self.origin_export.start()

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
        from column_plots import preset
        return preset(self,'ocv')
    def show_fixed(self,by_index=False):
        from column_plots import preset
        return preset(self,'fixed',by_index)
    def show_columns(self,group=None):
        if not self.data:return messagebox.showinfo('График по столбцам','Сначала добавьте файлы через меню «Импорт».',parent=self.root)
        from column_plots import ColumnDialog
        return ColumnDialog(self,group)
    def show_vax(self):
        from live_plot import LivePlot
        return LivePlot(self,'vax')
    def show_z(self,mode):
        from live_plot import LivePlot
        return LivePlot(self,mode)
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
        xmin,xmax=x_default if x_default else self.nice_bounds(*ax.get_xlim(),log=ax.get_xscale()=='log')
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
        canvas=FigureCanvasTkAgg(fig,master=viewport);canvas.draw_idle()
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

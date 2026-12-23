import math,queue,threading
from pathlib import Path
import tkinter as tk
from tkinter import ttk,messagebox,simpledialog
from ui_layout import ScrollablePage,ProgressAction,fit_to_screen
from ndat_import import inspect_recording,find_pairs,combine,time_text,database,identifier,channel_number

class NdatImportWindow:
    def __init__(self,app):
        self.app=app;self.busy=False;self.cancel=threading.Event();self.events=queue.Queue();self.closed=False
        self.pairs=[];self.pair_checked={};self.channels={};self.results=[]
        self.range_limits=None;self.applied_range=None
        self.win=tk.Toplevel(app.root);self.win.title('Импорт NDAT · вольтметр + нагрузка');fit_to_screen(self.win,1260,820)
        self.win.protocol('WM_DELETE_WINDOW',self.close)
        self.page=ScrollablePage(self.win);host=self.page.content
        ttk.Label(host,text='ВАХ из двух приборов',font='AppTitleFont').pack(anchor='w',padx=10,pady=8)
        ttk.Label(host,text='Ток — из нагрузки (А), напряжение — из вольтметра. Связь по абсолютным дате и времени с долями секунды.').pack(anchor='w',padx=10)
        ttk.Label(host,text='Можно по очереди добавить HELZXV3 и NGISoftware из Program Files или любые папки с копиями NDAT. Прибор определяется по содержимому файла.',wraplength=1100).pack(anchor='w',padx=10,pady=(0,4))
        bar=ttk.Frame(host,padding=8);bar.pack(fill='x')
        ttk.Button(bar,text='Добавить файлы…',command=app.import_ndat_files).pack(side='left')
        ttk.Button(bar,text='Добавить папку…',command=app.import_ndat_folder).pack(side='left',padx=5)
        self.build_button=ProgressAction(bar,text='Создать ВАХ из выбранных пар',command=self.build);self.build_button.pack(side='left',padx=10)
        ttk.Button(bar,text='Остановить',command=self.cancel.set).pack(side='left')
        ttk.Button(bar,text='Закрыть',command=self.close).pack(side='right')
        options=ttk.LabelFrame(host,text='Единицы, полярность и время',padding=8);options.pack(fill='x',padx=8,pady=4)
        self.unit=tk.StringVar(value='мВ → В');self.polarity=tk.StringVar(value='Авто: положительная медиана')
        self.current=tk.StringVar(value='Как записано');self.method=tk.StringVar(value='Ближайшая запись')
        self.tolerance=tk.StringVar(value='1.5');self.shift=tk.StringVar(value='0')
        settings=[('Напряжение',self.unit,('мВ → В','В (без пересчёта)')),
            ('Полярность U',self.polarity,('Авто: положительная медиана','Как записано','Инвертировать')),
            ('Полярность I',self.current,('Как записано','Инвертировать')),
            ('Сопоставление',self.method,('Ближайшая запись','Линейная интерполяция U'))]
        for i,(label,var,values) in enumerate(settings):
            ttk.Label(options,text=label).grid(row=i//2,column=(i%2)*2,sticky='w',padx=4,pady=3)
            ttk.Combobox(options,textvariable=var,values=values,state='readonly',width=29).grid(row=i//2,column=(i%2)*2+1,sticky='ew',padx=4)
        ttk.Label(options,text='Допуск времени, с').grid(row=2,column=0,sticky='w',padx=4)
        ttk.Entry(options,textvariable=self.tolerance,width=10).grid(row=2,column=1,sticky='w',padx=4)
        ttk.Label(options,text='Сдвиг времени нагрузки, с').grid(row=2,column=2,sticky='w',padx=4)
        ttk.Entry(options,textvariable=self.shift,width=10).grid(row=2,column=3,sticky='w',padx=4)
        ttk.Button(options,text='Обновить пары',command=self.refresh).grid(row=2,column=4,padx=6)
        ttk.Label(options,text='Авто-полярность делает медиану каждого канала положительной. Проверьте настройку; знак будет сохранён в сеансе.\nЧасы приборов должны быть согласованы. Сдвиг корректирует только время нагрузки. За пределами пересечения данные не достраиваются.',wraplength=1100).grid(row=3,column=0,columnspan=5,sticky='w',padx=4,pady=5)
        self.source_table=self.make_table(host,'Добавленные исходники',('name','role','period','count'),('Файл','Прибор','Период','Точек'),(410,100,340,80),height=4)
        body=ttk.Frame(host,padding=8);body.pack(fill='both',expand=True)
        body.columnconfigure(0,weight=4);body.columnconfigure(1,weight=1)
        pairbox=ttk.LabelFrame(body,text='Пары с общим временем',padding=5);pairbox.grid(row=0,column=0,sticky='nsew')
        self.pair_table=self.make_table(pairbox,'',('use','v','a','overlap'),('✓','Вольтметр','Нагрузка','Совпадающие дата и время'),(35,300,260,350),height=7)
        self.pair_table.bind('<Button-1>',self.pair_click)
        channelbox=ttk.LabelFrame(body,text='Каналы напряжения',padding=5);channelbox.grid(row=0,column=1,sticky='nsew',padx=(8,0))
        rangebar=ttk.Frame(channelbox);rangebar.pack(fill='x',padx=4,pady=4)
        self.channel_from=tk.StringVar();self.channel_to=tk.StringVar()
        ttk.Label(rangebar,text='От').pack(side='left')
        first=ttk.Entry(rangebar,textvariable=self.channel_from,width=5);first.pack(side='left',padx=4)
        ttk.Label(rangebar,text='до').pack(side='left')
        last=ttk.Entry(rangebar,textvariable=self.channel_to,width=5);last.pack(side='left',padx=4)
        for entry in (first,last):entry.bind('<Return>',lambda e:self.apply_channel_range())
        ttk.Button(channelbox,text='Выбрать диапазон',command=self.apply_channel_range).pack(fill='x',padx=4)
        self.channel_table=self.make_table(channelbox,'',('use','name','sample'),('✓','Канал','Первое значение'),(35,100,120),height=7)
        self.channel_table.bind('<Button-1>',self.channel_click)
        self.status=tk.StringVar(value='Добавьте файлы обоих приборов. Можно выбирать их из разных папок отдельными вызовами импорта.')
        ttk.Label(host,textvariable=self.status,wraplength=1150,padding=8).pack(fill='x')
        self.refresh();self.poll_id=self.win.after(100,self.poll);app.interface_scale.apply_widgets(self.win)
    def make_table(self,parent,title,columns,labels,widths,height):
        box=ttk.LabelFrame(parent,text=title,padding=4) if title else ttk.Frame(parent)
        box.pack(fill='both',expand=True,padx=4,pady=4)
        box.columnconfigure(0,weight=1);box.rowconfigure(0,weight=1)
        table=ttk.Treeview(box,columns=columns,show='headings',height=height)
        for col,label,width in zip(columns,labels,widths):table.heading(col,text=label);table.column(col,width=width,minwidth=30,stretch=col in ('name','v','a'))
        table.grid(row=0,column=0,sticky='nsew')
        vertical=ttk.Scrollbar(box,orient='vertical',command=table.yview);vertical.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(box,orient='horizontal',command=table.xview);horizontal.grid(row=1,column=0,sticky='ew')
        table.configure(yscrollcommand=vertical.set,xscrollcommand=horizontal.set)
        return table
    def add_paths(self,paths):
        if self.busy:self.status.set('Дождитесь текущего чтения или нажмите «Остановить».');return
        paths=list(dict.fromkeys(str(Path(p).resolve()) for p in paths));self.busy=True;self.cancel.clear()
        self.build_button.start(len(paths));self.errors=[];self.pending_sources=[]
        def worker():
            try:
                for i,path in enumerate(paths):
                    if self.cancel.is_set():break
                    try:self.events.put(('source',inspect_recording(path)))
                    except Exception as exc:self.events.put(('error',Path(path).name+': '+str(exc)))
                    self.events.put(('progress',i+1,len(paths),'Чтение NDAT'))
            finally:self.events.put(('sources_done',))
        threading.Thread(target=worker,daemon=True).start()
    def refresh(self):
        if self.busy:return
        try:shift=float(self.shift.get().replace(',','.'))
        except ValueError:self.status.set('Сдвиг времени должен быть числом.');return
        infos=list(self.app.ndat_catalog.values());self.pairs=find_pairs(infos,shift)
        for table in (self.source_table,self.pair_table,self.channel_table):
            children=table.get_children()
            if children:table.delete(*children)
        for i,info in enumerate(infos):self.source_table.insert('', 'end',iid=str(i),values=(Path(info.path).name,'Вольтметр' if info.role=='voltage' else 'Нагрузка',time_text(info.start,True)+' — '+time_text(info.end,True),info.count))
        self.pair_checked={i:True for i in range(len(self.pairs))}
        for i,(v,a) in enumerate(self.pairs):self.pair_table.insert('', 'end',iid=str(i),values=('☑',Path(v.path).name,Path(a.path).name,time_text(max(v.start,a.start+shift),True)+' — '+time_text(min(v.end,a.end+shift),True)))
        volts={v.path:v for v,a in self.pairs}
        if not volts:volts={i.path:i for i in infos if i.role=='voltage'}
        available={label for info in volts.values() for label in info.channels}
        def channel_key(label):
            n=channel_number(label);return (n if n is not None else 9999,label)
        self.channel_labels=sorted(available,key=channel_key)
        numbers=[n for label in self.channel_labels if (n:=channel_number(label)) is not None]
        if self.range_limits is None:
            self.channel_from.set(str(min(numbers)) if numbers else '')
            self.channel_to.set(str(max(numbers)) if numbers else '')
            self.applied_range=(self.channel_from.get(),self.channel_to.get())
        examples={}
        for info in volts.values():
            with database(info.path) as db:
                labels=list(info.channels)
                if labels:
                    row=db.execute('SELECT '+','.join(identifier(info.channels[l]) for l in labels)+' FROM N1200WorkList ORDER BY ID LIMIT 1').fetchone()
                    if row:
                        for label,value in zip(labels,row):examples.setdefault(label,value)
        for i,label in enumerate(self.channel_labels):
            number=channel_number(label)
            self.channels.setdefault(label,self.range_limits is None or (number is not None and self.range_limits[0]<=number<=self.range_limits[1]))
            sample=examples.get(label)
            self.channel_table.insert('', 'end',iid=str(i),values=('☑' if self.channels[label] else '☐',label,f'{sample:.6g}' if sample is not None else '—'))
        paired={info.path for pair in self.pairs for info in pair}
        unmatched=sum(info.path not in paired for info in infos)
        self.status.set(f'Исходников: {len(infos)}. Пар по времени: {len(self.pairs)}. Без пары: {unmatched}. Выберите каналы и создайте ВАХ.')
    def pair_click(self,event):
        row=self.pair_table.identify_row(event.y)
        if row and self.pair_table.identify_column(event.x)=='#1':
            i=int(row);self.pair_checked[i]=not self.pair_checked[i];self.pair_table.set(row,'use','☑' if self.pair_checked[i] else '☐');return 'break'
    def channel_click(self,event):
        row=self.channel_table.identify_row(event.y)
        if row and self.channel_table.identify_column(event.x)=='#1':
            label=self.channel_labels[int(row)];self.channels[label]=not self.channels[label];self.channel_table.set(row,'use','☑' if self.channels[label] else '☐');return 'break'
    def apply_channel_range(self):
        if self.busy:return False
        try:
            first=int(self.channel_from.get().strip());last=int(self.channel_to.get().strip())
            if first<1 or last<first:raise ValueError()
        except ValueError:
            self.status.set('Укажите целые номера каналов «от» и «до»: от 1, начало не больше конца.');return False
        chosen={label for label in self.channel_labels if (n:=channel_number(label)) is not None and first<=n<=last}
        if not chosen:self.status.set('В этом диапазоне нет доступных каналов. Проверьте номера.');return False
        self.range_limits=(first,last);self.applied_range=(self.channel_from.get().strip(),self.channel_to.get().strip())
        for i,label in enumerate(self.channel_labels):
            self.channels[label]=label in chosen
            self.channel_table.set(str(i),'use','☑' if self.channels[label] else '☐')
        self.status.set(f'Выбраны каналы {first}–{last}: {len(chosen)}. Галочками можно изменить отдельные каналы.');return True
    def build(self):
        if self.busy:return
        if (self.channel_from.get().strip(),self.channel_to.get().strip())!=self.applied_range:
            if not self.apply_channel_range():return
        pairs=[p for i,p in enumerate(self.pairs) if self.pair_checked.get(i)]
        labels=[l for l in self.channel_labels if self.channels[l]]
        if not pairs or not labels:self.status.set('Нужны пара с общим временем и хотя бы один канал.');return
        try:
            options={'voltage_factor':.001 if self.unit.get()=='мВ → В' else 1.,
                'polarity':'auto' if self.polarity.get().startswith('Авто') else -1. if self.polarity.get()=='Инвертировать' else 1.,
                'current_sign':1. if self.current.get()=='Как записано' else -1.,
                'shift':float(self.shift.get().replace(',','.')),'tolerance':float(self.tolerance.get().replace(',','.')),
                'method':'nearest' if self.method.get()=='Ближайшая запись' else 'linear'}
            if not all(math.isfinite(options[k]) for k in ('shift','tolerance')) or options['tolerance']<=0:raise ValueError()
        except ValueError:self.status.set('Проверьте допуск времени и сдвиг: нужны конечные числа, допуск больше нуля.');return
        # Re-evaluate overlap with the entered shift before processing.
        pairs=[(v,a) for v,a in pairs if min(v.end,a.end+options['shift'])>max(v.start,a.start+options['shift'])]
        self.busy=True;self.cancel.clear();self.errors=[];self.results=[];self.added=0;self.build_button.start(len(pairs))
        def worker():
            try:
                for i,(v,a) in enumerate(pairs):
                    if self.cancel.is_set():break
                    try:
                        total_labels=list(v.channels)
                        curves=combine(v,a,labels,options)
                        if not curves:self.events.put(('error',Path(a.path).name+': нет совпадающих точек с выбранным допуском.'))
                        for curve in curves:self.events.put(('curve',curve))
                        if len(total_labels)>1:
                            try:
                                total=combine(v,a,total_labels,options,include_total=True)
                                if total:self.events.put(('curve',total[-1]))
                            except Exception as exc:self.events.put(('error',Path(a.path).name+' — общая ВАХ: '+str(exc)))
                    except Exception as exc:self.events.put(('error',Path(a.path).name+': '+str(exc)))
                    self.events.put(('progress',i+1,len(pairs),'Объединение'))
            finally:self.events.put(('build_done',))
        threading.Thread(target=worker,daemon=True).start()
    def poll(self):
        try:
            while True:
                event=self.events.get_nowait()
                if event[0]=='source':self.pending_sources.append(event[1])
                elif event[0]=='curve':
                    self.results.append(event[1])
                elif event[0]=='progress':self.build_button.advance(event[1]);self.status.set(f'{event[3]}: {event[1]} / {event[2]}')
                elif event[0]=='error':self.errors.append(event[1])
                elif event[0] in ('sources_done','build_done'):
                    self.busy=False;self.build_button.finish(self.cancel.is_set())
                    if event[0]=='sources_done':
                        for info in self.pending_sources:self.app.register_ndat(info,rebuild=False)
                        self.app.rebuild();self.app.vax_notebook.select(self.app.group_regions['ndat']);self.refresh()
                    else:
                        for result in self.results:
                            added=self.app.add_ndat_curve(result,rebuild=False)
                            if added and result['recipe'].get('total'):self.app.legend_labels[result['name']]='Образец целиком'
                            self.added+=int(added)
                        self.app.rebuild();self.app.vax_notebook.select(self.app.group_regions['ndat'])
                        points=sum(r['points'] for r in self.results)
                        delta=max((r['max_delta'] for r in self.results),default=0)
                        self.status.set(f'Добавлено ВАХ: {self.added}; точек: {points}; максимальное расхождение времени: {delta:.3f} с. Готово во вкладке VAX · NDAT.')
                        self.app.status.config(text=f'NDAT: добавлено {self.added} ВАХ. Для построения нажмите «Показать график ВАХ».')
                    if self.errors:messagebox.showwarning('Импорт выполнен частично','\n'.join(self.errors[:15]),parent=self.win)
        except queue.Empty:pass
        if not self.closed:self.poll_id=self.win.after(100,self.poll)
    def close(self):
        if self.closed:return
        self.closed=True;self.cancel.set()
        if hasattr(self,'poll_id'):
            try:self.win.after_cancel(self.poll_id)
            except tk.TclError:pass
        self.build_button.finish(True);self.win.destroy()
        if self.app.import_window is self:self.app.import_window=None

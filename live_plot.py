"""A graph owns its file selection independently of the main file list."""
import math
import re
from pathlib import Path
import tkinter as tk
from tkinter import ttk,messagebox,simpledialog
import numpy as np
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.ticker import MultipleLocator
from matplotlib import colormaps
from signal_math import differential_resistance
from plot_styles import legend_name as short_name,sample_color,folder_tag

class LivePlot:
    def __init__(self,app,kind,*,series=None,selected=None,labels=None,title=None,points=False):
        self.app=app;self.kind=kind;self.win=None
        self.labels=labels;self.points=points
        filekind='vax' if kind=='vax' else 'impedance'
        if series is None:selected={d[0] for d,v in app.selected(filekind)}
        if not selected:
            messagebox.showinfo('Нет файлов','Отметьте хотя бы один файл нужной группы.',parent=app.root);return
        self.files=series if series is not None else [d for d in app.data if d[1]==filekind and app.enabled_file(d)]
        self.checked={d[0]:d[0] in selected for d in self.files}
        self.specific=False if labels else (app.specific_vax.get() if kind=='vax' else app.specific_imp.get())
        self.area=app.area() if self.specific else 1
        if self.area is None:return
        self.mode=app.right_mode.get();self.im=app.im.get();self.re=app.re.get()
        self.smooth=tk.BooleanVar(value=app.smooth_resistance.get());self.window=tk.StringVar(value=app.smooth_window.get())
        self.repeat_last=tk.BooleanVar(value=True)
        self.slopes={}
        self.fig=Figure(figsize=(8,6));self.ax=self.fig.subplots()
        self.right=self.ax.twinx() if (kind=='vax' and self.mode!='none') or kind=='bode' else None
        self.key=f'vax:{self.specific}:{self.mode}' if kind=='vax' else f'{kind}:{self.specific}:{app.imp_groups["loaded"].get()}'
        if kind=='vax' and app.active_vax_group()=='ndat':self.key='ndat_'+self.key
        if labels:self.key='|'.join((kind,*labels))
        self.draw()
        app.current_figure_key=self.key
        self.win=app.open_figure(self.fig,self.ax,self.right,y_left_default=self.ax.get_ylim(),x_default=self.ax.get_xlim())
        if self.win is None:return
        self.win.controller=self
        self.controls()
        from graph_views import GraphTools
        if title:self.win.title(title)
        self.tools=GraphTools(app,self.win,self.fig,self.ax,self.right,kind,title)
        if kind in ('bode','nyquist'):app.impedance_plot_refreshers.append((self.win,self.update))
        app.interface_scale.apply_widgets(self.win)
    def controls(self):
        self.panel=ttk.LabelFrame(self.win.plot_body,text='Кривые на этом графике',padding=5)
        self.win.plot_body.insert(0,self.panel,weight=0)
        self.sidebar_width=230
        self.win.after_idle(lambda:self.win.plot_body.sashpos(0,self.sidebar_width) if self.list_visible and self.win.winfo_exists() else None)
        toolbar=ttk.Frame(self.panel);toolbar.pack(fill='x')
        self.search=tk.StringVar()
        ttk.Label(toolbar,text='Поиск:').pack(side='left')
        ttk.Entry(toolbar,textvariable=self.search,width=12).pack(side='left',padx=5,fill='x',expand=True)
        actions=ttk.Frame(self.panel);actions.pack(fill='x',pady=4)
        ttk.Button(actions,text='Все',command=lambda:self.set_all(True)).pack(side='left')
        ttk.Button(actions,text='Снять все',command=lambda:self.set_all(False)).pack(side='left',padx=4)
        self.list_visible=True
        self.count=tk.StringVar();ttk.Label(self.panel,textvariable=self.count).pack(anchor='w',pady=3)
        if self.kind=='vax' and self.mode=='resistance':
            settings=self.win.figure_controls
            ttk.Checkbutton(settings,text='Сглаживать Ω',variable=self.smooth,command=self.update).pack(side='left',padx=6)
            ttk.Label(settings,text='Точек окна:').pack(side='left')
            spin=ttk.Spinbox(settings,textvariable=self.window,values=(3,5,7,9,11,15,21,31),width=4,command=self.update);spin.pack(side='left',padx=5)
            spin.bind('<Return>',lambda e:self.update());spin.bind('<FocusOut>',lambda e:self.update())
            ttk.Checkbutton(settings,text='Убрать хвост последних двух Ω',variable=self.repeat_last,command=self.update).pack(side='left',padx=8)
        self.list_frame=ttk.Frame(self.panel);self.list_frame.pack(fill='both',expand=True,pady=4)
        self.table=ttk.Treeview(self.list_frame,columns=('use','name','legend'),show='headings',height=12,selectmode='extended')
        self.table.heading('use',text='✓');self.table.column('use',width=36,stretch=False)
        self.table.heading('name',text='Файл');self.table.column('name',width=175,minwidth=60)
        self.table.heading('legend',text='Подпись (двойной щелчок)');self.table.column('legend',width=180,minwidth=80)
        self.list_frame.rowconfigure(0,weight=1);self.list_frame.columnconfigure(0,weight=1)
        self.table.grid(row=0,column=0,sticky='nsew')
        scroll=ttk.Scrollbar(self.list_frame,orient='vertical',command=self.table.yview);scroll.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(self.list_frame,orient='horizontal',command=self.table.xview);horizontal.grid(row=1,column=0,sticky='ew')
        self.table.configure(yscrollcommand=scroll.set,xscrollcommand=horizontal.set)
        if self.kind in ('bode','nyquist'):
            ttk.Checkbutton(self.panel,text='Вычитать L во всех IMP',variable=self.app.subtract_l,command=self.app.on_subtract_l_changed).pack(anchor='w',pady=5)
        self.table.bind('<Button-1>',self.click)
        self.table.bind('<Double-Button-1>',self.edit_label)
        self.search.trace_add('write',lambda *args:self.refresh_list());self.refresh_list()
    def refresh_list(self):
        children=self.table.get_children()
        if children:self.table.delete(*children)
        query=self.search.get().strip().casefold()
        for i,(name,kind,rows) in enumerate(self.files):
            if query not in name.casefold():continue
            tag=folder_tag(self.app,self.table,name)
            self.table.insert('', 'end',iid=str(i),values=('☑' if self.checked[name] else '☐',name,self.app.legend_labels.get(name,short_name(name,self.app.source_paths.get(name)))),tags=(tag,))
        self.count.set(f'Кривых: {sum(self.checked.values())} / {len(self.files)}')
    def click(self,event):
        row=self.table.identify_row(event.y)
        if row and self.table.identify_column(event.x)=='#1':
            name=self.files[int(row)][0];self.checked[name]=not self.checked[name]
            self.table.set(row,'use','☑' if self.checked[name] else '☐')
            self.update();return 'break'
    def edit_label(self,event):
        row=self.table.identify_row(event.y)
        if not row or self.table.identify_column(event.x)=='#1':return
        name=self.files[int(row)][0]
        current=self.app.legend_labels.get(name,short_name(name,self.app.source_paths.get(name)))
        label=simpledialog.askstring('Подпись в легенде',name,initialvalue=current,parent=self.win)
        if label and label.strip():
            self.app.legend_labels[name]=label.strip();self.refresh_list();self.update()
    def undo_selected_l(self):
        names=[self.files[int(index)][0] for index in self.table.selection()]
        self.app.undo_inductance(names=names)
    def set_all(self,value):
        for name in self.checked:self.checked[name]=value
        self.refresh_list();self.update()
    def toggle_list(self):
        self.set_sidebar(not self.list_visible)
    def set_sidebar(self,visible):
        if self.list_visible==visible:return
        body=self.win.plot_body
        if visible:
            body.insert(0,self.panel,weight=0)
            self.win.after_idle(lambda:body.sashpos(0,self.sidebar_width) if self.list_visible and self.win.winfo_exists() else None)
        else:
            self.sidebar_width=max(100,body.sashpos(0));body.forget(self.panel)
        self.list_visible=visible
        if hasattr(self.win,'sidebar_button'):self.win.sidebar_button.configure(text='◀' if visible else '▶')
    def update(self):
        self.draw()
        if hasattr(self,'tools'):self.tools.render_zoom()
        self.win.sync_axis_entries();self.fig.canvas.draw_idle()
        if hasattr(self,'count'):self.count.set(f'Кривых: {sum(self.checked.values())} / {len(self.files)}')
    def draw(self):
        ax=self.ax;ax.clear();ax.grid(True,alpha=.25)
        if self.right is not None:self.right.clear()
        active=[];nyq_x=[];nyq_y=[];xmax=0
        for index,(name,kind,original) in enumerate(self.files):
            if not self.checked[name]:continue
            color=sample_color(self.app,name);label=self.app.legend_labels.get(name,short_name(name,self.app.source_paths.get(name)))
            if self.labels:
                ax.plot(original[:,0],original[:,1],'.' if self.points else '.-',ms=5 if self.points else 3,lw=1.6,color=color,label=label)
            elif self.kind=='vax':
                area=self.app.area_for(name,self.area) if self.specific else 1
                x=np.array([-r[2]/area for r in original]);y=np.array([r[1] for r in original])
                ax.plot(x,y,'.-',ms=2,lw=2,color=color,label=label)
                xmax=max(xmax,float(np.max(x)))
                if self.mode=='power':self.right.plot(x,x*y,'--',lw=2,color=color)
                if self.mode=='resistance':
                    try:window=max(3,min(101,int(self.window.get())))
                    except ValueError:window=7
                    key=(area,window if self.smooth.get() else 0,self.repeat_last.get())
                    if name not in self.slopes or self.slopes[name][0]!=key:
                        self.slopes[name]=(key,differential_resistance(x,y,key[1],repeat_last=key[2]))
                    self.right.plot(x,self.slopes[name][1],'--',lw=2,color=color)
                active.append((label,color))
            else:
                rows=self.app.impedance_rows(name,original)
                area=self.app.area_for(name,self.area) if self.specific else 1
                f=np.array([r[0] for r in rows]);re=np.array([r[1] for r in rows])*1000*area;im=np.array([r[2] for r in rows])*1000*area
                if self.kind=='nyquist':
                    ax.plot(re,im,'.-',lw=2,ms=3,color=color,label=label);nyq_x.extend(re);nyq_y.extend(im)
                else:
                    if self.im:ax.plot(f,im,'-',lw=2,color=color,label=label+' −Im(Z)')
                    if self.re:self.right.plot(f,re,'--',lw=2,color=color,label=label+' Re(Z)')
        if self.labels:
            ax.set(xlabel=self.labels[0],ylabel=self.labels[1])
            ax.ticklabel_format(useOffset=False)
            if ax.lines:ax.legend(fontsize=8,loc='upper right' if len(ax.lines)>15 else 'best')
        elif self.kind=='vax':
            ax.set_xlabel('j, А/см²' if self.specific else 'I, А');ax.set_ylabel('E, В')
            if self.key.startswith('ndat_') and ax.lines:
                ax.set_ylim(*self.app.data_bounds([v for line in ax.lines for v in line.get_ydata()]))
            else:ax.set_ylim(.6,1.15)
            ax.set_xlim(0,self.app.next_tick(xmax) if xmax>0 else 1)
            if self.right is not None:
                self.right.set_ylabel(('P, Вт/см²' if self.specific else 'P, Вт') if self.mode=='power' else ('Ω, Ом·см²' if self.specific else 'Ω, Ом'))
                if self.mode=='power':self.right.set_ylim(bottom=0)
                if active:
                    n=len(active);handles=([Line2D([],[],color='black',lw=2)]+[Line2D([],[],color=c,lw=2) for _,c in active]
                        +[Line2D([],[],color='black',lw=2,ls='--')]+[Line2D([],[],color=c,lw=2,ls='--') for _,c in active]
                        +[Line2D([],[],color='none') for _ in range(n+1)])
                    labels=['U']+['']*n+['P' if self.mode=='power' else 'Ω']+['']*n+['']+[name for name,_ in active]
                    ax.legend(handles,labels,ncol=3,fontsize=7,loc='upper right' if n>15 else 'best')
            elif active:ax.legend(fontsize=7,loc='upper right' if len(active)>15 else 'best')
        else:
            unit='мОм·см²' if self.specific else 'мОм'
            if self.kind=='nyquist':
                ax.set_xlabel('Re(Z), '+unit);ax.set_ylabel('−Im(Z), '+unit)
                if nyq_x:
                    step=self.app.nice_step(max(max(nyq_x),max(nyq_y),1e-12))
                    bottom=min(0,math.floor(min(nyq_y)/step)*step)
                    span=self.app.next_tick(max(max(nyq_x),max(nyq_y)-bottom,1e-12));step=self.app.nice_step(span)
                else:bottom=0;span=1;step=.2
                ax.set_xlim(0,span);ax.set_ylim(bottom,bottom+span);ax.set_aspect('equal',adjustable='box')
                ax.xaxis.set_major_locator(MultipleLocator(step));ax.yaxis.set_major_locator(MultipleLocator(step))
            else:
                ax.set_xscale('log');ax.set_xlim(.1,50000);ax.set_xlabel('F, Гц');ax.set_ylabel('−Im(Z), '+unit);self.right.set_ylabel('Re(Z), '+unit)
                ax.yaxis.set_visible(self.im);self.right.yaxis.set_visible(self.re)
                self.right.yaxis.tick_right();self.right.yaxis.set_label_position('right')
            handles,labels=ax.get_legend_handles_labels()
            if self.right is not None:
                h,l=self.right.get_legend_handles_labels();handles+=h;labels+=l
            if handles:ax.legend(handles,labels,fontsize=7,loc='upper right' if len(handles)>15 else 'best')
        saved=self.app.axis_settings.get(self.key,{})
        if self.kind=='bode':
            for axis in (ax,self.right):
                if axis.lines:axis.set_ylim(*self.app.data_bounds([v for line in axis.lines for v in line.get_ydata()]))
        elif self.kind=='vax' and self.right is not None and self.right.lines:
            if self.mode=='power':
                self.right.set_ylim(*self.app.data_bounds([v for line in self.right.lines for v in line.get_ydata()],zero_min=True))
            else:self.right.set_ylim(*self.app.data_bounds([v for line in self.right.lines for v in line.get_ydata()]))
        if 'x' in saved:ax.set_xlim(*saved['x'])
        if 'y' in saved:ax.set_ylim(*saved['y'])
        if self.right is not None and 'right' in saved:self.right.set_ylim(*saved['right'])
        if self.right is not None:
            self.right.yaxis.tick_right();self.right.yaxis.set_label_position('right')
            self.right.spines['right'].set_linewidth(ax.spines['left'].get_linewidth())
        self.fig.subplots_adjust(left=.11,right=.83 if self.right is not None else .96,bottom=.12,top=.96)
        names=[d[0] for d in self.files if self.checked[d[0]]]
        for axis in (ax,self.right):
            if axis is not None:
                for line,name in zip(axis.lines,names):line._sample=name

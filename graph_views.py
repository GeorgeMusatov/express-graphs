"""Frozen graph views, point inspection and a linked detail panel."""
import copy,time,uuid
import numpy as np
import tkinter as tk
from tkinter import ttk,messagebox,simpledialog
from matplotlib.widgets import RectangleSelector,Button
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.ticker import MultipleLocator
from plot_styles import minor_ticks,major_ticks
from ui_layout import ScrollablePage

def axis_state(axis):
    def values(data):
        array=np.asarray(data,float)
        if np.isfinite(array).all():return array.tolist()
        return np.where(np.isfinite(array),array,None).tolist()
    legend=axis.get_legend();ticks=axis.get_xticks()
    return {'x':list(axis.get_xlim()),'y':list(axis.get_ylim()),'xlabel':axis.get_xlabel(),
        'step':float(ticks[1]-ticks[0]) if len(ticks)>1 else 1.,
        'minor':copy.deepcopy(getattr(axis,'_minor_counts',{})),
        'major':copy.deepcopy(getattr(axis,'_major_steps',{})),
        'legend':{'labels':[t.get_text() for t in legend.get_texts()],'ncol':legend._ncols,
            'handles':[{'color':to_hex(h.get_color(),keep_alpha=True),'width':h.get_linewidth(),'dash':h.get_linestyle(),'marker':h.get_marker()} for h in legend.legend_handles]} if legend else None,
        'ylabel':axis.get_ylabel(),'xscale':axis.get_xscale(),'yscale':axis.get_yscale(),
        'visible':axis.yaxis.get_visible(),'lines':[{'x':values(l.get_xdata()),
        'y':values(l.get_ydata()),'color':to_hex(l.get_color()),'width':l.get_linewidth(),
        'dash':l.get_linestyle(),'marker':l.get_marker(),'label':l.get_label(),
        'source':getattr(l,'_sample',l.get_label())} for l in axis.lines if not l.get_label().startswith('_hover')]}

def fill_axis(axis,state):
    axis.set_xscale(state['xscale']);axis.set_yscale(state['yscale'])
    axis.set_xlabel(state['xlabel']);axis.set_ylabel(state['ylabel']);axis.yaxis.set_visible(state['visible'])
    for line in state['lines']:
        artist,=axis.plot(line['x'],line['y'],color=line['color'],lw=line['width'],ls=line['dash'],marker=line['marker'],ms=2,label=line['label'])
        artist._sample=line['source']
    axis.set_xlim(state['x']);axis.set_ylim(state['y']);axis.grid(True,alpha=.25)
    for coordinate,step in state.get('major',{}).items():major_ticks(axis,coordinate,step)
    for coordinate,count in state.get('minor',{}).items():minor_ticks(axis,coordinate,count)
    if state.get('legend'):
        legend=state['legend'];handles=[Line2D([],[],color=h['color'],lw=h['width'],ls=h['dash'],marker=h.get('marker','None')) for h in legend['handles']]
        axis.legend(handles,legend['labels'],ncol=legend['ncol'],fontsize=7)

class GraphTools:
    def __init__(self,app,win,fig,ax,right=None,kind='vax',name=None):
        self.app=app;self.win=win;self.fig=fig;self.ax=ax;self.right=right;self.kind=kind
        self.name=name;self.saved_id=None;self.zoom=None;self.zoom_axes=[];self.notes={};self.pixels={};self.last=0
        self.zoom_width=None;self.base_position=None
        self.zoom_widgets=[];self.zoom_buttons=[]
        self.major_settings=copy.deepcopy(app.axis_settings.get(getattr(app,'current_figure_key',''),{}).get('major',{}))
        self.minor_settings=copy.deepcopy(app.axis_settings.get(getattr(app,'current_figure_key',''),{}).get('minor',{}))
        for coordinate in ('x','y'):
            if coordinate in getattr(ax,'_minor_counts',{}):self.minor_settings['main_'+coordinate]=ax._minor_counts[coordinate]
            if coordinate in getattr(ax,'_major_steps',{}):self.major_settings['main_'+coordinate]=ax._major_steps[coordinate]
        if right is not None and 'y' in getattr(right,'_minor_counts',{}):self.minor_settings['main_right']=right._minor_counts['y']
        if right is not None and 'y' in getattr(right,'_major_steps',{}):self.major_settings['main_right']=right._major_steps['y']
        fig.subplots_adjust(left=.11,right=.83 if right is not None else .96,bottom=.12,top=.96)
        bar=ttk.Frame(win.plot_host,padding=(5,3));bar.pack(fill='x',before=win.plot_body)
        if hasattr(win,'controller'):
            win.sidebar_button=ttk.Button(bar,text='◀',width=3,command=win.controller.toggle_list)
            win.sidebar_button.pack(side='left',padx=(0,5))
        self.zoom_button=ttk.Button(bar,text='🔍',width=3,command=self.select_zoom);self.zoom_button.pack(side='left')
        self.zoom_restore=ttk.Button(bar,text='▶ Зум',command=self.toggle_zoom)
        menu=tk.Menu(win);files=tk.Menu(menu,tearoff=False);export=tk.Menu(menu,tearoff=False);view=tk.Menu(menu,tearoff=False)
        files.add_command(label='Сохранить график…',command=self.save)
        files.add_command(label='Сохранить сеанс…',command=app.save_session)
        export.add_command(label='Этот график в Origin…',command=lambda:app.export_origin(view=self.snapshot()))
        view.add_command(label='Major / minor ticks…',command=self.minor_dialog)
        view.add_command(label='Подписи легенды…',command=self.legend_dialog)
        if hasattr(win,'controller'):view.add_command(label='Показать / скрыть кривые',command=win.controller.toggle_list)
        view.add_command(label='Свернуть / развернуть зум',command=self.toggle_zoom)
        view.add_command(label='Удалить зум',command=self.remove_zoom)
        menu.add_cascade(label='Файл',menu=files);menu.add_cascade(label='Экспорт',menu=export);menu.add_cascade(label='Вид',menu=view)
        win.configure(menu=menu)
        self.status=tk.StringVar(value='Наведите курсор на кривую — появится ближайшая точка.')
        ttk.Label(win.plot_host,textvariable=self.status,padding=(7,2)).pack(fill='x',before=win.plot_body)
        self.selector=RectangleSelector(right if right is not None else ax,self.selected,useblit=False,button=[1],minspanx=5,minspany=5,spancoords='pixels',interactive=False)
        self.selector.set_active(False)
        self.background=None
        self.cids=[fig.canvas.mpl_connect('motion_notify_event',self.hover),fig.canvas.mpl_connect('draw_event',self.invalidate_hover)]
        win.graph_tools=self
        self.apply_minor_settings()
    def apply_minor_settings(self):
        axes={'main_x':(self.ax,'x'),'main_y':(self.ax,'y')}
        if self.right is not None:axes['main_right']=(self.right,'y')
        if self.zoom_axes:
            axes['zoom_x']=(self.zoom_axes[0],'x');axes['zoom_y']=(self.zoom_axes[0],'y')
            if len(self.zoom_axes)>1:axes['zoom_right']=(self.zoom_axes[1],'y')
        for key,(axis,coordinate) in axes.items():
            if key in self.major_settings:
                step=self.major_settings[key]
                if self.kind=='nyquist' and step is None:
                    step=self.app.nice_step(max(np.ptp(axis.get_xlim()),np.ptp(axis.get_ylim())))
                    axis.xaxis.set_major_locator(MultipleLocator(step));axis.yaxis.set_major_locator(MultipleLocator(step))
                    axis._major_steps={'x':None,'y':None}
                else:major_ticks(axis,coordinate,step)
            count=self.minor_settings.get(key,self.minor_settings.get(key.replace('zoom_','main_')))
            if count is not None:minor_ticks(axis,coordinate,count)
        if self.right is not None and 'main_x' in self.minor_settings:minor_ticks(self.right,'x',self.minor_settings['main_x'])
        if self.zoom is not None:
            self.zoom['minor']=copy.deepcopy(self.minor_settings);self.zoom['major']=copy.deepcopy(self.major_settings)
            if self.kind=='nyquist':self.zoom['step']=float(self.zoom_axes[0].get_xticks()[1]-self.zoom_axes[0].get_xticks()[0]) if self.zoom_axes else self.zoom.get('step',1)
    def minor_dialog(self):
        win=tk.Toplevel(self.win);win.title('Деления осей — major / minor')
        ttk.Label(win,text='Major: шаг, например 2,5; пусто — автоматически. Для log шаг задаётся в декадах.\nMinor: количество мелких делений; 0 — выключить, для log 8 — деления 2…9.',padding=8).grid(row=0,column=0,columnspan=3)
        ttk.Label(win,text='Шаг major').grid(row=1,column=1);ttk.Label(win,text='Minor').grid(row=1,column=2)
        rows=[('main_x','Основной: X'),('main_y','Основной: Y слева')]
        if self.right is not None:rows.append(('main_right','Основной: Y справа'))
        if self.zoom is not None:
            rows.extend([('zoom_x','Зум: X'),('zoom_y','Зум: Y слева')])
            if self.right is not None:rows.append(('zoom_right','Зум: Y справа'))
        fields={};major_fields={}
        for i,(key,label) in enumerate(rows,2):
            ttk.Label(win,text=label).grid(row=i,column=0,sticky='w',padx=8,pady=4)
            value=self.minor_settings.get(key,self.minor_settings.get(key.replace('zoom_','main_'),8 if key.endswith('_x') and self.ax.get_xscale()=='log' else 0))
            fields[key]=tk.StringVar(value=str(value))
            partner=key.replace('_y','_x')
            major_fields[key]=major_fields[partner] if self.kind=='nyquist' and key.endswith('_y') else tk.StringVar(value='' if self.major_settings.get(key) is None else str(self.major_settings[key]))
            ttk.Entry(win,textvariable=major_fields[key],width=12,state='disabled' if self.kind=='nyquist' and key.endswith('_y') else 'normal').grid(row=i,column=1,padx=8)
            ttk.Spinbox(win,from_=0,to=20,textvariable=fields[key],width=7).grid(row=i,column=2,padx=8,pady=4)
        def apply(close=False):
            try:
                settings={k:int(v.get()) for k,v in fields.items()}
                if any(not 0<=n<=20 for n in settings.values()):raise ValueError()
                majors={k:float(v.get().replace(',','.')) if v.get().strip() else None for k,v in major_fields.items()}
                for key,step in majors.items():
                    if step is None:continue
                    axis=self.right if key.endswith('right') else self.ax
                    if key.startswith('zoom_') and self.zoom_axes:axis=self.zoom_axes[-1] if key.endswith('right') else self.zoom_axes[0]
                    limits=axis.get_xlim() if key.endswith('_x') else axis.get_ylim()
                    scale=axis.get_xscale() if key.endswith('_x') else axis.get_yscale()
                    span=np.ptp(np.log10(limits)) if scale=='log' else np.ptp(limits)
                    if not np.isfinite(step) or step<=0 or span/step>1000:raise ValueError()
            except ValueError:
                messagebox.showerror('Деления осей','Minor: целое от 0 до 20. Major: положительный шаг; не более 1000 делений на ось.',parent=win);return
            self.minor_settings.update(settings)
            self.major_settings.update(majors)
            if hasattr(self.win,'controller'):
                self.app.axis_settings.setdefault(self.win.controller.key,{})['minor']=copy.deepcopy(self.minor_settings)
                self.app.axis_settings[self.win.controller.key]['major']=copy.deepcopy(self.major_settings)
            self.apply_minor_settings();self.fig.canvas.draw_idle()
            if close:win.destroy()
        ttk.Button(win,text='Применить',command=apply).grid(row=len(rows)+2,column=1,pady=8)
        ttk.Button(win,text='Готово',command=lambda:apply(True)).grid(row=len(rows)+2,column=2,pady=8)
        self.tick_fields=major_fields;self.minor_fields=fields;self.tick_apply=apply
    def snapshot(self):
        return {'id':self.saved_id or uuid.uuid4().hex,'name':self.name or {'vax':'ВАХ','nyquist':'IMP Найквист','bode':'IMP Боде'}.get(self.kind,'График'),
            'kind':self.kind,'left':axis_state(self.ax),'right':axis_state(self.right) if self.right is not None else None,'zoom':copy.deepcopy(self.zoom)}
    def save(self):
        view=self.snapshot()
        if not any(a['lines'] for a in (view['left'],view['right']) if a):
            messagebox.showinfo('Сохранение','Сначала включите хотя бы одну кривую.',parent=self.win);return
        name=simpledialog.askstring('Сохранить график','Название графика:',initialvalue=view['name'],parent=self.win)
        if not name or not name.strip():return
        self.name=name.strip();self.saved_id=view['id'];view['name']=self.name
        self.app.saved_graphs[self.saved_id]=view
        self.status.set('График сохранён. Он включён в общий экспорт и будет записан при сохранении сеанса.')
    def legend_dialog(self):
        win=tk.Toplevel(self.win);win.title('Подписи в легенде');win.geometry('780x500')
        page=ScrollablePage(win);host=page.content;fields={}
        if hasattr(self.win,'controller'):
            from plot_styles import legend_name
            names=[d[0] for d in self.win.controller.files]
            labels={n:self.app.legend_labels.get(n,legend_name(n,self.app.source_paths.get(n))) for n in names}
        else:
            labels={getattr(l,'_sample',l.get_label()):l.get_label().removesuffix(' −Im(Z)').removesuffix(' Re(Z)') for axis in (self.right,self.ax) if axis is not None for l in axis.lines}
        for i,(name,label) in enumerate(labels.items()):
            ttk.Label(host,text=name,wraplength=350).grid(row=i,column=0,padx=8,pady=4,sticky='w')
            fields[name]=tk.StringVar(value=label);ttk.Entry(host,textvariable=fields[name],width=42).grid(row=i,column=1,padx=8,pady=4,sticky='ew')
        def apply():
            mapping={n:v.get().strip() for n,v in fields.items()}
            if any(not label for label in mapping.values()):messagebox.showerror('Подписи','Подписи не должны быть пустыми.',parent=win);return
            self.rename_labels(mapping);win.destroy()
        ttk.Button(host,text='Применить подписи',command=apply).grid(row=len(fields),column=1,pady=10)
    def rename_labels(self,mapping):
        self.app.legend_labels.update(mapping)
        if hasattr(self.win,'controller'):
            self.app.legend_labels.update(mapping);self.win.controller.refresh_list();self.win.controller.update();return
        for axis in (self.ax,self.right):
            if axis is None:continue
            for line in axis.lines:
                source=getattr(line,'_sample',line.get_label())
                if source in mapping:
                    suffix=(' Re(Z)' if axis is self.right else ' −Im(Z)') if self.kind=='bode' else ''
                    line.set_label(mapping[source]+suffix)
        active=[(line.get_label(),line.get_color()) for line in self.ax.lines]
        if self.kind=='vax' and self.right is not None and active:
            n=len(active);handles=([Line2D([],[],color='black',lw=2)]+[Line2D([],[],color=c,lw=2) for _,c in active]+[Line2D([],[],color='black',lw=2,ls='--')]+[Line2D([],[],color=c,lw=2,ls='--') for _,c in active]+[Line2D([],[],color='none') for _ in range(n+1)])
            self.ax.legend(handles,['U']+['']*n+['P' if self.right.get_ylabel().startswith('P') else 'Ω']+['']*n+['']+[name for name,c in active],ncol=3,fontsize=7)
        else:
            handles,labels=self.ax.get_legend_handles_labels()
            if self.right is not None:
                h,l=self.right.get_legend_handles_labels();handles+=h;labels+=l
            if handles:self.ax.legend(handles,labels,fontsize=7)
        self.render_zoom();self.fig.canvas.draw_idle()
    def clear_zoom_controls(self):
        for widget in self.zoom_widgets:widget.disconnect_events()
        for axis in self.zoom_buttons:axis.remove()
        self.zoom_widgets=[];self.zoom_buttons=[]
    def toggle_zoom(self):
        if self.zoom is None:return
        self.zoom['collapsed']=not self.zoom.get('collapsed',False);self.render_zoom();self.fig.canvas.draw_idle()
    def single_layout(self):
        self.win.set_plot_width(0)
        self.ax.set_position([.11,.12,(.83 if self.right is not None else .96)-.11,.84])
        if self.right is not None:self.right.set_position(self.ax.get_position(original=True))
    def select_zoom(self):
        self.selector.set_active(True);self.selector.set_visible(True)
        self.status.set('Зажмите левую кнопку и выделите прямоугольник на основном графике.')
    def selected(self,start,end):
        axis=self.right if self.right is not None else self.ax
        if None in (start.xdata,start.ydata,end.xdata,end.ydata):return
        corners=axis.transData.transform([[start.xdata,start.ydata],[end.xdata,end.ydata]])
        left=self.ax.transData.inverted().transform(corners)
        self.zoom={'x':sorted(left[:,0].tolist()),'y':sorted(left[:,1].tolist())}
        for key in ('zoom_x','zoom_y','zoom_right'):self.major_settings.setdefault(key,None)
        if self.right is not None:self.zoom['right']=sorted(axis.transData.inverted().transform(corners)[:,1].tolist())
        self.selector.set_active(False);self.selector.set_visible(False);self.render_zoom()
        self.status.set('Справа — зум. Размер первого графика сохранён. Если места мало, прокрутите график вправо.')
    def render_zoom(self):
        self.clear_zoom_controls();self.zoom_restore.pack_forget()
        self.selector.disconnect_events()
        self.selector=RectangleSelector(self.right if self.right is not None else self.ax,self.selected,useblit=False,button=[1],minspanx=5,minspany=5,spancoords='pixels',interactive=False)
        self.selector.set_active(False);self.selector.set_visible(False)
        self.clear_notes()
        for axis in self.zoom_axes:axis.remove()
        self.zoom_axes=[];self.notes={};self.pixels.clear()
        if not self.zoom:
            self.apply_minor_settings();return
        if self.zoom.get('collapsed'):
            self.single_layout();self.zoom_restore.pack(side='left',padx=4);self.apply_minor_settings();self.fig.canvas.draw_idle();return
        if self.zoom_width is None:
            self.zoom_width=self.win.plot_viewport.winfo_width()
            if self.zoom_width<50:self.zoom_width=self.fig.canvas.get_width_height()[0]
            self.base_position=self.ax.get_position(original=True).bounds
            if hasattr(self.win,'controller'):self.win.controller.set_sidebar(False)
        self.win.set_plot_width(2*self.zoom_width)
        left,bottom,width,height=self.base_position
        self.ax.set_position([left/2,bottom,width/2,height])
        if self.right is not None:self.right.set_position(self.ax.get_position(original=True))
        detail=self.fig.add_axes([.5+left/2,bottom,width/2,height]);fill_axis(detail,axis_state(self.ax));self.zoom_axes.append(detail)
        if detail.get_legend():detail.get_legend().remove()
        detail.set_xlim(self.zoom['x']);detail.set_ylim(self.zoom['y'])
        if self.kind=='nyquist':
            detail.set_aspect('equal',adjustable='box')
            step=self.app.nice_step(max(np.ptp(self.zoom['x']),np.ptp(self.zoom['y'])))
            self.zoom['step']=step
            detail.xaxis.set_major_locator(MultipleLocator(step));detail.yaxis.set_major_locator(MultipleLocator(step))
        if self.right is not None:
            other=detail.twinx();fill_axis(other,axis_state(self.right));other.grid(False)
            other.set_xlim(self.zoom['x']);other.set_ylim(self.zoom['right']);self.zoom_axes.append(other)
        self.apply_minor_settings()
        for dx,label,callback in [(.065,'−',self.toggle_zoom),(.03,'×',self.remove_zoom)]:
            button_axis=self.fig.add_axes([.5+left/2+width/2-dx,.962,.027,.035])
            widget=Button(button_axis,label);widget.on_clicked(lambda event,fn=callback:fn())
            self.zoom_buttons.append(button_axis);self.zoom_widgets.append(widget)
        self.fig.canvas.draw_idle()
    def remove_zoom(self):
        self.zoom=None
        self.clear_zoom_controls();self.zoom_restore.pack_forget()
        self.clear_notes()
        for axis in self.zoom_axes:axis.remove()
        self.zoom_axes=[];self.notes={};self.pixels.clear();self.selector.set_active(False);self.selector.set_visible(False)
        self.zoom_width=None;self.base_position=None;self.win.set_plot_width(0)
        self.fig.subplots_adjust(left=.11,right=.83 if self.right is not None else .96,bottom=.12,top=.96)
        self.ax.set_position([.11,.12,(.83 if self.right is not None else .96)-.11,.84])
        if self.right is not None:self.right.set_position(self.ax.get_position())
        self.fig.canvas.draw_idle()
    def clear_notes(self):
        self.invalidate_hover()
        # A live redraw has already removed annotations from the primary axes.
        for note in self.notes.values():
            try:note.remove()
            except (ValueError,NotImplementedError):pass
        self.notes={}
    def invalidate_hover(self,event=None):
        self.pixels.clear()
        self.background=None
        for note in self.notes.values():note.set_visible(False)

    def visible_points(self,axis):
        if axis not in self.pixels:
            parts=[]
            for index,line in enumerate(axis.lines):
                if not line.get_visible():continue
                xy=line.get_xydata()
                px=line.get_transform().transform(xy)
                keep=(px[:,0]>=axis.bbox.x0)&(px[:,0]<=axis.bbox.x1)&(px[:,1]>=axis.bbox.y0)&(px[:,1]<=axis.bbox.y1)
                if keep.any():parts.append(np.column_stack((px[keep],xy[keep],np.full(keep.sum(),index))))
            self.pixels[axis]=np.vstack(parts) if parts else np.empty((0,5))
        return self.pixels[axis]

    def hover(self,event):
        if self.selector.active:return
        if time.monotonic()-self.last<.04:return
        self.last=time.monotonic();best=None;distance=14**2
        for axis in [self.ax,self.right]+self.zoom_axes:
            if axis is None or not axis.bbox.contains(event.x,event.y):continue
            points=self.visible_points(axis)
            if not len(points):continue
            distances=(points[:,0]-event.x)**2+(points[:,1]-event.y)**2
            i=int(np.argmin(distances))
            if distances[i]<distance:
                distance=distances[i]
                best=(axis,axis.lines[int(points[i,4])],points[i,2:4])
        changed=False
        for note in self.notes.values():
            if note.get_visible():note.set_visible(False);changed=True
        if best:
            axis,line,point=best
            if axis not in self.notes:self.notes[axis]=axis.annotate('',xy=point,xytext=(12,15),textcoords='offset points',bbox=dict(boxstyle='round',fc='white',alpha=.95),zorder=100,fontsize=9,animated=True)
            note=self.notes[axis];note.xy=point
            note.set_position((-180 if event.x>axis.bbox.x1-200 else 12,-60 if event.y>axis.bbox.y1-80 else 15))
            note.set_text(f"{getattr(line,'_sample',line.get_label())}\n{axis.get_xlabel() or self.ax.get_xlabel()}: {point[0]:.7g}\n{axis.get_ylabel()}: {point[1]:.7g}")
            note.set_visible(True);changed=True
        if changed:
            canvas=self.fig.canvas
            if self.background is None:self.background=canvas.copy_from_bbox(self.fig.bbox)
            canvas.restore_region(self.background)
            if best:axis.draw_artist(note)
            canvas.blit()

def open_saved(app,view):
    fig=Figure(figsize=(10,6));ax=fig.subplots();fill_axis(ax,view['left'])
    right=None
    if view['right'] is not None:right=ax.twinx();fill_axis(right,view['right']);right.grid(False)
    if view['kind']=='nyquist':ax.set_aspect('equal',adjustable='box')
    app.current_figure_key='saved:'+view['id']
    app.axis_settings.pop(app.current_figure_key,None)
    win=app.open_figure(fig,ax,right,y_left_default=ax.get_ylim(),x_default=ax.get_xlim())
    tools=GraphTools(app,win,fig,ax,right,view['kind'],view['name']);tools.saved_id=view['id']
    tools.zoom=copy.deepcopy(view['zoom'])
    if tools.zoom:
        tools.minor_settings.update(tools.zoom.get('minor',{}));tools.major_settings.update(tools.zoom.get('major',{}))
        for key in ('zoom_x','zoom_y','zoom_right'):tools.major_settings.setdefault(key,None)
    tools.render_zoom();return tools

def library(app):
    win=tk.Toplevel(app.root);win.title('Сохранённые графики');win.geometry('600x360')
    listing=tk.Listbox(win);listing.pack(fill='both',expand=True,padx=8,pady=8)
    ids=list(app.saved_graphs)
    for key in ids:listing.insert('end',app.saved_graphs[key]['name'])
    def chosen():return ids[listing.curselection()[0]] if listing.curselection() else None
    def show():
        key=chosen()
        if key:open_saved(app,app.saved_graphs[key])
    def delete():
        key=chosen()
        if key:app.saved_graphs.pop(key);i=ids.index(key);ids.pop(i);listing.delete(i)
    ttk.Button(win,text='Открыть',command=show).pack(side='left',padx=8,pady=6)
    ttk.Button(win,text='Убрать из сохранённых',command=delete).pack(side='left',padx=8)
    listing.bind('<Double-Button-1>',lambda e:show())

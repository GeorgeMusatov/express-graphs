"""Shared scrollable pages and application font scaling (relative to system DPI)."""
import tkinter as tk
from tkinter import ttk, font

class ProgressAction(ttk.Frame):
    """Button with an embedded progress strip and animated work indicator."""
    def __init__(self,parent,text,command):
        super().__init__(parent)
        self.title=text;self.running=False;self.done=0;self.total=1;self.tick=0;self.timer=None
        self.button=ttk.Button(self,text=text,command=command);self.button.pack(fill='both',expand=True)
        self.bar=ttk.Progressbar(self,mode='determinate',maximum=100)
        self.bar.place(relx=0,rely=1,anchor='sw',relwidth=1,height=4)
    def start(self,total):
        self.running=True;self.done=0;self.total=max(1,total)
        self.button.state(['disabled']);self.bar['value']=0;self.animate()
    def animate(self):
        if not self.running:return
        self.tick=(self.tick+1)%4
        self.button.configure(text=f'{self.title}: {self.done}/{self.total} '+'.'*(self.tick+1))
        self.timer=self.after(300,self.animate)
    def advance(self,done):
        self.done=done;self.bar['value']=100*done/self.total
    def finish(self,cancelled=False):
        self.running=False
        if self.timer is not None:
            try:self.after_cancel(self.timer)
            except tk.TclError:pass
            self.timer=None
        self.button.state(['!disabled']);self.button.configure(text=self.title)
        if not cancelled:self.bar['value']=100
    def state(self,*args):return self.button.state(*args)
    def destroy(self):
        self.finish(cancelled=True);super().destroy()

def fit_to_screen(win,width,height):
    width=min(width,max(420,win.winfo_screenwidth()-80))
    height=min(height,max(320,win.winfo_screenheight()-100))
    win.geometry(f'{width}x{height}')
    win.minsize(min(640,width),min(420,height))

class ScrollablePage(ttk.Frame):
    def __init__(self,parent):
        super().__init__(parent)
        self.pack(fill='both',expand=True)
        self.rowconfigure(0,weight=1);self.columnconfigure(0,weight=1)
        self.canvas=tk.Canvas(self,highlightthickness=0,borderwidth=0)
        self.vertical=ttk.Scrollbar(self,orient='vertical',command=self.canvas.yview)
        self.horizontal=ttk.Scrollbar(self,orient='horizontal',command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vertical.set,xscrollcommand=self.horizontal.set)
        self.canvas.grid(row=0,column=0,sticky='nsew');self.vertical.grid(row=0,column=1,sticky='ns')
        self.horizontal.grid(row=1,column=0,sticky='ew')
        self.content=ttk.Frame(self.canvas);self.content._scroll_host=self
        self.item=self.canvas.create_window(0,0,anchor='nw',window=self.content)
        self.reflow_id=None
        self.canvas.bind('<Configure>',self.schedule)
        self.content.bind('<Configure>',self.schedule)
    def schedule(self,event=None):
        if self.reflow_id is None:self.reflow_id=self.after_idle(self.reflow)
    def reflow(self):
        self.reflow_id=None
        width=max(self.canvas.winfo_width(),self.content.winfo_reqwidth())
        height=max(self.canvas.winfo_height(),self.content.winfo_reqheight())
        self.canvas.itemconfigure(self.item,width=width,height=height)
        self.canvas.configure(scrollregion=(0,0,width,height))
    def destroy(self):
        if self.reflow_id is not None:
            try:self.after_cancel(self.reflow_id)
            except tk.TclError:pass
            self.reflow_id=None
        super().destroy()

class InterfaceScale:
    def __init__(self,root):
        self.root=root;self.percent=tk.IntVar(root,value=100)
        self.extra_fonts=[font.Font(root,name='AppBodyFont',family='Segoe UI',size=10),
            font.Font(root,name='AppHeadingFont',family='Segoe UI',size=10,weight='bold'),
            font.Font(root,name='AppTitleFont',family='Segoe UI',size=12,weight='bold')]
        self.base={name:font.nametofont(name,root=root).cget('size') for name in font.names(root)}
        root.bind_all('<MouseWheel>',self.wheel,add='+')
    def menu(self,parent):
        view=tk.Menu(parent,tearoff=False);scale=tk.Menu(view,tearoff=False)
        for value in (65,75,85,100,115,125,150,175,200):
            scale.add_radiobutton(label=f'{value}%',variable=self.percent,value=value,command=lambda v=value:self.apply(v))
        view.add_cascade(label='Масштаб интерфейса',menu=scale)
        view.add_command(label='Сбросить масштаб — 100%',command=lambda:self.apply(100))
        parent.add_cascade(label='Вид',menu=view)
    def apply(self,percent):
        percent=int(percent)
        if not 65<=percent<=200:raise ValueError('Масштаб должен быть от 65% до 200%.')
        self.percent.set(percent);factor=percent/100
        for name,size in self.base.items():
            font.nametofont(name,root=self.root).configure(size=(1 if size>=0 else -1)*max(1,round(abs(size)*factor)))
        style=ttk.Style(self.root)
        style.configure('Treeview',font='AppBodyFont',rowheight=max(20,round(28*factor)))
        style.configure('Treeview.Heading',font='AppHeadingFont')
        style.configure('TButton',padding=(round(9*factor),round(5*factor)))
        self.root.update_idletasks()
        self.apply_widgets(self.root)
    def apply_widgets(self,parent):
        factor=self.percent.get()/100
        def walk(widget):
            if isinstance(widget,ttk.Treeview):
                if not hasattr(widget,'_base_columns'):
                    widget._base_columns={col:(widget.column(col,'width'),widget.column(col,'minwidth')) for col in widget['columns']}
                for col,(width,minimum) in widget._base_columns.items():
                    widget.column(col,width=round(width*factor),minwidth=max(20,round(minimum*factor)))
            if isinstance(widget,ScrollablePage):widget.schedule()
            if isinstance(widget,ttk.Notebook) and widget.bind('<<NotebookTabChanged>>'):
                widget.after_idle(lambda w=widget:w.event_generate('<<NotebookTabChanged>>') if w.winfo_exists() else None)
            for child in widget.winfo_children():walk(child)
        walk(parent)
    def wheel(self,event):
        widget=event.widget
        if isinstance(widget,(ttk.Treeview,tk.Listbox,tk.Text,ttk.Combobox,tk.Spinbox)):return
        while widget is not None:
            host=getattr(widget,'_scroll_host',None)
            if host is not None:
                if event.delta:host.canvas.yview_scroll(-max(1,abs(event.delta)//120)*(1 if event.delta>0 else -1),'units')
                return 'break'
            widget=getattr(widget,'master',None)

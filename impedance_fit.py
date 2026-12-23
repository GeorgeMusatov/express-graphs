"""Equivalent circuit fitting in SI units; EDF third column is -Im(Z)."""
import math
import threading
import queue
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from ui_layout import ScrollablePage, fit_to_screen, ProgressAction
import numpy as np
from types import SimpleNamespace
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

NAMES=('L1','R1','R2','CPE1-T','CPE1-P','R3','CPE2-T','CPE2-P')
INITIAL=np.array([-1.3892e-8,.021897,.026512,3.228,.33887,.012527,4.851,.91813])
UNITS=('Гн','Ом','Ом','См·сⁿ','безразм.','Ом','См·сⁿ','безразм.')
AUTO_R1=.003
AUTO_TOLERANCE=.25
FIT_FIELDS=('weight','robust','fmin','fmax','tail','auto_min','auto_max',
            'check_r1','use_reference','reference_mohm','tolerance_pct')

def least_squares(fun,x,bounds,max_nfev=2000,loss='linear',f_scale=.02,**kwargs):
    """Bounded damped Gauss-Newton, finite difference Jacobian (NumPy only)."""
    x=np.asarray(x,dtype=float).copy();lo,hi=bounds
    damping=1e-3;calls=0;success=False
    def evaluate(xx):
        nonlocal calls
        calls+=1
        return fun(xx)
    def cost(rr):
        if loss=='soft_l1':return float(np.sum(2*f_scale**2*(np.sqrt(1+(rr/f_scale)**2)-1)))
        return float(rr@rr)
    def jacobian(xx,rr):
        columns=[]
        for i in range(len(xx)):
            h=1e-5*max(1,abs(xx[i]));trial=xx.copy()
            if xx[i]+h>hi[i]:h=-h
            trial[i]=np.clip(xx[i]+h,lo[i],hi[i]);h=trial[i]-xx[i]
            columns.append((evaluate(trial)-rr)/h)
        return np.column_stack(columns)
    residual=evaluate(x);value=cost(residual)
    while calls<max_nfev:
        jac=jacobian(x,residual)
        influence=(1+(residual/f_scale)**2)**(-.25) if loss=='soft_l1' else np.ones(len(residual))
        j=jac*influence[:,None];r=residual*influence
        gradient=j.T@r;normal=j.T@j;diag=np.maximum(np.diag(normal),1e-16)
        # A CPE exponent can reach 1. Solve for the remaining free directions
        # instead of repeatedly clipping a coupled step at the same bound.
        active=((x<=lo)&(gradient>0))|((x>=hi)&(gradient<0))
        if active.any():
            normal[active,:]=0;normal[:,active]=0
            normal[active,active]=1;gradient[active]=0
        if np.max(np.abs(gradient)/np.sqrt(diag))<1e-9:success=True;break
        accepted=False
        for attempt in range(18):
            try:step=np.linalg.solve(normal+damping*np.diag(diag),-gradient)
            except np.linalg.LinAlgError:step=np.linalg.lstsq(normal+damping*np.diag(diag),-gradient,rcond=None)[0]
            trial=np.clip(x+step,lo,hi);candidate=evaluate(trial);new_value=cost(candidate)
            if np.isfinite(new_value) and new_value<value:
                delta=value-new_value;size=np.linalg.norm(trial-x)
                x=trial;residual=candidate;value=new_value;damping=max(damping/3,1e-12);accepted=True
                if size<1e-8*(1+np.linalg.norm(x)) or delta<1e-10*max(value,1e-15):success=True
                break
            damping=min(damping*10,1e16)
            if calls>=max_nfev:break
        if success or not accepted:break
    jac=jacobian(x,residual)
    return SimpleNamespace(x=x,fun=residual,jac=jac,success=success,nfev=calls)

def model(f,p):
    w=2*np.pi*np.asarray(f,dtype=float)
    l,r0,r1,q1,n1,r2,q2,n2=p
    return 1j*w*l+r0+r1/(1+r1*q1*(1j*w)**n1)+r2/(1+r2*q2*(1j*w)**n2)

def subtract_l(rows,l):
    # Zcorrected = Zraw - j*w*L; stored -Im therefore increases by w*L.
    return [[f,re,mi+2*math.pi*f*l] for f,re,mi in rows]

class Cancelled(Exception):pass

def tail_estimate(f,z):
    """Robust slope of Im(Z) vs omega, used only to seed the full model."""
    idx=np.argsort(f)
    idx=idx[f[idx]>=f[idx[-1]]/5][-18:]
    if len(idx)<5:return None
    w=2*np.pi*f[idx];y=z.imag[idx]
    i,j=np.triu_indices(len(idx),1)
    keep=w[j]-w[i]>.15*w[-1]
    if keep.sum()<4:return None
    slopes=(y[j[keep]]-y[i[keep]])/(w[j[keep]]-w[i[keep]])
    return float(np.median(slopes))

def spectrum_start(f,z):
    """Scale the two branches to the measured resistance span and characteristic frequencies."""
    low,high=np.percentile(z.real,[5,95])
    if low<=0 or high<=low:return None
    r0=.9*low
    branch=(high-r0)/2
    omega=2*np.pi*np.geomspace(f.min(),f.max(),5)
    return np.array([tail_estimate(f,z) or 0.,r0,branch,1/(branch*omega[3]**.5),.5,
                     branch,1/(branch*omega[1]**.9),.9])

def fit_spectrum(rows,initial=None,fixed=None,fmin=.1,fmax=50000,
                 weighting='Calc-Modulus',robust=False,staged=False,
                 high_max=50000,max_nfev=2000,cancel=None,restarts=3,tail=False):
    raw=np.asarray(rows,dtype=float)
    valid=np.all(np.isfinite(raw),axis=1)&(raw[:,0]>0)&(raw[:,0]>=fmin)&(raw[:,0]<=fmax)
    data=raw[valid];f=data[:,0];z=data[:,1]-1j*data[:,2]
    p=np.array(INITIAL if initial is None else initial,dtype=float).copy()
    fixed=np.array([False]*8 if fixed is None else fixed,dtype=bool)
    if not np.all(np.isfinite(p)) or np.any(p[1:]<0) or p[4]>1 or p[7]>1:
        raise ValueError('R и CPE должны быть неотрицательными; показатели CPE-P — от 0 до 1.')
    if any(p[i]<=0 and not fixed[i] for i in range(1,8)):
        raise ValueError('Свободные R и CPE должны иметь положительное начальное значение.')
    if len(f)<max(5,int(np.sum(~fixed))+1):raise ValueError('Недостаточно точек в выбранном диапазоне частот.')
    seed=tail_estimate(f,z) if tail and not fixed[0] else None
    strong=seed is not None and abs(2*np.pi*f.max()*seed)>.5*np.median(np.abs(z.real))
    if strong:
        p[0]=seed
        if not fixed[1]:p[1]=max(1e-10,float(np.median(z.real[f>=f.max()/3])))
    def check():
        if cancel is not None and cancel.is_set():raise Cancelled()
    def encode(params,indices):
        return np.array([params[i]/1e-8 if i==0 else params[i] if i in (4,7) else np.log(max(params[i],1e-30)) for i in indices])
    def decode(x,base,indices):
        result=base.copy()
        for i,v in zip(indices,x):result[i]=v*1e-8 if i==0 else v if i in (4,7) else np.exp(v)
        return result
    def solve(base,locked,mask,starts=1):
        check();indices=np.flatnonzero(~locked);ff=f[mask];zz=z[mask]
        if not len(indices):return base,None,indices
        if len(ff)<max(5,len(indices)+1):raise ValueError('Недостаточно точек для одного из этапов. Используйте прямой fitting или измените диапазон.')
        lower=np.array([-np.inf if i==0 else 1e-8 if i in (4,7) else -69. for i in indices])
        upper=np.array([np.inf if i==0 else 1. if i in (4,7) else 69. for i in indices])
        best=None;rng=np.random.default_rng(42)
        adaptive=spectrum_start(ff,zz) if starts>1 and not locked.any() else None
        for attempt in range(starts):
            x=encode(base,indices)
            if attempt==1 and adaptive is not None:x=encode(adaptive,indices)
            elif attempt:x+=rng.normal(0,.35,len(x))
            x=np.clip(x,lower+1e-10,upper-1e-10)
            weights=np.maximum(np.abs(zz),1e-15)
            result=None
            for outer in range(6 if weighting=='Calc-Modulus' else 1):
                check()
                if weighting=='Unit':weights=np.ones(len(ff))
                if weighting=='Calc-Modulus':weights=np.maximum(np.abs(model(ff,decode(x,base,indices))),1e-15)
                if strong and weighting=='Calc-Modulus':
                    # The inductive tail must not suppress the HF residuals.
                    approx=decode(x,base,indices);approx[0]=0
                    weights=np.maximum(np.abs(model(ff,approx)),max(1e-12,.1*np.median(abs(zz.real))))
                def residual(xx):
                    check();d=(model(ff,decode(xx,base,indices))-zz)/weights
                    return np.r_[d.real,d.imag]
                result=least_squares(residual,x,bounds=(lower,upper),max_nfev=max_nfev,
                    loss='soft_l1' if robust or strong else 'linear',f_scale=.02,x_scale='jac',ftol=1e-9,xtol=1e-9,gtol=1e-9)
                change=np.linalg.norm(result.x-x);x=result.x
                if change<1e-6:break
            candidate=decode(x,base,indices)
            divisor=np.ones(len(ff)) if weighting=='Unit' else np.maximum(np.abs(zz) if weighting=='Data-Modulus' else np.abs(model(ff,candidate)),1e-15)
            score=float(np.mean(np.abs((model(ff,candidate)-zz)/divisor)**2))
            if strong:score=float(np.mean(np.hypot((model(ff,candidate)-zz).real/weights,.02)+np.hypot((model(ff,candidate)-zz).imag/weights,.02)))
            if best is None or score<best[0]:best=(score,candidate,result)
        return best[1],best[2],indices
    if staged:
        if any(fixed[i] and p[i]!=0 for i in (0,2,3,4)):
            raise ValueError('Поэтапный режим отключает L/R2/CPE1 на первом этапе. Снимите их ручную фиксацию или выберите прямой fitting.')
        low_fixed=fixed.copy();low_fixed[[0,2,3,4]]=True
        low=p.copy();low[[0,2,3,4]]=0
        p,_,_=solve(low,low_fixed,(f>=.1)&(f<=10))
        # Restore disabled HF branch to supplied initial values before releasing it.
        original=np.array(INITIAL if initial is None else initial,dtype=float).copy()
        if strong:original[0]=seed
        p[[0,2,3,4]]=original[[0,2,3,4]]
        high_fixed=fixed.copy();high_fixed[[5,6,7]]=True
        p,_,_=solve(p,high_fixed,(f>=50)&(f<=high_max))
    p,res,indices=solve(p,fixed,np.ones(len(f),dtype=bool),restarts)
    predicted=model(f,p);relative=(predicted-z)/np.maximum(np.abs(z),1e-15)
    rms=float(np.sqrt(np.mean(np.abs(relative)**2))*100)
    errors=np.full(8,np.nan);warnings=[]
    if res is not None:
        if not res.success:warnings.append('Достигнут лимит вычислений; сходимость не подтверждена.')
        if np.linalg.matrix_rank(res.jac)<len(indices):warnings.append('Параметры плохо различимы: матрица вырождена.')
        else:
            cov=np.linalg.pinv(res.jac.T@res.jac)*float(np.sum(res.fun**2))/max(1,len(res.fun)-len(indices))
            for i,se in zip(indices,np.sqrt(np.maximum(np.diag(cov),0))):
                errors[i]=se*(1e-8 if i==0 else 1 if i in (4,7) else p[i])
    if rms>10:warnings.append('Относительная ошибка больше 10%; проверьте модель и диапазон.')
    r1_above_data=bool(p[1]>max(z.real))
    r1_uncertain=bool(not fixed[1] and (not np.isfinite(errors[1]) or errors[1]>.3*p[1]))
    if r1_above_data:
        warnings.append('R1 выше всего измеренного Re(Z). Проверьте единицы и фиксацию R1.')
    elif r1_uncertain or (not fixed[1] and p[1]<.05*np.median(abs(z.real))):
        warnings.append('R1 определяется неуверенно. Проверьте частотный диапазон.')
    if not fixed[0] and (not np.isfinite(errors[0]) or errors[0]>abs(p[0])*.5):
        warnings.append('Индуктивность определена неуверенно: оценка ошибки L больше 50% либо недоступна.')
    if robust:warnings.append('Ошибки параметров при устойчивом подборе являются приближёнными.')
    if strong:
        hi=f>=f.max()/4
        excess=np.median(abs((predicted-z).imag[hi]))
        if excess>.02*np.median(abs(z.real[hi])):warnings.append('Остаток на ВЧ велик. Проверьте диапазон и выбросы.')
    return {'params':p.tolist(),'errors':errors.tolist(),'rms':rms,'warnings':warnings,
            'r1_unreliable':r1_above_data or r1_uncertain,
            'tail_seed':seed if strong else None,
            'fmin':fmin,'fmax':fmax,'points':len(f),'weighting':weighting,'robust':robust,
            'converged':res is None or bool(res.success)}

def fit_auto(rows, *, fmin=.1, fmax=8000, check_r1=True, reference_r1=None, tolerance=AUTO_TOLERANCE,
             cancel=None, progress=None, **options):
    """Test smaller frequency windows independently. R1 stays free in every solve."""
    def run(limit):
        args=dict(options,fmin=fmin,fmax=limit,tail=True,cancel=cancel)
        fit=fit_spectrum(rows,**args)
        if fit.get('tail_seed') is None and (fit['warnings'] or fit['rms']>5):
            try:
                staged=fit_spectrum(rows,**dict(args,staged=True))
                if staged['rms']<fit['rms']:fit=staged
            except ValueError:pass
        return fit

    original=run(fmax)
    if not check_r1:return original
    bounds=None if reference_r1 is None else [reference_r1*(1-tolerance),reference_r1*(1+tolerance)]
    attempts=[]
    def record(fit):
        r1=fit['params'][1]
        se=fit['errors'][1]
        attempts.append(dict(fmax=fit['fmax'],r1=r1,rms=fit['rms'],points=fit['points'],
                             r1_error_pct=100*se/r1 if math.isfinite(se) and r1>0 else None))
        fit['auto_attempts']=attempts
        if bounds is not None:fit['r1_bounds']=bounds
        return (fit['converged'] and not fit['r1_unreliable'] and
                (bounds is None or bounds[0]<=r1<=bounds[1]))

    if record(original):return original
    raw=np.asarray(rows,dtype=float)
    measured=raw[np.isfinite(raw).all(axis=1)&(raw[:,0]>=fmin),0]
    freq=measured[measured<=fmax]
    # Halve the requested bound, not the nearest sample below it (e.g. 7927 Hz).
    limit=min(fmax,float(measured.max()))
    previous=len(freq)
    for _ in range(3):
        if cancel is not None and cancel.is_set():raise Cancelled()
        limit/=2
        count=np.count_nonzero(freq<=limit)
        if limit<=fmin or count<len(NAMES)+1:break
        if count==previous:continue
        previous=count
        if progress:progress(limit)
        try:
            trial=run(limit)
        except (ValueError,np.linalg.LinAlgError,FloatingPointError):
            attempts.append(dict(fmax=limit,r1=None,rms=None,points=int(count)))
            continue
        if record(trial) and not trial['warnings'] and trial['rms']<=5:
            return trial
    if bounds is not None and not bounds[0]<=original['params'][1]<=bounds[1]:
        original['warnings'].append(f'R1 вне заданного допуска {1000*bounds[0]:g}–{1000*bounds[1]:g} мОм.')
    original['warnings'].append('Надёжный повторный фит не найден. Сохранён исходный диапазон.')
    return original

def range_history(result):
    trials=result.get('auto_attempts',[])
    if len(trials)<2:return ''
    def describe(a):
        error=a.get('r1_error_pct')
        value='ошибка' if a['r1'] is None else f'{a["r1"]*1000:.4g} мОм'
        if error is not None:value+=f' ±{error:.3g}%'
        return f'{a["fmax"]:g} Гц ({value})'
    return 'Автофит R1 · '+' → '.join(map(describe,trials))

class ParameterTable(ttk.Frame):
    def __init__(self,parent,app):
        super().__init__(parent,padding=6,width=740,height=330);self.app=app
        self.grid_propagate(False)
        columns=('name',)+NAMES+('fmax','rms','status','applied')
        self.tree=ttk.Treeview(self,columns=columns,show='headings',height=12,selectmode='extended')
        titles=('Файл',)+tuple(f'{n}, {u}' if u!='безразм.' else n for n,u in zip(NAMES,UNITS))+('F макс., Гц','RMS, %','Качество','L вычтена')
        self.titles=titles
        for col,title in zip(columns,titles):
            self.tree.heading(col,text=title);self.tree.column(col,width=260 if col=='name' else 115,minwidth=70,stretch=col=='name')
        self.rowconfigure(0,weight=1);self.columnconfigure(0,weight=1)
        self.tree.grid(row=0,column=0,sticky='nsew')
        scroll=ttk.Scrollbar(self,orient='vertical',command=self.tree.yview);scroll.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(self,orient='horizontal',command=self.tree.xview);horizontal.grid(row=1,column=0,sticky='ew')
        self.tree.configure(yscrollcommand=scroll.set,xscrollcommand=horizontal.set)
        tools=ttk.Frame(self);tools.grid(row=2,column=0,sticky='ew',pady=6)
        ttk.Button(tools,text='Значения и ошибки',command=self.details).pack(side='left')
        ttk.Button(tools,text='Копировать таблицу',command=self.copy).pack(side='left',padx=5)
        self.tree.bind('<Double-1>',lambda e:self.details())
        self.refresh()
    def refresh(self):
        selection=self.tree.selection();children=self.tree.get_children()
        if children:self.tree.delete(*children)
        for name,result in self.app.fit_results.items():
            applied=self.app.inductance.get(name)
            vals=tuple(f'{v:.8g}' if j or result.get('has_l',True) else '—' for j,v in enumerate(result['params']))
            self.tree.insert('', 'end',iid=name,values=(name,)+vals+(f'{result["fmax"]:g}',f'{result["rms"]:.5g}','Проверить' if result['warnings'] else 'Готов',('Да' if applied['params']==result['params'] else 'Прежняя L') if applied else 'Нет'))
        selected=[name for name in selection if self.tree.exists(name)]
        if selected:self.tree.selection_set(selected)
    def copy(self):
        rows=[self.titles]+[self.tree.item(row,'values') for row in (self.tree.selection() or self.tree.get_children())]
        self.clipboard_clear();self.clipboard_append('\n'.join('\t'.join(map(str,row)) for row in rows))
    def save_csv(self):
        import csv
        target=filedialog.asksaveasfilename(parent=self.winfo_toplevel(),defaultextension='.csv',filetypes=[('Таблица параметров','*.csv')])
        if target:
            with open(target,'w',encoding='utf-8-sig',newline='') as stream:
                writer=csv.writer(stream,delimiter=';');writer.writerow(self.titles)
                for row in self.tree.get_children():writer.writerow(self.tree.item(row,'values'))
    def details(self):
        selected=self.tree.selection()
        if not selected:return
        name=selected[0];result=self.app.fit_results[name]
        win=tk.Toplevel(self);win.title('Параметры: '+name);win.geometry('760x420')
        table=ttk.Treeview(win,columns=('name','value','unit','error','percent'),show='headings')
        for col,title in zip(table['columns'],('Параметр','Значение','Единицы','Оценка ошибки ±','Ошибка, %')):
            table.heading(col,text=title);table.column(col,width=145,stretch=True)
        table.pack(fill='both',expand=True)
        for n,v,u,e in zip(NAMES,result['params'],UNITS,result['errors']):
            finite=e is not None and math.isfinite(e)
            table.insert('', 'end',values=(n,f'{v:.9g}',u,f'{e:.4g}' if finite else '—',f'{abs(e/v)*100:.3g}' if finite and v else '—'))
        info=[f'RMS = {result["rms"]:.5g}% · {result["fmin"]:g}–{result["fmax"]:g} Гц',range_history(result),*result['warnings']]
        ttk.Label(win,text='\n'.join(filter(None,info)),wraplength=730).pack(fill='x',padx=8,pady=8)

class FitWindow:
    def __init__(self,app):
        self.app=app;self.results={};self.excluded={};self.busy=False
        self.cancel=threading.Event();self.events=queue.Queue();self.worker=None
        self.files=[item for item in app.data if item[1]=='impedance']
        self.results={i:app.fit_results[item[0]] for i,item in enumerate(self.files) if item[0] in app.fit_results}
        self.excluded={i:set(app.fit_excluded.get(item[0],[])) for i,item in enumerate(self.files)}
        self.point_selection=None;self.failures=[]
        if not self.files:
            messagebox.showinfo('Fitting','Сначала загрузите IMP-файлы.',parent=app.root);return
        self.win=tk.Toplevel(app.root);self.win.title('Fitting и вычитание индуктивности');fit_to_screen(self.win,1250,830)
        menu=tk.Menu(self.win);file_menu=tk.Menu(menu,tearoff=False)
        file_menu.add_command(label='Сохранить сеанс…',command=app.save_session)
        file_menu.add_command(label='Открыть сеанс…',command=app.load_session);menu.add_cascade(label='Файл',menu=file_menu)
        export_menu=tk.Menu(menu,tearoff=False)
        export_menu.add_command(label='Отчёт fitting…',command=self.report)
        export_menu.add_command(label='Таблица параметров CSV…',command=lambda:self.parameter_table.save_csv())
        menu.add_cascade(label='Экспорт',menu=export_menu)
        app.interface_scale.menu(menu);self.win.configure(menu=menu)
        self.page=ScrollablePage(self.win);host=self.page.content
        self.win.protocol('WM_DELETE_WINDOW',self.close)
        ttk.Label(host,text='L1 + R1 + (R2 ∥ CPE1) + (R3 ∥ CPE2)',font='AppTitleFont').pack(anchor='w',padx=12,pady=8)
        self.auto_apply=app.subtract_l
        ttk.Checkbutton(host,text='Вычитать L во всех IMP с найденными параметрами',variable=self.auto_apply,command=app.on_subtract_l_changed).pack(anchor='w',padx=12,pady=4)
        self.tabs=ttk.Notebook(host);self.tabs.pack(fill='x',padx=10,pady=8)
        auto_page=ttk.Frame(self.tabs,padding=12);manual_page=ttk.Frame(self.tabs,padding=8)
        parts=ttk.Frame(self.tabs,padding=8)
        self.tabs.add(auto_page,text='1. Авто');self.tabs.add(parts,text='2. Фит по частям');self.tabs.add(manual_page,text='3. Ручной подбор')
        limits=ttk.Frame(auto_page);limits.pack(anchor='w')
        self.auto_min=tk.StringVar(value='0,1');self.auto_max=tk.StringVar(value='8000')
        ttk.Label(limits,text='Диапазон автофита, Гц    от').pack(side='left')
        ttk.Entry(limits,textvariable=self.auto_min,width=9).pack(side='left',padx=6)
        ttk.Label(limits,text='до').pack(side='left')
        ttk.Combobox(limits,textvariable=self.auto_max,values=('4000','8000','10000','50000'),width=10).pack(side='left',padx=6)
        ttk.Label(limits,text='Для быстрого фита и обеих кнопок ниже').pack(side='left',padx=6)
        check=ttk.Frame(auto_page);check.pack(anchor='w',pady=(6,0))
        self.check_r1=tk.BooleanVar(value=True)
        self.use_reference=tk.BooleanVar(value=False)
        self.reference_mohm=tk.StringVar(value=f'{1000*AUTO_R1:g}')
        self.tolerance_pct=tk.StringVar(value=f'{100*AUTO_TOLERANCE:g}')
        ttk.Checkbutton(check,text='Снижать верхнюю частоту при ненадёжном R1',
                        variable=self.check_r1).pack(side='left')
        extra=ttk.Checkbutton(check,text='Задать ориентир R1, мОм',variable=self.use_reference)
        extra.pack(side='left',padx=(16,5))
        target=ttk.Entry(check,textvariable=self.reference_mohm,width=7)
        target.pack(side='left')
        ttk.Label(check,text='±').pack(side='left',padx=5)
        margin=ttk.Entry(check,textvariable=self.tolerance_pct,width=5)
        margin.pack(side='left')
        ttk.Label(check,text='%').pack(side='left',padx=4)
        def update_reference(*_):
            extra.state(['!disabled' if self.check_r1.get() else 'disabled'])
            enabled=self.check_r1.get() and self.use_reference.get()
            for entry in (target,margin):entry.state(['!disabled' if enabled else 'disabled'])
        for flag in (self.check_r1,self.use_reference):flag.trace_add('write',update_reference)
        update_reference()
        auto_bar=ttk.Frame(auto_page);auto_bar.pack(anchor='w',pady=8)
        self.auto_button=ProgressAction(auto_bar,text='Фит всех IMP',command=lambda:self.run(auto=True))
        self.auto_button.pack(side='left',ipadx=15,ipady=5)
        self.selected_button=ProgressAction(auto_bar,text='Фит выделенных IMP',command=lambda:self.run(auto=True,selected=True))
        self.selected_button.pack(side='left',padx=8,ipadx=15,ipady=5)
        self.progress_action=self.auto_button
        ttk.Label(auto_page,text='Выделите строки с Ctrl или Shift. За пределами диапазона модель не подбирается. Вычитание L применяется ко всему спектру.').pack(anchor='w')
        self.ranges={};self.stage_buttons=[]
        for j,title in enumerate(('Этап','От, Гц','До, Гц','Подбираемые параметры')):
            ttk.Label(parts,text=title,font='AppHeadingFont').grid(row=0,column=j,sticky='w',padx=6)
        for i,(key,label,lo,hi,hint) in enumerate((
                ('low','Низкие частоты','0,1','10','R1 и ветвь R3 ∥ CPE2'),
                ('high','Высокие частоты','50','50000','L, R1 и ветвь R2 ∥ CPE1'),
                ('full','Вся схема','0,1','50000','Все восемь параметров')),1):
            button=ttk.Button(parts,text=label,command=lambda k=key:self.run(stage=k))
            button.grid(row=i,column=0,sticky='ew',padx=6,pady=2);self.stage_buttons.append(button)
            self.ranges[key]=[tk.StringVar(value=v) for v in app.fit_settings.get('ranges',{}).get(key,[lo,hi])]
            for j,var in enumerate(self.ranges[key],1):ttk.Entry(parts,textvariable=var,width=11).grid(row=i,column=j,padx=6)
            ttk.Label(parts,text=hint).grid(row=i,column=3,padx=6,sticky='w')
        ttk.Label(parts,text='Запускайте этапы в любом порядке для выделенных строк. Остальные параметры фиксируются на текущих значениях каждого файла.').grid(row=4,column=0,columnspan=4,sticky='w',pady=4)
        controls=ttk.Frame(manual_page,padding=4);controls.pack(fill='x')
        self.weight=tk.StringVar(value='Calc-Modulus');self.robust=tk.BooleanVar(value=False)
        ttk.Label(controls,text='Веса').pack(side='left')
        ttk.Combobox(controls,textvariable=self.weight,values=('Calc-Modulus','Data-Modulus','Unit'),state='readonly',width=16).pack(side='left',padx=6)
        self.fmin=tk.StringVar(value='0.1');self.fmax=tk.StringVar(value='50000')
        for title,var in [('От, Гц',self.fmin),('До, Гц',self.fmax)]:
            ttk.Label(controls,text=title).pack(side='left',padx=(8,2));ttk.Entry(controls,textvariable=var,width=9).pack(side='left')
        ttk.Checkbutton(controls,text='Устойчиво к шуму',variable=self.robust).pack(side='left',padx=8)
        self.tail=tk.BooleanVar(value=False)
        ttk.Checkbutton(controls,text='Оценить L по ВЧ',variable=self.tail).pack(side='left',padx=8)
        self.defaults_button=ttk.Button(manual_page,text='▶ Начальные параметры и фиксации',command=self.toggle_defaults)
        self.defaults_button.pack(anchor='w',pady=4)
        manual_body=ttk.Frame(manual_page);manual_body.pack(fill='x')
        params=ttk.Frame(manual_body);self.param_frame=params;self.defaults_visible=False
        instructions=ttk.Frame(manual_body,padding=10);instructions.pack(side='left',fill='both',expand=True)
        self.instructions=instructions
        grid=ttk.Frame(params);grid.pack(fill='x');self.values=[];self.fixed=[]
        for col,title in enumerate(('Параметр','Значение','Единицы','Фикс.')):ttk.Label(grid,text=title).grid(row=0,column=col,padx=4)
        for row,(name,value,unit) in enumerate(zip(NAMES,INITIAL,UNITS),1):
            var=tk.StringVar(value=f'{value:.7g}');fixed=tk.BooleanVar(value=False);self.values.append(var);self.fixed.append(fixed)
            ttk.Label(grid,text=name).grid(row=row,column=0,sticky='w');ttk.Entry(grid,textvariable=var,width=14).grid(row=row,column=1,pady=3)
            ttk.Label(grid,text=unit).grid(row=row,column=2,padx=4);ttk.Checkbutton(grid,variable=fixed).grid(row=row,column=3)
        ttk.Button(params,text='Вернуть исходные параметры',command=self.reset_initial).pack(anchor='w',pady=3)
        ttk.Label(instructions,text='Следующий расчёт начинается с последнего результата каждого файла. Изменённые вручную поля применяются ко всем выделенным строкам.',wraplength=550).pack(anchor='w')
        self.run_button=ttk.Button(instructions,text='Фит выделенных файлов',command=self.run);self.run_button.pack(anchor='w',pady=6)
        ttk.Button(instructions,text='Уточнить только L по ВЧ…',command=self.prepare_l).pack(anchor='w')
        self.file_actions=ttk.Frame(host,padding=(8,4));self.file_actions.pack(fill='x')
        self.edit_points=tk.BooleanVar(value=False);self.corrected_only=tk.BooleanVar(value=False)
        self.drag=None;self.history={};self.seeds={};self.seed_index=None;self.baseline=[]
        self.point_text=tk.StringVar(value='Щелчок исключает точку или возвращает её. Рамка исключает область на текущем спектре.')
        tools=ttk.Frame(host,padding=(8,2));tools.pack(fill='x')
        ttk.Checkbutton(tools,text='Исключать точки',variable=self.edit_points,command=self.cancel_drag).pack(side='left')
        ttk.Button(tools,text='Отменить последнее',command=self.undo_points).pack(side='left',padx=4)
        ttk.Button(tools,text='Вернуть все точки',command=self.reset_points).pack(side='left')
        ttk.Checkbutton(tools,text='Только после вычитания L',variable=self.corrected_only,command=self.preview).pack(side='left',padx=12)
        ttk.Label(host,textvariable=self.point_text,padding=(10,1)).pack(anchor='w')
        body=ttk.Panedwindow(host,orient='horizontal');body.pack(fill='both',expand=True,padx=10)
        left=ttk.Frame(body);right=ttk.Frame(body);body.add(left,weight=1);body.add(right,weight=3)
        self.table=ttk.Treeview(left,columns=('name','l','error','status'),show='headings',height=9)
        for col,title,width in [('name','Файл',180),('l','L, Гн',95),('error','RMS, %',65),('status','Состояние',110)]:self.table.heading(col,text=title);self.table.column(col,width=width)
        scrollbar=ttk.Scrollbar(left,orient='vertical',command=self.table.yview);self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right',fill='y');self.table.pack(fill='both',expand=True)
        for index,item in enumerate(self.files):
            result=self.results.get(index)
            self.table.insert('', 'end',iid=str(index),values=(item[0],f'{result["params"][0]:.5g}' if result and result.get('has_l',True) else '—',f'{result["rms"]:.3g}' if result else '—','Проверить' if result and result['warnings'] else 'Готов' if result else 'Не выполнен'))
        self.table.bind('<<TreeviewSelect>>',lambda e:self.preview())
        views=ttk.Notebook(right);views.pack(fill='both',expand=True)
        graphs=ttk.Frame(views);views.add(graphs,text='Графики')
        self.parameter_table=ParameterTable(views,app);views.add(self.parameter_table,text='Таблица параметров')
        self.fig=Figure(figsize=(7,5));self.canvas=FigureCanvasTkAgg(self.fig,master=graphs);self.canvas.get_tk_widget().pack(fill='both',expand=True)
        for event,handler in [('button_press_event',self.press),('motion_notify_event',self.motion),('button_release_event',self.release)]:
            self.canvas.mpl_connect(event,handler)
        self.details=tk.StringVar(value='Выберите файл и запустите подбор. Выделите несколько строк для пакетного fitting.')
        ttk.Label(right,textvariable=self.details,wraplength=730,justify='left').pack(fill='x',pady=8)
        bar=self.file_actions
        ttk.Button(bar,text='Все файлы',command=lambda:self.table.selection_set(self.table.get_children())).pack(side='left',padx=5)
        ttk.Button(bar,text='Остановить',command=self.cancel.set).pack(side='left')
        self.apply_button=ttk.Button(bar,text='Передать все L в основную программу',command=lambda:self.apply(all_results=True));self.apply_button.pack(side='left',padx=8)
        self.batch_progress=ttk.Progressbar(host,mode='determinate');self.batch_progress.pack(fill='x',padx=10,pady=2,before=body)
        self.batch_activity=ttk.Progressbar(host,mode='indeterminate');self.batch_activity.pack(fill='x',padx=10,pady=(0,4),before=body)
        self.status=tk.StringVar(value='Готово');ttk.Label(host,textvariable=self.status,padding=8).pack(fill='x')
        for key in FIT_FIELDS:
            if key in app.fit_settings:getattr(self,key).set(app.fit_settings[key])
        for var,value in zip(self.fixed,app.fit_settings.get('fixed',[])):var.set(value)
        for i,item in enumerate(self.files):
            self.seeds[i]=app.fit_settings.get('seeds',{}).get(item[0],self.results.get(i,{}).get('params',INITIAL.tolist()))
        self.load_seed(0)
        self.table.selection_set('0');self.preview();self.poll_id=self.win.after(150,self.poll)
        self.tabs.bind('<<NotebookTabChanged>>',self.resize_tab)
        self.resize_id=self.win.after_idle(self.resize_tab)
        self.sync_auto_correction()
        app.interface_scale.apply_widgets(self.win)
    def sync_auto_correction(self):
        self.persist();self.app.refresh_impedance_plots()
    def resize_tab(self,event=None):
        page=self.win.nametowidget(self.tabs.select())
        self.tabs.configure(height=page.winfo_reqheight())
        self.page.schedule()
    def toggle_defaults(self):
        self.defaults_visible=not self.defaults_visible
        if self.defaults_visible:self.param_frame.pack(side='left',before=self.instructions)
        else:self.param_frame.pack_forget()
        self.defaults_button.configure(text=('▼' if self.defaults_visible else '▶')+' Начальные параметры и фиксации')
        self.win.update_idletasks();self.resize_tab()
    def indices(self):return [int(i) for i in self.table.selection()]
    def number(self,var):return float(var.get().replace(',','.'))
    def load_seed(self,index):
        self.seed_index=index
        self.baseline=[str(v) for v in self.seeds[index]]
        for var,value in zip(self.values,self.baseline):var.set(value)
    def use_result(self):
        indices=self.indices()
        if indices and indices[0] in self.results:
            i=indices[0];self.seeds[i]=self.results[i]['params'][:];self.load_seed(i)
    def reset_initial(self):
        if self.busy:return
        for i in self.indices():self.seeds[i]=INITIAL.tolist()
        if self.indices():self.load_seed(self.indices()[0])
        for fixed in self.fixed:fixed.set(False)
        self.tail.set(False)
        self.persist()
    def prepare_l(self):
        if self.busy:return
        if not self.indices() or any(i not in self.results for i in self.indices()):
            self.status.set('Сначала выполните полный фит для выделенных файлов.');return
        for i in self.indices():self.seeds[i]=self.results[i]['params'][:]
        self.load_seed(self.indices()[0])
        for i,fixed in enumerate(self.fixed):fixed.set(i!=0)
        self.tail.set(False);self.robust.set(True);self.weight.set('Calc-Modulus')
        self.fmin.set('5000');self.fmax.set('50000')
        if not self.defaults_visible:self.toggle_defaults()
        self.point_text.set('Свободна только L. Проверьте диапазон ВЧ и нажмите «Фит выделенных файлов». Чтобы снова освободить параметры, снимите фиксации.')
    def remember_edits(self):
        if self.seed_index is None:return
        for j,var in enumerate(self.values):
            if var.get()!=self.baseline[j]:
                self.seeds[self.seed_index][j]=var.get()
    def change_points(self,index,excluded):
        old=self.excluded.get(index,set())
        if old==excluded:return
        self.history.setdefault(index,[]).append(old.copy())
        self.excluded[index]=excluded
        self.points_changed(index)
    def points_changed(self,index):
        if index in self.results:self.table.set(str(index),'status','Точки изменены')
        self.point_text.set(f'Исключено точек: {len(self.excluded.get(index,set()))}. Запустите фит, чтобы пересчитать параметры.')
        self.persist();self.preview()
    def reset_points(self):
        if self.busy:return
        for i in self.indices():self.change_points(i,set())
    def undo_points(self):
        if self.busy or not self.indices():return
        i=self.indices()[0]
        if self.history.get(i):
            self.excluded[i]=self.history[i].pop();self.points_changed(i)
    def cancel_drag(self):
        if self.drag is not None:
            self.drag[-1].remove();self.drag=None;self.canvas.draw_idle()
    def press(self,event):
        if self.busy or not self.edit_points.get() or event.button!=1 or event.inaxes not in self.point_artists:return
        from matplotlib.patches import Rectangle
        self.cancel_drag()
        ax=event.inaxes
        box=Rectangle((event.xdata,event.ydata),0,0,edgecolor='#2364ac',facecolor='#2364ac30',lw=1.2)
        ax.add_patch(box);self.drag=(ax,event.x,event.y,box)
    def motion(self,event):
        if not self.drag:return
        ax,x,y,box=self.drag
        a,b=ax.transData.inverted().transform([[x,y],[event.x,event.y]])
        box.set_bounds(*a,*(b-a));self.canvas.draw_idle()
    def release(self,event):
        if not self.drag:return
        ax,x,y,box=self.drag;self.cancel_drag()
        if self.busy or not self.edit_points.get() or event.button!=1:return
        index,artist=self.point_artists[ax]
        pixels=artist.get_transform().transform(artist.get_xydata())
        excluded=self.excluded.get(index,set()).copy()
        if np.hypot(event.x-x,event.y-y)<4:
            distances=np.hypot(pixels[:,0]-x,pixels[:,1]-y)
            distances[~np.isfinite(distances)]=np.inf
            point=int(np.argmin(distances))
            if distances[point]>4:return
            excluded.symmetric_difference_update([point])
        else:
            lo=np.minimum([x,y],[event.x,event.y]);hi=np.maximum([x,y],[event.x,event.y])
            excluded.update(np.flatnonzero(np.all((pixels>=lo)&(pixels<=hi),axis=1)).tolist())
        self.change_points(index,excluded)
    def persist(self):
        self.app.fit_results={**self.app.fit_results,**{self.files[i][0]:r for i,r in self.results.items()}}
        for i,item in enumerate(self.files):self.app.fit_excluded[item[0]]=sorted(self.excluded.get(i,set()))
        self.remember_edits()
        self.app.fit_settings={key:getattr(self,key).get() for key in FIT_FIELDS}
        self.app.fit_settings['ranges']={k:[a.get(),b.get()] for k,(a,b) in self.ranges.items()}
        self.app.fit_settings['seeds']={self.files[i][0]:p[:] for i,p in self.seeds.items()}
        self.app.fit_settings['fixed']=[v.get() for v in self.fixed]
        self.app.fit_settings['auto_apply']=self.auto_apply.get()
        self.app.refresh_fit_views()
        if hasattr(self,'parameter_table'):self.parameter_table.refresh()
    def buttons_busy(self,busy):
        for b in [self.auto_button,self.selected_button,self.run_button,self.apply_button,*self.stage_buttons]:
            b.state(['disabled' if busy else '!disabled'])
    def run(self,auto=False,selected=False,stage=None):
        if self.busy:return
        indices=list(range(len(self.files))) if auto and not selected else self.indices()
        if not indices:
            self.status.set('Выделите строки IMP в таблице.');return
        try:
            if auto:
                settings=dict(initial=INITIAL.tolist(),fixed=[False]*8,fmin=self.number(self.auto_min),fmax=self.number(self.auto_max),weighting='Calc-Modulus')
                settings['check_r1']=self.check_r1.get()
                if self.check_r1.get() and self.use_reference.get():
                    try:
                        reference=self.number(self.reference_mohm)/1000
                        tolerance=self.number(self.tolerance_pct)/100
                    except ValueError:
                        raise ValueError('Введите числа для ориентира R1 и допуска.')
                    if not (0<reference<math.inf and 0<tolerance<1):
                        raise ValueError('Ориентир R1 должен быть положительным, допуск больше 0 и меньше 100%.')
                    settings.update(reference_r1=reference,tolerance=tolerance)
            else:
                lo,hi=self.ranges[stage] if stage else (self.fmin,self.fmax)
                locks={'low':(0,2,3,4),'high':(5,6,7),'full':()}
                fixed=[j in locks[stage] for j in range(8)] if stage else [v.get() for v in self.fixed]
                settings=dict(fixed=fixed,fmin=self.number(lo),fmax=self.number(hi),stage=stage,
                    weighting='Calc-Modulus' if stage else self.weight.get(),robust=False if stage else self.robust.get(),
                    tail=self.tail.get() if not stage else False)
            if not 0<settings['fmin']<settings['fmax']<math.inf:raise ValueError('Неверный диапазон частот.')
            jobs=[]
            for i in indices:
                excluded=self.excluded.get(i,set())
                rows=[r for j,r in enumerate(self.files[i][2]) if j not in excluded]
                override={}
                if not auto:
                    initial=[self.number(var) if var.get()!=self.baseline[j] else float(str(self.seeds[i][j]).replace(',','.')) for j,var in enumerate(self.values)]
                    override['initial']=initial
                jobs.append((i,self.files[i][0],rows,sorted(excluded),override))
        except ValueError as exc:
            if self.win.state()=='withdrawn':self.win.deiconify()
            messagebox.showerror('Параметры',str(exc),parent=self.win);return
        self.cancel_drag();self.persist();self.failures=[]
        self.busy=True;self.cancel.clear();self.buttons_busy(True)
        from fit_jobs import FileFitJob
        self.completed=0;self.total_jobs=len(indices)
        self.progress_action=self.selected_button if selected else self.auto_button
        if auto:self.progress_action.start(self.total_jobs)
        self.batch_progress.configure(maximum=self.total_jobs,value=0)
        self.batch_activity.start(40);self.app.set_fit_progress(0,self.total_jobs,True)
        try:
            if self.worker is not None:self.worker.cleanup()
            self.worker=None
            self.worker=FileFitJob(jobs,settings,auto);self.events=self.worker
        except Exception as exc:
            self.busy=False;self.progress_action.finish(True);self.batch_activity.stop()
            self.buttons_busy(False)
            self.app.set_fit_progress(0,self.total_jobs,False,True)
            messagebox.showerror('Fitting',str(exc),parent=self.win)
    def poll(self):
        if self.busy and self.worker is not None and self.cancel.is_set():self.worker.request_cancel()
        try:
            while True:
                event=self.events.get_nowait()
                if event[0]=='result':
                    _,index,result=event
                    if result.get('run_mode')=='low':
                        prior=self.results.get(index)
                        result['has_l']=bool(prior and prior.get('has_l',True) and prior['params'][0]==result['params'][0])
                        result['warnings'].append('НЧ-этап не определяет L. Для оценки L выполните ВЧ или всю схему.')
                    self.results[index]=result
                    self.seeds[index]=result['params'][:]
                    if index==self.seed_index:self.load_seed(index)
                    self.sync_auto_correction()
                    self.table.set(str(index),'l',f'{result["params"][0]:.5g}' if result.get('has_l',True) else '—');self.table.set(str(index),'error',f'{result["rms"]:.3g}')
                    self.table.set(str(index),'status','Проверить' if result['warnings'] else 'Готов')
                    self.advance_progress()
                    if self.win.state()!='withdrawn':self.preview()
                elif event[0]=='status':self.status.set(event[1])
                elif event[0]=='fatal':
                    self.failures.append(event[1]);self.status.set(event[1])
                elif event[0]=='error':
                    self.failures.append(self.files[event[1]][0]+': '+event[2]);self.table.set(str(event[1]),'status','Ошибка');self.status.set(self.failures[-1])
                    self.advance_progress()
                elif event[0]=='done':
                    self.busy=False;self.buttons_busy(False)
                    self.progress_action.finish(self.cancel.is_set());self.batch_activity.stop()
                    self.app.set_fit_progress(self.completed,self.total_jobs,False,self.cancel.is_set())
                    if self.worker is not None:self.worker.join(timeout=.05)
                    self.status.set('Остановлено' if self.cancel.is_set() else f'Готово: {self.completed-len(self.failures)} из {self.total_jobs}. Ошибок: {len(self.failures)}.')
                    if self.failures:
                        if self.win.state()=='withdrawn':self.win.deiconify()
                        messagebox.showwarning('Не все файлы зафитированы','\n'.join(self.failures),parent=self.win)
        except queue.Empty:pass
        if self.busy and self.worker is not None and self.worker.exitcode not in (None,0):
            self.busy=False;self.progress_action.finish(True);self.batch_activity.stop()
            self.buttons_busy(False)
            self.app.set_fit_progress(self.completed,self.total_jobs,False,True)
            self.status.set(f'Процесс fitting завершился с ошибкой {self.worker.exitcode}. Уже рассчитанные результаты сохранены.')
        if self.win.winfo_exists():self.poll_id=self.win.after(150,self.poll)
    def advance_progress(self):
        self.completed+=1;self.progress_action.advance(self.completed);self.batch_progress['value']=self.completed
        self.app.set_fit_progress(self.completed,self.total_jobs,True)
    def preview(self):
        self.cancel_drag();self.point_artists={}
        indices=self.indices()
        if not indices:
            self.fig.clear();self.canvas.draw_idle();self.details.set('Выделите файл в таблице.');return
        index=indices[0]
        if self.seed_index!=index:
            self.remember_edits();self.load_seed(index)
        name,_,rows=self.files[index];raw=np.asarray(rows);f=raw[:,0];z=raw[:,1]-1j*raw[:,2]
        excluded=sorted(self.excluded.get(index,set()))
        keep=np.ones(len(f),bool);keep[excluded]=False
        result=self.results.get(index)
        after=self.corrected_only.get()
        inductance=result['params'][0] if result and result.get('has_l',True) else None
        provisional=False
        if after and inductance is None and keep.sum()>=5:
            inductance=tail_estimate(f[keep],z[keep]);provisional=inductance is not None
        corrected=z-1j*2*np.pi*f*inductance if inductance is not None else None
        shown=corrected if after and corrected is not None else z
        label='Предварительно без L' if provisional else 'После вычитания L' if shown is not z else 'Исходный'
        self.fig.clear();nyq=self.fig.add_subplot(211);bode=self.fig.add_subplot(212)
        def scatter(values,style,title):
            a,=nyq.plot(values.real*1000,-values.imag*1000,style,label=title)
            b,=bode.semilogx(f,-values.imag*1000,style,label=title)
            return a,b
        a,b=scatter(shown,'.',label)
        self.point_artists={nyq:(index,a),bode:(index,b)}
        if excluded:
            nyq.plot(shown.real[excluded]*1000,-shown.imag[excluded]*1000,'rx',label='Исключены')
            bode.semilogx(f[excluded],-shown.imag[excluded]*1000,'rx',label='Исключены')
        text=[name]
        if result:
            p=result['params'];predicted=model(f,p)
            if after and corrected is not None:predicted-=1j*2*np.pi*f*inductance
            scatter(predicted,'-','Модель')
            if not after and corrected is not None:scatter(corrected,'--','После вычитания L')
            text.append(f'R1 = {p[1]:.6g} Ом ({1000*p[1]:.4g} мОм)   ·   RMS = {result["rms"]:.3g}%   ·   {result["points"]} точек   ·   {result["fmin"]:g}–{result["fmax"]:g} Гц')
            history=range_history(result)
            if history:text.append(history)
            if result.get('tail_seed') is not None:text.append('ВЧ-оценка L уточнена по модели. Ошибки параметров приближённые.')
            text.extend(result['warnings'])
        if provisional:text.append(f'Предпросмотр по наклону ВЧ, L ≈ {inductance*1e9:.4g} нГн. К данным не применяется.')
        elif after and corrected is None:text.append('Недостаточно данных для оценки L. Показан исходный спектр.')
        elif not result:text.append('Фит ещё не выполнен.')
        self.details.set('\n'.join(text))
        nyq.set_xlabel('Re(Z), мОм');nyq.set_ylabel('−Im(Z), мОм');nyq.set_aspect('equal',adjustable='datalim')
        bode.set_xlabel('F, Гц');bode.set_ylabel('−Im(Z), мОм')
        for ax in (nyq,bode):ax.grid(alpha=.25);ax.legend(fontsize=8)
        self.fig.tight_layout();self.canvas.draw_idle()
    def apply(self,all_results=False):
        if self.busy:return
        self.auto_apply.set(True);self.persist();self.app.on_subtract_l_changed()
        self.status.set('Вычитание L включено для всех IMP с найденными параметрами, включая «Проверить».')
    def undo(self):
        self.auto_apply.set(False)
        self.app.undo_inductance(names=[self.files[i][0] for i in self.indices()])
        self.persist();self.app.refresh_impedance_plots();self.status.set('Для выделенных файлов восстановлены исходные данные. Автовычитание выключено.')
    def report(self):
        import json
        target=filedialog.asksaveasfilename(parent=self.win,defaultextension='.json',filetypes=[('Отчёт fitting','*.json')])
        if target:
            from pathlib import Path
            report={'circuit':'L1 + R1 + (R2 || CPE1) + (R3 || CPE2)','units':'Ohm, H, S*s^n','files':{self.files[i][0]:r for i,r in self.results.items()}}
            def clean(x):
                if isinstance(x,float) and not math.isfinite(x):return None
                if isinstance(x,list):return [clean(v) for v in x]
                if isinstance(x,dict):return {k:clean(v) for k,v in x.items()}
                return x
            Path(target).write_text(json.dumps(clean(report),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    def close(self):
        self.cancel.set();self.persist()
        if self.worker is not None:
            self.worker.request_cancel()
            self.worker.join(timeout=.15)
            if self.worker.is_alive():self.worker.terminate();self.worker.join(timeout=.3)
            self.worker.cleanup()
        if self.busy:self.app.set_fit_progress(getattr(self,'completed',0),getattr(self,'total_jobs',1),False,True)
        self.batch_activity.stop();self.progress_action.finish(True)
        for callback in (getattr(self,'poll_id',None),getattr(self,'resize_id',None)):
            if callback:
                try:self.win.after_cancel(callback)
                except tk.TclError:pass
        if self.canvas._idle_draw_id:
            try:self.canvas.get_tk_widget().after_cancel(self.canvas._idle_draw_id)
            except tk.TclError:pass
            self.canvas._idle_draw_id=None
        self.win.destroy()
        if self.app.fit_window is self:self.app.fit_window=None

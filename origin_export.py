"""Non-blocking Origin export. Only the Tk thread reads widgets or changes the UI."""
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import numpy as np
from signal_math import differential_resistance


class AxisBounds:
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


def build_payload(payload, progress=lambda *args: None):
    scale=AxisBounds()
    for index,item in enumerate(payload['files'],1):
        progress('Подготовка данных',index,len(payload['files']))
        raw=np.asarray(item.pop('rows'),dtype=float)
        area=item['area']
        if item['kind']=='vax':
            i,e=-raw[:,2],raw[:,1]
            j=i/area
            omega=np.asarray(differential_resistance(i,e,payload['window']))
            columns=[i,e,i*e,omega,j,j*e,omega*area]
        else:
            f,re,im=raw[:,0],raw[:,1]*1000,raw[:,2]*1000
            columns=[f,re,im,re*area,im*area]
            if item['has_correction']:
                corrected=im+2*np.pi*f*item['l']*1000
                columns.extend([re,corrected,re*area,corrected*area])
        item['table']=np.stack(columns).T
    def column(tables,index):
        return np.concatenate([table[:,index] for table in tables])
    def auto_bounds(values, bottom_zero=False):
        finite=values[np.isfinite(values)]
        if not len(finite):return [0,1]
        return list(scale.data_bounds([finite.min(),finite.max()],zero_min=bottom_zero))
    vax_tables=[f['table'] for f in payload['files'] if f['kind']=='vax']
    payload['axis']={}
    if vax_tables:
        for key,xcol,pcol,rcol in [('vax',0,2,3),('vaxs',4,5,6)]:
            payload['axis'][key]={'x':[0,scale.next_tick(float(column(vax_tables,xcol).max()))],
                'power':auto_bounds(column(vax_tables,pcol),True),'resistance':auto_bounds(column(vax_tables,rcol))}
            if any(f.get('ndat') for f in payload['files']):
                payload['axis'][key]['voltage']=auto_bounds(column(vax_tables,1))
    for loaded in (False,True):
        subset=[f for f in payload['files'] if f['kind']=='impedance' and f['loaded']==loaded]
        imp_tables=[f['table'] for f in subset]
        corrected_tables=[f['table'] for f in subset if f.get('has_correction')]
        for key,recol,imcol,tables in [('imp',1,2,imp_tables),('imps',3,4,imp_tables),('imp_l',5,6,corrected_tables),('imps_l',7,8,corrected_tables)]:
            if tables:
                re_values=column(tables,recol)
                im_values=column(tables,imcol)
                max_re,max_im=float(re_values.max()),float(im_values.max())
                nyq_max=scale.next_tick(max(max_re,max_im))
                nyq_step=scale.nice_step(nyq_max)
                nyq_bottom=min(0,math.floor(im_values.min()/nyq_step)*nyq_step)
                nyq_span=scale.next_tick(max(max_re,max_im-nyq_bottom))
                payload['axis'][key+('_load' if loaded else '')]={'re':auto_bounds(re_values),'im':auto_bounds(im_values),
                    'nyq':[0,nyq_span],'nyqy':[nyq_bottom,nyq_bottom+nyq_span],'step':scale.nice_step(nyq_span)}
    imp_tables=[f for f in payload['files'] if f['kind']=='impedance']
    corrected_tables=[f for f in imp_tables if f.get('has_correction')]
    if imp_tables and not payload['export_raw'] and not payload['export_corrected']:
        raise ValueError('В меню «Экспорт» включите хотя бы один вариант графиков IMP.')
    if imp_tables and payload['export_corrected'] and not corrected_tables and not payload['export_raw'] and not vax_tables:
        raise ValueError('Для экспорта с вычитанием L сначала выполните fitting. Найденных L нет.')
    return payload


class Cancelled(Exception):
    pass


def write_tables(folder, payload, report):
    """Keep JSON small. Both sides traverse files, then saved views, in the same order."""
    with (folder/'tables.bin').open('wb') as stream:
        def table(columns):
            arr=np.asarray(columns,dtype='<f8')
            arr.tofile(stream)
            return dict(cols=arr.shape[0],rows=arr.shape[1])

        for i,item in enumerate(payload['files'],1):
            report('Запись таблиц',i,len(payload['files']))
            item['table']=table(item['table'].T)
        views=[]
        for i,view in enumerate(payload['views'],1):
            copy=dict(view)
            views.append(copy)
            for side in ('left','right'):
                if not view.get(side):continue
                state=dict(view[side],lines=[])
                copy[side]=state
                state.pop('legend',None)
                for source in view[side]['lines']:
                    report('Подготовка сохранённых графиков',i,len(payload['views']))
                    line=dict(source)
                    line['table']=table([line.pop('x'),line.pop('y')])
                    state['lines'].append(line)
        payload['views']=views
    (folder/'data.json').write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8')


class ExportJob:
    def __init__(self, payload):
        self.payload=payload
        self.target=Path(payload['project'])
        self.status=('Подготовка данных',0,0)
        self.cancelled=threading.Event()
        self.error=None
        self.saved=False
        self.worker=threading.Thread(target=self.run,name='Origin export')

    def report(self,title,current=0,total=0):
        if self.cancelled.is_set():
            raise Cancelled
        self.status=(title,current,total)

    def run(self):
        try:
            with tempfile.TemporaryDirectory(prefix='express_origin_') as scratch:
                folder=Path(scratch)
                payload=build_payload(self.payload,self.report)
                # Stage on the destination volume. Only publish after Origin closes.
                with tempfile.TemporaryDirectory(prefix='.eg_',dir=self.target.parent,ignore_cleanup_errors=True) as stage:
                    temp=Path(stage)/self.target.name
                    payload['project']=str(temp)
                    write_tables(folder,payload,self.report)
                    self.report('Запуск Origin')
                    self.run_bridge(folder)
                    self.report('Проверка проекта')
                    if not temp.is_file() or not temp.stat().st_size:
                        raise RuntimeError('Origin не создал проект. Проверьте формат файла и права на запись.')
                    while True:
                        self.report('Завершение записи проекта')
                        try:
                            os.replace(temp,self.target)
                            break
                        except PermissionError as exc:
                            # Origin can keep its output open for a while after Exit().
                            if getattr(exc,'winerror',None)!=32:raise
                            self.cancelled.wait(.25)
                    self.saved=True
        except Cancelled:
            pass
        except Exception as exc:
            self.error=str(exc)

    def run_bridge(self,folder):
        script=folder/'export.ps1'
        script.write_text(ORIGIN_SCRIPT,encoding='utf-8-sig')
        command=['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(script)]
        log=folder/'origin.log'
        with log.open('wb') as output, log.open('rb') as reader:
            with subprocess.Popen(command,stdout=output,stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                requested=False
                pending=b''
                while proc.poll() is None:
                    if self.cancelled.is_set() and not requested:
                        (folder/'cancel').touch()
                        requested=True
                    lines=(pending+reader.read()).split(b'\n')
                    pending=lines.pop()
                    for line in reversed(lines):
                        if line.startswith(b'@progress|'):
                            _,current,total,title=line.decode('utf-8','replace').strip().split('|',3)
                            self.status=(title,int(current),int(total))
                            break
                    time.sleep(.08)
        if self.cancelled.is_set():raise Cancelled
        if proc.returncode:
            errors=[line for line in log.read_text('utf-8',errors='replace').splitlines()
                    if not line.startswith('@progress|')]
            raise RuntimeError('\n'.join(errors)[-1400:] or 'Origin не смог создать проект')


class OriginExport:
    """Non-modal progress window. Tk stays on the main thread."""
    def __init__(self,app,payload):
        self.app=app
        self.job=ExportJob(payload)
        self.close_app=False
        self.win=tk.Toplevel(app.root)
        self.win.title('Экспорт в Origin')
        self.win.protocol('WM_DELETE_WINDOW',self.cancel)
        self.win.resizable(True,False)
        box=ttk.Frame(self.win,padding=16)
        box.pack(fill='both',expand=True)
        ttk.Label(box,text=self.job.target.name,font='AppHeadingFont',wraplength=460).pack(anchor='w')
        self.label=ttk.Label(box,width=57,wraplength=460)
        self.label.pack(fill='x',pady=(12,6))
        self.bar=ttk.Progressbar(box,mode='indeterminate')
        self.bar.pack(fill='x')
        self.bar.start(16)
        bottom=ttk.Frame(box)
        bottom.pack(fill='x',pady=(12,0))
        self.elapsed=ttk.Label(bottom)
        self.elapsed.pack(side='left')
        self.button=ttk.Button(bottom,text='Отменить экспорт',command=self.cancel)
        self.button.pack(side='right')
        self.win.bind('<Escape>',lambda e:self.cancel())

    def show(self):
        self.win.deiconify()
        self.win.lift()

    def start(self):
        self.started=time.monotonic()
        self.job.worker.start()
        self.poll()

    def cancel(self,close_app=False):
        self.close_app|=close_app
        self.job.cancelled.set()
        self.button.configure(state='disabled')
        self.label.configure(text='Отмена… Ждём завершения текущей операции Origin.')

    def poll(self):
        if self.job.worker.is_alive():
            title,current,total=self.job.status
            if not self.job.cancelled.is_set():
                self.label.configure(text=title+(f'  ·  {current} из {total}' if total else ''))
                if total:
                    self.bar.stop()
                    self.bar.configure(mode='determinate',maximum=total,value=current)
                elif str(self.bar['mode'])!='indeterminate':
                    self.bar.configure(mode='indeterminate',maximum=100)
                    self.bar.start(16)
            seconds=int(time.monotonic()-self.started)
            self.elapsed.configure(text=f'Прошло {seconds//60:02d}:{seconds%60:02d}')
            self.app.root.after(120,self.poll)
            return
        self.bar.stop()
        self.win.destroy()
        self.app.origin_export=None
        if self.close_app:
            self.app.close()
        elif self.job.saved:
            try:os.startfile(str(self.job.target.parent))
            except OSError:pass
            messagebox.showinfo('Экспорт завершён',f'Проект Origin создан:\n{self.job.target}',parent=self.app.root)
        elif self.job.error:
            messagebox.showerror('Ошибка экспорта в Origin',self.job.error,parent=self.app.root)
        else:
            self.app.status.config(text='Экспорт отменён. Файл назначения не изменён.')


ORIGIN_SCRIPT=r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ProgressPreference='SilentlyContinue'
$cancel=Join-Path $PSScriptRoot 'cancel'
function CheckCancel {
    if([IO.File]::Exists($cancel)){ throw 'CANCELLED' }
}
function Report([string]$title,[int]$current=0,[int]$total=0) {
    CheckCancel
    [Console]::WriteLine(('@progress|'+$current+'|'+$total+'|'+$title))
}
function PutColumns([string]$page,$meta) {
    $size=[int]$meta.rows
    $values=[double[]]::new($size)
    $bytes=[byte[]]::new(8*$size)
    for($j=0;$j -lt $meta.cols;$j++) {
        CheckCancel
        $pos=0
        while($pos -lt $bytes.Length){
            $read=$stream.Read($bytes,$pos,$bytes.Length-$pos)
            if(!$read){throw 'Неполная таблица данных'}
            $pos+=$read
        }
        [Buffer]::BlockCopy($bytes,0,$values,0,$bytes.Length)
        if(!$o.PutWorksheet($page,$values,0,$j)){throw ('Не удалось записать столбец '+($j+1)+' в '+$page)}
    }
}
$bookColors=@{}
Report 'Запуск Origin'
$data = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'data.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$project = $data.project
CheckCancel
$o = New-Object -ComObject Origin.Application
try {
$stream=[IO.File]::OpenRead((Join-Path $PSScriptRoot 'tables.bin'))
$o.Visible = $false
CheckCancel
[void]$o.NewProject()
function LT([string]$s) { CheckCancel; [void]$o.Execute($s) }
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
    $script:labels+=('wks.col'+$column+'.lname$="'+$ln+'"; wks.col'+$column+'.unit$="'+$un+'"; wks.col'+$column+'.type='+$type+';')
}
function MakeBook([string]$shortName,[string]$longName,[string]$kind,$rows) {
    CheckCancel
    $page=$o.CreatePage(2,$shortName,'origin')
    if(!$page){throw ('Не удалось создать таблицу '+$longName)}
    SetPageLongName $page $longName
    $ncols=$rows.cols
    LT(('win -a '+$page+'; wks.ncols='+$ncols+';'))
    PutColumns $page $rows
    $script:labels=''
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
    LT ('win -a '+$page+'; '+$script:labels)
    return $page
}
$batch=''
function FlushPlots {
    if($script:batch){LT $script:batch;$script:batch=''}
}
function Plot([string]$book,[int]$xcol,[int]$ycol,[int]$layer,[int]$plotType,[bool]$dashed,[double]$width=2) {
    $xname=$book+'_'+[char](64+$xcol)
    $yname=$book+'_'+[char](64+$ycol)
    $cmd='page.active='+$layer+'; layer.plotxy('+$xname+','+$yname+','+$plotType+'); layer -c; layer.plot=count; set %C -w 1000;'
    if($dashed) { $cmd+='set %C -d 1;' } else { $cmd+='set %C -d 0;' }
    $hex=[string]$bookColors[$book]
    if($hex){
        $hex=$hex.TrimStart('#');$red=[Convert]::ToInt32($hex.Substring(0,2),16);$green=[Convert]::ToInt32($hex.Substring(2,2),16);$blue=[Convert]::ToInt32($hex.Substring(4,2),16)
        $cmd+=(('set %C -c color('+$red+','+$green+','+$blue+');'))
    }
    if($width -ne 2){$cmd+='set %C -w '+($width*500)+';'}
    $script:batch+=$cmd
    if($script:batch.Length -gt 1200){FlushPlots}
}
function VerifyLayer([string]$graph,[int]$layer,[int]$expected) {
    FlushPlots
    LT ('page.active='+$layer+'; layer -c;')
    $actual=[int]$o.LTVar('count')
    if($actual -ne $expected){throw ('График '+$graph+', слой '+$layer+': построено '+$actual+' из '+$expected+' кривых.')}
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
    if(!$g){throw ('Не удалось создать график '+$longName)}
    SetPageLongName $g $longName
    ClearAxisTitles $g 1
    if($hasRight) { ClearAxisTitles $g 2 }
    for($fileIndex=0;$fileIndex -lt $items.Count;$fileIndex++) {
        Report $longName ($fileIndex+1) $items.Count
        $f=$items[$fileIndex]
        $book=$f.book
        if($kind -eq 'vax') {
            $x=1;$p=3;$r=4
            if($specific) {$x=5;$p=6;$r=7}
            Plot $book $x 2 1 202 $false
            if($vaxRightMode -eq 'power') { Plot $book $x $p 2 200 $true }
            if($vaxRightMode -eq 'resistance') { Plot $book $x $r 2 200 $true }
        }
        if($kind -eq 'nyquist') {
            $x=2;$y=3;if($specific){$x=4;$y=5};if($withoutL){$x+=4;$y+=4};Plot $book $x $y 1 202 $false
        }
        if($kind -eq 'bode') {
            $re=2;$im=3;if($specific){$re=4;$im=5}
            if($withoutL){$re+=4;$im+=4}
            if($data.bode_im) { Plot $book 1 $im 1 200 $false }
            if($data.bode_re) { Plot $book 1 $re 2 200 $true }
        }
    }
    if($kind -ne 'bode' -or $data.bode_im){VerifyLayer $g 1 $items.Count}
    if($hasRight){VerifyLayer $g 2 $items.Count}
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
OriginCd 'Файлы'
foreach($f in $data.files) {
    $index++
    Report 'Таблицы Origin' $index $data.files.Count
    $short=('D{0:D3}' -f $index)
    $src=MakeBook $short ([string]$f.name) ([string]$f.kind) $f.table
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
        $vi++;Report 'Сохранённые графики' $vi $data.views.Count;OriginCd 'Сохранённые графики';$viewItems=@()
        $g=$o.CreatePage(3,('SV'+$vi),$singleTemplate);SetPageLongName $g ([string]$view.name)
        $states=@($view.left);if($null -ne $view.right){$states+=@($view.right)}
        $panels=if($null -ne $view.zoom -and -not $view.zoom.collapsed){2}else{1};$layers=$states.Count*$panels
        for($li=1;$li -lt $layers;$li++){LT(('win -a '+$g+'; layer -n;'))}
        for($side=0;$side -lt $states.Count;$side++) {
            $state=$states[$side];$refs=@();$ni=0
            foreach($line in $state.lines) {
                $ni++;Report ('График '+$vi+' из '+$data.views.Count+' · таблицы') $ni $state.lines.Count;OriginCd 'Сохранённые графики'
                $book=$o.CreatePage(2,('V'+$vi+'S'+$side+'L'+$ni),'origin')
                SetPageLongName $book ([string]$line.source)
                LT(('win -a '+$book+'; wks.ncols=2;'))
                PutColumns $book $line.table
                $script:labels=''
                SetColumn $book 1 ([string]$state.xlabel) '' 4;SetColumn $book 2 ([string]$state.ylabel) '' 1
                LT ('win -a '+$book+'; '+$script:labels)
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
                LT ('win -a '+$g+';')
                $plotIndex=0
                foreach($ref in $refs) {
                    $plotIndex++;Report ('График '+$vi+' из '+$data.views.Count+' · слой '+$li) $plotIndex $refs.Count
                    $line=$ref.line;$type=if($line.marker -and $line.marker -ne 'None'){202}else{200}
                    $bookColors[$ref.book]=[string]$line.color
                    Plot $ref.book 1 2 $li $type ($line.dash -ne '-') $line.width
                }
                VerifyLayer $g $li $refs.Count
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
Report 'Сохранение проекта'
$saved=$o.Save($project)
if (!$saved -or ![IO.File]::Exists($project)) {throw 'Origin не сохранил файл проекта'}
[void]$o.NewProject()
CheckCancel
Report 'Завершение работы с Origin'
} finally {
    if($stream){$stream.Dispose()}
    try { $o.CanClose = $true; [void]$o.Exit() } catch {}
}
'''

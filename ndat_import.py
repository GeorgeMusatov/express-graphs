"""Read-only NGI NDAT import and timestamp matching of CVM and load records."""
import hashlib,json,math,re,sqlite3
from dataclasses import dataclass
from datetime import datetime,timedelta
from pathlib import Path
import numpy as np
from contextlib import contextmanager

def identifier(name):return '"'+name.replace('"','""')+'"'

@contextmanager
def database(path):
    path=Path(path).resolve()
    if Path(str(path)+'-wal').is_file() and Path(str(path)+'-wal').stat().st_size:
        raise ValueError('У базы есть активный WAL. Закройте запись прибора и используйте завершённую копию NDAT.')
    connection=sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)
    connection.execute('PRAGMA query_only=ON')
    try:yield connection
    finally:connection.close()

@dataclass
class Recording:
    path:str
    role:str
    start:float
    end:float
    count:int
    channels:dict

def inspect_recording(path):
    path=Path(path).resolve()
    with database(path) as db:
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'N1200WorkList' in tables:
            table='N1200WorkList';role='voltage'
            columns={r[1] for r in db.execute('PRAGMA table_info(N1200WorkList)')}
            channels={}
            if 'N1200ChlList' in tables:
                for key,caption in db.execute('SELECT ChlNID,Caption FROM N1200ChlList ORDER BY ID'):
                    col='Val'+str(key).replace('.','_')
                    if col in columns:
                        label=str(caption or key)
                        if label in channels:label+=' ['+str(key)+']'
                        channels[label]=col
            if not channels:channels={col:col for col in sorted(columns) if col.startswith('Val')}
        elif 'work_list' in tables:
            table='work_list';role='load';channels={}
            columns={r[1] for r in db.execute('PRAGMA table_info(work_list)')}
            if not {'SysTimeF','AValue'}<=columns:raise ValueError('В нагрузке отсутствуют время SysTimeF или ток AValue.')
        else:raise ValueError('Неизвестная структура NDAT: нет таблицы вольтметра или нагрузки.')
        count,start,end=db.execute(f'SELECT count(*),min(SysTimeF),max(SysTimeF) FROM {identifier(table)} WHERE SysTimeF>0').fetchone()
        if not count:raise ValueError('Файл не содержит измерений с метками времени.')
        return Recording(str(path),role,float(start)*86400,float(end)*86400,int(count),channels)

def time_text(seconds,precise=False):
    value=datetime(1899,12,30)+timedelta(seconds=float(seconds))
    return value.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3] if precise else value.strftime('%Y-%m-%d %H:%M:%S')

def channel_number(label):
    match=re.search(r'(?:CH|канал)\s*[_-]?\s*(\d+)',str(label),re.IGNORECASE)
    if match:return int(match[1])
    if str(label).isdigit():return int(label)
    # Unnamed NGI columns use a zero-based channel index after the device address.
    match=re.fullmatch(r'(?:Val)?\d+[._]\d+[._]\d+[._]\d+_\d+_(\d+)',str(label))
    return int(match[1])+1 if match else None

def find_pairs(recordings,shift=0):
    return [(v,l) for v in recordings if v.role=='voltage' for l in recordings if l.role=='load'
        and min(v.end,l.end+shift)>max(v.start,l.start+shift)]

def records(info,labels=None):
    with database(info.path) as db:
        if info.role=='load':table='work_list';cols=['AValue']
        else:table='N1200WorkList';cols=[info.channels[label] for label in labels]
        query='SELECT SysTimeF,'+','.join(map(identifier,cols))+' FROM '+identifier(table)+' WHERE SysTimeF>0 ORDER BY SysTimeF,ID'
        values=np.array(db.execute(query).fetchall(),dtype=float)
    values[:,0]*=86400
    # Keep the latest stored value if a timestamp occurs more than once.
    _,reverse_index=np.unique(values[::-1,0],return_index=True)
    values=values[np.sort(len(values)-1-reverse_index)]
    return values

def combine(voltage,load,labels,options=None,include_total=False):
    options={**{'voltage_factor':.001,'polarity':'auto','current_sign':1.,'shift':0.,'tolerance':1.5,'method':'nearest'},**(options or {})}
    labels=[label for label in labels if label in voltage.channels]
    if not labels:return []
    if options['tolerance']<=0:raise ValueError('Допустимое расхождение времени должно быть положительным.')
    v=records(voltage,labels);a=records(load)
    a[:,0]+=options['shift']
    overlap=(a[:,0]>=v[0,0])&(a[:,0]<=v[-1,0])&np.isfinite(a[:,1])&(a[:,1]!=-99)
    a=a[overlap]
    if len(a)<2:return []
    vt=v[:,0];at=a[:,0]
    right=np.clip(np.searchsorted(vt,at),0,len(vt)-1);left=np.maximum(0,right-1)
    nearest=np.where(abs(vt[left]-at)<=abs(vt[right]-at),left,right)
    delta=abs(vt[nearest]-at);valid=delta<=options['tolerance']
    if options['method']=='linear':valid&=((vt[right]-vt[left])<=2*options['tolerance'])|(delta<=1e-6)
    output=[]; components=[]
    for j,label in enumerate(labels,1):
        if options['method']=='linear':
            gap=vt[right]-vt[left]
            fraction=np.divide(at-vt[left],gap,out=np.zeros(len(at)),where=gap!=0)
            u=v[left,j]*(1-fraction)+v[right,j]*fraction
        else:u=v[nearest,j]
        keep=valid&np.isfinite(u)
        if keep.sum()<2:continue
        volts=u[keep]*float(options['voltage_factor'])
        polarity=options['polarity']
        sign=options.get('channel_signs',{}).get(label)
        if sign is None:sign=(-1. if np.median(volts)<0 else 1.) if polarity=='auto' else float(polarity)
        volts*=sign;amps=a[keep,1]*float(options['current_sign']);times=a[keep,0]
        components.append((label,keep,sign,u*float(options['voltage_factor'])*sign))
        # Existing app data convention: [elapsed seconds, E in V, negative I in A].
        rows=np.c_[times-times[0],volts,-amps].tolist()
        recipe={'voltage':voltage.path,'load':load.path,'channel':label,'options':{**options,'polarity':sign}}
        digest=hashlib.sha256(json.dumps(recipe,sort_keys=True).encode()).hexdigest()[:8]
        channel=label.replace(' ','_')
        if channel.upper().startswith('CH') and channel[2:].isdigit():channel='Ch_'+channel[2:]
        stamp=time_text(load.start+options['shift']).replace(' ','_').replace(':','-')
        name=f'NDAT_{stamp}_{channel}_{digest}'
        output.append({'name':name,'rows':rows,'recipe':recipe,'points':len(rows),'rejected':len(a)-len(rows),
            'max_delta':float(np.max(delta[keep])),'start':time_text(times[0]),'end':time_text(times[-1]),
            'u_range':[float(np.min(volts)),float(np.max(volts))],'i_range':[float(np.min(amps)),float(np.max(amps))],'sign':sign})
    if include_total and len(labels)>1:
        if len(components)!=len(labels):
            raise ValueError('Не удалось рассчитать общую ВАХ: один или несколько каналов не содержат достаточно точек.')
        common=np.logical_and.reduce([c[1] for c in components])
        if common.sum()<2:raise ValueError('Недостаточно общих точек всех каналов для общей ВАХ.')
        times=a[common,0]
        total=np.sum([c[3][common] for c in components],axis=0)
        amps=a[common,1]*float(options['current_sign'])
        recipe={'voltage':voltage.path,'load':load.path,'channels':labels,'signs':[c[2] for c in components],'options':options,'total':True}
        digest=hashlib.sha256(json.dumps(recipe,sort_keys=True).encode()).hexdigest()[:8]
        stamp=time_text(load.start+options['shift']).replace(' ','_').replace(':','-')
        output.append({'name':f'NDAT_{stamp}_total_{digest}','rows':np.c_[times-times[0],total,-amps].tolist(),
            'recipe':recipe,'points':len(times),'rejected':len(a)-len(times),'max_delta':float(np.max(delta[common])),
            'start':time_text(times[0]),'end':time_text(times[-1]),'channel':'Образец целиком'})
    return output

def restore(recipe):
    v=inspect_recording(recipe['voltage']);a=inspect_recording(recipe['load'])
    if recipe.get('total'):
        opts={**recipe['options'],'channel_signs':dict(zip(recipe['channels'],recipe['signs']))}
        results=combine(v,a,recipe['channels'],opts,include_total=True)
        return results[-1]['rows']
    results=combine(v,a,[recipe['channel']],recipe['options'])
    if not results:raise ValueError('Нет совпадающих точек в паре NDAT.')
    return results[0]['rows']

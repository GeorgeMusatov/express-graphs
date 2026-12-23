"""Shared sample naming, persistent colours and minor tick locators."""
import re,colorsys
from pathlib import Path
import numpy as np
from matplotlib import colormaps
from matplotlib.colors import to_hex,to_rgb
from matplotlib.ticker import AutoMinorLocator,LogLocator,NullLocator,NullFormatter,MultipleLocator,AutoLocator,Locator

class DecadeLocator(Locator):
    def __init__(self,step):self.step=step
    def __call__(self):
        lo,hi=sorted(self.axis.get_view_interval())
        if lo<=0:return []
        return 10.**np.arange(np.floor(np.log10(lo)/self.step)*self.step,np.ceil(np.log10(hi)/self.step)*self.step+self.step*.5,self.step)

def major_ticks(axis,coordinate,step):
    target=axis.xaxis if coordinate=='x' else axis.yaxis
    scale=axis.get_xscale() if coordinate=='x' else axis.get_yscale()
    locator=(LogLocator(base=10) if scale=='log' else AutoLocator()) if step is None else DecadeLocator(step) if scale=='log' else MultipleLocator(step)
    target.set_major_locator(locator)
    if not hasattr(axis,'_major_steps'):axis._major_steps={}
    axis._major_steps[coordinate]=step

def sample_name(name,source_path=None):
    if source_path and not name.startswith('NDAT_'):
        folder=Path(source_path).parent.name
        if folder:return folder
    parts=Path(name).stem.split('_')
    return name if name.startswith('NDAT_') else parts[1] if len(parts)>2 and parts[1] else Path(name).stem

def sample_key(name,source_path=None):
    label=sample_name(name,source_path)
    return 'EDF-folder:'+label if source_path and not name.startswith('NDAT_') else label

def legend_name(name,source_path=None):
    stem=Path(source_path or name).stem;parts=Path(name).stem.split('_')
    channel=re.search(r'(?:^|[_\s-])Ch[_\s-]*(\d+)(?=\D|$)',stem,re.IGNORECASE)
    if name.startswith('NDAT_') and len(parts)>2:
        return 'ВАХ NDAT '+('Ch'+str(int(channel[1])) if channel else '')
    return sample_name(name,source_path)+(' Ch'+str(int(channel[1])) if channel else '')

PALETTE=['#0057B8','#B84400','#00723D','#A52030','#7030A0','#006B73',
    '#874611','#A60073','#344E75','#596100','#542B6F','#00605A',
    '#8B2454','#4B570A','#3B4494','#994722','#456156','#674E94',
    '#294D52','#754354']

def contrast_white(color):
    rgb=np.array(to_rgb(color));linear=np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
    return 1.05/(float(linear@[.2126,.7152,.0722])+.05)

def readable_color(color):
    rgb=np.array(to_rgb(color))
    while contrast_white(to_hex(rgb))<4.5:rgb*=.94
    return to_hex(rgb)

def next_color(mapping):
    n=len(mapping);used={c.lower() for c in mapping.values()}
    while True:
        candidate=readable_color(PALETTE[n] if n<len(PALETTE) else colorsys.hls_to_rgb((n*.61803398875)%1,.33+(n%3)*.035,.76))
        if candidate not in used:return candidate
        n+=1

def folder_color(app,name):
    key=sample_key(name,app.source_paths.get(name))
    if key not in app.sample_colors:app.sample_colors[key]=next_color(app.sample_colors)
    app.sample_colors[key]=readable_color(app.sample_colors[key])
    return app.sample_colors[key]

def sample_color(app,name):
    """One colour per file; secondary quantities retain its colour and use dashes."""
    path=app.source_paths.get(name)
    key='curve:'+str(Path(path).resolve()).casefold() if path and not name.startswith('NDAT_') else 'curve:'+name
    if key not in app.curve_colors:app.curve_colors[key]=next_color(app.curve_colors)
    return app.curve_colors[key]

def folder_tag(app,table,name):
    color=folder_color(app,name);tag='folder:'+color
    table.tag_configure(tag,foreground=color)
    return tag

def minor_ticks(axis,coordinate,count):
    target=axis.xaxis if coordinate=='x' else axis.yaxis
    scale=axis.get_xscale() if coordinate=='x' else axis.get_yscale()
    if not count:locator=NullLocator()
    elif scale=='log':
        subs=np.arange(2,10) if count==8 else np.geomspace(1,10,count+2)[1:-1]
        locator=LogLocator(base=10,subs=subs,numticks=1000)
    else:locator=AutoMinorLocator(count+1)
    target.set_minor_locator(locator);target.set_minor_formatter(NullFormatter())
    axis.tick_params(axis=coordinate,which='minor',length=3.5,width=.8)
    if not hasattr(axis,'_minor_counts'):axis._minor_counts={}
    axis._minor_counts[coordinate]=count

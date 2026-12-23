"""Fitting subprocess protocol using private temporary files, no Windows handles."""
import json,os,queue,subprocess,sys,tempfile
from pathlib import Path

class FileCancel:
    def __init__(self,path):self.path=Path(path)
    def is_set(self):return self.path.exists()

def run_file_job(directory):
    folder=Path(directory)
    with (folder/'worker.log').open('a',encoding='utf-8',buffering=1) as log:
        sys.stderr=log;sys.stdout=log
        with (folder/'events.jsonl').open('a',encoding='utf-8',buffering=1) as stream:
            def emit(event):stream.write(json.dumps(event,ensure_ascii=False)+'\n');stream.flush()
            try:
                from impedance_fit import fit_spectrum,fit_auto,Cancelled
                request=json.loads((folder/'request.json').read_text(encoding='utf-8'))
                cancel=FileCancel(folder/'cancel');settings=request['settings'];auto=request['auto']
                for index,name,rows,excluded,*overrides in request['jobs']:
                    if cancel.is_set():break
                    emit(('status',f'Подбор: {name}'))
                    try:
                        if not rows:raise ValueError('Все точки исключены. Верните точки перед расчётом.')
                        options={**settings,**(overrides[0] if overrides else {})}
                        stage=options.pop('stage',None)
                        if auto:
                            result=fit_auto(rows,cancel=cancel,**options,
                                progress=lambda hz:emit(('status',f'Повторный фит до {hz:g} Гц · {name}')))
                        else:
                            result=fit_spectrum(rows,cancel=cancel,**options)
                        result['excluded_points']=excluded;result['run_mode']='auto' if auto else stage or 'manual'
                        emit(('result',index,result))
                    except Cancelled:break
                    except Exception as exc:emit(('error',index,str(exc)))
            except Exception as exc:
                import traceback
                log.write(traceback.format_exc());emit(('fatal',str(exc)))
            finally:emit(('done',))
    sys.stdout=sys.__stdout__;sys.stderr=sys.__stderr__

class FileFitJob:
    def __init__(self,jobs,settings,auto,executable=None):
        self.temp=tempfile.TemporaryDirectory(prefix='express_fit_');self.folder=Path(self.temp.name);self.offset=0
        (self.folder/'request.json').write_text(json.dumps({'jobs':jobs,'settings':settings,'auto':auto}),encoding='utf-8')
        if executable is not None:command=[str(executable),'--fit-worker',str(self.folder)]
        elif getattr(sys,'frozen',False):command=[sys.executable,'--fit-worker',str(self.folder)]
        else:command=[sys.executable,str(Path(__file__).with_name('edf_graphs.py')),'--fit-worker',str(self.folder)]
        self.process=subprocess.Popen(command,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    @property
    def exitcode(self):return self.process.poll()
    def is_alive(self):return self.process.poll() is None
    def join(self,timeout=None):
        try:self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:pass
    def request_cancel(self):
        if self.folder.is_dir():(self.folder/'cancel').touch()
    def get_nowait(self):
        path=self.folder/'events.jsonl'
        if not path.exists():raise queue.Empty
        with path.open('rb') as stream:
            stream.seek(self.offset);line=stream.readline()
            if not line.endswith(b'\n'):raise queue.Empty
            self.offset=stream.tell()
        return json.loads(line.decode('utf-8'))
    def terminate(self):
        if not self.is_alive():return
        if os.name=='nt':
            subprocess.run(['taskkill','/PID',str(self.process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,timeout=4)
        else:self.process.terminate()
        self.join(timeout=2)
    def cleanup(self):
        if self.is_alive():self.request_cancel();self.terminate()
        self.temp.cleanup()

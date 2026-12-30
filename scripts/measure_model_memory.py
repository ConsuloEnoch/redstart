"""仅生成合成图片，量测已有 GPU worker 的 Windows RAM（不下载/上传史料）。"""
import ctypes,json,os,tempfile,subprocess
from ctypes import wintypes
from pathlib import Path
import pymupdf
from src.processing import default_profile,create_vision_pool,close_vision_pool
from src.runtime_paths import temp_dir

class Counters(ctypes.Structure):
    _fields_=[('cb',wintypes.DWORD),('faults',wintypes.DWORD)]+[(name,ctypes.c_size_t) for name in ('peak','working','quota_peak','quota','nonpaged_peak','nonpaged','pagefile','peak_pagefile','private')]
def memory(pid):
    kernel=ctypes.windll.kernel32;kernel.OpenProcess.restype=wintypes.HANDLE;kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenProcess(0x410,False,pid);data=Counters();data.cb=ctypes.sizeof(data)
    query=ctypes.windll.psapi.GetProcessMemoryInfo;query.argtypes=[wintypes.HANDLE,ctypes.POINTER(Counters),wintypes.DWORD];query.restype=wintypes.BOOL
    try:
        if not handle or not query(handle,ctypes.byref(data),data.cb):return {'pid':pid,'unavailable':True}
        return {'pid':pid,'working_mib':round(data.working/1024**2,1),'peak_working_mib':round(data.peak/1024**2,1),'private_mib':round(data.private/1024**2,1)}
    finally:
        if handle:kernel.CloseHandle(handle)
def process_tree(pid):
    # venv 的 Windows python.exe 可是小型 launcher，模型实际驻留在其子进程。
    result=subprocess.run(['powershell.exe','-NoProfile','-Command','Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId | ConvertTo-Json -Compress'],capture_output=True,text=True,creationflags=subprocess.CREATE_NO_WINDOW,check=True)
    entries=json.loads(result.stdout);ids={pid}
    while True:
        more={entry['ProcessId'] for entry in entries if entry['ParentProcessId'] in ids}
        if more<=ids:break
        ids|=more
    values=[memory(id) for id in ids]
    return {'root_pid':pid,'processes':values,'working_mib':round(sum(value.get('working_mib',0) for value in values),1),'private_mib':round(sum(value.get('private_mib',0) for value in values),1)}
def main():
    if os.name!='nt':raise SystemExit('该量测脚本使用 Windows 进程内存 API。')
    with tempfile.TemporaryDirectory(dir=temp_dir(),prefix='memory-synthetic-') as folder:
        image=Path(folder)/'sample.png';doc=pymupdf.open();page=doc.new_page(width=700,height=250);page.insert_text((30,100),'合成 GPU 内存验收',fontname='china-s',fontsize=34);page.get_pixmap(dpi=160).save(image);doc.close()
        for instances in (1,2):
            p=default_profile();p['workers']=2;p['local_instances']=instances;p['vision']['device']='gpu';pool=[]
            try:
                pool=create_vision_pool(p);owned={id(worker):worker for worker in pool}.values()
                for worker in owned:worker.ocr_image(str(image))
                print(json.dumps({'requested_concurrency':2,'independent_instances':instances,'ram':[process_tree(worker._proc.pid) for worker in owned]},ensure_ascii=False),flush=True)
            finally:close_vision_pool(pool)
if __name__=='__main__':main()

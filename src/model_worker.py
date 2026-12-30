"""本地视觉／嵌入 worker 的版本化 JSONL 入口，stdout 仅协议。"""
import json
import os
import sys
from .processing import create_raw_vision, create_raw_embedder, validate_profile, model_fingerprint, ModelError

def main():
    wire=os.fdopen(os.dup(sys.stdout.fileno()),'w',encoding='utf-8',buffering=1)
    os.dup2(sys.stderr.fileno(),sys.stdout.fileno());sys.stdout=sys.stderr
    engine=None;role=None
    for line in sys.stdin:
        rid=None
        try:
            if len(line.encode('utf-8'))>4*1024**2:raise ModelError('worker 请求超限。')
            req=json.loads(line);rid=req.get('id')
            if req.get('v')!=1:raise ModelError('worker 协议版本不兼容。')
            op=req.get('op')
            if op=='init' and engine is None:
                role=req['role'];s=req['settings']
                if role not in {'vision','embedding'}:raise ModelError('worker 角色无效。')
                s=validate_profile({'id':'worker','name':'worker',role:s})[role]
                if role=='vision':engine=create_raw_vision({'vision':s},worker=False)
                elif role=='embedding':engine=create_raw_embedder(s,worker=False)
                else:raise ModelError('worker 角色无效。')
                result={'engine':getattr(engine,'name',s['adapter']+':'+s['model']),'device':getattr(engine,'device','cpu'),
                        'capabilities':engine.capabilities.to_dict(),'diagnostics':getattr(engine,'diagnostics',{}),
                        'max_tokens':getattr(engine,'max_tokens',s.get('max_tokens')),
                        'prompt_bytes':getattr(engine,'prompt_bytes',{}),
                        'weight_fingerprint':model_fingerprint(getattr(engine,'model_dir',None))}
            elif op=='ocr' and role=='vision':
                page=engine.ocr_image(req['path']);result=page.to_dict()
            elif op=='embed' and role=='embedding':
                result={'vectors':engine.raw(req['texts'],query=req.get('query',False)).tolist()}
            elif op=='shutdown':
                wire.write(json.dumps({'v':1,'id':rid,'ok':True,'result':{}})+'\n');break
            else:raise ModelError('worker 方法或生命周期无效。')
            wire.write(json.dumps({'v':1,'id':rid,'ok':True,'result':result},ensure_ascii=False)+'\n')
        except ModelError as exc:wire.write(json.dumps({'v':1,'id':rid,'ok':False,'error':str(exc)},ensure_ascii=False)+'\n')
        except Exception as exc:wire.write(json.dumps({'v':1,'id':rid,'ok':False,'error':f'本地模型失败（{type(exc).__name__}），请检查环境／模型配置。'},ensure_ascii=False)+'\n')
        wire.flush()
    if engine and hasattr(engine,'close'):engine.close()
    return 0

if __name__=='__main__':raise SystemExit(main())

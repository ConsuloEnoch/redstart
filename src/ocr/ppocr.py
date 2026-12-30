"""PaddleOCR 引擎（默认，CPU 可跑，繁体模型）。

延迟导入 paddleocr：未安装时其余模块与测试不受影响。
兼容 PaddleOCR 2.x / 3.x 两代 API 的返回结构。

Windows 注意：Paddle C++ 推理库无法打开含非 ASCII 字符（如中文用户名）路径下的
模型文件，会在 create_predictor 阶段报 "parse empty input" JSON 错误。
若检测到用户 home 目录非纯 ASCII，自动把 PADDLE_PDX_CACHE_HOME 重定向到
代码根目录下的 .paddlex-cache（ASCII 路径）以规避此问题。
"""
from __future__ import annotations

import os
import threading
import importlib.metadata
import json
from pathlib import Path

from .base import PageResult
from ..model_access.contracts import Capabilities, ModelError
from ..model_access.normalizers import normalize_result


def _ensure_ascii_paddlex_cache() -> None:
    """确保 PaddleOCR 模型缓存落在纯 ASCII 路径下。

    若用户已显式设置 PADDLE_PDX_CACHE_HOME，则尊重不动；
    否则当默认 home 目录含非 ASCII 字符时，重定向到代码根下的 .paddlex-cache。
    必须在 import paddleocr/paddlex 之前调用（paddlex.utils.cache 在导入时即读取此变量）。
    """
    if os.environ.get("PADDLE_PDX_CACHE_HOME"):
        return
    from ..runtime_paths import cache_dir
    cache = cache_dir("paddlex")
    os.environ["PADDLE_PDX_CACHE_HOME"] = str(cache)


def _detect_device() -> str:
    """检测可用设备：CUDA 可用返回 "gpu"，否则 "cpu"。

    paddle 未安装 / 导入异常 / 无 GPU 一律回退 "cpu"，保证无 GPU 环境可跑。
    """
    try:
        import paddle

        if paddle.device.is_compiled_with_cuda() and paddle.device.cuda.device_count() > 0:
            return "gpu"
    except Exception:
        pass
    return "cpu"


class PPOcrEngine:
    name = "ppocr"
    capabilities = Capabilities(parse_image=True, blocks=True, thread_safe=True)

    def __init__(self, lang: str = "chinese_cht", enable_mkldnn: bool = False,
                 device: str = "auto", model_dirs: dict | None = None,cpu_threads:int=2,det_limit_side_len:int|None=None,
                 model_names:dict|None=None,model:str='ppocr',options:dict|None=None,offline:bool=True):
        # device：auto（自动检测，默认）/ gpu / cpu。
        # 显式 GPU 不可用时失败，不静默回退。
        self._lock=threading.Lock()
        if device == "auto":
            resolved = _detect_device()
        elif device in ("gpu", "cpu"):
            resolved = device
            if device == "gpu" and _detect_device() != "gpu":
                raise RuntimeError('显式 GPU 请求不可用；请检查现有 Paddle CUDA 环境或选择 auto。')
        else:
            raise ValueError(f"device 仅支持 auto/gpu/cpu，收到: {device}")
        self.device = resolved
        # PaddleOCR 3.x：繁体 = "chinese_cht"，简体 = "ch"，PP-OCRv6 默认支持
        _ensure_ascii_paddlex_cache()  # 必须在导入 paddleocr 前设置
        if offline:os.environ['PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK']='True'
        try:
            import paddleocr
            from paddleocr import PaddleOCR
        except ImportError:raise ModelError('该 Python 环境缺少 paddleocr／paddle，请安装兼容 OCR 运行依赖。') from None
        options=dict(options or {});model_dirs=dict(model_dirs or {});model_names=dict(model_names or {})
        if model in {'PP-OCRv3','PP-OCRv4','PP-OCRv5','PP-OCRv6'}:
            options.setdefault('ocr_version',model)
        elif model!='ppocr' and not model_names and not model_dirs:
            raise ModelError('PaddleOCR 自定义模型须提供检测／识别 model_name 或 model_dir；model 字段不会被忽略。')
        if options.get('use_doc_orientation_classify') or options.get('use_doc_unwarping'):
            raise ModelError('当前结构坐标对应原始页，方向分类／矫正须关闭；变换页坐标需要另设适配器。')
        try:version=importlib.metadata.version('paddleocr')
        except importlib.metadata.PackageNotFoundError:version=str(getattr(paddleocr,'__version__','3'))
        self._api='v2' if version.split('.')[0]=='2' else 'v3'
        if offline:
            # Resolve SDK default names without constructing a pipeline, then
            # pass existing directories explicitly so no missing weight fetches.
            if options.get('use_textline_orientation'):
                raise ModelError('当前离线 OCR 未登记行方向分类权重，请关闭 use_textline_orientation。')
            if self._api=='v3' and any(prefix+'_model_name' not in model_names and prefix+'_model_dir' not in model_dirs for prefix in ('det','rec')):
                resolver=getattr(PaddleOCR,'_get_ocr_model_names',None)
                if resolver:
                    det,rec=resolver(object.__new__(PaddleOCR),lang,options.get('ocr_version'))
                    for prefix,name in (('det',det),('rec',rec)):
                        if prefix+'_model_name' not in model_names and prefix+'_model_dir' not in model_dirs:model_names[prefix+'_model_name']=name
            root=Path(os.environ['PADDLE_PDX_CACHE_HOME'])/'official_models'
            for prefix in ('det','rec'):
                key=prefix+'_model_dir'
                if key not in model_dirs:
                    name=model_names.get(prefix+'_model_name')
                    if name and (root/name).is_dir():model_dirs[key]=str(root/name)
                    else:raise ModelError('离线 PaddleOCR 缺少完整已有检测／识别权重目录，请配置 det_model_dir／rec_model_dir。')
        for key,value in model_dirs.items():
            if not Path(value).is_dir():raise ModelError(f'{key} 指定的模型目录不存在。')

        # enable_mkldnn 默认 False：Paddle 3.3.x 的 PIR+oneDNN 在 CPU 上存在
        # "ConvertPirAttribute2RuntimeAttribute not support ArrayAttribute<DoubleAttribute>"
        # 的未实现错误，关闭 mkldnn 走纯 paddle 执行器可规避（速度略慢但可用）。
        if self._api=='v3':
            # PaddleOCR 3.x：关闭文档方向分类/矫正/行方向（史料扫描件通常规整，关掉提速）；
            # device 参数透传给 PaddleX（"gpu" / "cpu"），GPU 版 paddle 走 CUDA 推理
            self._ocr = PaddleOCR(
                lang=lang,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=options.get('use_textline_orientation',False),
                enable_mkldnn=options.get('enable_mkldnn',enable_mkldnn),
                device=resolved,
                cpu_threads=cpu_threads,
                **({'text_det_limit_side_len':det_limit_side_len} if det_limit_side_len else {}),
                **{({'det_model_dir':'text_detection_model_dir','rec_model_dir':'text_recognition_model_dir'}[key]):value for key,value in (model_dirs or {}).items()},
                **{({'det_model_name':'text_detection_model_name','rec_model_name':'text_recognition_model_name'}[key]):value for key,value in model_names.items()},
                **{key:value for key,value in options.items() if key in {'ocr_version','text_recognition_batch_size','text_rec_score_thresh'}},
            )
        else:
            # PaddleOCR 2.x：lang 用 "ch_tra"，无 enable_mkldnn/device 参数，用 use_gpu
            if model_names or options.get('ocr_version') or options.get('use_textline_orientation') or options.get('enable_mkldnn') or any(key in options for key in ('text_recognition_batch_size','text_rec_score_thresh')):
                raise ModelError('当前 PaddleOCR 2.x 不支持所填 3.x 模型名称／版本／方向参数，请升级环境或使用兼容参数。')
            self._ocr = PaddleOCR(use_angle_cls=False, lang='ch_tra' if lang=='chinese_cht' else lang, show_log=False,
                                  use_gpu=(resolved == "gpu"),cpu_threads=cpu_threads,
                                  **model_dirs,**({'det_limit_side_len':det_limit_side_len} if det_limit_side_len else {}))
        self.name = f"ppocr-{self._api}-{lang}-{resolved}"
        self.diagnostics={'sdk':{'paddleocr':version},'device':resolved,'model_names':model_names,'model_dirs':model_dirs,'offline':offline}

    def ocr_image(self, image_path: str) -> PageResult:
        with self._lock:return self._ocr_image(image_path)

    def _ocr_image(self, image_path: str) -> PageResult:
        size=_image_size(image_path)
        if self._api == "v3":
            results = self._ocr.predict(image_path)
            texts, scores, blocks = [], [], []
            for res in results or []:
                data = getattr(res, "json", None)
                payload = data() if callable(data) else data if isinstance(data,dict) else res
                if isinstance(payload,str):payload=json.loads(payload)
                if isinstance(payload, dict):
                    inner = payload.get("res", payload)
                    found=inner.get('rec_texts',[]);confidence=inner.get('rec_scores',[]);polygons=inner.get('rec_polys',[])
                    for index,text in enumerate(found):
                        score=float(confidence[index]) if index<len(confidence) else None
                        texts.append(text)
                        if score is not None:scores.append(score)
                        block={'type':'text','text':text,'conf':score,'coordinate_system':'pixels','source':{'engine':self.name,'block_index':len(blocks)}}
                        if index<len(polygons):
                            polygon=polygons[index];block['polygon']=polygon.tolist() if callable(getattr(polygon,'tolist',None)) else polygon
                        blocks.append(block)
            return normalize_result(PageResult(text="\n".join(texts),conf=_avg(scores),blocks=blocks,engine=self.name,page_size=size,metadata={'sdk':'paddleocr','api':self._api}),engine=self.name)
        # v2
        raw = self._ocr.ocr(image_path, cls=False)
        texts, scores, blocks = [], [], []
        for block in raw or []:
            for line in block or []:
                try:
                    texts.append(line[1][0])
                    scores.append(float(line[1][1]))
                    blocks.append({'type':'text','text':str(line[1][0]),'conf':float(line[1][1]),'polygon':line[0],'coordinate_system':'pixels','source':{'engine':self.name,'block_index':len(blocks)}})
                except (IndexError, TypeError):
                    continue
        return normalize_result(PageResult(text="\n".join(texts),conf=_avg(scores),blocks=blocks,engine=self.name,page_size=size,metadata={'sdk':'paddleocr','api':self._api}),engine=self.name)

    def close(self):
        with self._lock:self._ocr=None


def _avg(scores: list[float]) -> float:
    return round(sum(scores) / len(scores), 4) if scores else None


def _image_size(path):
    import pymupdf
    try:
        image=pymupdf.Pixmap(str(path))
        return [image.width,image.height]
    except Exception:raise ModelError('无法读取原始页图片尺寸，不能归一化 OCR 坐标。') from None

"""Conservative local verification of quarantined provider empty-page echoes.

This never classifies ordinary provider text and never edits stored raw output.
Sparse white pixels alone are insufficient: any text layer, interior stroke or
nontrivial component keeps the page quarantined for an explicit retry/review.
"""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pymupdf

from ..ocr.pdf import PDF_IO_LOCK
from .contracts import ParseResult


def _blank_raster(gray):
    if gray.ndim!=2 or min(gray.shape)<100 or gray.size>16_000_000:return False
    height,width=gray.shape
    background=float(np.percentile(gray,95))
    if background<250 or float(gray.mean())<250:return False
    ink=gray<min(248,background-8)
    if int(ink.sum())>gray.size*.003:return False
    points=set(zip(*np.nonzero(ink)))
    specks=0
    while points:
        start=points.pop();stack=[start];component=[start]
        while stack:
            y,x=stack.pop()
            for dy,dx in ((-1,-1),(-1,0),(-1,1),(0,-1),(0,1),(1,-1),(1,0),(1,1)):
                neighbor=(y+dy,x+dx)
                if neighbor in points:points.remove(neighbor);stack.append(neighbor);component.append(neighbor)
        ys,xs=zip(*component);left,right,top,bottom=min(xs),max(xs),min(ys),max(ys)
        w,h=right-left+1,bottom-top+1
        # A few tiny isolated dust flecks are accepted. Small glyphs, faint text,
        # diagrams and stamps have larger connected strokes and fail closed.
        if len(component)<=8 and w<=4 and h<=4:
            specks+=len(component)
            if specks>32:return False
            continue
        edge=left<=2 or top<=2 or right>=width-3 or bottom>=height-3
        straight_edge_line=edge and (w<=5 and h>=max(25,w*6) or h<=5 and w>=max(25,h*6))
        if not straight_edge_line:return False
    return True


def source_is_blank(source,page):
    """Fail closed for unsupported, changed, oversized or unreadable sources."""
    if type(page) is not int or page<1:return False
    try:
        with PDF_IO_LOCK,pymupdf.open(str(Path(source))) as document:
            if page>document.page_count:return False
            target=document[page-1]
            if target.get_text().strip():return False
            scale=180/72
            if target.rect.width*target.rect.height*scale*scale>16_000_000:return False
            pix=target.get_pixmap(matrix=pymupdf.Matrix(scale,scale),colorspace=pymupdf.csGRAY,alpha=False)
            gray=np.frombuffer(pix.samples,dtype=np.uint8).reshape(pix.height,pix.width)
        return _blank_raster(gray)
    except Exception:return False


def resolve_blank_echo(result:ParseResult,source,page)->ParseResult:
    issue=result.metadata.get('quality_issue') or {}
    if result.status!='error' or issue.get('code')!='provider_prompt_echo' or not source_is_blank(source,page):return result
    metadata=copy.deepcopy(result.metadata)
    metadata['quality_issue']={**issue,'action':'confirmed_blank'}
    metadata['blank_verification']={'method':'local_sparse_components_v1','source_page':page,'raw_output_preserved':True}
    return ParseResult('',blocks=[],engine=result.engine,source=result.source,page_size=result.page_size,metadata=metadata)

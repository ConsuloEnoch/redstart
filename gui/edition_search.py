"""Evaluate the existing search grammar against one edition per document at a time."""
from collections import defaultdict
import json
from src.edition_scope import read_scope
from src import catalogue_fields
from src.catalogue_service import publication_rows
from .catalogue_query import execute, hydrated_metadata, preview
from .catalogue_service import basic_metadata, bounded, positive_terms, validate
from .search_analysis import analyze_document


class EditionAnalysis:
    def __init__(self, conn, query, check):
        self.conn,self.query,self.check=conn,query,check
        self.items={}

    def get(self,doc):
        key=doc["id"]
        if key not in self.items:
            self.items[key]=analyze_document(self.conn,self.query,key,check=self.check)[0]
        return self.items[key]


def catalogue(conn, query, scope, offset, limit, sort, descending, *, ids_only=False, check=lambda:None):
    source=query["textSource"]
    if source not in ("ocr","manual"):
        raise ValueError("正文版本筛选无效")
    rows=validate(query,scope,offset,limit,sort)
    docs=basic_metadata(conn,scope)
    groups=[]
    by_doc=defaultdict(list)
    for v in conn.execute("""SELECT * FROM document_versions WHERE kind=? AND
            (? IS NULL OR document_id IN(SELECT value FROM json_each(?))) ORDER BY document_id,id""",
                          (source,None if scope is None else 1,json.dumps(scope or []))):
        did=v["document_id"]
        n=len(by_doc[did])
        by_doc[did].append(v)
        if n==len(groups):groups.append({})
        groups[n][did]=v
    without={did:-1 for did in docs if did not in by_doc}
    if without or not groups:groups.append({did:None for did in without})
    matches=defaultdict(list)
    publication={}
    scores={}
    local={**query,"textSource":"adopted"}
    def pages(v):
        return len(v["pages"])
    for group in groups:
        check()
        if not group:continue
        read_scope(conn,{did:v["id"] if v else -1 for did,v in group.items()})
        analysis=EditionAnalysis(conn,local,check)
        found=execute(conn,local,list(group),sort="id",analysis=analysis,ids_only="metrics",check_cancel=check)
        if not found:continue
        publication.update(found["publication"])
        for did in found["ids"]:
            v=group[did]
            bundle=matches[did]
            if v and found["counts"].get(did,0):
                summary=analysis.get(docs[did])
                numbers=summary["pages"]
                if numbers:
                    first=conn.execute("SELECT uuid,head_revision_id FROM pages WHERE version_id=? AND page_no=?",(v["id"],numbers[0])).fetchone()
                    bundle.append({"version":v["version_uuid"],"name":v["name"],"adopted":bool(v["is_adopted"]),
                                   "pages":numbers,"count":summary["count"],"firstPage":first[0],"revision":first[1],
                                   "firstLocation":summary["firstLocations"].get(str(numbers[0]))})
            score=found["scores"].get(did)
            if score is not None:scores[did]=min(score,scores.get(did,score))
    read_scope(conn)
    summary={did:(max(map(pages,items),default=0),max((r["count"] for r in items),default=0)) for did,items in matches.items()}
    if sort in ("hits","occurrences","relevance"):
        slot=0 if sort=="hits" else 1
        ids=sorted(sorted(matches),key=lambda did: scores.get(did,0) if sort=="relevance" else summary[did][slot],reverse=descending)
    else:
        ids=execute(conn,{},list(matches),sort=sort,descending=descending,ids_only=True,check_cancel=check)
    if ids_only:return ids
    shown=ids[offset:offset+limit]; data=hydrated_metadata(conn,shown,check_cancel=check)
    custom=catalogue_fields.document_values(conn,shown,brief=True)
    hits={}
    for did in shown:
        items=matches[did]
        items.sort(key=lambda v:(-(v["count"] if sort=="occurrences" else pages(v)),not v["adopted"],v["version"]))
        first=items[0] if items else None
        info=[]
        for v in items:
            info.append({**{k:value for k,value in v.items() if k!="pages"},"hitPages":pages(v)})
        previews=[]
        if first:
            vid=conn.execute("SELECT id FROM document_versions WHERE version_uuid=?",(first["version"],)).fetchone()[0]
            read_scope(conn,{did:vid})
            # The first stable string belongs to the selected edition.
            page=conn.execute("SELECT ocr_text FROM pages WHERE uuid=?",(first["firstPage"],)).fetchone()
            previews=[preview(page[0] or "",positive_terms(rows),first["pages"][0],None,location=first["firstLocation"])]
        data[did]=dict(data[did],entryOrigin=docs[did]["entryOrigin"],customValues=custom.get(did,{}),
                       versionHits=info,highestPages=summary[did][0],highestOccurrences=summary[did][1])
        hits[str(did)]={"pages":first["pages"][:1] if first else [],"labels":{},"snippet":previews[0]["snippet"] if previews else "",
                        "segments":previews[0]["segments"] if previews else [],"previews":previews}
    read_scope(conn)
    from .catalogue_query import catalogue_options
    return bounded({"ids":ids,"rows":[data[did] for did in shown],"hits":hits,"total":len(ids),
                    "totalHits":sum(s[0] for s in summary.values()),"editionOccurrences":sum(s[1] for s in summary.values()),
                    "publication":publication_rows(publication.values()),**catalogue_options(conn,scope)})

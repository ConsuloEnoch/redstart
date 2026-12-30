import{expect,it}from'vitest'
import{vectorCoverageState,vectorCoverageDescription,vectorizationNeeded,sortDocuments,demoDocuments}from'./catalogue'
it('shows partial source coverage even before a whole page has a vector',()=>{
 expect(vectorCoverageState({pages:2,ocrDone:2,vectorDone:0,vectorPartial:1})).toEqual({tone:'warn',label:'部分覆盖'})
 expect(vectorCoverageState({pages:2,ocrDone:2,vectorDone:2,vectorPartial:0})).toEqual({tone:'ok',label:'已完成'})
 expect(vectorCoverageState({pages:2,ocrDone:2,vectorDone:0})).toEqual({tone:'muted',label:'未完成'})
})
it('counts only nonempty OCR-completed pages and explains skipped blank pages',()=>{
 const doc={pages:6,ocrDone:6,vectorDone:4,vectorPartial:0,vectorEligible:4,vectorSkipped:2,vectorComplete:true}
 expect(vectorCoverageState(doc)).toEqual({tone:'ok',label:'已完成'})
 expect(vectorCoverageDescription(doc)).toContain('4 / 4 正文页')
 expect(vectorCoverageDescription(doc)).toContain('跳过 2 空白页，无需向量化')
 expect(vectorizationNeeded(doc)).toBe(false)
})
it('distinguishes all-blank finished documents from unparsed documents',()=>{
 const blank={pages:2,ocrDone:2,vectorDone:0,vectorEligible:0,vectorSkipped:2,vectorComplete:true}
 expect(vectorCoverageState(blank)).toEqual({tone:'muted',label:'不需向量化'})
 expect(vectorCoverageDescription(blank)).toContain('2 页均无正文')
 expect(vectorizationNeeded(blank)).toBe(false)
 const unparsed={...blank,ocrDone:0,vectorSkipped:0,vectorComplete:false}
 expect(vectorCoverageState(unparsed)).toEqual({tone:'muted',label:'未完成'})
 expect(vectorizationNeeded(unparsed)).toBe(true)
 expect(vectorCoverageDescription(unparsed)).toContain('2 页尚未完成 OCR')
})
it('does not mark a partly indexed source complete and sorts new coverage consistently',()=>{
 const pending={...demoDocuments[0]!,id:1,pages:3,ocrDone:3,vectorDone:1,vectorPartial:1,vectorEligible:2,vectorSkipped:1,vectorComplete:false}
 const finished={...pending,id:2,vectorDone:2,vectorPartial:0,vectorComplete:true}
 expect(vectorCoverageState(pending)).toEqual({tone:'warn',label:'部分覆盖'})
 expect(vectorizationNeeded(pending)).toBe(true)
 expect(vectorCoverageDescription(pending)).toContain('另有 1 正文页部分覆盖')
 expect(sortDocuments([pending,finished],'vector',true).map(doc=>doc.id)).toEqual([2,1])
})

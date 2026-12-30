import { expect, it } from 'vitest'
import { adjacentHitPage, readSearchContext } from './hitNavigation'
import { emptyQuery } from './catalogue'
import type { PanelTab } from './panels'
it('steps to adjacent matching pages without wrapping or inventing hits',()=>{
  expect(adjacentHitPage([1,3,7],3,1)).toBe(7);expect(adjacentHitPage([1,3,7],3,-1)).toBe(1)
  expect(adjacentHitPage([1,3,7],2,1)).toBe(3);expect(adjacentHitPage([1,3,7],7,1)).toBeNull();expect(adjacentHitPage([1,3,7],1,-1)).toBeNull()
})
it('sanitizes persisted hit page lists and ignores malformed search snapshots',()=>{
  const tab={state:{searchContext:{version:1,query:emptyQuery(),pages:[3,1,3,0,-2,1.5]}}} as unknown as PanelTab
  expect(readSearchContext(tab)?.pages).toEqual([1,3]);(tab.state.searchContext as any).query.keyword='AND';expect(readSearchContext(tab)).toBeNull()
})

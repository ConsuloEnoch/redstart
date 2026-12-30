import { afterEach, describe, expect, it } from 'vitest'
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import { concurrencyPreference, TaskSettingsStore } from '../../electron/task-settings'

const directories:string[]=[]
async function directory(){const root=await mkdtemp(path.join(os.tmpdir(),'shiliao-task-settings-'));directories.push(root);return root}
afterEach(async()=>{for(const root of directories.splice(0))await rm(root,{recursive:true,force:true})})
describe('user task concurrency preference',()=>{
  it('persists the last serialized update across store recreation',async()=>{
    const root=await directory(),store=new TaskSettingsStore(root)
    expect(await store.load()).toEqual({mode:'auto'})
    await Promise.all([store.save({mode:'manual',limit:1}),store.save({mode:'manual',limit:4})])
    expect(await new TaskSettingsStore(root).load()).toEqual({mode:'manual',limit:4})
    await store.save({mode:'auto'})
    expect(await new TaskSettingsStore(root).load()).toEqual({mode:'auto'})
    expect(await readdir(root)).toEqual(['task-settings.v1.json'])
  })
  it('preserves invalid settings and uses auto without replaying any task',async()=>{
    const root=await directory(),raw='{"mode":"manual","limit":999}'
    await writeFile(path.join(root,'task-settings.v1.json'),raw)
    expect(await new TaskSettingsStore(root).load()).toEqual({mode:'auto'})
    const names=await readdir(root)
    expect(names).toHaveLength(1);expect(names[0]).toMatch(/^task-settings.v1.json.invalid-/)
    expect(await readFile(path.join(root,names[0]!),'utf8')).toBe(raw)
  })
  it('rejects unknown fields, nonintegers and out of range values',()=>{
    for(const value of [null,[],{mode:'auto',limit:4},{mode:'manual',limit:0},{mode:'manual',limit:5},{mode:'manual',limit:1.5},{mode:'manual',limit:'2'},{mode:'manual',limit:2,path:'arbitrary'}])expect(()=>concurrencyPreference(value)).toThrow()
  })
})

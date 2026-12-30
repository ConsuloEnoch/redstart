import path from 'node:path'
import fs from 'node:fs'
import crypto from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { FuseVersion, FuseV1Options } from '@electron/fuses'
const versionSource = fs.readFileSync(path.resolve('../src/version.py'), 'utf8')
const appVersion = versionSource.match(/^__version__\s*=\s*["'](\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?)["']/m)?.[1]
if (!appVersion) throw new Error('Cannot read product version from src/version.py')
const buildVersion = appVersion.replace(/(?:a|b|rc)(\d+)$/, '.$1')
const appIcon = fs.realpathSync('public/shiliao.ico')
const electronChecksums=JSON.parse(fs.readFileSync(path.resolve('node_modules','electron','checksums.json'),'utf8'))
function sidecarDigest(){const hash=crypto.createHash('sha256');for(const folder of ['../gui','../src','../migrations']){for(const entry of fs.readdirSync(path.resolve(folder),{recursive:true}).map(String).sort()){const file=path.resolve(folder,entry);if(/\.(py|sql)$/.test(file)&&fs.statSync(file).isFile())hash.update(entry).update(fs.readFileSync(file))}}hash.update(fs.readFileSync(path.resolve('../packaging/build_electron_sidecar.ps1')));hash.update(fs.readFileSync(path.resolve('../pyproject.toml')));hash.update(fs.readFileSync(path.resolve('../requirements/core-win-py311.txt')));return hash.digest('hex')}
export default {
  outDir: ['r2-layout','r2-layout-feedback','r2-models','r2-task-flow','r3-actions','models-v2','models-v2-compat','cloud-models','model-services-v3','model-services-v3-simple','model-services-global','model-services-diagnostics','model-services-concurrent','task-recovery','task-download','document-import','document-import-review','document-import-compact','reader-workspace'].includes(process.env.SK_ELECTRON_CHECKPOINT_OUT)?`out-${process.env.SK_ELECTRON_CHECKPOINT_OUT}`:'out',
  packagerConfig: {
    appVersion,
    buildVersion,
    asar: true,
    name: 'Redstart',
    executableName: 'Redstart',
    icon: appIcon,
    win32metadata: { CompanyName: 'ShiliaoKB', ProductName: '水渠（Redstart）', FileDescription: '水渠（Redstart）' },
    download: { cacheRoot: path.resolve('.electron-cache'), checksums: electronChecksums },
    extraResource: [appIcon, path.resolve('.sidecar', 'sidecar'), path.resolve('.sidecar', 'model-worker')],
  },
  makers: [],
  plugins: [{ name: '@electron-forge/plugin-vite', config: {
    build: [
      { entry: 'electron/main.ts', config: 'vite.main.config.ts' },
      { entry: 'electron/preload.ts', config: 'vite.preload.config.ts' },
      { entry: 'electron/wheel-zoom.ts', config: 'vite.preload.config.ts' },
    ],
    renderer: [{ name: 'main_window', config: 'vite.renderer.config.ts' }],
    concurrent: 1,
  } },{name:'@electron-forge/plugin-fuses',config:{version:FuseVersion.V1,[FuseV1Options.RunAsNode]:false,[FuseV1Options.EnableCookieEncryption]:true,[FuseV1Options.EnableNodeOptionsEnvironmentVariable]:false,[FuseV1Options.EnableNodeCliInspectArguments]:false,[FuseV1Options.EnableEmbeddedAsarIntegrityValidation]:true,[FuseV1Options.OnlyLoadAppFromAsar]:true}}],
  hooks:{prePackage:async()=>{const output=path.resolve('.sidecar','sidecar','shiliao-sidecar.exe');const worker=path.resolve('.sidecar','model-worker','src','model_worker.py');const stamp=path.resolve('.sidecar','source.sha256');const digest=sidecarDigest();if(!fs.existsSync(output)||!fs.existsSync(worker)||!fs.existsSync(stamp)||fs.readFileSync(stamp,'utf8')!==digest){const python=process.env.SK_PYTHON||path.resolve('..','.venv','Scripts','python.exe');execFileSync('powershell.exe',['-NoProfile','-ExecutionPolicy','Bypass','-File',path.resolve('..','packaging','build_electron_sidecar.ps1'),'-Python',python],{stdio:'inherit'});fs.writeFileSync(stamp,digest,'utf8')}}},
}

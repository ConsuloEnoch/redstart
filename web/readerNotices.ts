import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import type { Plugin } from 'vite'

const LICENSE_FILE_RE = /(?:^|[-_.])(licen[cs]e|copying|notice)([._-]|$)/i

function collectDirLicenses(folder: string, subfolders: string[]): Array<{ subfolder: string; filename: string; fullPath: string }> {
  const found: Array<{ subfolder: string; filename: string; fullPath: string }> = []
  for (const subfolder of subfolders) {
    const directory = path.join(folder, subfolder)
    if (!existsSync(directory)) continue
    for (const filename of readdirSync(directory).sort()) {
      if (!LICENSE_FILE_RE.test(filename)) continue
      const fullPath = path.join(directory, filename)
      if (!statSync(fullPath).isFile()) continue
      found.push({ subfolder, filename, fullPath })
    }
  }
  return found
}

function companionPackageCandidates(packageName: string): string[] {
  const candidates: string[] = []
  const nestedMarker = '/node_modules/'
  const nestedIdx = packageName.lastIndexOf(nestedMarker)
  if (nestedIdx !== -1) {
    candidates.push(packageName.slice(nestedIdx + nestedMarker.length))
  }
  const platformSuffix = packageName.match(/^(@[^/]+\/[^-]+)-(?:win32|linux|darwin)-.+$/i)
  if (platformSuffix) {
    candidates.push(platformSuffix[1]!)
  }
  return candidates
}

/** Emit licences next to the offline reader assets in both Vite and Forge. */
export function readerNotices(): Plugin {
  const root = fileURLToPath(new URL('./', import.meta.url))
  return {
    name: 'reader-distribution-notices',
    generateBundle() {
      const lock = JSON.parse(readFileSync(path.join(root, 'package-lock.json'), 'utf8'))
      const manifest: Array<{
        package: string
        version: string
        declaredLicense: string
        files: string[]
        licenseSource?: string
      }> = []
      const emittedAssets = new Set<string>()
      const emitAssetOnce = (fileName: string, source: Buffer) => {
        if (emittedAssets.has(fileName)) return
        emittedAssets.add(fileName)
        this.emitFile({ type: 'asset', fileName, source })
      }
      for (const [relative, metadata] of Object.entries<any>(lock.packages || {}).sort(([a], [b]) => a.localeCompare(b))) {
        if (!relative.startsWith('node_modules/') || metadata.dev) continue
        const folder = path.join(root, relative)
        if (!existsSync(folder)) continue
        const packageName = relative.slice('node_modules/'.length)
        const safeName = packageName.replace(/[^A-Za-z0-9._-]/g, '_')
        const files: string[] = []
        const subfolders = packageName === 'pdfjs-dist' ? ['', 'cmaps', 'standard_fonts', 'wasm'] : ['']
        let entries = collectDirLicenses(folder, subfolders)
        let licenseSource: string | undefined
        if (!entries.length) {
          for (const candidate of companionPackageCandidates(packageName)) {
            const companionDir = path.join(root, 'node_modules', candidate)
            if (!existsSync(companionDir)) continue
            const companionEntries = collectDirLicenses(companionDir, [''])
            if (companionEntries.length) {
              entries = companionEntries
              licenseSource = candidate
              break
            }
          }
        }
        for (const entry of entries) {
          const emitted = `notices/${safeName}/${entry.subfolder ? entry.subfolder + '/' : ''}${entry.filename}`
          emitAssetOnce(emitted, readFileSync(entry.fullPath))
          files.push(emitted)
        }
        const row: (typeof manifest)[number] = {
          package: packageName,
          version: metadata.version || '',
          declaredLicense: metadata.license || '',
          files,
        }
        if (licenseSource) row.licenseSource = licenseSource
        manifest.push(row)
      }
      const oflPath = path.resolve(root, '..', 'gui', 'assets', 'fonts', 'OFL.txt')
      if (existsSync(oflPath)) emitAssetOnce('notices/fonts/OFL.txt', readFileSync(oflPath))
      const uiLicense = path.resolve(root, 'src', 'components', 'ui', 'LICENSE')
      if (existsSync(uiLicense)) emitAssetOnce('notices/shadcn-vue-LICENSE.txt', readFileSync(uiLicense))
      this.emitFile({ type: 'asset', fileName: 'notices/dependencies.json', source: JSON.stringify(manifest, null, 2) + '\n' })
    },
  }
}

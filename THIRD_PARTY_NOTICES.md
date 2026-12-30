# Third-party notices

A release must include the license texts for its actual locked and bundled dependencies. This overview does not replace those texts or a final build SBOM.

## Current Electron desktop

- Electron — MIT; bundled Chromium, Node.js and other components carry their own notices. Include the notices supplied by the actual Electron distribution.
- Vue, Pinia and Vite — MIT; Lucide Vue icons — ISC. Exact frontend versions are locked in `web/package-lock.json`.
- shadcn-vue registry source — MIT; copied component licence is retained in [web/src/components/ui/LICENSE](web/src/components/ui/LICENSE), with the upstream commit and project adaptations in [component provenance](web/src/components/ui/README.md). Tailwind CSS, Reka UI, VueUse, clsx, tailwind-merge, class-variance-authority, tw-animate-css and vue-sonner carry their applicable MIT licences; retain the texts from the actual locked packages. Their presence in the interactive reference does not imply existing desktop output directories have been rebuilt.
- Reader workspace and data: dockview-vue / dockview / dockview-core 8.6.1 and @tanstack/vue-query / query-core 5.104.5 — MIT. Dockview Enterprise is not installed or bundled; its commercial licence must not be described as covered by the core packages' MIT licence.
- Markdown windowing: @tanstack/vue-virtual 3.13.52 and @tanstack/virtual-core 3.19.11 — MIT.
- Text editing: @codemirror/state 6.7.6, view 6.43.15, commands 6.11.1 and lang-markdown 6.5.2 — MIT, together with their locked Lezer / CodeMirror dependencies. Preserve each distributed package's own licence text.
- Markdown preview and source mapping: unified 11.0.5, remark-parse 11.0.0, remark-gfm 4.0.1, remark-rehype 11.1.2, rehype-sanitize 6.0.0, rehype-stringify 10.0.1, micromark 4.0.3, micromark-extension-gfm 3.0.0, micromark-util-decode-string 2.0.1 and decode-named-character-reference 1.3.0 — MIT. Transitive syntax-tree / unified packages retain their own notices. The browser preview still uses this pipeline; the JavaScript markdown-it and DOMPurify packages from the earlier research proposal are not used.
- Backend source-block analysis: markdown-it-py 4.2.0 — MIT. Already present through Rich, now a direct dependency for CommonMark paragraph/heading and table-row source positions; it does not replace the browser preview or rewrite original Markdown.
- Image interaction: @panzoom/panzoom 4.6.2 — MIT; its installed notice is MIT-License.txt.
- PDF reader: pdfjs-dist 6.4.299 — Apache License 2.0. Worker and binary assets are distributed locally. Preserve the exact package's LICENSE and the additional notices supplied with the actual assets: cmaps/LICENSE (Adobe CMaps), standard_fonts/LICENSE_FOXIT (PDFium/Foxit font notices), standard_fonts/LICENSE_LIBERATION (GPLv2 with the stated font exceptions), wasm/LICENSE_OPENJPEG (BSD 2-Clause), wasm/LICENSE_PDFJS_JBIG2 (Apache 2.0) and wasm/LICENSE_QCMS (MIT). A renderer asset import alone does not collect these licence files; the final desktop artifact must include the applicable texts separately.
- PyMuPDF / MuPDF — GNU Affero General Public License v3 or an applicable commercial Artifex license.
- Noto Sans SC and Noto Serif SC — SIL Open Font License 1.1; the bundled text and copyright lines remain in [gui/assets/fonts/OFL.txt](gui/assets/fonts/OFL.txt).
- CPython and Python dependencies, including NumPy, requests, Rich, jieba, OpenCC and tomlkit — retain their applicable licenses from the exact build environment. `jieba==0.42.1` omits its `LICENSE` file in the PyPI wheel; its upstream MIT text (`Copyright (c) 2013 Sun Junyi`, from `https://github.com/fxsjy/jieba`) is retained at [packaging/licenses/jieba-0.42.1-LICENSE.txt](packaging/licenses/jieba-0.42.1-LICENSE.txt).
- Microsoft Visual C++ Redistributable runtime DLLs (`msvcp140.dll`, `vcruntime140.dll`, `vcruntime140_1.dll`) — Microsoft-signed application-local redistributable binaries bundled into `resources/sidecar/` under Microsoft Visual Studio redistributable terms to support PyMuPDF on Windows hosts without a pre-installed VC++ Redistributable.

## Optional and historical components

- PySide6 / Qt — LGPLv3/GPLv3/commercial terms; retained for the historical Qt implementation and optional packaging profiles.
- pywebview — BSD 3-Clause; pystray — LGPLv3; WebView2 — Microsoft runtime terms. These describe the historical host, not the current Electron host.
- PaddlePaddle and PaddleOCR — Apache License 2.0 components in optional OCR environments. fastembed, ONNX Runtime and Sentence Transformers require their own component and model notices when distributed. Availability in source does not mean these components or weights are bundled in the current desktop output.

The Windows portable build uses `packaging/build_portable.ps1` and `packaging/verify_distribution.py` to collect notices, generate a CycloneDX SBOM and reject missing licence records for the enumerated npm and Python packages. The older `packaging/build_windows.ps1` pipeline has separate coverage. Verify the exact contents of each release against the [release checklist](RELEASE-CHECKLIST.md).

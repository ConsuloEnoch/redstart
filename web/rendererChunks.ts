// Web 与 Electron 使用相同的模块边界。保留动态导入，打开阅读器后再取 PDF 和编辑器。
export const rendererChunks = {
  includeDependenciesRecursively: true,
  groups: [
    // 预加载助手是首屏和异步模块的公共依赖。将它归入阅读器会把阅读器带回首屏。
    {
      name: 'helpers',
      priority: 12,
      test: (id: string) => id.startsWith('\0') && id.includes('vite'),
    },
    { name: 'vue', priority: 10, test: /node_modules[\\/](?:vue|@vue|pinia)[\\/]/ },
    {
      name: 'ui',
      priority: 3,
      test: /node_modules[\\/](?:reka-ui|tailwind-merge|clsx|class-variance-authority|@tanstack|@floating-ui|@internationalized|@vueuse)[\\/]/,
    },
    { name: 'icons', test: /node_modules[\\/]@lucide[\\/]/ },
    { name: 'workspace', test: /node_modules[\\/]dockview(?:-core|-vue)?[\\/]/ },
    { name: 'pdf', test: /node_modules[\\/]pdfjs-dist[\\/]build[\\/]pdf\.mjs$/ },
    {
      name: 'editor',
      test: /node_modules[\\/](?:@codemirror|@lezer|crelt|style-mod|w3c-keyname)[\\/]/,
    },
    {
      name: 'markdown',
      test: /node_modules[\\/](?:rehype[^\\/]*|remark[^\\/]*|unified)[\\/]/,
    },
  ],
}

import type { Locator } from '@playwright/test'

// Compare with the resolved token in the element's own scope, including nested themes.
export async function themeColor(element: Locator, name: string) {
  return element.evaluate((el, token) => {
    const probe = document.createElement('span')
    probe.style.color = getComputedStyle(el).getPropertyValue(token).trim()
    if (!probe.style.color) throw new Error('未解析到主题色 ' + token)
    return probe.style.color
  }, name)
}

export function contrast(foreground: string, background: string) {
  function luminance(color: string) {
    const rgb = /^rgb\((\d+), (\d+), (\d+)\)$/.exec(color)
    // Chromium serializes the timeline's color-mix(in srgb, …) as fractional sRGB.
    const srgb = /^color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)\)$/.exec(color)
    if (!rgb && !srgb) throw new Error('未解析到不透明的前景或背景 ' + color)
    const values = rgb ? rgb.slice(1).map(n => Number(n) / 255) : srgb!.slice(1).map(Number)
    const channels = values.map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
  }
  const a = luminance(foreground)
  const b = luminance(background)
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
}

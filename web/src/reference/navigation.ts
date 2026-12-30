import type { Component } from 'vue'

export type ReferencePageId = 'replacement' | 'components' | 'icons' | 'forms' | 'feedback' | 'data' | 'plan'

export interface ReferenceNavigationItem {
  id: ReferencePageId
  label: string
  icon: Component
}

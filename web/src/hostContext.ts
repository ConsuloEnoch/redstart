import type { InjectionKey, Ref } from 'vue'
export interface HostPanelContext { task:Ref<TaskSnapshot>; connected:Ref<boolean>; error:Ref<string>; action:(op:'start'|'cancel')=>Promise<void> }
export const hostPanelContext:InjectionKey<HostPanelContext>=Symbol('host-panel-context')

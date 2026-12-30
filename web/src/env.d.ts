/// <reference types="vite/client" />
declare const __APP_VERSION__:string
type TaskSnapshot=import('../electron/contracts').TaskSnapshot
interface Window {shiliao?:import('../electron/contracts').ElectronApi}

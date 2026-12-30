import { createApp } from 'vue'
import ReferenceApp from './ReferenceApp.vue'
import './reference.css'

document.documentElement.classList.add('gui-theme')
createApp(ReferenceApp).mount('#reference-app')

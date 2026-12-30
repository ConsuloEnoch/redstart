import { createApp } from 'vue'
import { createPinia } from 'pinia'
import 'vue-sonner/style.css'
import App from './App.vue'
import './import-ui.css'
import './styles.css'
import './reader-ui.css'

createApp(App).use(createPinia()).mount('#app')

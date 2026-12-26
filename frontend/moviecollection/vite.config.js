import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import federation from '@originjs/vite-plugin-federation'

export default defineConfig({
  base: './',
  plugins: [
    vue(),
    federation({
      name: 'MovieCollection',
      filename: 'remoteEntry.js',
      exposes: {
        './Page': './src/Page.vue',
        './AppPage': './src/AppPage.vue',
        './Config': './src/Config.vue',
      },
      shared: { vue: { requiredVersion: false, generate: false, import: false } },
    }),
  ],
  build: {
    outDir: '../../plugins.v3/moviecollection/dist/assets',
    assetsDir: '',
    emptyOutDir: true,
    target: 'esnext',
    modulePreload: false,
    rollupOptions: { input: 'src/entry.js' },
  },
})

import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { resolve } from 'path'
import { fileURLToPath } from 'node:url'

const configDir = fileURLToPath(new URL('.', import.meta.url))

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, configDir, '')
  return {
  plugins: [
    vue(),
    // Element Plus 按需引入：只打包用到的组件和样式。
    // 之前是 `app.use(ElementPlus)` 全量引入，产物里有 1MB 的
    // element-plus.js 和 390KB 的完整 CSS，用户首屏要全量下载。
    AutoImport({
      resolvers: [ElementPlusResolver()],
      dts: false,
    }),
    Components({
      resolvers: [
        // importStyle: 'sass' —— 用按需 sass，产物体积比全量 css 更小
        ElementPlusResolver({ importStyle: 'sass' }),
      ],
      dts: false,
    }),
  ],
  resolve: {
    alias: {
      '@': resolve(configDir, 'src'),
    },
  },
  css: {
    preprocessorOptions: {
      scss: {
        // 移除自动导入，改用@use语法
      }
    }
  },
  server: {
    // 默认只监听本机回环；确需局域网访问时显式设置 VITE_HOST=0.0.0.0 并开启后端鉴权。
    host: env.VITE_HOST || process.env.VITE_HOST || '127.0.0.1',
    port: 5173,
    open: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:5409',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, '')
      }
    }
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 1600,
    rollupOptions: {
      output: {
        manualChunks: {
          vue: ['vue', 'vue-router', 'pinia'],
          utils: ['axios']
        }
      }
    }
  }
  }
})

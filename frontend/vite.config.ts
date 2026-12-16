import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
// Üçüncü taraf kütüphaneler ayrı parçalara bölünür: uygulama güncellendiğinde
// tarayıcı önbelleğindeki React ve ikon paketleri yeniden indirilmez.
export default defineConfig({
  plugins:[react()],
  build:{rollupOptions:{output:{manualChunks:{react:['react','react-dom'],icons:['lucide-react'],sanitizer:['dompurify']}}}},
  server:{proxy:{'/api':'http://127.0.0.1:18614','/downloads':'http://127.0.0.1:18614','/public':'http://127.0.0.1:18614'}}
})

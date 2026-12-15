import { defineConfig } from 'vite'; import react from '@vitejs/plugin-react'; import path from 'node:path';
export default defineConfig({
  plugins: [react()],
  resolve: { alias: { react: path.resolve(process.cwd(), 'node_modules/react'), 'react-dom': path.resolve(process.cwd(), 'node_modules/react-dom') } },
  server: { port: 5173, proxy: { '/api': 'http://localhost:8000' } },
});

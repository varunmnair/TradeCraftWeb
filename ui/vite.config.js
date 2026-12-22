import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
var buildCommit = process.env.VITE_BUILD_COMMIT || process.env.BUILD_COMMIT || 'dev';
var buildTime = process.env.VITE_BUILD_TIME || process.env.BUILD_TIME || '';
export default defineConfig({
    plugins: [react()],
    define: {
        __APP_BUILD_COMMIT__: JSON.stringify(buildCommit),
        __APP_BUILD_TIME__: JSON.stringify(buildTime),
    },
    server: {
        port: 5173,
    },
});

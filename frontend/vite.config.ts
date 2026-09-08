import react from '@vitejs/plugin-react';
// From `vitest/config`, not `vite`: it is the one whose `defineConfig` knows
// about the `test` block below.
import { defineConfig } from 'vitest/config';

/**
 * The dev server proxies the API instead of talking to it cross-origin.
 *
 * That is not a convenience, it is what makes the session work at all. The
 * cookie is HttpOnly and SameSite=Lax, and the CSRF token is read from a second
 * cookie by JavaScript; served through the proxy, the browser sees one origin
 * and both behave exactly as they will in production. Pointing fetch straight at
 * :5000 would mean CORS, credentialed requests and a cookie story that differs
 * from the deployed one — which is the kind of difference that only shows up
 * after a deploy.
 *
 * In production this app is built to `dist/` and served by Flask itself, so the
 * same-origin assumption holds there too.
 */
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://localhost:5000', changeOrigin: false },
      '/auth': { target: 'http://localhost:5000', changeOrigin: false },
      '/openapi.json': { target: 'http://localhost:5000', changeOrigin: false },
    },
  },
  build: {
    outDir: 'dist',
    // Flask serves these from /assets; keeping the default keeps that mapping
    // obvious in both the template and the route.
    assetsDir: 'assets',
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    globals: true,
    css: false,
  },
});

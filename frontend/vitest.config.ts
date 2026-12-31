import { defineConfig } from 'vitest/config';
import { tanstackRouter } from '@tanstack/router-plugin/vite';
import { resolve } from 'path';

// Unit-test baseline config — decoupled from the full Vite production bundle,
// while using the same TanStack Router routeTree plugin so tests exercise the
// real production router instead of a separate react-router-dom shim.
export default defineConfig({
  plugins: [
    tanstackRouter({
      target: 'react',
      autoCodeSplitting: false,
      routesDirectory: './src/routes',
      generatedRouteTree: './src/routeTree.gen.ts',
    }),
  ],
  resolve: {
    alias: {
      '@astrabox/console-extension': resolve(import.meta.dirname, 'src/extension/defaultExtension.ts'),
      '@': process.env.ASTRABOX_FE_FS_ALLOW
        ? resolve(process.cwd(), 'src')
        : resolve(import.meta.dirname, 'src'),
    },
    ...(process.env.ASTRABOX_FE_FS_ALLOW ? { preserveSymlinks: true } : {}),
  },
  ...(process.env.ASTRABOX_FE_FS_ALLOW
    ? { server: { fs: { allow: [import.meta.dirname, process.env.ASTRABOX_FE_FS_ALLOW] } } }
    : {}),
  test: {
    environment: 'node',
    include: ['src/**/*.{test,spec}.{ts,tsx}'],
    // Gives every jsdom document the base-path meta element the console reads
    // at load (see the file).
    setupFiles: ['./src/test/setup.ts'],
    globals: false,
  },
});

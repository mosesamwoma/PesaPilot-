import { build } from 'esbuild';
import { cpSync, mkdirSync, rmSync } from 'node:fs';

rmSync('dist', { recursive: true, force: true });
mkdirSync('dist/static', { recursive: true });

await build({
  entryPoints: ['src/main.ts'],
  outfile: 'dist/static/app.js',
  bundle: true,
  minify: true,
  format: 'iife',
  target: 'es2022',
  platform: 'browser',
  legalComments: 'none',
  logLevel: 'info',
});

cpSync('public/index.html', 'dist/index.html');
cpSync('public/app.css', 'dist/static/app.css');

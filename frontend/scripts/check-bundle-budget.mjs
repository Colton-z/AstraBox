import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';

const MAX_MAIN_BR_BYTES = 220 * 1024; // 220 KiB hard ceiling for entry chunk (down from 946 KiB)
const FORBIDDEN_MAIN_MARKERS = [
  'cytoscape',
  'createHighlighter',
  'streamdown',
  'react-router-dom',
];

const assetsDir = resolve('dist/assets');
const files = readdirSync(assetsDir);
const mainJs = files.find((name) => /^main-.+\.js$/.test(name));
if (!mainJs) {
  throw new Error(`check-bundle-budget: no assets/main-*.js found in ${assetsDir}`);
}

const mainJsPath = join(assetsDir, mainJs);
const mainBrPath = `${mainJsPath}.br`;
const rawBytes = statSync(mainJsPath).size;
let brBytes = rawBytes;
try {
  brBytes = statSync(mainBrPath).size;
} catch {
  throw new Error(`check-bundle-budget: missing precompressed ${mainBrPath}`);
}

console.log(
  `[bundle-budget] ${mainJs}: raw=${(rawBytes / 1024).toFixed(1)} KiB, br=${(brBytes / 1024).toFixed(1)} KiB (limit=${(MAX_MAIN_BR_BYTES / 1024).toFixed(0)} KiB)`,
);

if (brBytes > MAX_MAIN_BR_BYTES) {
  throw new Error(
    `check-bundle-budget: ${mainJs}.br is ${(brBytes / 1024).toFixed(1)} KiB, exceeding ${(MAX_MAIN_BR_BYTES / 1024).toFixed(0)} KiB budget`,
  );
}

const content = readFileSync(mainJsPath, 'utf8');
// Strip Vite's lazy preload mapDeps filename array so dynamic chunk names do not false-positive.
const codeOnly = content.replace(/const __vite__mapDeps=[\s\S]*?return[\s\S]*?\]\);/, '');
for (const marker of FORBIDDEN_MAIN_MARKERS) {
  const idx = codeOnly.indexOf(marker);
  if (idx !== -1) {
    const snippet = codeOnly.slice(Math.max(0, idx - 40), idx + marker.length + 40);
    throw new Error(
      `check-bundle-budget: forbidden heavy dependency marker "${marker}" leaked into ${mainJs}: ${JSON.stringify(snippet)}`,
    );
  }
}

const html = readFileSync(resolve('dist/index.html'), 'utf8');
if (html.includes('fonts.googleapis.com') || html.includes('fonts.gstatic.com')) {
  throw new Error('check-bundle-budget: external Google Fonts link found in dist/index.html');
}

// Route-nesting guard: prevent leaf routes without <Outlet /> from swallowing child routes.
const routesDir = resolve('src/routes');
const routeFiles = readdirSync(routesDir).filter((name) => name.endsWith('.tsx') && name !== '__root.tsx');
for (const file of routeFiles) {
  const stem = file.slice(0, -4);
  if (stem.endsWith('.index')) continue;
  const children = routeFiles.filter(
    (other) => other !== file && other.startsWith(`${stem}.`) && !other.startsWith(`${stem}_.`),
  );
  if (children.length === 0) continue;
  const src = readFileSync(join(routesDir, file), 'utf8');
  if (!src.includes('<Outlet')) {
    throw new Error(
      `check-bundle-budget: route "${file}" has child route(s) [${children.join(', ')}] but renders no <Outlet />; rename it to "${stem}.index.tsx"`,
    );
  }
}

// Single-router & single-data-layer guards: forbid re-introducing react-router-dom or swr anywhere in src/.
function walkTs(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkTs(full));
    else if (/\.(ts|tsx)$/.test(entry.name)) out.push(full);
  }
  return out;
}
for (const file of walkTs(resolve('src'))) {
  const src = readFileSync(file, 'utf8');
  if (/from\s+['"]react-router-dom['"]/.test(src)) {
    throw new Error(`check-bundle-budget: forbidden react-router-dom import found in ${file}`);
  }
  if (/from\s+['"]swr(\/.*)?['"]/.test(src)) {
    throw new Error(`check-bundle-budget: forbidden swr import found in ${file}`);
  }
}

console.log('[bundle-budget] PASS');

import { copyFileSync, existsSync, mkdirSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const desktopRoot = resolve(__dirname, '..');
const repoRoot = resolve(desktopRoot, '../..');
const distDir = resolve(desktopRoot, 'dist');

function readReleaseVersion() {
  const metaPath = resolve(repoRoot, 'web_api/release-meta.json');
  if (existsSync(metaPath)) {
    const meta = JSON.parse(readFileSync(metaPath, 'utf-8'));
    if (typeof meta.version === 'string' && meta.version.trim()) return meta.version.trim();
  }
  const pkg = JSON.parse(readFileSync(resolve(desktopRoot, 'package.json'), 'utf-8'));
  return typeof pkg.version === 'string' && pkg.version.trim() ? pkg.version.trim() : '0.2.0-preview.1';
}

const releaseVersion = readReleaseVersion();
const sharedDefine = { __AXIS_VERSION__: JSON.stringify(releaseVersion) };

mkdirSync(distDir, { recursive: true });

// 1. 打包 Electron 主进程
await build({
  entryPoints: [resolve(desktopRoot, 'src/main.ts')],
  outfile: resolve(distDir, 'main.mjs'),
  bundle: true,
  platform: 'node',
  format: 'esm',
  target: 'node22',
  external: ['electron'],
  define: sharedDefine,
  banner: {
    js: "import { createRequire as __axisCreateRequire } from 'node:module'; const require = __axisCreateRequire(import.meta.url);",
  },
  sourcemap: true,
});

// 2. 打包 Preload（Electron Preload 必须为 CommonJS）
await build({
  entryPoints: [resolve(desktopRoot, 'src/preload.ts')],
  outfile: resolve(distDir, 'preload.cjs'),
  bundle: true,
  platform: 'node',
  format: 'cjs',
  target: 'node22',
  external: ['electron'],
  define: sharedDefine,
  sourcemap: true,
});

// 3. 拷贝启动器静态页与官方 Axis 品牌资产（严格复用原版 Axis Logo）
copyFileSync(resolve(desktopRoot, 'assets/splash.html'), resolve(distDir, 'splash.html'));

const brandAssets = [
  ['web/public/axis-mark-light.png', 'axis-mark-light.png'],
  ['web/public/axis-mark-dark.png', 'axis-mark-dark.png'],
  ['web/public/axis-wordmark.png', 'axis-wordmark.png'],
];
for (const [srcRel, destName] of brandAssets) {
  const src = resolve(repoRoot, srcRel);
  if (existsSync(src)) {
    copyFileSync(src, resolve(distDir, destName));
  }
}

// 优先使用由官方 axis-mark-light.png 生成的多分辨率 axis.ico，缺失时回退 web/public/favicon.ico
const icoCandidates = [
  resolve(desktopRoot, 'assets/axis.ico'),
  resolve(repoRoot, 'web/public/favicon.ico'),
];
const icoSource = icoCandidates.find((p) => existsSync(p));
if (icoSource) {
  copyFileSync(icoSource, resolve(distDir, 'axis.ico'));
}

console.log('Built @axis/desktop into', distDir);

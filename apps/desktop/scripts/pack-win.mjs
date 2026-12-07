import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const desktopRoot = resolve(__dirname, '..');
const repoRoot = resolve(desktopRoot, '../..');
const require = createRequire(import.meta.url);

function readReleaseMeta() {
  const metaPath = resolve(repoRoot, 'web_api/release-meta.json');
  if (existsSync(metaPath)) {
    const meta = JSON.parse(readFileSync(metaPath, 'utf-8'));
    const version = typeof meta.version === 'string' && meta.version.trim() ? meta.version.trim() : '0.2.0-preview.1';
    const tuple = Array.isArray(meta.versionTuple) && meta.versionTuple.length === 4
      ? meta.versionTuple.map((n) => Number(n) || 0).join('.')
      : '0.2.0.1';
    return { version, peVersion: tuple };
  }
  return { version: '0.2.0-preview.1', peVersion: '0.2.0.1' };
}

const releaseMeta = readReleaseMeta();

// 1. 准备独立内嵌 Python 3.13.17 运行时与原版 Axis-Evo 后端 + web/dist
const pythonCandidates = [
  resolve(repoRoot, '.local/m8.6/venv/Scripts/python.exe'),
  resolve(repoRoot, '.venv/Scripts/python.exe'),
  'python',
];
const hostPython = pythonCandidates.find((p) => p === 'python' || existsSync(p)) ?? 'python';
execFileSync(hostPython, [resolve(__dirname, 'stage-backend.py')], {
  cwd: repoRoot,
  stdio: 'inherit',
});

// 2. 复用本机已校验的 Electron dist，避免 electron-builder 重复联网下载
const electronPkgDir = dirname(require.resolve('electron/package.json', { paths: [desktopRoot] }));
const electronDist = resolve(electronPkgDir, 'dist');
if (!existsSync(resolve(electronDist, 'electron.exe'))) {
  throw new Error(`Missing local Electron binary at ${electronDist}`);
}

const builderBin = resolve(desktopRoot, 'node_modules/.bin/electron-builder.cmd');
execFileSync(
  builderBin,
  [
    '--win',
    'dir',
    '--x64',
    '--config',
    'electron-builder.json',
    `-c.electronDist=${electronDist}`,
    '-c.win.signAndEditExecutable=false',
  ],
  { cwd: desktopRoot, stdio: 'inherit', shell: true },
);

// 3. 如本机存在 rcedit，则把官方 Axis 图标与版本元数据直接嵌入 Axis-Evo.exe 资源节
const exePath = resolve(desktopRoot, 'release/win-unpacked/Axis-Evo.exe');
const iconPath = resolve(desktopRoot, 'dist/axis.ico');
const rceditCandidates = [
  resolve(repoRoot, '.local/tools/rcedit-x64.exe'),
  resolve(repoRoot, '.local/tools/rcedit.exe'),
];
const rceditBin = rceditCandidates.find((p) => existsSync(p));
if (rceditBin && existsSync(exePath) && existsSync(iconPath)) {
  execFileSync(
    rceditBin,
    [
      exePath,
      '--set-icon', iconPath,
      '--set-version-string', 'ProductName', 'Axis-Evo',
      '--set-version-string', 'FileDescription', 'Axis-Evo Local Agent Workbench',
      '--set-version-string', 'CompanyName', 'Axis-Evo',
      '--set-version-string', 'ProductVersion', releaseMeta.version,
      '--set-file-version', releaseMeta.peVersion,
      '--set-product-version', releaseMeta.peVersion,
    ],
    { stdio: 'inherit' },
  );
  console.log('Embedded official Axis icon and PE metadata into:', exePath);
} else {
  console.log('Note: rcedit not found; Axis-Evo.exe runtime window/tray/installer icons still use official axis.ico.');
}

console.log('Standalone unpacked Electron app ready at:', join(desktopRoot, 'release/win-unpacked'));

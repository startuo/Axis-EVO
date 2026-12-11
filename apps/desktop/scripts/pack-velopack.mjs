import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { releaseVersion, requireCurrentPackedRelease } from './release-meta.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const desktopRoot = resolve(__dirname, '..');
const repoRoot = resolve(desktopRoot, '../..');
const unpackedDir = resolve(desktopRoot, 'release/win-unpacked');
const outDir = resolve(desktopRoot, 'release/velopack');

if (!existsSync(unpackedDir)) {
  throw new Error(`Missing unpacked Electron directory: ${unpackedDir}. Run pnpm pack:win first.`);
}
requireCurrentPackedRelease(unpackedDir);
mkdirSync(outDir, { recursive: true });

// 自动发现本机 .local/tools/vpk.exe 或全局 PATH 中的 vpk
const vpkCandidates = [
  resolve(repoRoot, '.local/tools/vpk.exe'),
  'vpk',
];
const vpkBin = vpkCandidates.find((p) => p === 'vpk' || existsSync(p)) ?? 'vpk';

const splashCandidates = [
  resolve(desktopRoot, 'assets/velopack-splash.png'),
  resolve(repoRoot, 'web/public/axis-mark-light.png'),
];
const splashImage = splashCandidates.find((p) => existsSync(p));
const iconPath = resolve(desktopRoot, 'dist/axis.ico');

const args = [
  'pack',
  '--packId', 'AxisEvo',
  '--packTitle', 'Axis-Evo',
  '--packVersion', releaseVersion,
  '--packDir', unpackedDir,
  '--mainExe', 'Axis-Evo.exe',
  '--outputDir', outDir,
  '--icon', iconPath,
  '--channel', 'win-x64',
];
if (splashImage) {
  args.push('--splashImage', splashImage);
}

console.log('Running Velopack:', vpkBin, args.join(' '));
execFileSync(vpkBin, args, { stdio: 'inherit' });

// 生成 SHA256SUMS.txt 方便校验与发布归档
const files = readdirSync(outDir)
  .filter((name) => name !== 'SHA256SUMS.txt' && statSync(join(outDir, name)).isFile())
  .sort();
const lines = files.map((name) => {
  const hash = createHash('sha256').update(readFileSync(join(outDir, name))).digest('hex');
  return `${hash}  ${name}`;
});
writeFileSync(join(outDir, 'SHA256SUMS.txt'), lines.join('\n') + '\n', 'utf-8');
console.log('Velopack installer and SHA256SUMS.txt ready at:', outDir);

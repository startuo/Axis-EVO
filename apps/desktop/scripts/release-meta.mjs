import { createHash } from 'node:crypto';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { extractFile } from '@electron/asar';

const source = readFileSync(new URL('../../../web_api/release-meta.json', import.meta.url));
const { version, versionTuple } = JSON.parse(source.toString('utf-8'));
const match = typeof version === 'string'
  && /^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})(?:-preview\.([1-9][0-9]{0,4}))?$/.exec(version);
const finalReleaseNumber = 65535;
const expected = match && [...match.slice(1, 4).map(Number), match[4] ? Number(match[4]) : finalReleaseNumber];
if (!match || match[0] !== version || (match[4] && Number(match[4]) >= finalReleaseNumber)
    || !Array.isArray(versionTuple) || versionTuple.length !== expected.length
    || !versionTuple.every((part, index) => part === expected[index] && part <= finalReleaseNumber)) {
  throw new Error('Invalid desktop version in web_api/release-meta.json');
}

export const releaseVersion = version;
export const releasePeVersion = versionTuple.join('.');

function packedRelease(unpackedDir) {
  const bundled = resolve(unpackedDir, 'resources/app-backend');
  const metadata = resolve(bundled, 'web_api/release-meta.json');
  if (!existsSync(metadata) || !readFileSync(metadata).equals(source)) {
    throw new Error('The unpacked app uses different release metadata. Run pack:win again.');
  }
  const manifestPath = resolve(bundled, 'install-manifest.json');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf-8'));
  return { manifest, manifestPath, archive: resolve(unpackedDir, 'resources/app.asar') };
}

function archiveSha256(archive) {
  return createHash('sha256').update(readFileSync(archive)).digest('hex');
}

export function recordPackedRelease(unpackedDir) {
  const { archive, manifest, manifestPath } = packedRelease(unpackedDir);
  const packaged = JSON.parse(extractFile(archive, 'package.json').toString('utf-8'));
  if (packaged.version !== releaseVersion || manifest.version !== releaseVersion) {
    throw new Error('The packaged app and backend versions do not match the release metadata.');
  }
  manifest.electronAppSha256 = archiveSha256(archive);
  writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n', 'utf-8');
}

export function requireCurrentPackedRelease(unpackedDir) {
  const { archive, manifest } = packedRelease(unpackedDir);
  if (manifest.version !== releaseVersion || manifest.electronAppSha256 !== archiveSha256(archive)) {
    throw new Error('The unpacked app failed release verification. Run pack:win again.');
  }
}

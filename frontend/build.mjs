import { build } from 'esbuild';
import { readFile, writeFile, mkdir, readdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('.', import.meta.url));
const outdir = path.resolve(root, '../src/orchpact/static/canvas');
const result = await build({
  absWorkingDir: root,
  entryPoints: { app: 'src/app.jsx', release: 'src/release.jsx' },
  outdir,
  bundle: true,
  format: 'esm',
  target: 'es2022',
  jsx: 'automatic',
  minify: true,
  metafile: true,
  write: false,
  legalComments: 'eof',
  define: { 'process.env.NODE_ENV': '"production"' },
});
const packages = new Set();
for (const output of Object.values(result.metafile.outputs)) {
  for (const [name, input] of Object.entries(output.inputs)) {
    if (!input.bytesInOutput) continue;
    const pkg = name.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)/)?.[1];
    if (pkg) packages.add(pkg);
  }
}
const notices = await Promise.all(
  ['LICENSE-shadcn.txt', 'licenses/LICENSE-wordmark.txt'].map((name) =>
    readFile(path.join(root, name), 'utf8'),
  ),
);
for (const pkg of [...packages].sort()) {
  const dir = path.resolve(root, pkg);
  const info = JSON.parse(await readFile(path.join(dir, 'package.json')));
  const names = (await readdir(dir)).filter((n) => /^(licen[sc]e|copying)(?:\b|\.)/i.test(n)).sort();
  const licenses = await Promise.all(names.map((n) => readFile(path.join(dir, n), 'utf8')));
  if (!licenses.length)
    licenses.push(
      await readFile(path.join(root, 'licenses', info.name + '-' + info.version + '.txt'), 'utf8'),
    );
  notices.push(info.name + ' ' + info.version + '\n' + licenses.join('\n'));
}
const files = new Map(result.outputFiles.map((f) => [f.path, Buffer.from(f.contents)]));
files.set(path.join(outdir, 'LICENSES.txt'), Buffer.from(notices.join('\n\n')));
await mkdir(outdir, { recursive: true });
for (const [file, bytes] of files) {
  if (process.argv.includes('--check')) {
    if (!(await readFile(file)).equals(bytes)) throw new Error('Stale canvas asset: ' + path.basename(file));
  } else {
    await writeFile(file, bytes);
  }
}

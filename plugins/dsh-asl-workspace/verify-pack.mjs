import {statSync} from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

export function verifyClientBundle(rootDir = path.dirname(fileURLToPath(import.meta.url))) {
  const bundle = path.join(rootDir, 'dist', 'client.js');
  let info;
  try {
    info = statSync(bundle);
  } catch {
    throw new Error(
      `Cannot pack dsh-asl-workspace: missing ${bundle}. `
      + "Run 'npm run build' from the full asl-harness repository workspace (requires root packages/asl-canvas).",
    );
  }
  if (!info.isFile() || info.size <= 0) {
    throw new Error(
      `Cannot pack dsh-asl-workspace: ${bundle} is empty (${info.size} bytes). `
      + "Run 'npm run build' from the full asl-harness repository workspace first.",
    );
  }
  return {bundle, size: info.size};
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const {bundle, size} = verifyClientBundle();
    console.log(`Verified ${bundle} (${size} bytes)`);
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    process.exit(1);
  }
}

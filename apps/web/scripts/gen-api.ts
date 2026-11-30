import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import openapiTS, { astToString } from 'openapi-typescript';

// Types come from the web edition's two specs, dumped without a server:
//   .venv/Scripts/python -m scripts.dump_openapi --edition web
// (writes runs/openapi-web.json and runs/openapi-auth.json at the repo root).
const here = dirname(fileURLToPath(import.meta.url));
const runs = resolve(here, '../../../runs');
const specs = [
  [process.env.OPENAPI_WEB_FILE ?? resolve(runs, 'openapi-web.json'), 'schema.d.ts'],
  [process.env.OPENAPI_AUTH_FILE ?? resolve(runs, 'openapi-auth.json'), 'auth-schema.d.ts']
] as const;

for (const [file, name] of specs) {
  const source = pathToFileURL(resolve(file));
  const outPath = resolve(here, '../src/lib/api', name);
  const ast = await openapiTS(source, { exportType: true });
  mkdirSync(dirname(outPath), { recursive: true });
  writeFileSync(outPath, astToString(ast));
  console.log(`wrote ${outPath} from ${source}`);
}

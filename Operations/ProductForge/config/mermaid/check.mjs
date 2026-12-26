import { readFileSync } from 'node:fs';
import { parse, PeleError } from 'pele';

if (Number(process.versions.node.split('.')[0]) < 20) throw new Error('Node.js 20 or later is required');
const read = (path) => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const expected = read('./package.json').dependencies.pele;
if (read('./node_modules/pele/package.json').version !== expected) throw new Error(`Expected pele ${expected}`);

const errors = JSON.parse(readFileSync(0, 'utf8')).map((diagram) => {
  try {
    parse(diagram);
    return null;
  } catch (error) {
    if (!(error instanceof PeleError)) throw error;
    return { line: error.line || 1, message: error.message.replace(/\s+/g, ' ') };
  }
});
process.stdout.write(JSON.stringify(errors));

// Compiles every classic script a portal page loads, in load order, in one shared global scope. Classic
// scripts share their top-level let, const and class names, so two files that declare the same name stop
// the page with "Identifier has already been declared". A per-file `node --check` cannot see that.
//
// Usage: node scripts/check-portal-scripts.mjs <index.html>...
// A script the page references is looked up next to the page. The user portal serves the shared scripts in
// SHARED (user_portal/app.py) from the root portal's public/ folder, so those are looked up there too.
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const sharedDir = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..', 'public');
const shared = new Set(['apps-menu.js', 'account-menu.js', 'docs.js']);
const pages = process.argv.slice(2);
if (!pages.length) {
  console.error('Usage: node scripts/check-portal-scripts.mjs <index.html>...');
  process.exit(2);
}

function scripts(html) {
  const tags = [...fs.readFileSync(html, 'utf8').matchAll(/<script\b([^>]*)>/g)].map(match => match[1]);
  const classic = tags
    .filter(attributes => /\bsrc="/.test(attributes) && !/\btype="module"/.test(attributes))
    .map(attributes => ({ src: attributes.match(/\bsrc="([^"]+)"/)[1], defer: /\b(defer|async)\b/.test(attributes) }));
  // Scripts without defer run while the page parses, the deferred ones after it, in document order.
  return [...classic.filter(script => !script.defer), ...classic.filter(script => script.defer)].map(script => script.src);
}

function locate(html, src) {
  const relative = src.replace(/^\//, '').split(/[?#]/)[0];
  const candidates = [path.join(path.dirname(html), relative)];
  if (shared.has(relative)) candidates.push(path.join(sharedDir, relative));
  return candidates.find(file => fs.existsSync(file));
}

let failures = 0;
for (const html of pages) {
  const context = vm.createContext({});
  for (const src of scripts(html)) {
    const file = locate(html, src);
    if (!file) {
      console.error(`${html}: ${src} does not exist`);
      failures++;
      continue;
    }
    let script;
    try {
      script = new vm.Script(fs.readFileSync(file, 'utf8'), { filename: file });
    } catch (error) {
      console.error(`${html}: ${error.stack.split('\n').slice(0, 5).join('\n')}`);
      failures++;
      continue;
    }
    // Running the script declares its names before any of its code runs; a clash throws a SyntaxError
    // at that point. The context has no DOM, so the code itself stops at its first browser API.
    try {
      script.runInContext(context, { timeout: 1000 });
    } catch (error) {
      if (error?.name === 'SyntaxError') {
        console.error(`${file}: ${error.message}`);
        failures++;
      }
    }
  }
}
if (failures) process.exit(1);
console.log(`${pages.length} page${pages.length === 1 ? '' : 's'}: scripts compile together`);

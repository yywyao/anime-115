import { copyFile, mkdir, readFile, readdir, rename, unlink, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const frontend = path.dirname(fileURLToPath(import.meta.url))
const dist = path.join(frontend, 'dist')
const root = path.dirname(frontend)
const target = path.join(root, 'static', 'seanime')
const html = await readFile(path.join(dist, 'index.html'), 'utf8')
const references = [...html.matchAll(/(?:src|href)="\/static\/seanime\/([^"]+)"/g)]
if (!references.length || references.some(([, file]) => !/^[a-zA-Z0-9_./-]+$/.test(file) || file.split('/').includes('..'))) {
  throw new Error('Build did not emit a usable static entry')
}
await mkdir(target, { recursive: true })
async function files(directory, prefix = '') {
  const result = []
  for (const child of await readdir(path.join(directory, prefix), { withFileTypes: true })) {
    const relative = path.join(prefix, child.name)
    if (child.isDirectory()) result.push(...await files(directory, relative))
    else if (child.isFile()) result.push(relative)
  }
  return result
}
const built = new Set((await files(dist)).filter(file => file.split(path.sep)[0] === 'static'))
for (const file of built) {
  const destination = path.join(target, file)
  await mkdir(path.dirname(destination), { recursive: true })
  await copyFile(path.join(dist, file), destination)
}
const template = path.join(root, 'templates', 'index.html')
await writeFile(template + '.next', html)
await rename(template + '.next', template)
for (const file of await files(target)) {
  if (file.split(path.sep)[0] === 'static' && !built.has(file)) await unlink(path.join(target, file))
}
console.log('SEANIME_PORT_ASSETS_READY', references.length)

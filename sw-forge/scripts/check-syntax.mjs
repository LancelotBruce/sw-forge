/**
 * 全包语法自检。node scripts/check-syntax.mjs
 *
 * 只做两件事：每个 .js 过一遍 node --check，每个 .py 过一遍 py_compile。
 * 它证明不了功能对，只保证"装进 dsh 不会因为语法错加载失败"。
 */

import { execFileSync } from 'node:child_process'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { extname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('..', import.meta.url))
const PACKAGES = join(ROOT, 'packages')

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === '__pycache__' || name.startsWith('.')) continue
    const full = join(dir, name)
    const st = statSync(full)
    if (st.isDirectory()) walk(full, out)
    else out.push(full)
  }
  return out
}

// 版本一致性：八包 version、子包 peerDependencies、桥 VERSION 必须是同一个值
const PKG_NAMES = ['core', 'feature', 'surface', 'mesh', 'param', 'drawing', 'sheetmetal', 'analysis']
const coreJson = JSON.parse(readFileSync(join(PACKAGES, 'core', 'package.json'), 'utf8'))
const VERSION = coreJson.version
let vfail = 0

console.log(`版本一致性：基准 ${coreJson.name} ${VERSION}`)

for (const name of PKG_NAMES) {
  const pkg = JSON.parse(readFileSync(join(PACKAGES, name, 'package.json'), 'utf8'))
  if (pkg.version !== VERSION) {
    vfail += 1
    console.log(`  FAIL ${pkg.name} version ${pkg.version} != ${VERSION}`)
  }
  const peer = pkg.peerDependencies?.[coreJson.name]
  // 扩展包用 pnpm 的 workspace:* 声明内部依赖（离线 lockfile 也走这条），
  // 它并不携带版本号，不能按 ^x.y.z 判错；其余取值仍必须是 ^VERSION。
  if (peer && peer !== 'workspace:*' && peer !== `^${VERSION}`) {
    vfail += 1
    console.log(`  FAIL ${pkg.name} peerDependencies ${coreJson.name}@${peer} != ^${VERSION}`)
  }
}

const bridge = readFileSync(join(PACKAGES, 'core', 'py', 'forge_server.py'), 'utf8').match(/^VERSION = "([^"]+)"/m)
if (!bridge) {
  vfail += 1
  console.log('  FAIL forge_server.py 未找到 VERSION')
} else if (bridge[1] !== VERSION) {
  vfail += 1
  console.log(`  FAIL 桥 VERSION ${bridge[1]} != ${VERSION}`)
} else {
  console.log(`  ok   桥 VERSION ${bridge[1]}`)
}

if (vfail === 0) console.log(`  ${PKG_NAMES.length} 个包与桥同版本`)

let fail = 0
let total = 0

for (const file of walk(PACKAGES)) {
  const ext = extname(file)
  const shown = relative(ROOT, file)
  total += 1
  try {
    if (ext === '.js' || ext === '.mjs') {
      execFileSync(process.execPath, ['--check', file], { stdio: 'pipe' })
    } else if (ext === '.py') {
      execFileSync('py', ['-3', '-m', 'py_compile', file], { stdio: 'pipe' })
    } else {
      total -= 1
      continue
    }
    console.log(`  ok   ${shown}`)
  } catch (error) {
    fail += 1
    console.log(`  FAIL ${shown}`)
    console.log(String(error.stderr ?? error.message).trim())
  }
}

console.log(`\n${total - fail}/${total} 通过`)
process.exit(fail === 0 && vfail === 0 ? 0 : 1)
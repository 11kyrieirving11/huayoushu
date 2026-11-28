// 截图导入「检查并预览」白屏的结构契约测试
// 真因：ScreenshotImport 把 keepRows 初始化成普通对象 {}，
// 而 ImportReview 的 ReviewStep 里调用 keepRows.has(row_no) →
// 点击「检查并预览」进第 3 步时抛 TypeError，整页白屏。
// 这里直接检查源码契约，防止再被改回对象。

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const SRC = path.resolve(HERE, '..', 'src', 'pages', 'ScreenshotImport.jsx')
const REVIEW = path.resolve(HERE, '..', 'src', 'pages', 'ImportReview.jsx')

let failures = 0
function check(name, ok, detail = '') {
  if (ok) {
    console.log(`  PASS ${name}`)
  } else {
    failures += 1
    console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`)
  }
}

const src = fs.readFileSync(SRC, 'utf8')
const review = fs.readFileSync(REVIEW, 'utf8')

console.log('[1] keepRows 必须是 Set')
check('ScreenshotImport 用 new Set() 初始化 keepRows', /useState\(\(\) => new Set\(\)\)/.test(src))
check('切换时用 new Set(prev) 复制', /new Set\(prev\)/.test(src))
check('重置时用 setKeepRows(new Set())', /setKeepRows\(new Set\(\)\)/.test(src))
check('不再出现 setKeepRows({})', !/setKeepRows\(\{\}\)/.test(src))
check('不再把 keepRows 当对象展开', !/setKeepRows\(\(prev\)\s*=>\s*\(\{\s*\.\.\.prev/.test(src))

console.log('[2] 提交给后端的 include_rows 由 Set 展开')
check('使用 [...keepRows]', /\[\.\.\.keepRows\]/.test(src))
check('不再用 Object.entries(keepRows)', !/Object\.entries\(keepRows\)/.test(src))

console.log('[3] 检查页确实依赖 Set 接口（解释为什么必须用 Set）')
check('ReviewStep 调用 keepRows.has(', /keepRows\.has\(/.test(review))

if (failures > 0) {
  console.log(`\n截图导入检查页契约测试失败：${failures} 项`)
  process.exit(1)
}
console.log('\n截图导入检查页契约测试全部通过')

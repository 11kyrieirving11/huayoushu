// AI 猜分类与复核结果表格的布局契约，防止操作列再次被理由文本挤窄。
import fs from 'node:fs'
import path from 'node:path'

const bills = fs.readFileSync(path.join(process.cwd(), 'src', 'pages', 'Bills.jsx'), 'utf8')
const styles = fs.readFileSync(path.join(process.cwd(), 'src', 'ui', 'pop.css'), 'utf8')

let pass = 0
let fail = 0
function check(name, ok) {
  if (ok) {
    pass += 1
    console.log('  PASS ' + name)
  } else {
    fail += 1
    console.log('  FAIL ' + name)
  }
}

check('猜分类表格使用独立布局类和列定义', /ai-candidate-table-guess[\s\S]*?<colgroup>[\s\S]*?candidate-col-action/.test(bills))
check('已分类复核表格单独定义操作列', /ai-candidate-table-review[\s\S]*?<colgroup>[\s\S]*?candidate-col-review-actions/.test(bills))
check('两张结果表都在可横向滚动容器内', (bills.match(/className="ai-candidate-table-wrap"/g) || []).length === 2)
check('结果表使用固定布局并保留最小可读宽度', /table\.ai-candidate-table\s*\{[^}]*min-width:\s*900px;[^}]*table-layout:\s*fixed;/s.test(styles))
check('操作按钮禁止文字折行', /candidate-action-cell\s*\{[^}]*white-space:\s*nowrap/s.test(styles) && /candidate-action-cell \.btn\s*\{[^}]*white-space:\s*nowrap/s.test(styles))
check('理由列允许换行并承担剩余宽度', /candidate-reason\s*\{[^}]*white-space:\s*normal;[^}]*overflow-wrap:\s*anywhere/s.test(styles))

console.log(pass + ' passed, ' + fail + ' failed')
if (fail > 0) process.exit(1)

// 购买页「紧迫程度」结构契约测试（源码级，不替代运行时与布局验证）
// 目的：防止 field-span-2 容器、三个选项、selected 状态、点击回调被误删或改名。
import fs from 'node:fs'
import path from 'node:path'

const FILE = path.join(process.cwd(), 'src', 'pages', 'Purchase.jsx')
const src = fs.readFileSync(FILE, 'utf8')

let pass = 0
let fail = 0
function check(name, ok, detail = '') {
  if (ok) {
    pass += 1
    console.log('  PASS ' + name)
  } else {
    fail += 1
    console.log('  FAIL ' + name + (detail ? ' — ' + detail : ''))
  }
}

check('紧迫程度字段使用 field field-span-2 容器', /className="field field-span-2"/.test(src))
check('该字段内含 choice-row 选项组', /field-span-2[\s\S]{0,200}?className="choice-row"/.test(src))
check(
  '三个选项由 meta.urgency_options 渲染',
  /meta\.urgency_options\.map\(/.test(src),
)
check(
  '选项按钮带 choice + selected 二态类名',
  /className=\{`choice \$\{form\.urgency === option\.key \? 'selected' : ''\}`\}/.test(src),
)
check(
  '点击选项写回 form.urgency',
  /onClick=\{\(\) => setField\('urgency', option\.key\)\}/.test(src),
)
check(
  '分析请求仍携带 urgency 字段',
  /urgency:\s*form\.urgency/.test(src),
)
check('选项使用 type="button" 不触发表单提交', /type="button"/.test(src))

console.log(pass + ' passed, ' + fail + ' failed')
if (fail > 0) process.exit(1)

const pkgPath = path.join(process.cwd(), 'package.json')
const pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf8'))
void pkg

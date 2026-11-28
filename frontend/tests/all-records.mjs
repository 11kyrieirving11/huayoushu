// Bills page must fetch every page before filtering and rendering the ledger.
import fs from 'node:fs'
import path from 'node:path'

const src = fs.readFileSync(path.join(process.cwd(), 'src', 'pages', 'Bills.jsx'), 'utf8')
const loadBody = src.match(/const load = async \(\) => \{([\s\S]*?)\n  \}\n\n  useEffect/)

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

check('列表会按后端 total 继续取完所有页', Boolean(loadBody && /while \(allRows\.length < first\.total\)/.test(loadBody[1])))
check('后续请求从已取到的行数继续，不重复首屏', Boolean(loadBody && /offset=\$\{allRows\.length\}/.test(loadBody[1])))
check('筛选前把所有页合并进账单列表', Boolean(loadBody && /setRows\(allRows\)/.test(loadBody[1])))
check('页面不再显示加载更多入口', !/加载更多/.test(src) && !/hasMore/.test(src))
check('转账筛选同时匹配转账方向与转账性质', /if \(filter === 'transfer'\)[\s\S]{0,180}row\.direction !== 'transfer'[\s\S]{0,100}row\.nature !== 'transfer'/.test(src))

console.log(pass + ' passed, ' + fail + ' failed')
if (fail > 0) process.exit(1)

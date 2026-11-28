// Excel 导入向导（阶段 2A：上传 → 选表头与字段映射 → 可编辑预览）
// 这一版**不会写进账单**：预览完在最后一步停下，等 2B 把确认导入接上。

import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, ApiError } from '../api.js'
import { PageHead, Note, Field, Tag, Loading, Empty } from '../components/ui.jsx'
import { formatCents, parseYuanToCents } from '../format.js'
import { useMeta } from '../meta.js'
import { ReviewStep, ResultStep } from './ImportReview.jsx'
import {
  applyEdit,
  defaultRowValues,
  isRowSelected as computeRowSelected,
  resolveAction,
  resolveIssues,
} from '../importLogic.js'

const PLATFORMS = [
  { key: 'alipay', label: '支付宝' },
  { key: 'wechat', label: '微信' },
  { key: 'other', label: '其他平台' },
  { key: 'unknown', label: '不确定' },
]

function newRequestKey() {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID()
  return `imp-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}

// 预览响应里有些字段是"可选/可能为 null"的。这里统一兜一层：
// 后端某天少给一个字段、或者给了 null，页面最多显示不全，不该整页白屏。
function asList(value) {
  if (Array.isArray(value)) return value
  if (value === null || value === undefined || value === '') return []
  return [value]
}

function asText(value, sep = '、') {
  if (Array.isArray(value)) return value.filter((item) => item !== null && item !== undefined && item !== '').join(sep)
  if (value === null || value === undefined) return ''
  return String(value)
}

function asNumber(value, fallback = 0) {
  const num = Number(value)
  return Number.isFinite(num) ? num : fallback
}

const FIELDS = [
  { key: 'trade_date', label: '交易时间', required: true, hint: '日期，可带时间' },
  { key: 'amount', label: '金额', required: true, hint: '只填数字，单位元' },
  { key: 'direction', label: '收支方向', hint: '支出 / 收入 / 退款 / 转账' },
  { key: 'status', label: '交易状态', hint: '成功 / 待确认 / 失败 / 已关闭' },
  { key: 'merchant', label: '商户或摘要', hint: '交易对方、商品说明' },
  { key: 'category', label: '消费分类', hint: '可留空，程序按商户猜一个' },
  { key: 'note', label: '备注', hint: '可留空' },
  { key: 'external_id', label: '原始交易编号', hint: '有就用它去重，没有也没关系' },
]

const DIRECTION_OPTIONS = [
  { value: 'expense', label: '支出' },
  { value: 'income', label: '收入' },
  { value: 'refund', label: '退款' },
  { value: 'transfer', label: '转账' },
]

const STATUS_OPTIONS = [
  { value: 'success', label: '成功' },
  { value: 'pending', label: '待确认' },
  { value: 'failed', label: '失败' },
  { value: 'closed', label: '已关闭' },
]

const ACTION_LABELS = { import: '可导入', needs_fix: '待处理', skip: '跳过' }
const ACTION_TONES = { import: 'teal', needs_fix: 'demo', skip: 'ghost' }
const PAGE_SIZE = 50

function mappingFromSuggestions(sheet) {

  const mapping = {}
  for (const field of FIELDS) {
    const value = sheet?.mapping_suggestions?.[field.key]
    mapping[field.key] = typeof value === 'number' ? value : null
  }
  return mapping
}

export default function ImportPage() {

  const { categories } = useMeta()
  const [step, setStep] = useState(1)

  const [file, setFile] = useState(null)
  const [sheetName, setSheetName] = useState('')
  const [headerRow, setHeaderRow] = useState(1)
  const [sheetInfo, setSheetInfo] = useState(null)
  const [mapping, setMapping] = useState({})
  const [defaults, setDefaults] = useState({ direction: '', status: '', category: '' })
  const [showDefaults, setShowDefaults] = useState(false)

  const [preview, setPreview] = useState(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [edits, setEdits] = useState({})
  const [selected, setSelected] = useState({})
  // 一份"解析条件"对应一套编辑与勾选；条件变了才清空，翻页不清空（复核意见第 3 条）
  const [previewKey, setPreviewKey] = useState('')

  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [samples, setSamples] = useState([])
  const inputRef = useRef(null)
  // 列信息的取数状态机（复核后修复：区分「等防抖」「请求中」「已完成」「已取消/失败」）。
  // 只把成功完成的那个条件记进 columnsStatusRef，取消或失败一律退回 idle，绝不阻止同条件重试。
  const columnsTicketRef = useRef(0)
  const columnsStatusRef = useRef({ key: '', status: 'idle' })
  const [columnsStatus, setColumnsStatus] = useState({ key: '', status: 'idle', message: '' })
  // 手动重试用：改一下就重新进 effect
  const [columnsNonce, setColumnsNonce] = useState(0)

  // 阶段 2B：检查与确认导入。金额与结论全部来自后端，这里只收集用户的决定。
  const [platform, setPlatform] = useState('alipay')
  const [summary, setSummary] = useState(null)
  const [checkId, setCheckId] = useState(null)
  const [result, setResult] = useState(null)
  const [keepRows, setKeepRows] = useState(() => new Set())
  const [ownRows, setOwnRows] = useState({})
  const [reviewPage, setReviewPage] = useState(0)
  const [requestKey, setRequestKey] = useState(() => newRequestKey())

  useEffect(() => {
    let alive = true
    api
      .importSamples()
      .then((data) => {
        if (alive) setSamples(data.items || [])
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [])

  const sheet = useMemo(
    () => file?.sheets?.find((item) => item.name === sheetName) || file?.sheets?.[0] || null,
    [file, sheetName],
  )

  // 列名与样例以 sheetInfo 为准：用户手改表头行后要重新向后端取（复核意见第 4 条）
  const columns = sheetInfo?.columns || []

  // 预览响应是后端给的，字段缺失/为 null 时不能直接 .map() 或读属性（否则整页白屏）
  const rows = asList(preview?.rows).filter(
    (row) => row && typeof row === 'object' && row.row_no !== null && row.row_no !== undefined,
  )
  const previewCounts = (preview?.counts && typeof preview.counts === 'object' ? preview.counts : {}) || {}
  const previewDefaulted =
    (previewCounts.defaulted && typeof previewCounts.defaulted === 'object' ? previewCounts.defaulted : {}) || {}
  const previewMissing = asList(preview?.missing_required)
  const previewOffset = asNumber(preview?.offset, 0)
  const previewTotal = asNumber(preview?.total_rows, rows.length)
  const previewHasMore = Boolean(preview?.has_more)

  function resetToUpload() {
    setStep(1)
    setFile(null)
    setSheetName('')
    setSheetInfo(null)
    setPreview(null)
    setEdits({})
    setSelected({})
    setPreviewKey('')
    setPageIndex(0)
    setError('')
    setSummary(null)
    setCheckId(null)
    setResult(null)
    setKeepRows(new Set())
    setOwnRows({})
    setReviewPage(0)
    setRequestKey(newRequestKey())
    columnsTicketRef.current += 1
    setColumnsState('', 'idle')
  }

  async function handleFile(event) {
    const picked = event.target.files?.[0]
    if (!picked) return
    setError('')
    if (!picked.name.toLowerCase().endsWith('.xlsx')) {
      setError('目前只支持 .xlsx。可以先把文件在 Excel 里另存为 .xlsx 再上传。')
      return
    }
    if (picked.size > 5 * 1024 * 1024) {
      setError(`这个文件 ${(picked.size / 1024 / 1024).toFixed(1)} MB，超过 5 MB 上限。请先删掉不需要的月份再导出。`)
      return
    }
    setBusy('upload')
    try {
      const data = await api.uploadBill(picked)
      const first = data.sheets?.[0]
      setFile(data)
      // 后端按表头列名认出了平台就先替用户选上；认不出就保持原样，让他自己选
      if (data.platform?.platform && data.platform.platform !== 'unknown') {
        setPlatform(data.platform.platform)
      }
      setSheetName(first?.name || '')
      setHeaderRow(first?.header_row || 1)
      setSheetInfo(first || null)
      setMapping(mappingFromSuggestions(first))
      setPreview(null)
      setPreviewKey('')
      setEdits({})
      setSelected({})
      setStep(2)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '上传失败，请重试')
    } finally {
      setBusy('')
      if (inputRef.current) inputRef.current.value = ''
    }
  }

  function handleSheetChange(name) {
    const next = file?.sheets?.find((item) => item.name === name)
    setSheetName(name)
    setHeaderRow(next?.header_row || 1)
    setSheetInfo(next || null)
    setMapping(mappingFromSuggestions(next))
    setPreview(null)
    setPreviewKey('')
    setEdits({})
    setSelected({})
  }

  // 当前"文件 + 工作表 + 表头行"对应的列信息条件；
  // 只有这条条件真的取回来了，列名/样例/映射才算就绪，才能点"解析并预览"。
  const wantedHeader = Number(headerRow) || 1
  const columnsKey = file && sheetName ? `${file.file.file_id}|${sheetName}|${wantedHeader}` : ''
  const columnsReady =
    Boolean(columnsKey) &&
    columnsStatus.status === 'ready' &&
    columnsStatus.key === columnsKey &&
    (sheetInfo?.columns || []).length > 0 &&
    Number(sheetInfo?.header_row) === wantedHeader

  function setColumnsState(key, status, message = '') {
    columnsStatusRef.current = { key, status }
    setColumnsStatus({ key, status, message })
  }

  // 表头行改了：回后端按这一行重新取列名与样例。
  // 只把 headerRow 发过去是不够的——列名不跟着变，用户会照着旧列名映射（复核意见第 4 条）。
  // 这段用「请求序号 + 状态机」保证：①连续改行不会漏掉最后一次；②旧响应回来不会覆盖新条件；
  // ③取消/失败不会把某个条件永久标记成"已请求"（复测报告：1→2→1 时列名卡在第 2 行就是这么来的）。
  useEffect(() => {
    if (!file || step < 2 || !sheetName) return undefined
    const wanted = Number(headerRow) || 1
    const key = `${file.file.file_id}|${sheetName}|${wanted}`

    // 已经拿到了这个条件的列名：什么都不用做
    if (
      columnsStatusRef.current.key === key &&
      columnsStatusRef.current.status === 'ready' &&
      Number(sheetInfo?.header_row) === wanted
    ) {
      return undefined
    }
    // 上传时后端已经把这个表头行的列名一起给回来了
    if (Number(sheetInfo?.header_row) === wanted && (sheetInfo?.columns || []).length > 0) {
      setColumnsState(key, 'ready')
      return undefined
    }
    // 同一个条件正在等：去掉防抖时不要重复发，也别把定时器清掉
    if (columnsStatusRef.current.key === key && columnsStatusRef.current.status === 'pending') {
      return undefined
    }

    const ticket = columnsTicketRef.current + 1
    columnsTicketRef.current = ticket
    setColumnsState(key, 'pending')
    // 这一轮 effect 自己的取消标记：cleanup 之后，这次请求无论成功还是失败都不许再写状态
    // （复测报告：改回已有列信息的行时不发新请求，旧请求迟到的 400 仍会被 catch 写进来）
    let cancelled = false

    const timer = setTimeout(async () => {
      try {
        const data = await api.importColumns({
          file_id: file.file.file_id,
          sheet: sheetName,
          header_row: wanted,
        })
        // 条件已经变了（cleanup 跑过）或序号被顶掉：这份响应作废，成功也一样
        if (cancelled || columnsTicketRef.current !== ticket) return
        setSheetInfo(data)
        setMapping(mappingFromSuggestions(data))
        setPreview(null)
        setPreviewKey('')
        setEdits({})
        setSelected({})
        setError('')
        setColumnsState(key, 'ready')
      } catch (err) {
        if (cancelled || columnsTicketRef.current !== ticket) return
        const message = err instanceof ApiError ? err.message : '读不到这一行，换个表头行试试'
        setError(message)
        setColumnsState(key, 'error', message)
      }
    }, 350)

    return () => {
      // 先作废这一轮：不论后面走新请求还是走缓存分支，旧响应都不再有写入资格
      cancelled = true
      columnsTicketRef.current += 1
      clearTimeout(timer)
      // 条件变了或被卸载：如果这次请求还没成功，就退回 idle——以后回到同一行还要能重试
      if (columnsStatusRef.current.key === key && columnsStatusRef.current.status === 'pending') {
        setColumnsState(key, 'idle')
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file, sheetName, headerRow, step, sheetInfo, columnsNonce])

  function retryColumns() {
    columnsTicketRef.current += 1
    setColumnsState(columnsKey, 'idle')
    setError('')
    setColumnsNonce((value) => value + 1)
  }

  function setMappingField(field, value) {
    setMapping((prev) => ({ ...prev, [field]: value === '' ? null : Number(value) }))
  }

  function currentKey() {
    return [
      file?.file?.file_id || '',
      sheetName,
      Number(headerRow) || 1,
      JSON.stringify(mapping),
      JSON.stringify(defaults),
    ].join('|')
  }

  async function loadPreview(nextPage = 0) {
    if (!file) return
    if (!columnsReady) {
      setError(
        columnsStatus.status === 'pending'
          ? '还在读取这一行的列名，等列名出来了再解析。'
          : '这一行的列名还没读到（刚才读取失败或被取消了）。先点「重新读取列名」，或者换个表头行。',
      )
      return
    }
    const key = currentKey()
    setBusy('preview')
    setError('')
    try {
      const payload = {
        file_id: file.file.file_id,
        sheet: sheetName,
        header_row: Number(headerRow) || 1,
        mapping,
        defaults,
        offset: nextPage * PAGE_SIZE,
        limit: PAGE_SIZE,
      }
      const data = await api.previewImport(payload)
      if (!data || typeof data !== 'object' || data.ok === false) {
        // 200 但结构不对（后端版本不一致、反向代理塞回来一页 HTML 之类）：
        // 留在导入页给提示，绝不能进第 3 步渲染一个空壳再白屏。
        const detail = data && typeof data === 'object' ? data.detail || data.message || '' : ''
        setError(detail || '后端返回的内容看不懂，预览没生成。可以再试一次，或者重新上传文件。')
        return
      }
      setPreview(data)
      setPageIndex(nextPage)
      setStep(3)
      if (key !== previewKey) {
        // 解析条件变了：按旧列/旧表头改过的内容不再有效，清掉并重来。
        // 只是翻页的话 key 相同，编辑与勾选都保留（复核意见第 3 条）。
        setEdits({})
        setSelected({})
        setPreviewKey(key)
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '预览失败，请检查映射')
    } finally {
      setBusy('')
    }
  }

  async function discard() {
    if (file) {
      try {
        await api.discardImport(file.file.file_id)
      } catch {
        // 丢弃失败不影响用户体验：文件 30 分钟后自己会过期
      }
    }
    resetToUpload()
  }

  function updateRow(rowNo, field, value) {
    setEdits((prev) => ({
      ...prev,
      [rowNo]: applyEdit(prev[rowNo], field, value, findRow(rowNo)?.values, parseYuanToCents),
    }))
  }

  function findRow(rowNo) {
    return rows.find((row) => row.row_no === rowNo)
  }

  function rowValues(row) {
    const edit = edits[row.row_no]
    const base = row.values && typeof row.values === 'object' ? row.values : {}
    if (!edit) return { ...defaultRowValues(), ...base }
    return { ...defaultRowValues(), ...base, ...edit.values }
  }

  // 改过的字段按**当前值**重新校验，没改过的字段沿用后端判断（复核意见第 1 条）：
  // 改对 → 错误消失；改坏 → 立刻出现错误。以前是"清空反而没错误"，正好反了。
  function rowIssues(row) {
    return resolveIssues(row.issues, edits[row.row_no], rowValues(row))
  }

  function rowAction(row) {
    return resolveAction(row.action, rowIssues(row))
  }

  // 只有"可导入"的行能勾；用户没说过的行默认勾上（复核意见第 2 条）。
  function isRowSelected(row) {
    return computeRowSelected(rowAction(row), selected, row.row_no)
  }

  function toggleRow(row) {
    if (rowAction(row) !== 'import') return
    setSelected((prev) => ({ ...prev, [row.row_no]: !isRowSelected(row) }))
  }

  const selectableRows = rows.filter((row) => rowAction(row) === 'import')
  const selectedCount = rows.filter((row) => isRowSelected(row)).length
  const editedCount = Object.keys(edits).length

  // 只把"用户真改过"的字段发上去；没碰过的字段留空，后端按它自己的解析结果算。
  // 后端会重新解析，所以这里发的是原始文本（金额发"元"，日期发 ISO 字符串）。
  function buildRowEdits() {
    const list = []
    Object.entries(edits).forEach(([rowNo, edit]) => {
      const touched = new Set(edit.touched || [])
      if (touched.size === 0) return
      const item = { row_no: Number(rowNo) }
      if (touched.has('trade_date')) item.trade_date = edit.values?.trade_date || ''
      if (touched.has('amount')) item.amount_text = edit.amountText ?? ''
      if (touched.has('direction')) item.direction = edit.values?.direction || ''
      if (touched.has('status')) item.status = edit.values?.status || ''
      if (touched.has('merchant')) item.merchant = edit.values?.merchant ?? ''
      if (touched.has('category')) item.category = edit.values?.category || ''
      list.push(item)
    })
    return list
  }

  // 勾选语义是"全部有效行 − 排除集合"：这样翻页、只加载一页都不会漏掉别的页。
  function excludedRowNumbers() {
    return Object.keys(selected)
      .filter((key) => selected[key] === false)
      .map((key) => Number(key))
  }

  function checkPayload() {
    return {
      file_id: file.file.file_id,
      sheet: sheetName,
      header_row: Number(headerRow) || 1,
      mapping,
      defaults,
      platform,
      edits: buildRowEdits(),
      excluded_rows: excludedRowNumbers(),
      include_rows: Array.from(keepRows),
      ownership: Object.entries(ownRows).map(([rowNo, excluded]) => ({
        row_no: Number(rowNo),
        excluded,
      })),
    }
  }

  async function handleCheck() {
    if (!file) return
    if (!columnsReady) {
      setError('还在读取列名，稍等一下再检查。')
      return
    }
    setBusy('check')
    setError('')
    try {
      const data = await api.checkImport(checkPayload())
      setSummary(data.summary)
      setCheckId(data.check_id)
      setReviewPage(0)
      setStep(4)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '检查失败，请重试')
    } finally {
      setBusy('')
    }
  }

  async function handleRecheck() {
    await handleCheck()
  }

  async function handleConfirmImport() {
    if (!file) return
    setBusy('commit')
    setError('')
    try {
      // 先按当前决定重新检查一次：账本在这几分钟里可能变了，后端再核一遍。
      const checked = await api.checkImport(checkPayload())
      setSummary(checked.summary)
      setCheckId(checked.check_id)
      if ((checked.summary?.totals?.included ?? 0) === 0) {
        setError('按现在的决定没有可导入的行。先取消排除，或者回到预览改几行。')
        return
      }
      const data = await api.commitImport({
        check_id: checked.check_id,
        client_request_id: requestKey,
      })
      setResult(data)
      setStep(5)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '导入失败，账本没有变化，请重试')
    } finally {
      setBusy('')
    }
  }

  function toggleKeep(rowNo) {
    setKeepRows((prev) => {
      const next = new Set(prev)
      if (next.has(rowNo)) next.delete(rowNo)
      else next.add(rowNo)
      return next
    })
  }

  function toggleOwn(rowNo, value) {
    setOwnRows((prev) => ({ ...prev, [rowNo]: value }))
  }

  function restartImport() {
    resetToUpload()
  }

  return (
    <div className="page">
      <PageHead
        title="导入 Excel 账单"
        lede="先看清楚文件长什么样，再决定哪些行进账本。这一步只解析和预览，不会改动任何账单。"
        aside={
          <>
            <Link className="btn btn-quiet btn-sm" to="/bills/import/screenshots">
              改用截图导入
            </Link>
            <Link className="btn btn-ghost btn-sm" to="/bills">
              回到账单记录
            </Link>
          </>
        }
      />

      <ol className="stepper">
        {['上传文件', '选工作表与字段', '预览并核对', '检查与确认'].map((label, index) => (
          <li key={label} className={`stepper-item${step === index + 1 ? ' active' : ''}${step > index + 1 ? ' done' : ''}`}>
            <span className="stepper-index">{index + 1}</span>
            <span>{label}</span>
          </li>
        ))}
      </ol>

      <Note tone="info" title="两种导入方式">
        整份账单文件用这里的 Excel 导入；零散几笔只想拍张图，用<Link to="/bills/import/screenshots">截图导入</Link>。
        两条路最后写进的都是同一个账本，去重、冲突和余额归属的规则完全一样。
      </Note>

      {error ? (
        <Note tone="error" title="这一步没走通">
          {error}
        </Note>
      ) : null}

      {step === 1 ? (
        <section className="section">
          <div className="section-head">
            <h2 className="section-title">选择文件</h2>
            <span className="section-note">只支持 .xlsx，最大 5 MB，单次最多 1 万行</span>
          </div>
          <Note tone="info" title="上传之前先说清楚数据去哪">
            文件会先放在运行服务的这台电脑的内存里（30 分钟后自动丢弃，不写磁盘）。
            真正导入之后，账单会存进这台电脑的数据库文件 —— 主机管理员在技术上可以打开它。
            自己导入的原始 Excel 不会发给任何模型服务；如果你另外开启了 AI 建议，
            发出去的也只是那项功能需要的汇总数字与少量商户名，明细不会整份上传。
          </Note>
          <div className="upload-box">
            <input
              ref={inputRef}
              id="bill-file"
              type="file"
              accept=".xlsx"
              onChange={handleFile}
              disabled={busy === 'upload'}
            />
            <label htmlFor="bill-file" className="upload-label">
              {busy === 'upload' ? '正在读取文件…' : '点这里选一个 .xlsx 账单'}
            </label>
            <p className="field-hint">
              文件只在内存里待 30 分钟，不会写进磁盘，也不会长期保存原始账单。
            </p>
          </div>

          <Note tone="warn" title="上传之后还有一步检查">
            选好文件和字段、看到预览之后，还要点一次「检查这批账单」：程序会去重、判断重复与冲突、算好每条记录在余额口径里该不该扣。
            真正写进账本要等你再点「确认导入」。
          </Note>

          <div className="section-head" style={{ marginTop: 24 }}>
            <h2 className="section-title">没有账单文件？先用模拟数据试试</h2>
            <span className="section-note">这些是我们自己编的模拟账单，不是任何人的真实数据</span>
          </div>
          {samples.length === 0 ? (
            <Empty title="没有找到样例文件" text="samples 目录里还没有生成模拟账单，可以跳过这一步。" />
          ) : (
            <ul className="sample-list">
              {samples.map((item) => (
                <li key={item.name}>
                  <div>
                    <span className="sample-name">{item.name}</span>
                    <Tag tone="demo">模拟数据</Tag>
                    <div className="cell-sub">{item.note}</div>
                  </div>
                  <a className="btn btn-ghost btn-sm" href={`/api/import/samples/${encodeURIComponent(item.name)}`}>
                    下载
                  </a>
                </li>
              ))}
            </ul>
          )}
        </section>
      ) : null}

      {step === 2 && file ? (
        <>
          <section className="section">
            <div className="section-head">
              <h2 className="section-title">工作表与表头</h2>
              <span className="section-note">
                {file.file.filename} · {(file.file.size_bytes / 1024).toFixed(0)} KB
              </span>
            </div>
            <div className="form-grid">
              <Field label="工作表" hint={`这个文件有 ${file.sheets.length} 个工作表`}>
                <select value={sheetName} onChange={(event) => handleSheetChange(event.target.value)}>
                  {file.sheets.map((item) => (
                    <option key={item.name} value={item.name}>
                      {item.name}（约 {item.max_row} 行）
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="表头在第几行" hint="表头上方常有一两行说明文字">
                <input
                  id="header-row"
                  type="number"
                  min="1"
                  value={headerRow}
                  onChange={(event) => setHeaderRow(Number(event.target.value))}
                />
              </Field>
            </div>
            <p className="field-hint">
              {columnsStatus.status === 'pending'
                ? `正在按第 ${wantedHeader} 行重新读列名…下面的列名和样例还是上一次的，先别急着映射。`
                : columnsStatus.status === 'error'
                  ? `读取第 ${wantedHeader} 行的列名失败${columnsStatus.message ? `：${columnsStatus.message}` : ''}。下面的列名不可信，请重试或换个表头行。`
                  : `程序猜的表头行是第 ${sheet?.header_row ?? 1} 行；现在按第 ${wantedHeader} 行读列名，下面的列名和前几条内容都来自这一行。`}
            </p>
            {columnsStatus.status === 'pending' ? (
              <p className="field-hint">等列名读回来，「解析并预览」才可以点。</p>
            ) : null}
            {columnsStatus.status === 'error' ? (
              <div className="btn-row">
                <button type="button" className="btn btn-sm" onClick={retryColumns}>
                  重新读取列名
                </button>
              </div>
            ) : null}
            {sheet?.too_wide ? (
              <Note tone="error" title="这张表太宽了">
                {sheet.error || `这个工作表超过 ${file.limits?.max_columns ?? 60} 列，程序不会替你截断。请先在 Excel 里删掉用不到的列再上传。`}
              </Note>
            ) : null}
            <div className="table-wrap">
              <table className="table ledger">
                <thead>
                  <tr>
                    <th>列</th>
                    <th>列名</th>
                    <th>前几条内容</th>
                  </tr>
                </thead>
                <tbody>
                  {columns.map((column) => (
                    <tr key={column.index}>
                      <td className="cell-sub">{column.letter}</td>
                      <td>{column.name}</td>
                      <td className="cell-sub">{asText(column.samples, ' · ') || '（空）'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="section">
            <div className="section-head">
              <h2 className="section-title">每列对应什么</h2>
              <span className="section-note">交易时间和金额必须选，其它可以留空</span>
            </div>
            <div className="map-grid">
              {FIELDS.map((field) => (
                <label className="field" key={field.key}>
                  <span className="field-label">
                    {field.label}
                    {field.required ? <span className="req">必填</span> : null}
                  </span>
                  <select
                    value={mapping[field.key] === null || mapping[field.key] === undefined ? '' : mapping[field.key]}
                    onChange={(event) => setMappingField(field.key, event.target.value)}
                  >
                    <option value="">（没有这一列）</option>
                    {columns.map((column) => (
                      <option key={column.index} value={column.index}>
                        {column.letter} 列 · {column.name}
                      </option>
                    ))}
                  </select>
                  <span className="field-hint">{field.hint}</span>
                </label>
              ))}
            </div>

            <button type="button" className="btn btn-quiet btn-sm" onClick={() => setShowDefaults((prev) => !prev)}>
              {showDefaults ? '收起整批默认值' : '某些列整列缺失？设一个整批默认值'}
            </button>
            {showDefaults ? (
              <div className="defaults-box">
                <p className="field-hint">
                  默认值只对「那一格是空的」的行生效，预览里会写清楚影响了多少行。程序不会替你猜收支方向。
                </p>
                <div className="form-grid">
                  <Field label="默认收支方向">
                    <select
                      value={defaults.direction}
                      onChange={(event) => setDefaults({ ...defaults, direction: event.target.value })}
                    >
                      <option value="">不设默认值</option>
                      {DIRECTION_OPTIONS.map((item) => (
                        <option key={item.value} value={item.value}>
                          {item.label}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="默认交易状态">
                    <select
                      value={defaults.status}
                      onChange={(event) => setDefaults({ ...defaults, status: event.target.value })}
                    >
                      <option value="">不设默认值</option>
                      {STATUS_OPTIONS.map((item) => (
                        <option key={item.value} value={item.value}>
                          {item.label}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="默认分类">
                    <select
                      value={defaults.category}
                      onChange={(event) => setDefaults({ ...defaults, category: event.target.value })}
                    >
                      <option value="">不设默认值</option>
                      {categories.map((item) => (
                        <option key={item.key} value={item.key}>
                          {item.key}
                        </option>
                      ))}
                    </select>
                  </Field>
                </div>
              </div>
            ) : null}

            <div className="btn-row">
              <button
                type="button"
                className="btn"
                onClick={() => loadPreview(0)}
                disabled={busy === 'preview' || !columnsReady}
                title={columnsReady ? '' : '等第 ' + wantedHeader + ' 行的列名读回来再解析'}
              >
                {busy === 'preview'
                  ? '正在解析…'
                  : columnsReady
                    ? '解析并预览'
                    : columnsStatus.status === 'pending'
                      ? '正在读列名…'
                      : '列名未就绪'}
              </button>
              <button type="button" className="btn btn-ghost" onClick={discard}>
                换一个文件
              </button>
            </div>
          </section>
        </>
      ) : null}

      {step === 3 && preview ? (
        <>
          <section className="section">
            <div className="section-head">
              <h2 className="section-title">解析结果</h2>
              <span className="section-note">这一步还没有写进账单</span>
            </div>
            <div className="trio">
              <div className="trio-cell">
                <span className="trio-label">后端解析到的行</span>
                <span className="trio-value">{asNumber(previewCounts.parsed)}</span>
              </div>
              <div className="trio-cell">
                <span className="trio-label">原始可导入</span>
                <span className="trio-value ok">{asNumber(previewCounts.importable)}</span>
              </div>
              <div className="trio-cell">
                <span className="trio-label">原始待处理 / 跳过</span>
                <span className="trio-value gap">
                  {asNumber(previewCounts.needs_fix)} / {asNumber(previewCounts.skipped)}
                </span>
              </div>
            </div>
            <p className="section-note" style={{ marginTop: 8 }}>
              这三个数字是后端第一次解析的结果，不会随你的修改变化；改过的行以列表里每一行的状态为准
              {editedCount > 0 ? `（你已经改过 ${editedCount} 行）` : ''}。
            </p>
            {asNumber(previewDefaulted.direction) ||
            asNumber(previewDefaulted.status) ||
            asNumber(previewDefaulted.category) ? (
              <Note tone="info" title="用了整批默认值">
                方向 {asNumber(previewDefaulted.direction)} 行、状态 {asNumber(previewDefaulted.status)} 行、分类{' '}
                {asNumber(previewDefaulted.category)} 行。这些行原来那一格是空的，请确认默认值没写错。
              </Note>
            ) : null}
            {previewMissing.length > 0 ? (
              <Note tone="warn" title="还没选必填列">
                缺 {asText(previewMissing)}，所有行都会变成待处理。回到上一步选上再解析。
              </Note>
            ) : null}
          </section>

          <section className="section">
            <div className="section-head">
              <h2 className="section-title">逐行核对</h2>
              <span className="section-note">
                第 {previewOffset + 1}–{previewOffset + rows.length} 行，共 {previewTotal} 行
              </span>
            </div>
            {busy === 'preview' ? <Loading label="正在加载这一页…" /> : null}
            {rows.length === 0 ? (
              <Empty title="这个工作表里没有可解析的行" text="换个工作表，或确认表头行选对了。" />
            ) : (
              <div className="table-wrap">
                <table className="table ledger preview-table">
                  <thead>
                    <tr>
                      <th style={{ width: 34 }}>
                        <input
                          type="checkbox"
                          aria-label="全选本页可导入的行"
                          disabled={selectableRows.length === 0}
                          checked={selectableRows.length > 0 && selectedCount === selectableRows.length}
                          onChange={(event) => {
                            const next = { ...selected }
                            selectableRows.forEach((row) => {
                              next[row.row_no] = event.target.checked
                            })
                            setSelected(next)
                          }}
                        />
                      </th>
                      <th style={{ width: 52 }}>行</th>
                      <th style={{ width: 128 }}>日期</th>
                      <th style={{ width: 104 }}>金额</th>
                      <th style={{ width: 92 }}>方向</th>
                      <th style={{ width: 96 }}>状态</th>
                      <th>商户 / 摘要</th>
                      <th style={{ width: 104 }}>分类</th>
                      <th style={{ width: 96 }}>结果</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => {
                      const values = rowValues(row)
                      const issues = rowIssues(row)
                      const action = rowAction(row)
                      return (
                        <tr key={row.row_no} className={action === 'skip' ? 'row-skip' : ''}>
                          <td>
                            <input
                              type="checkbox"
                              disabled={action !== 'import'}
                              checked={isRowSelected(row)}
                              title={action === 'import' ? '勾上才会导入' : '先把这一行的问题处理掉'}
                              onChange={() => toggleRow(row)}
                            />
                          </td>
                          <td className="cell-sub">{row.row_no}</td>
                          <td>
                            {action === 'skip' ? (
                              <span className="cell-sub">{values.trade_date || '—'}</span>
                            ) : (
                              <input
                                type="date"
                                value={values.trade_date || ''}
                                onChange={(event) => updateRow(row.row_no, 'trade_date', event.target.value)}
                              />
                            )}
                          </td>
                          <td className="num">
                            {action === 'skip' ? (
                              <span className="cell-sub">—</span>
                            ) : (
                              <input
                                className="amount-input"
                                inputMode="decimal"
                                value={
                                  edits[row.row_no]?.amountText ??
                                  (values.amount_cents === null || values.amount_cents === undefined
                                    ? ''
                                    : (values.amount_cents / 100).toFixed(2))
                                }
                                onChange={(event) => updateRow(row.row_no, 'amount', event.target.value)}
                              />
                            )}
                          </td>
                          <td>
                            {action === 'skip' ? null : (
                              <select
                                value={values.direction || ''}
                                onChange={(event) => updateRow(row.row_no, 'direction', event.target.value)}
                              >
                                <option value="">待定</option>
                                {DIRECTION_OPTIONS.map((item) => (
                                  <option key={item.value} value={item.value}>
                                    {item.label}
                                  </option>
                                ))}
                              </select>
                            )}
                          </td>
                          <td>
                            {action === 'skip' ? null : (
                              <select
                                value={values.status || ''}
                                onChange={(event) => updateRow(row.row_no, 'status', event.target.value)}
                              >
                                <option value="">待定</option>
                                {STATUS_OPTIONS.map((item) => (
                                  <option key={item.value} value={item.value}>
                                    {item.label}
                                  </option>
                                ))}
                              </select>
                            )}
                          </td>
                          <td>
                            {action === 'skip' ? (
                              <span className="cell-sub">{issues[0]?.message}</span>
                            ) : (
                              <input
                                value={values.merchant || ''}
                                maxLength={60}
                                onChange={(event) => updateRow(row.row_no, 'merchant', event.target.value)}
                              />
                            )}
                          </td>
                          <td>
                            {action === 'skip' ? null : (
                              <select
                                value={values.category || ''}
                                onChange={(event) => updateRow(row.row_no, 'category', event.target.value)}
                              >
                                {categories.map((item) => (
                                  <option key={item.key} value={item.key}>
                                    {item.key}
                                  </option>
                                ))}
                              </select>
                            )}
                            {row.memory ? (
                              <div className="memory-tag">
                                <Tag tone={row.memory.scope === 'merchant_product' ? 'teal' : 'demo'}>
                                  {row.memory.label}
                                </Tag>
                                <span className="cell-sub">{values.category}</span>
                                {row.memory.scope === 'merchant' ? (
                                  <button
                                    className="btn btn-quiet btn-sm"
                                    type="button"
                                    onClick={() => updateRow(row.row_no, 'category', '其他')}
                                    title="这次不采用商户历史分类，改成「其他」；以后同商户的记录不受影响"
                                  >
                                    本次不采用
                                  </button>
                                ) : null}
                              </div>
                            ) : null}
                          </td>
                          <td>
                            <Tag tone={ACTION_TONES[action]}>{ACTION_LABELS[action]}</Tag>
                            {issues.length > 0 ? (
                              <ul className="issue-list">
                                {issues.map((issue, index) => (
                                  <li key={`${issue.code}-${index}`} className={`issue issue-${issue.level}`}>
                                    {issue.message}
                                  </li>
                                ))}
                              </ul>
                            ) : null}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}

            <div className="btn-row">
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => loadPreview(pageIndex - 1)}
                disabled={pageIndex === 0 || busy === 'preview'}
              >
                上一页
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => loadPreview(pageIndex + 1)}
                disabled={!previewHasMore || busy === 'preview'}
              >
                下一页
              </button>
              <span className="cell-sub">
                本页已勾选 {selectedCount} 行（本页可导入 {selectableRows.length} 行，共 {previewTotal} 行）
                {editedCount > 0 ? `，整份文件改过 ${editedCount} 行` : ''}
                {previewTotal > rows.length ? '；勾选和修改按行号存着，翻页不会丢' : ''}
              </span>
            </div>
          </section>

          <section className="section">
            <div className="section-head">
              <h2 className="section-title">下一步：检查这批账单</h2>
              <span className="section-note">检查不会写账本</span>
            </div>

            <Field
              label="这份账单来自哪个平台"
              hint="去重按「平台 + 原始交易编号」判断。平台选错，两笔不同的消费可能被当成重复。"
            >
              <div className="choice-row">
                {PLATFORMS.map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    className={`choice ${platform === item.key ? 'selected' : ''}`}
                    onClick={() => setPlatform(item.key)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </Field>
            {file?.platform?.platform && file.platform.platform !== 'unknown' ? (
              <p className="field-hint">
                程序按表头认出来这是{file.platform.label || file.platform.platform}的账单
                {asText(file.platform.evidence) ? `（依据：${asText(file.platform.evidence)}）` : ''}。
                如果你确定不是，可以改上面那个选择。
              </p>
            ) : (
              <p className="field-hint">
                程序没能从表头认出平台，默认选「支付宝」。不确定的话选「不确定平台」更安全——只是重复判断会更保守。
              </p>
            )}

            <Note tone="info" title="检查会做什么">
              逐行判断：这笔是新的、还是账本里已经有的（重复）、编号相同但金额或状态对不上（冲突）、
              没编号但和已有记录很像（疑似）。之后按你现在的余额口径算出每条该不该扣，并预估导入后的可用资金。
            </Note>

            <div className="btn-row">
              <button type="button" className="btn" onClick={handleCheck} disabled={busy === 'check'}>
                {busy === 'check' ? '正在检查…' : '检查这批账单'}
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => setStep(2)}>
                返回改映射
              </button>
              <button type="button" className="btn btn-danger" onClick={discard}>
                放弃这份文件
              </button>
            </div>
          </section>
        </>
      ) : null}

      {step === 4 && summary ? (
        <ReviewStep
          summary={summary}
          keepRows={keepRows}
          ownRows={ownRows}
          onToggleKeep={toggleKeep}
          onToggleOwn={toggleOwn}
          onRecheck={handleRecheck}
          onConfirm={handleConfirmImport}
          onBack={() => setStep(3)}
          busy={busy}
          pageIndex={reviewPage}
          setPageIndex={setReviewPage}
        />
      ) : null}

      {step === 4 && summary && checkId ? (
        <p className="page-foot">
          这次检查单号 #{checkId}。检查结果存在本地数据库里，关掉页面再回来也能接着确认。
        </p>
      ) : null}

      {step === 5 && result ? <ResultStep result={result} onRestart={restartImport} /> : null}

      <p className="page-foot">
        解析规则：日期只认明确写法（2025-09-05、2025/9/5、2025.09.05、2025年9月5日 等）；
        金额最多两位小数、不接受负数；看不懂的方向和状态一律标「待处理」，不会当成成功支出。
      </p>
    </div>
  )
}

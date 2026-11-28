// 消费截图导入（阶段 4）。
//
// 这一步只做两件事：把图交给服务端识别、把候选行摆出来让人改。
// 之后的「检查 → 确认导入」完全复用 Excel 那条路（去重、冲突、余额归属、预算影响、原子提交），
// 所以这里不写任何跟金额规则有关的东西 —— 页面上看到的金额都来自后端。
//
// 渲染上刻意防御：接口字段可能是 null、可能是字符串，绝不直接 .map()/.join()。

import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'

import { api } from '../api.js'
import { useMeta } from '../meta.js'
import { formatCents, parseYuanToCents, todayIso } from '../format.js'
import { applyEdit, isRowSelected as computeRowSelected, resolveAction, resolveIssues } from '../importLogic.js'
import { Field, Loading, MoneyInput, Note, PageHead, Tag } from '../components/ui.jsx'
import { ResultStep, ReviewStep } from './ImportReview.jsx'

const PLATFORMS = [
  { key: '', label: '让程序判断' },
  { key: 'alipay', label: '支付宝' },
  { key: 'wechat', label: '微信' },
]

const DIRECTIONS = [
  { key: 'expense', label: '支出' },
  { key: 'income', label: '收入' },
  { key: 'refund', label: '退款' },
  { key: 'transfer', label: '转账' },
]

const STATUSES = [
  { key: 'success', label: '成功' },
  { key: 'pending', label: '待确认' },
  { key: 'failed', label: '失败' },
  { key: 'closed', label: '已关闭' },
]

const STATUS_LABELS = {
  ok: '识别成功',
  empty: '没读到交易',
  failed: '识别失败',
}

const EDITABLE = ['trade_date', 'merchant', 'product', 'amount', 'direction', 'status', 'category', 'external_id']

const MAX_FILES = 5
const MAX_BYTES = 8 * 1024 * 1024

// 截图常常不写年份：给出「去年 / 今年 / 明年」三个选项，默认让用户自己选。
function yearChoices() {
  const thisYear = new Date().getFullYear()
  return [thisYear - 1, thisYear, thisYear + 1]
}

function asList(value) {
  if (Array.isArray(value)) return value
  if (value === null || value === undefined || value === '') return []
  return [value]
}

function asText(value, sep = '、') {
  if (Array.isArray(value)) return value.map((item) => String(item)).join(sep)
  if (value === null || value === undefined) return ''
  return String(value)
}

function asNumber(value, fallback = 0) {
  const number = Number(value)
  return Number.isFinite(number) ? number : fallback
}

function newRequestKey() {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID()
  return `shot-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

function formatSize(bytes) {
  const size = asNumber(bytes, 0)
  if (size >= 1024 * 1024) return `${(size / 1024 / 1024).toFixed(2)} MB`
  return `${Math.max(1, Math.round(size / 1024))} KB`
}

export default function ScreenshotImport() {
  const meta = useMeta()
  const navigate = useNavigate()
  const categories = asList(meta?.categories).map((item) => (typeof item === 'string' ? item : item?.key)).filter(Boolean)

  const [step, setStep] = useState(1)
  const [files, setFiles] = useState([])
  const [platform, setPlatform] = useState('')
  const [status, setStatus] = useState(null)
  const [recognized, setRecognized] = useState(null)
  const [previewId, setPreviewId] = useState('')
  const [edits, setEdits] = useState({})
  const [excluded, setExcluded] = useState({})
  const [summary, setSummary] = useState(null)
  const [checkId, setCheckId] = useState(null)
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState('')
  const [busyText, setBusyText] = useState('')
  const [error, setError] = useState('')
  // 和 Excel 导入保持一致：keepRows 必须是 Set（检查页用 keepRows.has(rowNo)），
  // 传普通对象会让「检查并预览」直接抛异常 → 白屏。
  const [keepRows, setKeepRows] = useState(() => new Set())
  const [ownRows, setOwnRows] = useState({})
  const [reviewPage, setReviewPage] = useState(0)
  // 分类记忆：这一行是不是按"你以前给这个商户定的分类"预填的，以及你选了采用/修改/不采用
  const [memoryDecision, setMemoryDecision] = useState({})
  const [consentBusy, setConsentBusy] = useState(false)
  const requestKey = useRef(newRequestKey())
  const fileInput = useRef(null)

  useEffect(() => {
    let alive = true
    api
      .imageStatus()
      .then((data) => {
        if (alive) setStatus(data)
      })
      .catch(() => {
        if (alive) setStatus({ configured: false, status_text: '读不到图片识别服务状态' })
      })
    return () => {
      alive = false
    }
  }, [])

  const rows = asList(recognized?.preview?.rows).filter(
    (row) => row && typeof row === 'object' && row.row_no != null,
  )

  const rowValues = (row) => ({ ...(row?.values && typeof row.values === 'object' ? row.values : {}) })

  const rowIssues = (row) => {
    const edit = edits[row.row_no]
    const values = currentValues(row)
    return resolveIssues(asList(row.issues), edit, values)
  }

  const currentValues = (row) => {
    const base = rowValues(row)
    const edit = edits[row.row_no]
    if (!edit) return base
    return { ...base, ...edit.values }
  }

  const rowAction = (row) => {
    const issues = rowIssues(row)
    return resolveAction(row.action, issues)
  }

  const selectableRows = rows.filter((row) => rowAction(row) === 'import')
  const selectedCount = selectableRows.filter((row) => computeRowSelected('import', excluded, row.row_no)).length

  const updateRow = (row, field, value) => {
    setEdits((prev) => ({
      ...prev,
      [row.row_no]: applyEdit(prev[row.row_no], field, value, rowValues(row), parseYuanToCents),
    }))
  }

  const toggleRow = (row) => {
    if (rowAction(row) !== 'import') return
    setExcluded((prev) => ({ ...prev, [row.row_no]: !prev[row.row_no] }))
  }

  const toggleAll = () => {
    if (!selectableRows.length) return
    const all = selectedCount === selectableRows.length
    const next = { ...excluded }
    selectableRows.forEach((row) => {
      next[row.row_no] = all
    })
    setExcluded(next)
  }

  const handlePick = (event) => {
    const picked = Array.from(event.target?.files || [])
    setError('')
    if (!picked.length) return
    const accepted = []
    for (const file of picked) {
      const type = String(file.type || '')
      if (!['image/png', 'image/jpeg', 'image/jpg'].includes(type)) {
        setError(`「${file.name}」不是 PNG 或 JPG 图片，换一张再试。`)
        continue
      }
      if (file.size > MAX_BYTES) {
        setError(`「${file.name}」超过 8 MB，先压缩一下。`)
        continue
      }
      accepted.push(file)
    }
    const merged = [...files, ...accepted].slice(0, MAX_FILES)
    if (files.length + accepted.length > MAX_FILES) {
      setError(`一次最多 ${MAX_FILES} 张截图，多出来的先放一放。`)
    }
    setFiles(merged)
    if (fileInput.current) fileInput.current.value = ''
  }

  const removeFile = (index) => {
    setFiles((prev) => prev.filter((_, i) => i !== index))
  }

  const handleRecognize = async () => {
    if (!files.length) {
      setError('先选一张截图再点识别。')
      return
    }
    if (!consentAgreed) {
      setError('要先同意把截图发给图片识别服务商，才能识别。')
      return
    }
    // 每次「开始识别」都是一次新的付费调用：换一把新的 request_key，
    // 这样连点两次不会被当成同一请求而"看起来没反应"，后端点重也不会重复扣费。
    requestKey.current = newRequestKey()
    setBusy('recognize')
    setBusyText('正在上传截图…')
    setError('')
    try {
      const uploaded = await api.uploadImages(files)
      const imageIds = asList(uploaded?.images).map((item) => item?.image_id).filter(Boolean)
      if (!imageIds.length) {
        setError('上传没有成功，请再试一次。')
        return
      }
      setBusyText('模型正在读图，通常 5～30 秒…')
      const data = await api.recognizeImages({
        image_ids: imageIds,
        platform,
        request_key: requestKey.current,
      })
      setRecognized(data)
      setPreviewId(asText(data?.preview_id))
      setEdits({})
      setExcluded({})
      setMemoryDecision({})
      setSummary(null)
      setResult(null)
      setStep(2)
      if (asText(data?.platform?.note)) setError('')
      // 额度用掉了就刷新一下状态，别让页面停在上一次的数字上
      api
        .imageStatus()
        .then((fresh) => setStatus(fresh))
        .catch(() => {})
    } catch (err) {
      setError(err?.message || '识别失败，可以再试一次。')
    } finally {
      setBusy('')
      setBusyText('')
    }
  }

  const toggleConsent = async (agree) => {
    setConsentBusy(true)
    setError('')
    try {
      const data = await api.setImageConsent(agree)
      setStatus((prev) => ({ ...(prev || {}), consent: data?.consent || prev?.consent }))
    } catch (err) {
      setError(err?.message || '同意状态没保存成功，请再试一次。')
    } finally {
      setConsentBusy(false)
    }
  }

  const buildEdits = () =>
    Object.entries(edits)
      .map(([rowNo, edit]) => {
        const payload = { row_no: Number(rowNo) }
        const values = edit?.values || {}
        for (const field of EDITABLE) {
          if (!(field in values)) continue
          if (field === 'amount') {
            payload.amount_text = String(values.amount ?? '')
            continue
          }
          payload[field] = values[field] === null ? '' : String(values[field])
        }
        return payload
      })
      .filter((item) => Object.keys(item).length > 1)

  const handleCheck = async () => {
    if (!previewId) {
      setError('识别结果已经过期，请重新识别一次。')
      return
    }
    setBusy('check')
    setError('')
    try {
      const data = await api.checkImages({
        preview_id: previewId,
        platform: asText(recognized?.platform?.platform, '') || 'unknown',
        edits: buildEdits(),
        excluded_rows: Object.entries(excluded)
          .filter(([, skipped]) => skipped)
          .map(([rowNo]) => Number(rowNo)),
        include_rows: [...keepRows].map((rowNo) => Number(rowNo)),
        ownership: Object.entries(ownRows).map(([rowNo, value]) => ({
          row_no: Number(rowNo),
          excluded: value ? 1 : 0,
        })),
      })
      setSummary(data?.summary || null)
      setCheckId(data?.check_id ?? null)
      setReviewPage(0)
      setStep(3)
    } catch (err) {
      setError(err?.message || '检查没有完成，可以再试一次。')
    } finally {
      setBusy('')
    }
  }

  const handleConfirm = async () => {
    if (!checkId) {
      setError('先做一次检查。')
      return
    }
    setBusy('commit')
    setError('')
    try {
      const data = await api.commitImport({
        check_id: checkId,
        client_request_id: requestKey.current,
      })
      setResult(data)
      setStep(4)
    } catch (err) {
      setError(err?.message || '导入没有成功，这次没有写入任何账单。')
    } finally {
      setBusy('')
    }
  }

  const restart = () => {
    setStep(1)
    setFiles([])
    setRecognized(null)
    setPreviewId('')
    setEdits({})
    setExcluded({})
    setMemoryDecision({})
    setSummary(null)
    setCheckId(null)
    setResult(null)
    setError('')
    setKeepRows(new Set())
    setOwnRows({})
    requestKey.current = newRequestKey()
  }

  const configured = status?.configured !== false
  const quotaLeft = status?.quota?.left
  const quotaUsed = status?.quota?.used
  const quotaLimit = status?.limits?.daily_limit
  const serviceLeft = status?.quota?.service_left
  const consentAgreed = Boolean(status?.consent?.agreed)

  // 记忆命中时给出"采用 / 修改 / 本次不采用"：默认就是采用（分类已经预填），
  // 所以「采用」只是把状态记下来给用户一个明确反馈。
  const decideMemory = (row, decision) => {
    setMemoryDecision((prev) => ({ ...prev, [row.row_no]: decision }))
    if (decision === 'skip') updateRow(row, 'category', '')
  }

  return (
    <>
      <PageHead
        title="截图导入"
        lede="把支付宝或微信的账单截图交给模型读一遍，读出来的每一行都要你自己确认才会进账本。"
        aside={
          <Link className="btn btn-ghost" to="/bills/import">
            改用 Excel 导入
          </Link>
        }
      />

      <ol className="stepper">
        {['选图与识别', '核对识别结果', '检查与确认', '导入结果'].map((label, index) => (
          <li
            key={label}
            className={`stepper-item${step === index + 1 ? ' active' : ''}${step > index + 1 ? ' done' : ''}`}
          >
            <span className="stepper-index">{index + 1}</span>
            <span>{label}</span>
          </li>
        ))}
      </ol>

      {!configured && (
        <Note tone="warn" title="还没有配置图片识别模型">
          现在读不了截图。请在 <strong>backend\.env</strong> 里填好 <strong>VISION_AI_BASE_URL</strong>、
          <strong>VISION_AI_MODEL</strong>、<strong>VISION_AI_API_KEY</strong> 三项并重启服务。
          没配也可以照常用 Excel 导入和手动记账。
        </Note>
      )}

      {configured && quotaLeft !== undefined && (
        <Note tone="info" title="今天的识别次数">
          今天已经用了 {asNumber(quotaUsed)} 次，还剩 {asNumber(quotaLeft)} 次
          {quotaLimit ? `（每人每天上限 ${asNumber(quotaLimit)} 次）` : ''}。
          {serviceLeft !== undefined ? `整台服务今天还剩 ${asNumber(serviceLeft)} 次。` : ''}
          一张图算一次；同一张图重新识别会再算一次，失败的那次也算。
        </Note>
      )}

      {configured && (
        <section className={`section consent-card${consentAgreed ? ' consent-ok' : ''}`}>
          <div className="section-head">
            <h2 className="section-title">是否允许把截图发给图片识别服务商</h2>
            <span className="section-note">
              {consentAgreed ? '已同意' : '还没同意 —— 没同意不会发出任何图片'}
            </span>
          </div>

          <ul className="consent-list">
            <li>
              <strong>发出去的是什么：</strong>你选的那几张截图的<strong>原图</strong>
              （图里的金额、商户、订单号都在里面），不是只发汇总数字。
            </li>
            <li>
              <strong>发出去做什么：</strong>让图片模型把每一笔交易读成文字行，供你自己核对；
              模型给出的分类和金额都还要你确认才会进账本。
            </li>
            <li>
              <strong>原图怎么处理：</strong>先放在这台电脑的临时目录，识别成功后立刻删掉；
              识别失败会短暂保留，方便你直接重试，到期自动清理。图片不进 Git，也不会写进日志。
            </li>
            <li>
              <strong>和「AI 建议」的同意是分开的：</strong>只同意文本建议不会替你打开这一项，
              反过来也一样。
            </li>
          </ul>

          <div className="btn-row">
            {consentAgreed ? (
              <>
                <Tag tone="teal">已同意</Tag>
                {asText(status?.consent?.agreed_at) && (
                  <span className="field-hint">同意时间：{asText(status?.consent?.agreed_at)}</span>
                )}
                <button
                  type="button"
                  className="btn btn-quiet"
                  onClick={() => toggleConsent(false)}
                  disabled={consentBusy}
                >
                  {consentBusy ? '正在撤回…' : '撤回同意'}
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn"
                onClick={() => toggleConsent(true)}
                disabled={consentBusy}
              >
                {consentBusy ? '正在保存…' : '同意并把截图发给图片识别服务商'}
              </button>
            )}
          </div>
          {!consentAgreed && (
            <p className="field-hint">
              不同意也可以继续用 Excel 导入和手动记账，这两条路都不会调用模型。
            </p>
          )}
        </section>
      )}

      {error && (
        <Note tone="error" title="这次没成功">
          {asText(error)}
        </Note>
      )}

      {step === 1 && (
        <section className="section">
          <div className="section-head">
            <h2 className="section-title">选择截图</h2>
            <span className="section-note">
              支持 PNG / JPG，一次最多 {MAX_FILES} 张，每张不超过 8 MB
            </span>
          </div>

          <div className="upload-box">
            <input
              ref={fileInput}
              id="shot-input"
              type="file"
              accept="image/png,image/jpeg,image/jpg"
              multiple
              onChange={handlePick}
              style={{ display: 'none' }}
            />
            <label className="btn btn-ghost upload-label" htmlFor="shot-input">
              点这里选截图（可以多选）
            </label>
            <p className="field-hint">
              截图只放在这台电脑的临时目录里，识别完默认删掉原图；不会进 Git，也不会出现在任何日志里。
              <strong>截图里有你的支付信息（金额、商户、订单号），确认清楚了再上传。</strong>
            </p>
          </div>

          {files.length > 0 && (
            <ul className="shot-list">
              {files.map((file, index) => (
                <li className="shot-item" key={`${file.name}-${index}`}>
                  <span className="shot-name">{file.name}</span>
                  <span className="shot-meta">
                    {asText(file.type, '')} · {formatSize(file.size)}
                  </span>
                  <button type="button" className="btn btn-quiet btn-sm" onClick={() => removeFile(index)}>
                    删除
                  </button>
                </li>
              ))}
            </ul>
          )}

          <div className="form-grid">
            <Field label="账单来自哪个平台" hint="留空就让模型判断；判断不出来会让你自己选">
              <select className="select" value={platform} onChange={(event) => setPlatform(event.target.value)}>
                {PLATFORMS.map((item) => (
                  <option key={item.key || 'auto'} value={item.key}>
                    {item.label}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <div className="btn-row">
            <button
              type="button"
              className="btn"
              onClick={handleRecognize}
              disabled={busy === 'recognize' || !files.length || !configured || !consentAgreed}
            >
              {busy === 'recognize' ? '正在识别…' : '开始识别'}
            </button>
            <Link className="btn btn-quiet" to="/bills">
              回到账单记录
            </Link>
            {busy === 'recognize' && (
              <span className="field-hint">
                {busyText || '正在等模型返回'}；别关这个窗口，超过 150 秒会自己停下并报错。
              </span>
            )}
            {configured && !consentAgreed && (
              <span className="field-hint">上面同意之后才能开始识别。</span>
            )}
          </div>
        </section>
      )}

      {step === 2 && (
        <section className="section">
          <div className="section-head">
            <h2 className="section-title">核对识别结果</h2>
            <span className="section-note">改动只影响这一批，不会动已有账单</span>
          </div>

          <div className="trio">
            <div className="trio-cell">
              <span className="trio-label">识别到的行</span>
              <span className="trio-value">{rows.length}</span>
            </div>
            <div className="trio-cell">
              <span className="trio-label">可以直接导入</span>
              <span className="trio-value">{selectableRows.length}</span>
            </div>
            <div className="trio-cell">
              <span className="trio-label">本页已勾选</span>
              <span className="trio-value">{selectedCount}</span>
            </div>
          </div>

          <Note tone="info" title="平台判断">
            {asText(recognized?.platform?.note, '平台无法确认，请选择')}
            {' '}
            <select
              className="select"
              value={asText(recognized?.platform?.platform, 'unknown')}
              onChange={(event) =>
                setRecognized((prev) => ({
                  ...prev,
                  platform: { ...(prev?.platform || {}), platform: event.target.value, source: 'user', note: '平台来自用户选择' },
                }))
              }
            >
              <option value="alipay">支付宝</option>
              <option value="wechat">微信</option>
              <option value="other">其他平台</option>
              <option value="unknown">不确定</option>
            </select>
          </Note>

          <ul className="shot-list">
            {asList(recognized?.files).map((item, index) => (
              <li className="shot-item" key={`${asText(item?.image_id, String(index))}`}>
                <span className="shot-name">{asText(item?.filename, '截图')}</span>
                <span className="shot-meta">
                  {asText(item?.status_label, STATUS_LABELS[asText(item?.status, '')] || '已处理')}
                  {asNumber(item?.rows, 0) > 0 ? ` · ${asNumber(item.rows)} 行` : ''}
                  {asText(item?.error) ? ` · ${asText(item.error)}` : ''}
                </span>
              </li>
            ))}
          </ul>

          {asList(recognized?.warnings).length > 0 && (
            <Note tone="warn" title="识别时的一些提示">
              <ul>
                {asList(recognized.warnings).map((item, index) => (
                  <li key={index}>{asText(item)}</li>
                ))}
              </ul>
            </Note>
          )}

          {rows.length === 0 ? (
            <Note tone="warn" title="没有读到任何交易">
              换一张更清楚的截图，或者先用 Excel 导入。
            </Note>
          ) : (
            <div className="table-wrap">
              <table className="ledger preview-table">
                <thead>
                  <tr>
                    <th className="num">选择</th>
                    <th>日期</th>
                    <th>商户 / 商品</th>
                    <th>金额</th>
                    <th>方向</th>
                    <th>状态</th>
                    <th>分类</th>
                    <th>结论</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => {
                    const values = currentValues(row)
                    const issues = rowIssues(row)
                    const action = rowAction(row)
                    const checked = computeRowSelected('import', excluded, row.row_no)
                    return (
                      <tr key={row.row_no} className={action === 'import' ? '' : 'row-skip'}>
                        <td className="num">
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={action !== 'import'}
                            onChange={() => toggleRow(row)}
                            aria-label={`选择第 ${row.row_no} 行`}
                          />
                        </td>
                        <td>
                          <input
                            className="input"
                            value={asText(values.trade_date)}
                            placeholder={asText(values.date_partial) ? `${asText(values.date_partial)}（补年份）` : ''}
                            onChange={(event) => updateRow(row, 'trade_date', event.target.value)}
                          />
                          {!asText(values.trade_date) && asText(values.date_partial) && (
                            <select
                              className="select"
                              aria-label={`第 ${row.row_no} 行补年份`}
                              defaultValue=""
                              onChange={(event) => {
                                const year = event.target.value
                                if (!year) return
                                updateRow(row, 'trade_date', `${year}-${asText(values.date_partial)}`)
                              }}
                            >
                              <option value="">选年份补齐日期…</option>
                              {yearChoices().map((year) => (
                                <option key={year} value={year}>
                                  {year} 年
                                </option>
                              ))}
                            </select>
                          )}
                        </td>
                        <td>
                          <input
                            className="input"
                            value={asText(values.merchant)}
                            onChange={(event) => updateRow(row, 'merchant', event.target.value)}
                          />
                          <input
                            className="input"
                            placeholder="商品"
                            value={asText(values.product)}
                            onChange={(event) => updateRow(row, 'product', event.target.value)}
                          />
                        </td>
                        <td className="num">
                          <MoneyInput
                            value={asText(edits[row.row_no]?.values?.amount ?? '')}
                            onChange={(event) => updateRow(row, 'amount', event.target.value)}
                            placeholder={values.amount_cents ? formatCents(values.amount_cents) : '0.00'}
                          />
                        </td>
                        <td>
                          <select
                            className="select"
                            value={asText(values.direction)}
                            onChange={(event) => updateRow(row, 'direction', event.target.value)}
                          >
                            <option value="">请选择</option>
                            {DIRECTIONS.map((item) => (
                              <option key={item.key} value={item.key}>
                                {item.label}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <select
                            className="select"
                            value={asText(values.status)}
                            onChange={(event) => updateRow(row, 'status', event.target.value)}
                          >
                            <option value="">请选择</option>
                            {STATUSES.map((item) => (
                              <option key={item.key} value={item.key}>
                                {item.label}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <select
                            className="select"
                            value={asText(values.category)}
                            onChange={(event) => {
                              updateRow(row, 'category', event.target.value)
                              if (memoryDecision[row.row_no]) {
                                setMemoryDecision((prev) => ({ ...prev, [row.row_no]: 'edit' }))
                              }
                            }}
                          >
                            <option value="">请选择</option>
                            {categories.map((item) => (
                              <option key={item} value={item}>
                                {item}
                              </option>
                            ))}
                          </select>
                          {row.memory && (
                            <div className="memory-hint">
                              <span className="memory-tag">
                                按你以前给「{asText(row.memory.merchant_key || values.merchant, '这个商户')}
                                」定的分类：{asText(row.memory.category)}
                              </span>
                              <span className="memory-actions">
                                {memoryDecision[row.row_no] === 'adopt' ? (
                                  <span className="field-hint">已采用</span>
                                ) : memoryDecision[row.row_no] === 'skip' ? (
                                  <span className="field-hint">这次没用这条记忆</span>
                                ) : (
                                  <>
                                    <button
                                      type="button"
                                      className="btn btn-quiet btn-sm"
                                      onClick={() => decideMemory(row, 'adopt')}
                                    >
                                      采用
                                    </button>
                                    <button
                                      type="button"
                                      className="btn btn-quiet btn-sm"
                                      onClick={() => decideMemory(row, 'skip')}
                                    >
                                      本次不采用
                                    </button>
                                  </>
                                )}
                              </span>
                            </div>
                          )}
                        </td>
                        <td>
                          <Tag tone={action === 'import' ? 'teal' : 'demo'}>
                            {action === 'import' ? '可导入' : '待处理'}
                          </Tag>
                          {issues.length > 0 && (
                            <ul className="issue-list">
                              {issues.map((issue, index) => (
                                <li key={index} className={issue.level === 'error' ? 'issue issue-error' : 'issue'}>
                                  {asText(issue.message)}
                                </li>
                              ))}
                            </ul>
                          )}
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
              className="btn"
              onClick={handleCheck}
              disabled={busy === 'check' || rows.length === 0}
            >
              {busy === 'check' ? '正在检查…' : '检查并预览'}
            </button>
            <button type="button" className="btn btn-quiet" onClick={restart} disabled={busy === 'check'}>
              重新选图
            </button>
            <span className="field-hint">检查不会写账本；真正写入要再点一次「确认导入」。</span>
          </div>
        </section>
      )}

      {step === 3 && summary && (
        <ReviewStep
          summary={summary}
          keepRows={keepRows}
          ownRows={ownRows}
          onToggleKeep={(rowNo) =>
            setKeepRows((prev) => {
              const next = new Set(prev)
              if (next.has(rowNo)) next.delete(rowNo)
              else next.add(rowNo)
              return next
            })
          }
          onToggleOwn={(rowNo, value) => setOwnRows((prev) => ({ ...prev, [rowNo]: value }))}
          onRecheck={handleCheck}
          onConfirm={handleConfirm}
          onBack={() => setStep(2)}
          busy={busy}
          pageIndex={reviewPage}
          setPageIndex={setReviewPage}
        />
      )}

      {step === 4 && result && <ResultStep result={result} onRestart={restart} />}
    </>
  )
}

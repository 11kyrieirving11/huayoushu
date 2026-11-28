import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'

import { api } from '../api.js'
import {
  formatCents,
  formatDateFull,
  parseYuanToCents,
  todayIso,
  DIRECTION_LABELS,
  SOURCE_LABELS,
  STATUS_LABELS,
} from '../format.js'
import { useMeta } from '../meta.js'
import { ConfirmModal, Field, Loading, MoneyInput, Note, PageHead, Segmented, Tag } from '../components/ui.jsx'
import { IconRefresh, IconPlus, IconUpload, IconImage } from '../components/icons.jsx'

const PAGE_SIZE = 1000

/** 交易性质：钱花出去了，但不一定是「消费」（转账、红包、提现充值都不算）。 */
const NATURE_LABELS = {
  consumption: '消费',
  other: '其他支出',
  transfer: '转账',
  redpacket: '红包',
  withdraw: '提现',
  topup: '充值',
  refund: '退款',
  internal: '账户内部',
}

/** 分类是谁定的：标出来，用户才知道这个分类该不该信。 */
const CATEGORY_SOURCE_LABELS = {
  user: '你改的',
  user_rule: '你的规则',
  platform: '平台分类',
  rule: '关键词规则',
  default: '没认出来',
  model: '待核对',
}

const PLATFORM_LABELS = {
  alipay: '支付宝',
  wechat: '微信',
  other: '其他平台',
  unknown: '不确定',
}

function newUuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  return `manual-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}

const EMPTY_FORM = () => ({
  trade_date: todayIso(),
  direction: 'expense',
  amount: '',
  merchant: '',
  category: '餐饮',
  status: 'success',
  note: '',
  requestId: newUuid(),
})

function rowToForm(row) {
  return {
    trade_date: row.trade_date,
    direction: row.direction,
    amount: (row.amount_cents / 100).toFixed(2),
    merchant: row.merchant || '',
    category: row.category,
    status: row.status,
    note: row.note || '',
    // 余额口径归属：'auto' = 由程序按录入顺序判断；'1' = 已含在余额里不扣；'0' = 余额之后的新支出要扣
    snapshot_excluded:
      row.snapshot_excluded === null || row.snapshot_excluded === undefined
        ? 'auto'
        : String(row.snapshot_excluded),
  }
}

function statusClass(status) {
  if (status === 'success') return 'c-status-pill'
  if (status === 'pending') return 'c-status-pill pending'
  return 'c-status-pill void'
}

export default function Bills() {
  const meta = useMeta()

  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [serverSummary, setServerSummary] = useState(null)
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState(null)

  const [form, setForm] = useState(EMPTY_FORM)
  const [showForm, setShowForm] = useState(false)
  const [saving, setSaving] = useState(false)
  const [status, setStatus] = useState(null)
  const [filter, setFilter] = useState('all')
  const [pendingDelete, setPendingDelete] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [busyRow, setBusyRow] = useState(null)
  const [editing, setEditing] = useState(null)
  const [editDraft, setEditDraft] = useState(null)
  const [editSaving, setEditSaving] = useState(false)
  const [editError, setEditError] = useState(null)

  // 阶段 2C：真实账单会有 200 多笔，必须有筛选和批量改分类，否则分类占比永远准不了。
  const [searchParams] = useSearchParams()
  const [platformFilter, setPlatformFilter] = useState('all')
  const [natureFilter, setNatureFilter] = useState('all')
  const [sourceFilter, setSourceFilter] = useState('all')
  const [categorySourceFilter, setCategorySourceFilter] = useState('all')
  const [onlyUncategorized, setOnlyUncategorized] = useState(false)
  const [selectedIds, setSelectedIds] = useState(() => new Set())
  const [bulkCategory, setBulkCategory] = useState('餐饮')
  const [bulkNature, setBulkNature] = useState('')
  const [bulkBusy, setBulkBusy] = useState(false)
  const [aiBusy, setAiBusy] = useState(false)
  const [aiError, setAiError] = useState('')
  const [aiCandidates, setAiCandidates] = useState([])
  // 已分类复核是**另一个**操作：不进 aiCandidates，免得和"猜分类"混在一起
  const [reviewBusy, setReviewBusy] = useState(false)
  const [reviewError, setReviewError] = useState('')
  const [reviewCandidates, setReviewCandidates] = useState([])

  useEffect(() => {
    const wanted = searchParams.get('filter')
    if (wanted === 'uncategorized') setOnlyUncategorized(true)
    if (wanted === 'transfer') setNatureFilter('transfer')
    // 从概览「退款性质待确认」跳过来时，直接筛出退款行
    if (wanted === 'refund') setFilter('refund')
  }, [searchParams])

  const load = async () => {
    setLoading(true)
    setListError(null)
    try {
      const first = await api.listTransactions(`?limit=${PAGE_SIZE}&offset=0`)
      const allRows = [...(first.items || [])]
      while (allRows.length < first.total) {
        const page = await api.listTransactions(`?limit=${PAGE_SIZE}&offset=${allRows.length}`)
        if (!page.items?.length) break
        allRows.push(...page.items)
      }
      setRows(allRows)
      setTotal(first.total)
      setServerSummary(first.summary || null)
    } catch (err) {
      setListError(err.message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const filtered = useMemo(() => {
    return rows.filter((row) => {
      if (filter === 'transfer') {
        if (row.direction !== 'transfer' && row.nature !== 'transfer') return false
      } else if (filter !== 'all' && row.direction !== filter) return false
      if (platformFilter !== 'all' && (row.external_platform || 'unknown') !== platformFilter) return false
      if (natureFilter !== 'all' && (row.nature || 'other') !== natureFilter) return false
      if (sourceFilter !== 'all' && row.source !== sourceFilter) return false
      if (categorySourceFilter !== 'all' && (row.category_source || 'default') !== categorySourceFilter) {
        return false
      }
      if (onlyUncategorized) {
        // 「待分类」= 支出、已确认、还挂在「其他」上、而且不是用户自己选的
        if (row.direction !== 'expense' || row.status !== 'success') return false
        if (row.category !== '其他') return false
        if (row.category_source === 'user') return false
      }
      return true
    })
  }, [rows, filter, platformFilter, natureFilter, sourceFilter, categorySourceFilter, onlyUncategorized])

  const selectableRows = useMemo(
    () => filtered.filter((row) => row.direction === 'expense'),
    [filtered],
  )
  const selectedCount = selectedIds.size
  const allSelected = selectableRows.length > 0 && selectableRows.every((row) => selectedIds.has(row.id))

  const toggleSelect = (row) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(row.id)) next.delete(row.id)
      else next.add(row.id)
      return next
    })
  }

  const toggleAll = () => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (allSelected) {
        for (const row of selectableRows) next.delete(row.id)
      } else {
        for (const row of selectableRows) next.add(row.id)
      }
      return next
    })
  }

  const applyBulkCategory = async () => {
    if (selectedIds.size === 0) return
    if (!bulkCategory && !bulkNature) {
      setStatus({ tone: 'warn', text: '分类和性质都空着，没东西可改。' })
      return
    }
    setBulkBusy(true)
    setStatus(null)
    try {
      const result = await api.bulkCategory({
        ids: [...selectedIds],
        ...(bulkCategory ? { category: bulkCategory } : {}),
        ...(bulkNature ? { nature: bulkNature } : {}),
      })
      setStatus({
        tone: result.updated > 0 ? 'ok' : 'warn',
        text: result.message,
      })
      setSelectedIds(new Set())
      load()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
    } finally {
      setBulkBusy(false)
    }
  }

  async function askAiForCategories() {
    if (aiBusy) return
    const ids = [...selectedIds]
    if (!ids.length) {
      setAiError('先勾几笔记录，再让 AI 猜分类。')
      return
    }
    setAiBusy(true)
    setAiError('')
    try {
      const key =
        typeof crypto !== 'undefined' && crypto.randomUUID
          ? crypto.randomUUID()
          : `req-${Date.now()}`
      const data = await api.aiClassify({ tx_ids: ids.slice(0, 20), request_key: key })
      setAiCandidates(data.candidates || [])
      if (!(data.candidates || []).length) setAiError('这次没有拿到可用的猜测，可以手动改分类。')
    } catch (err) {
      setAiError(err.message || 'AI 暂时用不了')
    } finally {
      setAiBusy(false)
    }
  }

  async function applyCandidate(candidate) {
    try {
      await api.updateTransaction(candidate.tx_id, { category: candidate.suggested_category })
      setAiCandidates((old) => old.filter((item) => item.tx_id !== candidate.tx_id))
      setSelectedIds((old) => {
        const next = new Set(old)
        next.delete(candidate.tx_id)
        return next
      })
      load()
    } catch (err) {
      setAiError(err.message || '应用失败')
    }
  }

  async function askAiForReview() {
    if (reviewBusy) return
    const ids = [...selectedIds]
    if (!ids.length) {
      setReviewError('先勾几笔已经分好类的记录，再做复核。')
      return
    }
    setReviewBusy(true)
    setReviewError('')
    try {
      const key =
        typeof crypto !== 'undefined' && crypto.randomUUID
          ? crypto.randomUUID()
          : `rev-${Date.now()}`
      const data = await api.aiReview({ tx_ids: ids.slice(0, 20), request_key: key })
      const flagged = (data.candidates || []).filter((item) => item.has_suggestion)
      setReviewCandidates(flagged)
      if (!flagged.length) setReviewError('这次没有发现可疑的分类。')
    } catch (err) {
      setReviewError(err.message || 'AI 暂时用不了')
    } finally {
      setReviewBusy(false)
    }
  }

  async function applyReviewCandidate(candidate) {
    try {
      await api.updateTransaction(candidate.tx_id, { category: candidate.suggested_category })
      setReviewCandidates((old) => old.filter((item) => item.tx_id !== candidate.tx_id))
      load()
    } catch (err) {
      setReviewError(err.message || '改分类失败')
    }
  }

  const resetFilters = () => {
    setPlatformFilter('all')
    setNatureFilter('all')
    setSourceFilter('all')
    setCategorySourceFilter('all')
    setOnlyUncategorized(false)
    setFilter('all')
  }

  const setField = (key, value) => setForm((prev) => ({ ...prev, [key]: value }))

  const handleSubmit = async (event) => {
    event.preventDefault()
    let amount
    try {
      amount = parseYuanToCents(form.amount)
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
      return
    }
    if (!form.trade_date) {
      setStatus({ tone: 'error', text: '请选择交易日期' })
      return
    }
    setSaving(true)
    setStatus(null)
    try {
      const result = await api.createTransaction({
        trade_date: form.trade_date,
        amount_cents: amount,
        direction: form.direction,
        status: form.status,
        merchant: form.merchant.trim(),
        category: form.category,
        note: form.note.trim(),
        client_request_id: form.requestId,
      })
      setStatus({
        tone: result.created ? 'ok' : 'warn',
        text: result.created ? '已记一笔，概览和预算会跟着更新。' : result.message,
      })
      if (result.created) {
        setForm({ ...EMPTY_FORM(), trade_date: form.trade_date })
      }
      load()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
    } finally {
      setSaving(false)
    }
  }

  const patchRow = async (row, patch, successText) => {
    setBusyRow(row.id)
    setStatus(null)
    try {
      await api.updateTransaction(row.id, patch)
      if (successText) setStatus({ tone: 'ok', text: successText })
      load()
      return true
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
      return false
    } finally {
      setBusyRow(null)
    }
  }

  const changeCategory = async (row, category) => {
    if (category === row.category) return
    await patchRow(row, { category }, '分类改好了，统计已经重算。')
  }

  const openEdit = (row) => {
    setEditing(row)
    setEditDraft(rowToForm(row))
    setEditError(null)
  }

  const saveEdit = async () => {
    if (!editing || !editDraft) return
    let amount
    try {
      amount = parseYuanToCents(editDraft.amount)
    } catch (err) {
      setEditError(err.message)
      return
    }
    if (!editDraft.trade_date) {
      setEditError('请选择交易日期')
      return
    }
    setEditSaving(true)
    setEditError(null)
    const ok = await patchRow(
      editing,
      {
        trade_date: editDraft.trade_date,
        direction: editDraft.direction,
        amount_cents: amount,
        merchant: editDraft.merchant.trim(),
        category: editDraft.category,
        status: editDraft.status,
        note: editDraft.note.trim(),
        snapshot_excluded:
          editDraft.snapshot_excluded === 'auto' ? null : Number(editDraft.snapshot_excluded),
      },
      '这条记录改好了，统计已经重算。',
    )
    setEditSaving(false)
    if (ok) {
      setEditing(null)
      setEditDraft(null)
    }
  }

  const confirmDelete = async () => {
    if (!pendingDelete) return
    setDeleting(true)
    try {
      const result = await api.deleteTransaction(pendingDelete.id)
      setStatus({ tone: 'ok', text: result.message })
      setPendingDelete(null)
      load()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
      setPendingDelete(null)
    } finally {
      setDeleting(false)
    }
  }

  const anyFilter =
    filter !== 'all' ||
    platformFilter !== 'all' ||
    natureFilter !== 'all' ||
    sourceFilter !== 'all' ||
    categorySourceFilter !== 'all' ||
    onlyUncategorized

  return (
    <div className="page">
      <PageHead
        title="账单记录"
        lede="每一笔都要你自己确认过才进来。转账和收入默认不算消费，可以在消费统计口径中调整。"
        aside={
          <div className="page-actions">
            <button className="btn" type="button" onClick={() => setShowForm((value) => !value)}>
              <IconPlus size={16} />
              {showForm ? '收起录入' : '记一笔'}
            </button>
            <Link className="btn btn-ghost" to="/bills/import">
              <IconUpload size={16} />
              导入 Excel
            </Link>
            <Link className="btn btn-ghost" to="/bills/import/screenshots">
              <IconImage size={16} />
              导入截图
            </Link>
            <Link className="btn btn-quiet" to="/settings#consumption-preferences">
              消费统计口径
            </Link>
            <button
              className="btn btn-quiet btn-icon"
              type="button"
              onClick={() => load()}
              disabled={loading}
              aria-label="刷新账单列表"
              title="刷新"
            >
              <IconRefresh size={16} />
            </button>
          </div>
        }
      />

      <p className="page-note">
        导入有两种：Excel 账单（支付宝、微信导出的 .xlsx 都能认出表头）和账单截图（PNG / JPG，读出来给你核对）。
        两种都走同一套检查、去重和确认，写完进同一本账。
      </p>

      {status ? (
        <Note tone={status.tone} title={status.tone === 'error' ? '没有成功' : undefined}>
          {status.text}
        </Note>
      ) : null}

      {showForm ? (
        <section className="section section-card">
          <div className="section-head">
            <h2 className="section-title">手动记一笔</h2>
            <span className="section-note">同一笔重复点提交不会记两遍</span>
          </div>
          <form onSubmit={handleSubmit}>
            <div className="form-grid">
              <Field label="交易日期" htmlFor="trade_date">
                <input
                  id="trade_date"
                  type="date"
                  value={form.trade_date}
                  onChange={(event) => setField('trade_date', event.target.value)}
                />
              </Field>
              <Field label="收支方向" hint="转账不算消费，失败交易不计入支出">
                <select value={form.direction} onChange={(event) => setField('direction', event.target.value)}>
                  {Object.entries(DIRECTION_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="金额" htmlFor="amount">
                <MoneyInput id="amount" value={form.amount} onChange={(value) => setField('amount', value)} />
              </Field>
              <Field label="商户 / 交易摘要" htmlFor="merchant" hint="比如「一鸣真鲜奶吧」或「食堂」">
                <input
                  id="merchant"
                  value={form.merchant}
                  maxLength={60}
                  placeholder="选填"
                  onChange={(event) => setField('merchant', event.target.value)}
                />
              </Field>
              <Field label="消费分类">
                <select value={form.category} onChange={(event) => setField('category', event.target.value)}>
                  {meta.categories.map((item) => (
                    <option key={item.key} value={item.key}>
                      {item.key}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="交易状态" hint="不确定就先放「待确认」，它不会计入预算">
                <select value={form.status} onChange={(event) => setField('status', event.target.value)}>
                  {Object.entries(STATUS_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="备注" htmlFor="note">
                <input
                  id="note"
                  value={form.note}
                  maxLength={120}
                  placeholder="选填"
                  onChange={(event) => setField('note', event.target.value)}
                />
              </Field>
            </div>
            <div className="btn-row" style={{ marginTop: 16 }}>
              <button className="btn" type="submit" disabled={saving}>
                {saving ? '保存中…' : '记下这笔'}
              </button>
              <button
                className="btn btn-ghost"
                type="button"
                onClick={() => {
                  setForm(EMPTY_FORM())
                  setStatus(null)
                }}
              >
                清空表单
              </button>
            </div>
          </form>
        </section>
      ) : null}

      <div className="trio">
        <div className="trio-cell">
          <span className="trio-label">支出合计</span>
          <span className="trio-value">{formatCents(serverSummary?.expense || 0)}</span>
          <span className="trio-note">全部 {total} 笔记录里的已确认支出</span>
        </div>
        <div className="trio-cell">
          <span className="trio-label">退款合计</span>
          <span className="trio-value">{formatCents(serverSummary?.refund || 0)}</span>
          <span className="trio-note">
            全部成功退款，含红包/转账退回；概览里的「消费退款」只算消费那一类
          </span>
        </div>
        <div className="trio-cell">
          <span className="trio-label">收入 / 转账</span>
          <span className="trio-value">
            {formatCents(serverSummary?.income || 0)} / {formatCents(serverSummary?.transfer || 0)}
          </span>
          <span className="trio-note">收入含收到的转账；转账为转入与转出合计，两者可能重叠。是否计入消费可在统计口径中调整。</span>
        </div>
      </div>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">全部记录</h2>
          <Segmented
            value={filter}
            onChange={setFilter}
            options={[
              { value: 'all', label: `全部 ${rows.length}` },
              { value: 'expense', label: '支出' },
              { value: 'refund', label: '退款' },
              { value: 'income', label: '收入' },
              { value: 'transfer', label: '转账' },
            ]}
          />
        </div>

        <div className="bl-filters">
          <Field label="平台">
            <select value={platformFilter} onChange={(event) => setPlatformFilter(event.target.value)}>
              <option value="all">全部平台</option>
              <option value="alipay">支付宝</option>
              <option value="wechat">微信</option>
              <option value="other">其他平台</option>
              <option value="unknown">不确定</option>
            </select>
          </Field>
          <Field label="性质">
            <select value={natureFilter} onChange={(event) => setNatureFilter(event.target.value)}>
              <option value="all">全部性质</option>
              <option value="consumption">消费</option>
              <option value="other">其他支出</option>
              <option value="transfer">转账</option>
              <option value="redpacket">红包</option>
              <option value="withdraw">提现</option>
              <option value="topup">充值</option>
              <option value="refund">退款</option>
              <option value="internal">账户内部</option>
            </select>
          </Field>
          <Field label="来源">
            <select value={sourceFilter} onChange={(event) => setSourceFilter(event.target.value)}>
              <option value="all">全部来源</option>
              {Object.entries(SOURCE_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="分类来源">
            <select
              value={categorySourceFilter}
              onChange={(event) => setCategorySourceFilter(event.target.value)}
            >
              <option value="all">全部</option>
              {Object.entries(CATEGORY_SOURCE_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </Field>
          <label className="bl-check">
            <input
              type="checkbox"
              checked={onlyUncategorized}
              onChange={(event) => setOnlyUncategorized(event.target.checked)}
            />
            <span>只看还没分类的</span>
          </label>
          <div className="bl-filters-foot">
            <button className="btn btn-quiet btn-sm" type="button" onClick={resetFilters}>
              清空筛选
            </button>
            {anyFilter ? <span className="field-hint">筛选作用于全部账单记录。</span> : null}
          </div>
        </div>

        {selectedCount > 0 ? (
          <div className="bl-bulk">
            <span className="bl-bulk-count">
              已选 <b>{selectedCount}</b> 笔
            </span>
            <select value={bulkCategory} onChange={(event) => setBulkCategory(event.target.value)}>
              <option value="">不改分类</option>
              {meta.categories.map((item) => (
                <option key={item.key} value={item.key}>
                  {item.key}
                </option>
              ))}
            </select>
            <select value={bulkNature} onChange={(event) => setBulkNature(event.target.value)}>
              <option value="">不改性质</option>
              <option value="consumption">消费</option>
              <option value="other">其他支出</option>
              <option value="transfer">转账</option>
              <option value="redpacket">红包</option>
            </select>
            <button className="btn btn-sm" type="button" onClick={applyBulkCategory} disabled={bulkBusy}>
              {bulkBusy ? '正在改…' : '批量应用'}
            </button>
            <button
              className="btn btn-ghost btn-sm"
              type="button"
              onClick={askAiForCategories}
              disabled={aiBusy || bulkBusy}
            >
              {aiBusy ? 'AI 正在猜…' : '让 AI 猜分类'}
            </button>
            <button
              className="btn btn-quiet btn-sm"
              type="button"
              onClick={askAiForReview}
              disabled={reviewBusy || bulkBusy}
            >
              {reviewBusy ? 'AI 正在复核…' : '复核已分类'}
            </button>
            <button
              className="btn btn-quiet btn-sm"
              type="button"
              onClick={() => setSelectedIds(new Set())}
              disabled={bulkBusy}
            >
              取消选择
            </button>
          </div>
        ) : null}

        {aiError ? (
          <Note tone="warn" title="AI 分类没有完成">
            {aiError}
          </Note>
        ) : null}

        {aiCandidates.length ? (
          <div className="ai-candidates">
            <div className="ai-label">
              AI 猜的分类（{aiCandidates.length} 笔，确认后才生效，不会自动改）
            </div>
            <div className="ai-candidate-table-wrap">
              <table className="ledger ai-candidate-table ai-candidate-table-guess">
                <colgroup>
                  <col className="candidate-col-record" />
                  <col className="candidate-col-current" />
                  <col className="candidate-col-suggestion" />
                  <col className="candidate-col-source" />
                  <col className="candidate-col-reason" />
                  <col className="candidate-col-action" />
                </colgroup>
                <thead>
                  <tr>
                    <th>记录</th>
                    <th>现在</th>
                    <th>建议</th>
                    <th>来源</th>
                    <th>理由</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {aiCandidates.map((item) => (
                    <tr key={item.tx_id}>
                      <td>
                        {item.merchant || '（没有商户名）'}
                        <span className="cell-sub">{formatCents(item.amount_cents)}</span>
                      </td>
                      <td>{item.current_category}</td>
                      <td>
                        <b>{item.suggested_category}</b>
                      </td>
                      <td>
                        <Tag tone={item.source === 'memory' ? 'teal' : 'ghost'}>
                          {item.source === 'memory' ? '来自你的记忆' : 'AI 判断'}
                        </Tag>
                      </td>
                      <td className="cell-sub candidate-reason">{item.reason || '看不出特别的原因'}</td>
                      <td className="candidate-action-cell">
                        <button className="btn btn-sm" type="button" onClick={() => applyCandidate(item)}>
                          用这个
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="btn-row">
              <button className="btn btn-quiet btn-sm" type="button" onClick={() => setAiCandidates([])}>
                全部不采用
              </button>
            </div>
          </div>
        ) : null}

        {reviewError ? (
          <Note tone="warn" title="分类复核没有完成">
            {reviewError}
          </Note>
        ) : null}

        {reviewCandidates.length ? (
          <div className="ai-candidates">
            <div className="ai-label">
              复核结果（{reviewCandidates.length} 笔觉得可能不对，确认后才改，不会自动改）
            </div>
            <div className="ai-candidate-table-wrap">
              <table className="ledger ai-candidate-table ai-candidate-table-review">
                <colgroup>
                  <col className="candidate-col-record" />
                  <col className="candidate-col-current" />
                  <col className="candidate-col-suggestion" />
                  <col className="candidate-col-reason" />
                  <col className="candidate-col-review-actions" />
                </colgroup>
                <thead>
                  <tr>
                    <th>记录</th>
                    <th>现在</th>
                    <th>AI 觉得更像</th>
                    <th>理由</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {reviewCandidates.map((item) => (
                    <tr key={item.tx_id}>
                      <td>
                        {item.merchant || '（没有商户名）'}
                        <span className="cell-sub">{formatCents(item.amount_cents)}</span>
                      </td>
                      <td>{item.current_category}</td>
                      <td>
                        <b>{item.suggested_category}</b>
                      </td>
                      <td className="cell-sub candidate-reason">{item.reason || '没有给出理由'}</td>
                      <td className="candidate-action-cell">
                        <div className="candidate-review-actions-inner">
                          <button
                            className="btn btn-sm"
                            type="button"
                            onClick={() => applyReviewCandidate(item)}
                          >
                            改成这个
                          </button>
                          <button
                            className="btn btn-quiet btn-sm"
                            type="button"
                            onClick={() =>
                              setReviewCandidates((old) => old.filter((row) => row.tx_id !== item.tx_id))
                            }
                          >
                            保持原样
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="btn-row">
              <button className="btn btn-quiet btn-sm" type="button" onClick={() => setReviewCandidates([])}>
                全部保持原样
              </button>
            </div>
          </div>
        ) : null}

        {loading ? <Loading label="正在读取账单…" /> : null}

        {listError ? (
          <Note tone="error" title="读取账单失败">
            {listError}
            <div className="btn-row" style={{ marginTop: 10 }}>
              <button className="btn btn-ghost btn-sm" onClick={() => load()}>
                重试
              </button>
            </div>
          </Note>
        ) : null}

        {!loading && !listError && filtered.length === 0 ? (
          <div className="empty">
            <div className="empty-title">{rows.length === 0 ? '还没有任何记录' : '这个筛选下没有记录'}</div>
            <p className="empty-text">
              {rows.length === 0
                ? '先在上面记一笔，或者到「数据设置」装载一份明确标注为模拟数据的演示账单。'
                : '换一个筛选看看。'}
            </p>
          </div>
        ) : null}

        {filtered.length > 0 ? (
          <div className="bl-table">
            <div className="bl-head">
              <label className="c-check">
                <input
                  type="checkbox"
                  aria-label="全选当前筛选结果里的支出"
                  checked={allSelected}
                  disabled={selectableRows.length === 0}
                  onChange={toggleAll}
                />
              </label>
              <div className="c-desc">商户 / 摘要</div>
              <div className="c-date">日期</div>
              <div className="c-cat">分类</div>
              <div className="c-meta">
                <div className="c-nature">性质</div>
                <div className="c-source">来源</div>
                <div className="c-status">状态</div>
              </div>
              <div className="c-amount">金额</div>
              <div className="c-ops" />
            </div>

            {filtered.map((row) => (
              <div key={row.id} className={`bl-row ${row.status === 'pending' ? 'is-pending' : ''}`}>
                <label className="c-check">
                  <input
                    type="checkbox"
                    aria-label={`选择第 ${row.id} 笔`}
                    checked={selectedIds.has(row.id)}
                    disabled={row.direction !== 'expense'}
                    onChange={() => toggleSelect(row)}
                  />
                </label>

                <div className="c-desc">
                  <div className="c-merchant">{row.merchant || '未填写商户'}</div>
                  {row.product ? <span className="cell-sub">{row.product}</span> : null}
                  {row.note ? <span className="cell-sub">{row.note}</span> : null}
                  {row.purchase_name ? <span className="cell-sub">购买确认：{row.purchase_name}</span> : null}
                </div>

                <div className="c-body">
                  <div className="c-date">{formatDateFull(row.trade_date)}</div>

                  <div className="c-cat">
                    {row.direction === 'expense' ? (
                      <select
                        value={row.category}
                        disabled={busyRow === row.id}
                        aria-label={`第 ${row.id} 笔的分类`}
                        onChange={(event) => changeCategory(row, event.target.value)}
                      >
                        {meta.categories.map((item) => (
                          <option key={item.key} value={item.key}>
                            {item.key}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className="cell-sub">{row.category}</span>
                    )}
                    <span className="cell-sub">
                      {CATEGORY_SOURCE_LABELS[row.category_source] || row.category_source}
                    </span>
                  </div>
                </div>

                <div className="c-meta">
                  <div className="c-nature">
                    <span
                      className={`nature-tag ${row.nature === 'transfer' ? 'is-transfer' : ''} ${
                        row.nature === 'redpacket' ? 'is-redpacket' : ''
                      }`}
                    >
                      {NATURE_LABELS[row.nature] || row.nature}
                    </span>
                  </div>

                  <div className="c-source">
                    <span className="cell-sub">{SOURCE_LABELS[row.source] || row.source}</span>
                    {row.external_platform && row.external_platform !== 'unknown' ? (
                      <span className="cell-sub">
                        {PLATFORM_LABELS[row.external_platform] || row.external_platform}
                      </span>
                    ) : null}
                    {row.is_demo ? <Tag tone="demo">模拟</Tag> : null}
                  </div>

                  <div className="c-status">
                    {row.status === 'success' ? (
                      <span className="cell-sub">{STATUS_LABELS[row.status] || row.status}</span>
                    ) : (
                      <span className={statusClass(row.status)}>{STATUS_LABELS[row.status] || row.status}</span>
                    )}
                    {row.status === 'pending' ? (
                      <button
                        className="btn btn-quiet btn-sm"
                        disabled={busyRow === row.id}
                        onClick={() => patchRow(row, { status: 'success' }, '已确认，这笔现在计入预算。')}
                      >
                        确认
                      </button>
                    ) : null}
                  </div>
                </div>

                <div
                  className={`c-amount ${
                    row.status !== 'success'
                      ? 'muted'
                      : row.direction === 'income' || row.direction === 'refund'
                        ? 'income'
                        : 'expense'
                  }`}
                >
                  {row.direction === 'expense'
                    ? '−'
                    : row.direction === 'income' || row.direction === 'refund'
                      ? '+'
                      : '↔ '}
                  {formatCents(row.amount_cents)}
                  <span className="cell-sub">{DIRECTION_LABELS[row.direction]}</span>
                </div>

                <div className="c-ops">
                  <button className="btn btn-quiet btn-sm" onClick={() => openEdit(row)}>
                    编辑
                  </button>
                  <button className="btn btn-quiet btn-sm" onClick={() => setPendingDelete(row)}>
                    删除
                  </button>
                </div>
              </div>
            ))}
          </div>
        ) : null}

        {rows.length > 0 ? <p className="field-hint">已经显示全部 {total} 笔记录。</p> : null}
      </section>

      {editing && editDraft ? (
        <div className="modal-backdrop" onClick={() => (editSaving ? null : setEditing(null))}>
          <div className="modal modal-wide" onClick={(event) => event.stopPropagation()}>
            <h3>编辑这条记录</h3>
            <p>改完保存，概览和预算会立刻按新数字重算。原始数据只有你这里的这一份。</p>
            <div className="form-grid">
              <Field label="交易日期">
                <input
                  type="date"
                  value={editDraft.trade_date}
                  onChange={(event) => setEditDraft({ ...editDraft, trade_date: event.target.value })}
                />
              </Field>
              <Field label="收支方向">
                <select
                  value={editDraft.direction}
                  onChange={(event) => setEditDraft({ ...editDraft, direction: event.target.value })}
                >
                  {Object.entries(DIRECTION_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="金额">
                <MoneyInput
                  value={editDraft.amount}
                  onChange={(value) => setEditDraft({ ...editDraft, amount: value })}
                />
              </Field>
              <Field label="商户 / 交易摘要">
                <input
                  value={editDraft.merchant}
                  maxLength={60}
                  placeholder="选填"
                  onChange={(event) => setEditDraft({ ...editDraft, merchant: event.target.value })}
                />
              </Field>
              <Field label="消费分类">
                <select
                  value={editDraft.category}
                  onChange={(event) => setEditDraft({ ...editDraft, category: event.target.value })}
                >
                  {meta.categories.map((item) => (
                    <option key={item.key} value={item.key}>
                      {item.key}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="交易状态" hint="失败或关闭的交易不计入支出">
                <select
                  value={editDraft.status}
                  onChange={(event) => setEditDraft({ ...editDraft, status: event.target.value })}
                >
                  {Object.entries(STATUS_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="备注">
                <input
                  value={editDraft.note}
                  maxLength={120}
                  placeholder="选填"
                  onChange={(event) => setEditDraft({ ...editDraft, note: event.target.value })}
                />
              </Field>
              <Field
                label="余额口径归属"
                hint="只在「月中余额」口径下有用：这笔钱是不是已经包含在你填的那份余额里了"
              >
                <select
                  value={editDraft.snapshot_excluded}
                  onChange={(event) => setEditDraft({ ...editDraft, snapshot_excluded: event.target.value })}
                >
                  <option value="auto">自动判断（按录入顺序）</option>
                  <option value="1">已包含在余额里，不再扣一次</option>
                  <option value="0">余额之后的新支出，要扣</option>
                </select>
              </Field>
            </div>
            {editError ? (
              <Note tone="error" title="还不能保存">
                {editError}
              </Note>
            ) : null}
            <div className="modal-actions">
              <button className="btn btn-ghost" onClick={() => setEditing(null)} disabled={editSaving}>
                取消
              </button>
              <button className="btn" onClick={saveEdit} disabled={editSaving}>
                {editSaving ? '保存中…' : '保存修改'}
              </button>
            </div>
          </div>
        </div>
      ) : null}

      <ConfirmModal
        open={Boolean(pendingDelete)}
        title="删除这条记录？"
        text={
          pendingDelete
            ? `${formatDateFull(pendingDelete.trade_date)} ${pendingDelete.merchant || '未填写商户'} ${formatCents(
                pendingDelete.amount_cents,
              )}。删除后概览和预算会立刻重算，且无法撤销。${
                pendingDelete.purchase_id ? ' 它是一笔「确认购买」生成的支出，对应的购买记录会一起被标记为已撤销。' : ''
              }`
            : ''
        }
        confirmLabel="删除"
        danger
        busy={deleting}
        onCancel={() => setPendingDelete(null)}
        onConfirm={confirmDelete}
      />
    </div>
  )
}

import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { useAsync } from '../hooks.js'
import { formatCents, formatDateFull, parseYuanToCents, todayIso } from '../format.js'
import { useMeta } from '../meta.js'
import { ConfirmModal, Field, Loading, MoneyInput, Note, PageHead, Tag } from '../components/ui.jsx'
import { PurchaseAiPanel } from '../components/AiAdvice.jsx'

function newUuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  return `buy-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}

const EMPTY = () => ({
  name: '',
  price: '',
  category: '娱乐社交',
  purpose: '',
  urgency: 'medium',
  has_alternative: false,
  planned_date: '',
})

const VERDICT_TONE = {
  ok: 'teal',
  tight: 'demo',
  risk: 'rouge',
  insufficient: 'ghost',
}

export default function Purchase() {
  const meta = useMeta()
  const planState = useAsync(() => api.getPlan(), [])
  const listState = useAsync(() => api.listPurchases(), [])

  const [form, setForm] = useState(EMPTY)
  const [requestId, setRequestId] = useState(newUuid)
  const [analysis, setAnalysis] = useState(null)
  const [analyzing, setAnalyzing] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [status, setStatus] = useState(null)
  const [pendingCancel, setPendingCancel] = useState(null)
  const [cancelling, setCancelling] = useState(false)

  const [lastSubmitted, setLastSubmitted] = useState(null)

  const setField = (key, value) => setForm((prev) => ({ ...prev, [key]: value }))

  const budget = planState.data?.budget
  const hasPlan = Boolean(budget?.has_plan)

  useEffect(() => {
    setAnalysis(null)
  }, [form])

  const buildItem = () => {
    const name = form.name.trim()
    if (!name) throw new Error('先填一下想买的东西叫什么')
    const price = parseYuanToCents(form.price)
    return {
      name,
      price_cents: price,
      category: form.category,
      purpose: form.purpose.trim(),
      urgency: form.urgency,
      has_alternative: form.has_alternative,
      planned_date: form.planned_date || null,
    }
  }

  const handleAnalyze = async () => {
    let item
    try {
      item = buildItem()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
      return
    }
    setAnalyzing(true)
    setStatus(null)
    try {
      const result = await api.previewPurchase(item)
      setLastSubmitted(item)
      setAnalysis(result.analysis)
      // 每次「重新分析」都是一次新的确认机会，换一个新的幂等键
      setRequestId(newUuid())
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
    } finally {
      setAnalyzing(false)
    }
  }

  const handleConfirm = async () => {
    if (!analysis || !lastSubmitted) return
    setConfirming(true)
    setStatus(null)
    try {
      const result = await api.confirmPurchase({
        ...lastSubmitted,
        client_request_id: requestId,
        // 分析时按预计购买日期推算，记账也用同一天，两边口径才一致
        purchase_date: lastSubmitted.planned_date || todayIso(),
      })
      setStatus({
        tone: result.created ? 'ok' : 'warn',
        text: result.created
          ? `已经记成 ${formatCents(result.transaction.amount_cents)} 的支出，预算和概览都更新了。`
          : result.message || '这笔购买之前已经确认过了，没有重复记账。',
      })
      if (result.created) {
        setAnalysis(null)
        setForm(EMPTY())
        setRequestId(newUuid())
        listState.reload()
        planState.reload()
      }
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
    } finally {
      setConfirming(false)
    }
  }

  const handleCancel = async () => {
    if (!pendingCancel) return
    setCancelling(true)
    try {
      const result = await api.cancelPurchase(pendingCancel.id)
      setStatus({
        tone: 'ok',
        text: result.changed ? '已撤销这笔购买，对应支出已删除，预算恢复。' : '这笔购买已经不在生效状态了。',
      })
      setPendingCancel(null)
      listState.reload()
      planState.reload()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
      setPendingCancel(null)
    } finally {
      setCancelling(false)
    }
  }

  return (
    <div className="page">
      <PageHead
        title="购买分析"
        lede="先算清楚这笔钱从哪出，再决定买不买。分析只是预览，不会改账本；点「确认已购买」之后才会记一笔支出。"
        aside={
          <div className="page-actions">
            <Link className="btn btn-ghost btn-sm" to="/budget">
              调整预算
            </Link>
          </div>
        }
      />

      {planState.loading ? <Loading label="正在读取当前预算…" /> : null}

      {planState.error ? (
        <Note tone="error" title="读取预算失败">
          {planState.error}
        </Note>
      ) : null}

      {!planState.loading && !planState.error && !hasPlan ? (
        <Note tone="warn" title="还没有预算计划">
          购买分析需要先知道这个月有多少钱、哪些是必须花的。
          <Link to="/budget" style={{ marginLeft: 6, textDecoration: 'underline' }}>
            去填一份预算
          </Link>
        </Note>
      ) : null}

      {hasPlan ? (
        <div className="trio">
          <div className="trio-cell">
            <span className="trio-label">当前可用资金</span>
            <span className={`trio-value ${budget.totals.available_cents < 0 ? 'gap' : ''}`}>
              {formatCents(budget.totals.available_cents)}
            </span>
          </div>
          <div className="trio-cell">
            <span className="trio-label">自由额度</span>
            <span className={`trio-value ${budget.allocation.free_cents < 0 ? 'gap' : 'ok'}`}>
              {formatCents(budget.allocation.free_cents)}
            </span>
          </div>
          <div className="trio-cell">
            <span className="trio-label">已预留（必要+储蓄+缓冲）</span>
            <span className="trio-value">{formatCents(budget.allocation.reserved_cents)}</span>
          </div>
        </div>
      ) : null}

      {status ? (
        <Note tone={status.tone} title={status.tone === 'error' ? '没有成功' : undefined}>
          {status.text}
        </Note>
      ) : null}

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">想买什么</h2>
          <span className="section-note">填得越具体，算出来的说明越有用</span>
        </div>
        <div className="form-grid">
          <Field label="商品名称" htmlFor="name">
            <input
              id="name"
              value={form.name}
              maxLength={60}
              placeholder="例如：降噪耳机"
              onChange={(event) => setField('name', event.target.value)}
            />
          </Field>
          <Field label="价格" htmlFor="price">
            <MoneyInput id="price" value={form.price} onChange={(value) => setField('price', value)} />
          </Field>
          <Field label="对应预算类别">
            <select value={form.category} onChange={(event) => setField('category', event.target.value)}>
              {meta.categories.map((item) => (
                <option key={item.key} value={item.key}>
                  {item.key} — {item.hint}
                </option>
              ))}
            </select>
          </Field>
          <Field label="预计购买日期" htmlFor="planned_date" hint="选填，只用于记录">
            <input
              id="planned_date"
              type="date"
              value={form.planned_date}
              onChange={(event) => setField('planned_date', event.target.value)}
            />
          </Field>
          <Field label="用途" htmlFor="purpose" hint="不填的话，结论只能算「信息不足」">
            <input
              id="purpose"
              value={form.purpose}
              maxLength={200}
              placeholder="例如：跑步时听歌，现在的耳机线断了"
              onChange={(event) => setField('purpose', event.target.value)}
            />
          </Field>
          <div className="field field-span-2">
            <span className="field-label">紧迫程度</span>
            <div className="choice-row">
              {meta.urgency_options.map((option) => (
                <button
                  key={option.key}
                  type="button"
                  className={`choice ${form.urgency === option.key ? 'selected' : ''}`}
                  onClick={() => setField('urgency', option.key)}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
          <Field label="是否已有可用替代品" hint="有替代品时程序会提醒一句，但不会替你下结论">
            <div className="choice-row">
              <button
                type="button"
                className={`choice ${!form.has_alternative ? 'selected' : ''}`}
                onClick={() => setField('has_alternative', false)}
              >
                没有
              </button>
              <button
                type="button"
                className={`choice ${form.has_alternative ? 'selected' : ''}`}
                onClick={() => setField('has_alternative', true)}
              >
                有
              </button>
            </div>
          </Field>
        </div>
        <div className="btn-row">
          <button className="btn" onClick={handleAnalyze} disabled={analyzing || !hasPlan}>
            {analyzing ? '正在计算…' : analysis ? '重新分析' : '分析这笔购买'}
          </button>
          <span className="field-hint">分析不会写入账本</span>
        </div>
      </section>

      {analysis && analysis.ok === false ? (
        <Note tone="warn" title="暂时算不出影响">
          {analysis.message || '缺少预算计划，先回预算页填一份。'}
        </Note>
      ) : null}

      {analysis && analysis.ok !== false ? (
        <section className="section">
          <div className="section-head">
            <h2 className="section-title">这笔购买的影响</h2>
            <Tag tone={VERDICT_TONE[analysis.verdict] || 'ghost'}>{analysis.verdict_label}</Tag>
          </div>

          {analysis.outside_plan ? (
            <Note tone="warn" title="这笔不在当前计划期内">
              你选的预计购买日期是 {formatDateFull(analysis.planned_date)}，超出了预算计划的
              {formatDateFull(budget?.plan?.start_date)} 至 {formatDateFull(budget?.plan?.end_date)}
              。下面的数字是按这个价格、当前预算推算的参考值，不能当作「这笔钱已经在本期扣过」。
            </Note>
          ) : null}

          <div className="reconcile">
            <div className="reconcile-row">
              <span>
                可用资金
                {analysis.planned_date ? (
                  <span className="cell-sub">按 {formatDateFull(analysis.planned_date)} 购买计算</span>
                ) : null}
              </span>
              <span className="value">
                {formatCents(analysis.available_before_cents)} →{' '}
                <b className={analysis.available_after_cents < 0 ? 'gap' : ''}>
                  {formatCents(analysis.available_after_cents)}
                </b>
              </span>
            </div>
            <div className="reconcile-row">
              <span>
                自由额度（还剩）
                <span className="cell-sub">全期自由额度 {formatCents(analysis.free_total_cents)}</span>
              </span>
              <span className="value">
                {formatCents(analysis.free_before_cents)} →{' '}
                <b className={analysis.free_after_cents < 0 ? 'gap' : ''}>
                  {formatCents(analysis.free_after_cents)}
                </b>
              </span>
            </div>
            <div className="reconcile-row">
              <span>
                预留资金（必要还没花 + 储蓄 + 缓冲）
              </span>
              <span className="value">
                {formatCents(analysis.reserved_cents)} →{' '}
                {formatCents(analysis.reserved_after_cents)}
              </span>
            </div>
            <div className="reconcile-row">
              <span>
                「{analysis.category}」这一类
                {analysis.category_kind === 'necessary'
                  ? '（必要支出）'
                  : analysis.category_kind === 'budget'
                    ? '（分类预算）'
                    : '（未设预算）'}
              </span>
              <span className="value">
                {analysis.category_remaining_before_cents === null
                  ? '没有单独预算'
                  : `${formatCents(analysis.category_remaining_before_cents)} → ${formatCents(
                      analysis.category_remaining_after_cents,
                    )}`}
              </span>
            </div>
            <div className="reconcile-row total">
              <span>价格</span>
              <span className="value">{formatCents(analysis.price_cents)}</span>
            </div>
          </div>

          <div className="insight">
            {analysis.impacts.map((item, index) => (
              <div className="insight-item" key={index}>
                <span
                  className={`insight-marker ${
                    item.kind === 'deficit' ||
                    item.kind === 'reserved' ||
                    item.kind === 'period'
                      ? 'error'
                      : item.kind === 'focus' || item.kind === 'alternative'
                        ? 'warn'
                        : ''
                  }`}
                />
                <div className="insight-body">
                  <strong>{item.title}</strong>
                  <div>{item.detail}</div>
                </div>
              </div>
            ))}
          </div>

          {analysis.missing_info.length > 0 ? (
            <Note tone="warn" title="还差这些信息，补上之后结论会更具体">
              <ul>
                {analysis.missing_info.map((text, index) => (
                  <li key={index}>{text}</li>
                ))}
              </ul>
            </Note>
          ) : null}

          <div className="insight">
            {analysis.advice.map((text, index) => (
              <div className="insight-item" key={index}>
                <span className="insight-marker warn" />
                <div className="insight-body">{text}</div>
              </div>
            ))}
          </div>
          <Note tone="info" title="这些建议是程序规则生成的">
            上面每句话都由程序按你的数字拼出来，不构成对你的评价。下面的 AI 解释是可选的：开启后模型只负责换种说法，金额、判断和风险等级仍然是程序算的。
          </Note>

          <div className="btn-row">
            <button className="btn" onClick={handleConfirm} disabled={confirming}>
              {confirming ? '正在记入账本…' : '确认已购买'}
            </button>
            <button className="btn btn-ghost" onClick={() => setAnalysis(null)} disabled={confirming}>
              先不买
            </button>
            <span className="field-hint">确认后才会生成一笔支出；重复点击不会重复记账。</span>
          </div>
        </section>
      ) : null}

      <PurchaseAiPanel
        item={lastSubmitted}
        disabledHint={lastSubmitted ? null : '先在左面填好商品和价格，点一次「分析这笔购买」。'}
      />

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">购买记录</h2>
          <span className="section-note">撤销之后，对应的支出会被删除，预算自动恢复</span>
        </div>

        {listState.loading ? <Loading label="正在读取购买记录…" /> : null}
        {listState.error ? (
          <Note tone="error" title="读取失败">
            {listState.error}
          </Note>
        ) : null}

        {!listState.loading && !listState.error && (listState.data?.items?.length || 0) === 0 ? (
          <div className="empty">
            <div className="empty-title">还没有确认过任何购买</div>
            <p className="empty-text">上面分析完一笔，点「确认已购买」之后就会出现在这里。</p>
          </div>
        ) : null}

        {(listState.data?.items?.length || 0) > 0 ? (
          <div className="table-wrap">
            <table className="ledger">
              <thead>
                <tr>
                  <th>商品</th>
                  <th style={{ width: 110 }}>分类</th>
                  <th className="num" style={{ width: 120 }}>
                    价格
                  </th>
                  <th style={{ width: 110 }}>确认日期</th>
                  <th style={{ width: 80 }}>状态</th>
                  <th style={{ width: 64 }} />
                </tr>
              </thead>
              <tbody>
                {listState.data.items.map((row) => (
                  <tr key={row.id}>
                    <td>
                      {row.name}
                      {row.purpose ? <span className="cell-sub">{row.purpose}</span> : null}
                    </td>
                    <td>{row.category}</td>
                    <td className="num amount expense">{formatCents(row.price_cents)}</td>
                    <td className="num">{formatDateFull(row.purchase_date || row.created_at)}</td>
                    <td>
                      <Tag tone={row.status === 'bought' ? 'teal' : 'ghost'}>
                        {row.status === 'bought' ? '已购买' : '已撤销'}
                      </Tag>
                    </td>
                    <td>
                      {row.status === 'bought' ? (
                        <button className="btn btn-quiet" onClick={() => setPendingCancel(row)}>
                          撤销
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>

      <ConfirmModal
        open={Boolean(pendingCancel)}
        title="撤销这笔购买？"
        text={
          pendingCancel
            ? `「${pendingCancel.name}」${formatCents(pendingCancel.price_cents)}。撤销会删除它生成的那笔支出，预算和概览会立刻恢复。`
            : ''
        }
        confirmLabel="撤销"
        danger
        busy={cancelling}
        onCancel={() => setPendingCancel(null)}
        onConfirm={handleCancel}
      />
    </div>
  )
}

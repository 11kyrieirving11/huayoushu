import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { useAsync } from '../hooks.js'
import { centsToInput, formatCents, formatDateFull, monthRange, parseYuanToCents, todayIso } from '../format.js'
import { useMeta } from '../meta.js'
import { ConfirmModal, Field, Loading, MoneyInput, Note, PageHead, Segmented } from '../components/ui.jsx'

let rowKey = 0
const nextKey = () => `row-${++rowKey}`

function emptyDraft() {
  const { start, end, today } = monthRange()
  return {
    mode: 'total',
    start_date: start,
    end_date: end,
    baseline_date: start,
    include_baseline_day: true,
    opening: '',
    savings: '0.00',
    buffer: '0.00',
    focus_categories: [],
    necessary: [],
    category_budgets: [],
  }
}

function draftFromForm(form) {
  if (!form) return emptyDraft()
  const { start, end, today } = monthRange()
  return {
    mode: form.mode || 'total',
    start_date: form.start_date || start,
    end_date: form.end_date || end,
    baseline_date: form.baseline_date || start,
    include_baseline_day: form.include_baseline_day ?? true,
    opening: form.opening_cents ? centsToInput(form.opening_cents) : '',
    savings: centsToInput(form.savings_goal_cents || 0),
    buffer: centsToInput(form.buffer_cents || 0),
    focus_categories: form.focus_categories || [],
    necessary: (form.necessary || []).map((row) => ({
      key: nextKey(),
      name: row.name,
      category: row.category,
      amount: centsToInput(row.amount_cents),
    })),
    category_budgets: (form.category_budgets || []).map((row) => ({
      key: nextKey(),
      category: row.category,
      amount: centsToInput(row.amount_cents),
    })),
  }
}

function amountOf(text, label, { optional = true } = {}) {
  const raw = String(text ?? '').trim()
  if (!raw) {
    if (optional) return 0
    throw new Error(`请填写${label}`)
  }
  try {
    return parseYuanToCents(raw)
  } catch (error) {
    throw new Error(`${label}：${error.message}`)
  }
}

function buildPayload(draft) {
  const opening = amountOf(draft.opening, '可用生活费 / 剩余资金', { optional: false })
  const savings = amountOf(draft.savings, '储蓄目标')
  const buffer = amountOf(draft.buffer, '缓冲金额')
  const necessary = draft.necessary.map((row, index) => {
    const name = (row.name || '').trim()
    if (!name) throw new Error(`第 ${index + 1} 条必要支出还没有写名称`)
    if (!row.category) throw new Error(`「${name}」还没有选择分类`)
    return { name, category: row.category, amount_cents: amountOf(row.amount, `「${name}」的金额`) }
  })
  const category_budgets = draft.category_budgets.map((row, index) => {
    if (!row.category) throw new Error(`第 ${index + 1} 条分类预算还没有选择分类`)
    return { category: row.category, amount_cents: amountOf(row.amount, `「${row.category}」的分类预算`) }
  })
  return {
    mode: draft.mode,
    start_date: draft.start_date,
    end_date: draft.end_date,
    baseline_date: draft.baseline_date || undefined,
    include_baseline_day: draft.include_baseline_day,
    opening_cents: opening,
    savings_goal_cents: savings,
    buffer_cents: buffer,
    focus_categories: draft.focus_categories,
    necessary,
    category_budgets,
  }
}

export default function Budget() {
  const meta = useMeta()
  const { data, loading, error, reload } = useAsync(() => api.getPlan(), [])
  const [draft, setDraft] = useState(emptyDraft)
  const [savedPayload, setSavedPayload] = useState(null)
  const [preview, setPreview] = useState({ loading: false, budget: null, error: null, diff: null })
  const [status, setStatus] = useState(null)
  const [saving, setSaving] = useState(false)
  const [askDelete, setAskDelete] = useState(false)
  const initedRef = useRef(false)

  useEffect(() => {
    if (!data || initedRef.current) return
    initedRef.current = true
    const nextDraft = draftFromForm(data.form)
    setDraft(nextDraft)
    if (data.budget?.has_plan) {
      try {
        setSavedPayload(buildPayload(nextDraft))
      } catch {
        setSavedPayload(null)
      }
    }
  }, [data])

  // 参数一改就重算（不落库），让学生直观看到缺口和自由额度的变化
  useEffect(() => {
    if (!initedRef.current) return undefined
    let payload
    try {
      payload = buildPayload(draft)
    } catch (err) {
      setPreview({ loading: false, budget: null, error: err.message, diff: null })
      return undefined
    }
    const timer = setTimeout(() => {
      setPreview((prev) => ({ ...prev, loading: true, error: null }))
      api
        .previewPlan(payload)
        .then((result) => {
          setPreview({ loading: false, budget: result.budget, error: null, diff: result })
        })
        .catch((err) => setPreview({ loading: false, budget: null, error: err.message, diff: null }))
    }, 420)
    return () => clearTimeout(timer)
  }, [draft])

  const live = preview.budget
  const saved = data?.budget?.has_plan ? data.budget : null

  const dirty = useMemo(() => {
    if (!savedPayload) return true
    try {
      return JSON.stringify(buildPayload(draft)) !== JSON.stringify(savedPayload)
    } catch {
      return true
    }
  }, [draft, savedPayload])

  const setField = (key, value) => setDraft((prev) => ({ ...prev, [key]: value }))

  const switchMode = (mode) => {
    setDraft((prev) => {
      if (mode === 'total') {
        return { ...prev, mode, baseline_date: prev.start_date, include_baseline_day: true }
      }
      return {
        ...prev,
        mode,
        baseline_date: prev.baseline_date || todayIso(),
        include_baseline_day: false,
      }
    })
  }

  const addNecessary = () => {
    const used = new Set(draft.necessary.map((row) => row.category))
    const free = meta.categories.map((item) => item.key).find((key) => !used.has(key))
    setDraft((prev) => ({
      ...prev,
      necessary: [...prev.necessary, { key: nextKey(), name: '', category: free || '', amount: '' }],
    }))
  }

  const addCategoryBudget = () => {
    const used = new Set([
      ...draft.necessary.map((row) => row.category),
      ...draft.category_budgets.map((row) => row.category),
    ])
    const free = meta.categories.map((item) => item.key).find((key) => !used.has(key))
    if (!free) return
    setDraft((prev) => ({
      ...prev,
      category_budgets: [...prev.category_budgets, { key: nextKey(), category: free, amount: '' }],
    }))
  }

  const toggleFocus = (key) => {
    setDraft((prev) => {
      if (prev.focus_categories.includes(key)) {
        return { ...prev, focus_categories: prev.focus_categories.filter((item) => item !== key) }
      }
      if (prev.focus_categories.length >= 2) return prev
      return { ...prev, focus_categories: [...prev.focus_categories, key] }
    })
  }

  const handleSave = async () => {
    let payload
    try {
      payload = buildPayload(draft)
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
      return
    }
    setSaving(true)
    setStatus(null)
    try {
      const result = await api.savePlan(payload)
      setSavedPayload(payload)
      setPreview({ loading: false, budget: result.budget, error: null, diff: null })
      setStatus({
        tone: 'ok',
        text: result.warnings?.length
          ? `预算已保存，但有 ${result.warnings.length} 条需要注意的地方，见下方提示。`
          : '预算已保存。概览与购买分析都会按这份参数重新计算。',
      })
      initedRef.current = false
      reload()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async () => {
    try {
      await api.deletePlan()
      setAskDelete(false)
      setStatus({ tone: 'ok', text: '预算计划已删除，账单记录还在。' })
      initedRef.current = false
      setDraft(emptyDraft())
      setSavedPayload(null)
      reload()
    } catch (err) {
      setAskDelete(false)
      setStatus({ tone: 'error', text: err.message })
    }
  }

  if (loading) {
    return (
      <div className="page">
        <PageHead title="预算计划" />
        <Loading label="正在读取预算参数…" />
      </div>
    )
  }

  if (error) {
    return (
      <div className="page">
        <PageHead title="预算计划" />
        <Note tone="error" title="读取失败">
          {error}
        </Note>
        <div className="btn-row">
          <button className="btn" onClick={reload}>
            重试
          </button>
        </div>
      </div>
    )
  }

  const numbers = live || saved
  const allocation = numbers?.allocation
  const totals = numbers?.totals
  const necessaryUsed = new Map((numbers?.necessary || []).map((row) => [row.category, row]))
  const categoryUsed = new Map((numbers?.categories || []).map((row) => [row.category, row]))
  const usedNecessaryCats = new Set(draft.necessary.map((row) => row.category))
  const usedBudgetCats = new Set(draft.category_budgets.map((row) => row.category))

  return (
    <div className="page">
      <PageHead
        title="预算计划"
        lede="先选口径，再填钱。所有金额由程序按整数分计算，改动参数时下方会立刻重算，但只有点「保存」才会真正生效。"
        aside={
          <div className="page-actions">
            {saved ? (
              <button className="btn btn-danger btn-sm" onClick={() => setAskDelete(true)}>
                删除计划
              </button>
            ) : null}
            <button className="btn btn-sm" onClick={handleSave} disabled={saving}>
              {saving ? '保存中…' : '保存预算'}
            </button>
          </div>
        }
      />

      <Note tone="info" title="为什么要有两种口径">
        <ul>
          <li>
            <strong>全额口径（A）</strong>：你在计划开始时填写这个月的生活费总额，程序从计划开始日（含当天）起扣减支出。
          </li>
          <li>
            <strong>余额口径（B）</strong>：你在月中填写"此刻手头还剩多少"，程序只扣基线日之后的支出——之前的账单已经体现在余额里，再扣一次就是重复扣减。
          </li>
          <li>余额本身不存数据库，每次都是用「期初 − 已确认支出 + 已匹配退款」重算，所以删记录、撤购买之后数字会自动回到正确值。</li>
        </ul>
      </Note>

      {status ? (
        <Note tone={status.tone} title={status.tone === 'error' ? '没能保存' : '已保存'}>
          {status.text}
        </Note>
      ) : null}

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">1 · 口径与时间范围</h2>
          <Segmented
            value={draft.mode}
            onChange={switchMode}
            options={[
              { value: 'total', label: '全额口径 A' },
              { value: 'remaining', label: '余额口径 B' },
            ]}
          />
        </div>
        <div className="form-grid">
          <Field label="计划开始日期" htmlFor="start_date">
            <input
              id="start_date"
              type="date"
              value={draft.start_date}
              onChange={(event) => {
                const value = event.target.value
                setDraft((prev) => ({
                  ...prev,
                  start_date: value,
                  baseline_date: prev.mode === 'total' ? value : prev.baseline_date,
                }))
              }}
            />
          </Field>
          <Field label="计划结束日期" htmlFor="end_date">
            <input
              id="end_date"
              type="date"
              value={draft.end_date}
              onChange={(event) => setField('end_date', event.target.value)}
            />
          </Field>
          <Field
            label="基线日"
            htmlFor="baseline_date"
            hint={
              draft.mode === 'total'
                ? '全额口径下基线日 = 计划开始日'
                : '填写你此刻手头余额是哪一天的'
            }
          >
            <input
              id="baseline_date"
              type="date"
              value={draft.baseline_date}
              disabled={draft.mode === 'total'}
              onChange={(event) => setField('baseline_date', event.target.value)}
            />
          </Field>
          <Field
            label="基线日当天是否计入扣减"
            hint={
              draft.include_baseline_day
                ? '计入：基线日当天的支出也会被扣一次'
                : '不计入：基线日当天的支出已经反映在余额里'
            }
          >
            <div className="choice-row">
              <button
                type="button"
                className={`choice ${draft.include_baseline_day ? 'selected' : ''}`}
                onClick={() => setField('include_baseline_day', true)}
              >
                计入
                <small>适合全额口径</small>
              </button>
              <button
                type="button"
                className={`choice ${!draft.include_baseline_day ? 'selected' : ''}`}
                onClick={() => setField('include_baseline_day', false)}
              >
                不计入
                <small>适合余额口径</small>
              </button>
            </div>
          </Field>
          <Field
            label={draft.mode === 'total' ? '本计划期的生活费总额' : '此刻手头剩余的可用资金'}
            htmlFor="opening"
            hint={
              draft.mode === 'total'
                ? '填整月可用的钱，不是你现在的余额'
                : '填现在还剩多少，不是整月生活费'
            }
          >
            <MoneyInput id="opening" value={draft.opening} onChange={(value) => setField('opening', value)} placeholder="2500.00" />
          </Field>
        </div>
        {live?.plan?.rule_text ? <Note tone="info">{live.plan.rule_text}</Note> : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">2 · 预留：必要支出、储蓄、缓冲</h2>
          <span className="section-note">这三项会从可用资金里先扣掉，剩下的才是能自由安排的钱</span>
        </div>
        <div className="form-grid">
          <Field label="储蓄目标" htmlFor="savings" hint="本月希望留下来不动的钱">
            <MoneyInput id="savings" value={draft.savings} onChange={(value) => setField('savings', value)} />
          </Field>
          <Field label="缓冲金额" htmlFor="buffer" hint="留给突发小额开支的钱">
            <MoneyInput id="buffer" value={draft.buffer} onChange={(value) => setField('buffer', value)} />
          </Field>
        </div>

        <div className="table-wrap table-wrap-cards">
          <table className="ledger ledger-cards">
            <thead>
              <tr>
                <th style={{ width: '30%' }}>必要支出</th>
                <th style={{ width: 150 }}>分类</th>
                <th style={{ width: 150 }}>每月金额</th>
                <th style={{ width: 130 }} className="num">
                  已用 / 剩余
                </th>
                <th style={{ width: 56 }} />
              </tr>
            </thead>
            <tbody>
              {draft.necessary.length === 0 ? (
                <tr>
                  <td colSpan={5} className="empty-row">
                    还没有必要支出。比如「吃饭 900 元」「住宿水电 600 元」——它们是固定要花的钱，同时也会当作这一类的消费上限。
                  </td>
                </tr>
              ) : (
                draft.necessary.map((row, index) => {
                  const stat = necessaryUsed.get(row.category)
                  return (
                    <tr key={row.key}>
                      <td data-label="名称">
                        <input
                          value={row.name}
                          placeholder="例如：吃饭"
                          maxLength={30}
                          onChange={(event) => {
                            const value = event.target.value
                            setDraft((prev) => {
                              const next = [...prev.necessary]
                              next[index] = { ...next[index], name: value }
                              return { ...prev, necessary: next }
                            })
                          }}
                        />
                      </td>
                      <td data-label="分类">
                        <select
                          value={row.category}
                          onChange={(event) => {
                            const value = event.target.value
                            setDraft((prev) => {
                              const next = [...prev.necessary]
                              next[index] = { ...next[index], category: value }
                              return { ...prev, necessary: next }
                            })
                          }}
                        >
                          {meta.categories.map((item) => (
                            <option key={item.key} value={item.key} disabled={usedNecessaryCats.has(item.key) && item.key !== row.category}>
                              {item.key}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td data-label="金额">
                        <MoneyInput
                          value={row.amount}
                          onChange={(value) =>
                            setDraft((prev) => {
                              const next = [...prev.necessary]
                              next[index] = { ...next[index], amount: value }
                              return { ...prev, necessary: next }
                            })
                          }
                        />
                      </td>
                      <td data-label="已用" className="num">
                        {stat ? (
                          <>
                            {formatCents(stat.spent_cents)}
                            <span className={`cell-sub ${stat.remaining_cents < 0 ? '' : ''}`}>
                              {stat.remaining_cents < 0
                                ? `超出 ${formatCents(-stat.remaining_cents)}`
                                : `还剩 ${formatCents(stat.remaining_cents)}`}
                            </span>
                          </>
                        ) : (
                          <span className="cell-sub">保存后统计</span>
                        )}
                      </td>
                      <td data-label="操作">
                        <button
                          className="btn btn-quiet"
                          onClick={() =>
                            setDraft((prev) => ({
                              ...prev,
                              necessary: prev.necessary.filter((item) => item.key !== row.key),
                            }))
                          }
                        >
                          删除
                        </button>
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
        </div>
        <div className="btn-row">
          <button className="btn btn-ghost btn-sm" onClick={addNecessary} disabled={draft.necessary.length >= meta.categories.length}>
            添加一条必要支出
          </button>
          <span className="field-hint">同一类别只能有一条必要支出，否则没法统计这一类"已经用掉多少"。</span>
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">3 · 分类预算（只针对自由额度）</h2>
          <span className="section-note">各类别合计不能超过自由额度，超了会拒绝保存</span>
        </div>
        <div className="table-wrap table-wrap-cards">
          <table className="ledger ledger-cards">
            <thead>
              <tr>
                <th style={{ width: 170 }}>分类</th>
                <th style={{ width: 150 }}>计划上限</th>
                <th style={{ width: 140 }} className="num">
                  已用
                </th>
                <th style={{ width: 56 }} />
              </tr>
            </thead>
            <tbody>
              {draft.category_budgets.length === 0 ? (
                <tr>
                  <td colSpan={4} className="empty-row">
                    可以不设。不设的话，这一类的支出直接从自由额度里出，不会单独提醒。
                  </td>
                </tr>
              ) : (
                draft.category_budgets.map((row, index) => {
                  const stat = categoryUsed.get(row.category)
                  return (
                    <tr key={row.key}>
                      <td data-label="分类">
                        <select
                          value={row.category}
                          onChange={(event) => {
                            const value = event.target.value
                            setDraft((prev) => {
                              const next = [...prev.category_budgets]
                              next[index] = { ...next[index], category: value }
                              return { ...prev, category_budgets: next }
                            })
                          }}
                        >
                          {meta.categories.map((item) => (
                            <option
                              key={item.key}
                              value={item.key}
                              disabled={
                                (usedNecessaryCats.has(item.key) || usedBudgetCats.has(item.key)) && item.key !== row.category
                              }
                            >
                              {item.key}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td data-label="上限">
                        <MoneyInput
                          value={row.amount}
                          onChange={(value) =>
                            setDraft((prev) => {
                              const next = [...prev.category_budgets]
                              next[index] = { ...next[index], amount: value }
                              return { ...prev, category_budgets: next }
                            })
                          }
                        />
                      </td>
                      <td data-label="已用" className="num">
                        {stat ? formatCents(stat.spent_cents) : <span className="cell-sub">保存后统计</span>}
                        {stat && stat.remaining_cents < 0 ? (
                          <span className="cell-sub">超出 {formatCents(-stat.remaining_cents)}</span>
                        ) : null}
                      </td>
                      <td data-label="操作">
                        <button
                          className="btn btn-quiet"
                          onClick={() =>
                            setDraft((prev) => ({
                              ...prev,
                              category_budgets: prev.category_budgets.filter((item) => item.key !== row.key),
                            }))
                          }
                        >
                          删除
                        </button>
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
        </div>
        <div className="btn-row">
          <button
            className="btn btn-ghost btn-sm"
            onClick={addCategoryBudget}
            disabled={usedNecessaryCats.size + usedBudgetCats.size >= meta.categories.length}
          >
            添加分类预算
          </button>
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">4 · 本月想重点控制的类别</h2>
          <span className="section-note">最多选两个，购买分析时会单独提醒</span>
        </div>
        <div className="choice-row">
          {meta.categories.map((item) => (
            <button
              key={item.key}
              type="button"
              className={`choice ${draft.focus_categories.includes(item.key) ? 'selected' : ''}`}
              onClick={() => toggleFocus(item.key)}
            >
              {item.key}
              <small>{item.hint}</small>
            </button>
          ))}
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">5 · 对账</h2>
          <span className="section-note">
            {preview.loading ? '重算中…' : live ? '按当前填写的参数实时重算（未保存）' : '按已保存的计划'}
          </span>
        </div>

        {preview.error ? (
          <Note tone="warn" title="参数还有问题，暂时算不出结果">
            {preview.error}
          </Note>
        ) : null}

        {allocation && totals ? (
          <>
            <div className="reconcile">
              <div className="reconcile-title">计划期分配<em>按填写的参数算，和已经花了多少无关</em></div>
              <div className="reconcile-row">
                <span>{draft.mode === 'total' ? '生活费总额' : '手头剩余资金'}（期初）</span>
                <span className="value">{formatCents(numbers.plan.opening_cents)}</span>
              </div>
              <div className="reconcile-row">
                <span>− 必要支出预算</span>
                <span className="value">{formatCents(allocation.necessary_cents)}</span>
              </div>
              <div className="reconcile-row">
                <span>− 储蓄目标</span>
                <span className="value">{formatCents(allocation.savings_cents)}</span>
              </div>
              <div className="reconcile-row">
                <span>− 缓冲金额</span>
                <span className="value">{formatCents(allocation.buffer_cents)}</span>
              </div>
              <div className="reconcile-row total">
                <span>= 自由额度（全期）</span>
                <span className={`value ${allocation.free_total_cents < 0 ? 'gap' : 'ok'}`}>
                  {formatCents(allocation.free_total_cents)}
                </span>
              </div>
              <div className="reconcile-row">
                <span>− 已分配到分类</span>
                <span className="value">{formatCents(allocation.allocated_cents)}</span>
              </div>
              <div className="reconcile-row total">
                <span>= 还没分配的自由额度</span>
                <span className={`value ${allocation.unallocated_cents < 0 ? 'gap' : 'ok'}`}>
                  {formatCents(allocation.unallocated_cents)}
                </span>
              </div>

              <div className="reconcile-title">现在还剩<em>按已确认的账单算</em></div>
              <div className="reconcile-row">
                <span>
                  − 已确认支出，加回同期退款
                  <span className="cell-sub">
                    区间 {formatDateFull(numbers.window.lower)} —{' '}
                    {formatDateFull(numbers.window.upper)}
                    {totals.fund_restore_cents ? '；含红包/转账退回已还给可用资金的部分' : ''}
                  </span>
                </span>
                <span className="value">− {formatCents(totals.spent_cents)}</span>
              </div>
              {totals.fund_restore_cents ? (
                <div className="reconcile-row">
                  <span>
                    其中红包/转账退回（恢复可用资金）
                    <span className="cell-sub">它不算消费退款，也不抵任何消费分类</span>
                  </span>
                  <span className="value">+ {formatCents(totals.fund_restore_cents)}</span>
                </div>
              ) : null}
              {totals.fund_restore_unmatched_cents ? (
                <div className="reconcile-row">
                  <span>
                    还有退回没找到对应支出
                    <span className="cell-sub">没有还回资金，请到账单记录核对归属</span>
                  </span>
                  <span className="value gap">− {formatCents(totals.fund_restore_unmatched_cents)}</span>
                </div>
              ) : null}
              <div className="reconcile-row total">
                <span>当前可用资金</span>
                <span className={`value ${totals.available_cents < 0 ? 'gap' : 'ok'}`}>
                  {formatCents(totals.available_cents)}
                </span>
              </div>
              <div className="reconcile-row">
                <span>
                  其中必要支出还没花的部分
                  <span className="cell-sub">花掉的会从预留里释放，超支才会挤占自由额度</span>
                </span>
                <span className="value">{formatCents(allocation.necessary_reserved_cents)}</span>
              </div>
              <div className="reconcile-row">
                <span>其中留给储蓄和缓冲的部分</span>
                <span className="value">
                  {formatCents(allocation.savings_cents + allocation.buffer_cents)}
                </span>
              </div>
              <div className="reconcile-row total">
                <span>= 自由额度（还剩）</span>
                <span className={`value ${allocation.free_cents < 0 ? 'gap' : 'ok'}`}>
                  {formatCents(allocation.free_cents)}
                </span>
              </div>
              <div className="reconcile-row">
                <span>
                  − 没设分类预算的支出
                  <span className="cell-sub">未分配到分类的额度里已经花掉的钱</span>
                </span>
                <span className="value">{formatCents(allocation.unbudgeted_spent_cents)}</span>
              </div>
              <div className="reconcile-row total">
                <span>= 现在还能自由支配</span>
                <span
                  className={`value ${allocation.unallocated_remaining_cents < 0 ? 'gap' : 'ok'}`}
                >
                  {formatCents(allocation.unallocated_remaining_cents)}
                </span>
              </div>
            </div>

            {preview.diff && dirty ? (
              <Note tone="info" title="和已保存的版本相比">
                可用资金 {formatCents(preview.diff.before.available_cents)} →{' '}
                {formatCents(preview.diff.after.available_cents)}；自由额度（全期）{' '}
                {formatCents(preview.diff.before.free_total_cents)} →{' '}
                {formatCents(preview.diff.after.free_total_cents)}。
                点右上角「保存预算」才会生效。
              </Note>
            ) : null}

            {(numbers.warnings || []).length > 0 ? (
              <Note tone="error" title="这些地方对不上，程序不会替你抹平">
                <ul>
                  {numbers.warnings.map((text, index) => (
                    <li key={index}>{text}</li>
                  ))}
                </ul>
              </Note>
            ) : (
              <Note tone="ok">各项加起来和可用资金一致，没有发现缺口。</Note>
            )}
          </>
        ) : null}

        <div className="btn-row">
          <button className="btn" onClick={handleSave} disabled={saving || !dirty}>
            {saving ? '保存中…' : dirty ? '保存预算' : '已是最新'}
          </button>
          {!saved && (
            <Link className="btn btn-ghost" to="/settings">
              或先装载演示数据看看
            </Link>
          )}
        </div>
      </section>

      <ConfirmModal
        open={askDelete}
        title="删除这份预算计划？"
        text="账单记录不会删除，只是预算页回到空状态。之后再保存时会用新的参数重新计算。"
        confirmLabel="删除计划"
        danger
        onCancel={() => setAskDelete(false)}
        onConfirm={handleDelete}
      />
    </div>
  )
}

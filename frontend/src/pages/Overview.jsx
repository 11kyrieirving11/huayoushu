import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'

import { api } from '../api.js'
import { useAsync } from '../hooks.js'
import { formatCents, formatDateFull, SOURCE_LABELS, todayIso } from '../format.js'
import { useMeta } from '../meta.js'
import { Loading, Note, PageHead, Segmented, Tag } from '../components/ui.jsx'
import { AiPanel } from '../components/AiAdvice.jsx'
import { Chart, lineOption, natureBarOption, pieOption } from '../components/Charts.jsx'

// 后端统计接口会带 label；这里再兜一层，避免旧响应没有 label 时渲染成 undefined
const PLATFORM_LABELS = { alipay: '支付宝', wechat: '微信', other: '其他平台', unknown: '不确定' }
const RANGES = [
  { value: 'month', label: '本月' },
  { value: 'last', label: '上月' },
  { value: 'days30', label: '近 30 天' },
  { value: 'all', label: '全部' },
]

function shiftDays(iso, days) {
  const date = new Date(`${iso}T00:00:00`)
  date.setDate(date.getDate() + days)
  return date.toISOString().slice(0, 10)
}

function monthStart(iso) {
  return `${iso.slice(0, 7)}-01`
}

function monthEnd(iso) {
  const [year, month] = iso.split('-').map(Number)
  const last = new Date(year, month, 0).getDate()
  return `${iso.slice(0, 7)}-${String(last).padStart(2, '0')}`
}

// 图表和 AI 建议必须用同一段时间，所以边界只算一次，两处共用。
// 'all' 返回空边界：由后端解释成"全部已确认记录"，前端不擅自猜一个日期。
function rangeBounds(kind) {
  const today = todayIso()
  if (kind === 'month') return { start: monthStart(today), end: monthEnd(today) }
  if (kind === 'last') {
    const lastMonthDay = shiftDays(monthStart(today), -1)
    return { start: monthStart(lastMonthDay), end: monthEnd(lastMonthDay) }
  }
  if (kind === 'days30') return { start: shiftDays(today, -29), end: today }
  return { start: null, end: null }
}

function rangeQuery(kind) {
  const { start, end } = rangeBounds(kind)
  return start && end ? `?start=${start}&end=${end}` : ''
}

function rangeLabel(kind) {
  const found = RANGES.find((item) => item.value === kind)
  return found ? found.label : '全部'
}

export default function Overview() {
  const [range, setRange] = useState('month')
  const overview = useAsync(() => api.overview(), [])
  const query = rangeQuery(range)
  const bounds = rangeBounds(range)
  const stats = useAsync(() => api.statsSummary(query), [query])
  const meta = useMeta()

  // 注意：所有 hook 必须在任何 return 之前调用完。
  // 早返回（加载中 / 出错）如果放在 useMemo 前面，数据一到就会改变 hook 数量，
  // React 会直接抛 "Rendered more hooks than during the previous render"（#310）白屏。
  const data = overview.data || {}
  const budget = data.budget || {}
  const plan = budget.plan || null
  const totals = budget.totals || {}
  const allocation = budget.allocation || {}
  const period = budget.period || {}
  const available = totals.available_cents ?? 0
  const free = allocation.free_cents ?? 0
  const planMode = plan?.mode

  const summary = stats.data?.summary || null
  const statTotals = summary?.totals || {}
  const consumptionPrefs = summary?.consumption_preferences || {}
  const includedFlows = [
    consumptionPrefs.include_income ? '收入' : '',
    consumptionPrefs.include_transfer ? '转账' : '',
  ].filter(Boolean)
  // 概览接口偶尔读不到（失败/形状不对）时，派生值要能兜住，不能整页崩
  const coverage = data?.coverage || {}
  const dataTotals = data?.totals || {}
  const completeness = summary?.completeness || data?.completeness || {}
  const uncategorized = completeness.missing_category_count || 0

  // 没有预算计划时，主数字改用「当前筛选范围的消费」——和图表、净消费、AI 建议同源。
  // 统计还没回来时这里是 null，用来区分「读不到」和「确实是 0 元」。
  const consumptionCents = summary ? statTotals.consumption_cents || 0 : null
  // 切了日期范围、新数据还没回来：此时 summary 属于上一段范围，
  // 不能再把它当作当前范围的数字展示（否则旧金额看起来像是新范围的）。
  const statsStale = Boolean(stats.stale)
  // 统计没读出来（summary 为 null）时也是「不知道」，不能画成 0 元
  const statsUnknown = statsStale || consumptionCents === null
  const refundCents = summary ? statTotals.consumption_refund_cents || 0 : null
  const netCents = summary ? summary.net_cents || 0 : null

  const pieData = useMemo(
    () =>
      (summary?.by_category || []).map((row) => ({
        name: categoryLabel(meta, row.category),
        value: row.amount_cents,
      })),
    [summary, meta],
  )
  const lineData = useMemo(() => {
    const daily = summary?.daily || []
    return {
      dates: daily.map((item) => item.date.slice(5)),
      values: daily.map((item) => item.expense_cents),
    }
  }, [summary])
  // 转账/红包要分清「流出」和「流入」：把收到的钱画成"去向"会让人以为是自己花掉的。
  // 收入的总额里已经含了收到的转账和红包，所以「其他收入」要减掉它们，避免重复计数。
  const natureData = useMemo(() => {
    const t = summary?.totals || {}
    const transferIn = t.transfer_in_cents || 0
    const redpacketIn = t.redpacket_in_cents || 0
    const otherIncome = Math.max(0, (t.income_cents || 0) - transferIn - redpacketIn)
    const internalIn = t.internal_in_cents || 0
    const internalOut = t.internal_out_cents || 0
    return [
      { name: '转账 · 流出', value: t.transfer_out_cents || 0 },
      { name: '转账 · 流入', value: transferIn },
      { name: '红包 · 发出', value: t.redpacket_out_cents || 0 },
      { name: '红包 · 收到', value: redpacketIn },
      { name: '其他收入', value: otherIncome },
      { name: '提现 / 充值 · 流出', value: internalOut },
      { name: '提现 / 充值 · 流入', value: internalIn },
    ].filter((row) => row.value > 0)
  }, [summary])

  const hasAnyRecord = (summary?.totals?.count ?? data.coverage?.counted_count ?? 0) > 0

  const loading = overview.loading || stats.loading
  if (loading && !overview.data) {
    return (
      <div className="page">
        <PageHead title="消费概览" />
        <Loading label="正在统计已确认的账单…" />
        <div className="skeleton" style={{ width: '70%' }} />
        <div className="skeleton" style={{ width: '45%' }} />
      </div>
    )
  }

  if (overview.error) {
    return (
      <div className="page">
        <PageHead title="消费概览" />
        <Note tone="error" title="读取统计失败">
          {overview.error}
        </Note>
        <div className="btn-row">
          <button className="btn" onClick={overview.reload}>
            重试
          </button>
        </div>
      </div>
    )
  }

  // 提醒最多先显示两条，其余收进「还有 N 条」。这样首屏先给结论，把解释留在下面。
  const alerts = []
  if (!plan) {
    alerts.push({
      tone: 'warn',
      title: '还没有预算计划',
      body: (
        <>
          概览里的支出统计能看，但「还能花多少」「购买是否影响目标」需要先有一份预算计划。
          <Link to="/budget" className="link-inline">
            去填一份
          </Link>
        </>
      ),
    })
  }
  if ((totals.refund_unclear_count || 0) > 0) {
    alerts.push({
      tone: 'warn',
      title: `有 ${statTotals.refund_unclear_count} 笔退款还没确认性质`,
      body: (
        <>
          {summary?.refund_note}
          <Link to="/bills?filter=refund" className="link-inline">
            去账单里核对
          </Link>
        </>
      ),
    })
  }
  if (uncategorized > 0) {
    alerts.push({
      tone: 'warn',
      title: `有 ${uncategorized} 笔消费还没分类`,
      body: (
        <>
          这些记录暂时放在「其他」里，分类占比会把它们算成同一个大类。
          <Link to="/bills?filter=uncategorized" className="link-inline">
            去处理
          </Link>
        </>
      ),
    })
  }
  if (plan && free < 0) {
    alerts.unshift({
      tone: 'error',
      title: '这个计划对不上账',
      body: `必要支出、储蓄目标和缓冲加起来，比可用的钱多 ${formatCents(
        -free,
      )}。程序不会替你抹平这个缺口，请回预算页调整某一项。`,
    })
  }
  if (plan && (totals.fund_restore_cents || 0) > 0) {
    alerts.push({
      tone: 'info',
      title: '有红包/转账退回的钱已经还给可用资金',
      body: (
        <>
          <b>{formatCents(totals.fund_restore_cents)}</b> 是
          {totals.fund_restore_label || '红包 / 转账退回'}，已经算回「还能花」，但它
          <b>不算消费退款</b>，也不会去抵消费分类或释放必要支出的预留。
        </>
      ),
    })
  }
  if (plan && (totals.fund_restore_unmatched_cents || 0) > 0) {
    alerts.push({
      tone: 'warn',
      title: '有退回的钱没找到对应支出，暂时没还回来',
      body: `${formatCents(
        totals.fund_restore_unmatched_cents,
      )} 是红包/转账退回，但这一期没找到已经扣过钱的对应支出。程序没有替你猜，请到账单记录里核对归属。`,
    })
  }

  const shownAlerts = alerts.slice(0, 2)
  const restAlerts = alerts.slice(2)

  return (
    <div className="page">
      <PageHead
        title="消费概览"
        lede="数字全部由程序计算，模型只负责解释，不能改动金额。"
        aside={
          <div className="page-actions">
            <Link className="btn btn-ghost" to="/bills">
              记一笔
            </Link>
            <Link className="btn" to={plan ? '/purchase' : '/budget'}>
              {plan ? '分析一次购买' : '制定预算'}
            </Link>
          </div>
        }
      />

      <section className="ov-hero">
        <div className="ov-main">
          <div className="ov-eyebrow">
            <span>{plan ? '按当前计划还能花' : '这段时间的消费合计'}</span>
            {planMode ? (
              <Tag tone="ghost">
                {planMode === 'total' ? 'A 口径 · 整月生活费' : 'B 口径 · 月中剩余资金'}
              </Tag>
            ) : null}
            {data.has_demo ? <Tag tone="demo">模拟数据</Tag> : null}
          </div>

          {/* 没有预算时，主数字必须与下方日期筛选、消费退款和净消费同一口径（都来自 stats）。
              统计还没回来或读失败时显示占位符，绝不把「取不到」画成「确实是 0 元」。 */}
          <div className={`ov-amount ${plan && available < 0 ? 'is-gap' : ''}`}>
            {plan
              ? formatCents(available)
              : statsStale || consumptionCents === null
                ? '—'
                : formatCents(consumptionCents)}
            {plan || (!statsStale && consumptionCents !== null) ? <span className="ov-unit">元</span> : null}
          </div>

          {plan ? (
            <>
              <div className="ov-meta">
                <span>
                  计划期 <b>{formatDateFull(plan.start_date)}</b> 至 <b>{formatDateFull(plan.end_date)}</b>
                </span>
                <span>
                  已计入预算 <b>{formatCents(totals.spent_cents || 0)}</b>
                </span>
                <span>
                  还剩 <b>{period.days_left ?? 0}</b> 天
                </span>
              </div>
              <FundBar
                opening={plan.opening_cents || 0}
                spent={totals.spent_cents || 0}
                necessaryReserved={allocation.necessary_reserved_cents ?? 0}
                savingsBuffer={(allocation.savings_cents ?? 0) + (allocation.buffer_cents ?? 0)}
                freeRemaining={free}
              />
              <div className="ov-legend">
                <span>
                  <i className="ov-dot spent" /> 已经花了 {formatCents(totals.spent_cents || 0)}
                </span>
                <span>
                  <i className="ov-dot needed" /> 必要支出还没花{' '}
                  {formatCents(allocation.necessary_reserved_cents ?? 0)}
                </span>
                <span>
                  <i className="ov-dot savings" /> 储蓄与缓冲{' '}
                  {formatCents((allocation.savings_cents ?? 0) + (allocation.buffer_cents ?? 0))}
                </span>
                <span>
                  <i className="ov-dot free" /> 自由额度还剩 <span className="num">{formatCents(free)}</span>
                </span>
              </div>
              <p className="ov-range">
                上面这个数字是整个计划期还能花的钱，不会跟着下面的统计范围变。
              </p>
            </>
          ) : stats.error && !summary ? (
            <>
              <div className="ov-range">这段时间的统计没有读出来，所以先不显示金额。</div>
              <div className="btn-row">
                <button className="btn btn-ghost btn-sm" onClick={stats.reload}>
                  重新统计
                </button>
              </div>
            </>
          ) : statsStale ? (
            <div className="ov-meta">
              <span>正在更新这段时间的统计，稍等一下…</span>
            </div>
          ) : consumptionCents === null ? (
            <div className="ov-meta">
              <span>正在统计这段时间的消费…</span>
            </div>
          ) : (
            <>
              <div className="ov-meta">
                <span>
                  消费退款 <b>{formatCents(refundCents || 0)}</b>
                </span>
                <span>
                  净消费 <b>{formatCents(netCents || 0)}</b>
                </span>
                <span>
                  共 <b>{statTotals.count || 0}</b> 笔已确认记录
                </span>
              </div>
              <p className="ov-range">
                统计范围：{summary?.range?.start ? `${summary.range.start} 至 ${summary.range.end}` : '全部已确认记录'}
                。图表使用相同统计口径；AI 建议按实际消费账单分析，预算仍按原始收支规则计算。
              </p>
            </>
          )}
        </div>

        <div className="ov-side">
          <div className="ov-side-card">
            <span className="ov-side-label">消费合计</span>
            <span className="ov-side-value">{statsUnknown ? '—' : formatCents(statTotals.consumption_cents || 0)}</span>
            <span className="ov-side-note">{statTotals.consumption_count || 0} 笔，只在消费口径内</span>
          </div>
          <div className="ov-side-card">
            <span className="ov-side-label">消费退款</span>
            <span className="ov-side-value">{statsUnknown ? '—' : formatCents(statTotals.consumption_refund_cents || 0)}</span>
            <span className="ov-side-note">
              只算退回来的消费
              {(statTotals.non_consumption_refund_cents || 0) > 0
                ? `；另有 ${formatCents(statTotals.non_consumption_refund_cents)} 是红包/转账退回`
                : ''}
            </span>
          </div>
          <div className="ov-side-card">
            <span className="ov-side-label">净消费</span>
            <span className={`ov-side-value ${!statsUnknown && (summary?.net_cents || 0) < 0 ? 'is-gap' : ''}`}>
              {statsUnknown ? '—' : formatCents(summary?.net_cents || 0)}
            </span>
            <span className="ov-side-note">
              {(summary?.net_cents || 0) < 0
                ? '退款比消费还多（可能跨期退款），照实显示'
                : includedFlows.length
                  ? `按当前口径扣除消费退款；已计入${includedFlows.join('、')}`
                  : '消费合计 − 消费退款；分类占比仍按退款前算'}
            </span>
          </div>
        </div>
      </section>

      {shownAlerts.map((item, index) => (
        <Note key={index} tone={item.tone} title={item.title}>
          {item.body}
        </Note>
      ))}
      {restAlerts.length ? (
        <details className="ov-more-notes">
          <summary>还有 {restAlerts.length} 条提醒</summary>
          {restAlerts.map((item, index) => (
            <Note key={index} tone={item.tone} title={item.title}>
              {item.body}
            </Note>
          ))}
        </details>
      ) : null}

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">这段时间的消费</h2>
          <span className="section-note">
            统计范围：{rangeLabel(range)}
            {summary?.range?.start ? `（${summary.range.start} 至 ${summary.range.end}）` : ''}
          </span>
        </div>
        <Segmented options={RANGES} value={range} onChange={setRange} />

        {stats.error ? (
          <Note tone="error" title="统计数据读取失败">
            {stats.error}
            <button className="btn btn-sm btn-ghost" style={{ marginLeft: 8 }} onClick={stats.reload}>
              重试
            </button>
          </Note>
        ) : null}

        {summary ? (
          <>
            <div className="chart-grid">
              <div className="chart-card">
                <div className="chart-head">
                  <h3 className="section-title">分类占比</h3>
                  <span className="section-note">
                    {includedFlows.length
                      ? `按当前口径统计，已计入${includedFlows.join('、')}`
                      : '按退款前的消费金额算，不含转账与红包'}
                  </span>
                </div>
                {pieData.length === 0 ? (
                  <p className="empty-text">这段时间没有消费记录。</p>
                ) : (
                  <Chart
                    option={pieOption({ data: pieData, total: statTotals.consumption_cents })}
                    height={260}
                    ariaLabel="分类占比饼图"
                  />
                )}
              </div>
              <div className="chart-card">
                <div className="chart-head">
                  <h3 className="section-title">每日消费统计</h3>
                  <span className="section-note">只画当前统计口径下有记录的日期</span>
                </div>
                {lineData.dates.length === 0 ? (
                  <p className="empty-text">这段时间没有消费记录。</p>
                ) : (
                  <Chart option={lineOption(lineData)} height={260} ariaLabel="每日消费折线图" />
                )}
              </div>
            </div>

            <div className="chart-card">
              <div className="chart-head">
                <h3 className="section-title">转账、红包和收入</h3>
                <span className="section-note">
                  转账流出 {formatCents(statTotals.transfer_out_cents || 0)} / 流入{' '}
                  {formatCents(statTotals.transfer_in_cents || 0)} · 红包发出{' '}
                  {formatCents(statTotals.redpacket_out_cents || 0)} / 收到{' '}
                  {formatCents(statTotals.redpacket_in_cents || 0)} · 收入合计{' '}
                  {formatCents(statTotals.income_cents || 0)}
                </span>
              </div>
              {natureData.length === 0 ? (
                <p className="empty-text">这段时间没有已确认的记录。</p>
              ) : (
                <Chart
                  option={natureBarOption({ data: natureData })}
                  height={260}
                  ariaLabel="转账红包收支构成条形图"
                />
              )}
              <p className="field-hint">
                图里每条都标了「流出」或「流入」。{includedFlows.length
                  ? `当前消费统计额外计入${includedFlows.join('、')}；生活费预算仍只按实际支出计算。`
                  : '默认不把收入和转账算作消费；可到「数据设置 → 消费统计口径」调整。'}
              </p>
            </div>
          </>
        ) : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">主要消费项目</h2>
          <span className="section-note">按商户/摘要合并的前 10 项（超过会合并成一条）</span>
        </div>
        {(summary?.top_merchants || []).length === 0 ? (
          <div className="empty">
            <div className="empty-title">这段时间没有消费记录</div>
            <p className="empty-text">记一笔或导入账单之后，这里按商户合并显示。</p>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="ledger">
              <thead>
                <tr>
                  <th>商户 / 摘要</th>
                  <th style={{ width: 90 }}>笔数</th>
                  <th className="num" style={{ width: 130 }}>
                    金额
                  </th>
                </tr>
              </thead>
              <tbody>
                {summary.top_merchants.map((item) => (
                  <tr key={item.merchant}>
                    <td>{item.merchant}</td>
                    <td className="num">{item.count}</td>
                    <td className="num amount expense">{formatCents(item.amount_cents)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">这说明什么</h2>
          <span className="section-note">规则生成 · 不是模型输出</span>
        </div>
        <div className="insight">
          {buildInsights({ budget, totals, allocation, period, data, meta, summary, statTotals }).map(
            (item, index) => (
              <div className="insight-item" key={index}>
                <span className={`insight-marker ${item.tone || ''}`} />
                <div className="insight-body">{item.text}</div>
              </div>
            ),
          )}
        </div>
      </section>

      <AiPanel
        kind="consumption"
        title="请 AI 把这段时间的消费讲一讲"
        intro="数字还是上面那些数字。AI 只负责把它讲成人话，顺便给几条可以考虑的做法。"
        start={bounds.start}
        end={bounds.end}
        dataVersion={[
          bounds.start,
          bounds.end,
          statTotals?.consumption_cents,
          data?.totals?.expense_cents,
          budget?.allocation?.available_cents,
        ].join('|')}
        disabledHint={hasAnyRecord ? null : '现在还没有已确认的账单，先记一笔或导入一份再来。'}
      />

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">这份数据覆盖到什么程度</h2>
          <span className="section-note">只统计你自己确认过的记录</span>
        </div>
        <div className="reconcile">
          <div className="reconcile-row">
            <span>已确认记录的时间范围</span>
            <span className="value">
              {coverage.first_date
                ? `${formatDateFull(coverage.first_date)} — ${formatDateFull(coverage.last_date)}`
                : '还没有记录'}
            </span>
          </div>
          <div className="reconcile-row">
            <span>已确认记录笔数</span>
            <span className="value">{coverage.counted_count ?? 0} 笔</span>
          </div>
          <div className="reconcile-row">
            <span>录入来源</span>
            <span className="value">
              {(completeness.by_source || []).length === 0
                ? '—'
                : (completeness.by_source || [])
                    .map((row) => `${SOURCE_LABELS[row.source] || row.label} ${row.count} 笔`)
                    .join(' · ')}
            </span>
          </div>
          <div className="reconcile-row">
            <span>账单来自哪个平台</span>
            <span className="value">
              {(completeness.by_platform || []).length === 0
                ? '—'
                : (completeness.by_platform || [])
                    .map((row) => `${row.label || PLATFORM_LABELS[row.platform] || row.platform} ${row.count} 笔`)
                    .join(' · ')}
            </span>
          </div>
          <div className="reconcile-row">
            <span>未计入实际支出</span>
            <span className="value">
              失败 {dataTotals.failed_count ?? 0} 笔 · 已关闭 {dataTotals.closed_count ?? 0} 笔 ·
              待确认 {dataTotals.pending_count ?? 0} 笔
            </span>
          </div>
        </div>
        <Note tone={hasAnyRecord ? 'warn' : 'info'} title="完整性说明">
          {data?.completeness_text || '还没有足够的记录来判断完整程度。'}
        </Note>
      </section>
    </div>
  )
}

function FundBar({ opening, spent, necessaryReserved, savingsBuffer, freeRemaining }) {
  const total = Math.max(opening, 0)
  if (total <= 0) {
    return (
      <div className="ov-bar" aria-hidden="true">
        <span className="ov-bar-seg over" style={{ width: '100%' }} />
      </div>
    )
  }
  const pct = (value) => `${Math.max((value / total) * 100, 0)}%`
  return (
    <div className="ov-bar" aria-hidden="true">
      <span className="ov-bar-seg spent" style={{ width: pct(spent) }} />
      <span className="ov-bar-seg needed" style={{ width: pct(necessaryReserved) }} />
      <span className="ov-bar-seg savings" style={{ width: pct(savingsBuffer) }} />
      {freeRemaining < 0 ? (
        <span className="ov-bar-seg over" style={{ width: pct(-freeRemaining) }} />
      ) : (
        <span className="ov-bar-seg free" style={{ width: pct(freeRemaining) }} />
      )}
    </div>
  )
}

function categoryLabel(meta, key) {
  const found = meta.categories?.find((item) => item.key === key)
  return found ? found.key : key
}

function buildInsights({ budget, totals, allocation, period, data, meta, summary, statTotals }) {
  const items = []

  if (!summary || (summary.totals?.count ?? 0) === 0) {
    items.push({
      tone: 'warn',
      text: '选定的时间段里还没有已确认的记录，所以没有可解释的消费结构。换个范围，或者先记一两笔再回来看。',
    })
  }

  if (!budget.plan) {
    items.push({
      tone: 'warn',
      text: '还没有预算计划。现在只能看到支出总额，无法判断「还能花多少」，也没有办法给出和目标有关的建议。',
    })
  } else {
    if (totals.counted_transactions === 0) {
      items.push({
        tone: 'warn',
        text: '计划区间内还没有已确认的支出，所以暂时看不出消费结构。先记一两笔再回来看。',
      })
    }

    const topCategory = summary?.by_category?.[0]
    if (topCategory && (summary?.totals?.consumption_cents || 0) > 0) {
      items.push({
        text: `这段时间消费最多的是${categoryLabel(meta, topCategory.category)}，占 ${topCategory.pct}%（${formatCents(
          topCategory.amount_cents,
        )}）。如果这一类正好是你在预算里设了上限的类别，可以去账单记录里核对几笔大额。`,
      })
    }

    if ((period.days_left ?? 0) > 0) {
      const perDay = period.avg_daily_free_cents ?? 0
      items.push({
        text: `按现在的剩余额度平摊到剩下的 ${period.days_left} 天，每天可以自由安排大约 ${formatCents(
          perDay,
        )} 元。这只是平均线，不是每天的上限。`,
      })
    } else if (period.days_left === 0) {
      items.push({
        tone: 'warn',
        text: '计划期已经结束。可以回预算页把日期改到新的周期，再继续记录。',
      })
    }

    const overspend = (budget.overspend || []).slice(0, 2)
    for (const row of overspend) {
      items.push({
        tone: 'error',
        text: `${categoryLabel(meta, row.category)}已经比设的上限多花了 ${formatCents(
          row.gap_cents,
        )}。可以考虑把剩余的自由额度往这一类挪一点，或者把后面几天的同类开支压一压。`,
      })
    }

    if (allocation.unallocated_cents > 0) {
      items.push({
        text: `还有 ${formatCents(
          allocation.unallocated_cents,
        )} 元没有分配到具体类别。如果心里没数，先留在这个「未分配」里也可以。`,
      })
    }
  }

  if ((statTotals?.transfer_cents ?? 0) > 0 || (statTotals?.redpacket_cents ?? 0) > 0) {
    items.push({
      text: `这段时间还有转账 ${formatCents(statTotals.transfer_cents || 0)}、红包 ${formatCents(
        statTotals.redpacket_cents || 0,
      )}：钱确实出去了，但没有算进消费分类。如果其中有其实是买东西的，去账单里把那几笔的性质改成「消费」。`,
    })
  }

  if ((summary?.completeness?.missing_category_count ?? 0) > 0) {
    items.push({
      tone: 'warn',
      text: `有 ${summary.completeness.missing_category_count} 笔消费还放在「其他」里，占比会偏高。批量改一下分类，这张图才有意义。`,
    })
  }

  if ((totals.pending_count ?? 0) > 0) {
    items.push({
      tone: 'warn',
      text: `有 ${totals.pending_count} 笔记录还是待确认状态（合计 ${formatCents(
        totals.pending_expense_cents,
      )}），按规则暂时不计入预算。确认之后统计会自动更新。`,
    })
  }

  if ((totals.refund_unmatched_count ?? 0) > 0) {
    items.push({
      tone: 'warn',
      text: `有 ${totals.refund_unmatched_count} 笔退款（合计 ${formatCents(
        totals.refund_unmatched_cents,
      )} 元）没找到本期同类别的原支出，按规则暂时没有抵扣预算。可以补录对应的那笔支出，或者直接重新填写当前手头的余额。`,
    })
  }

  items.push({ text: data.completeness_text })
  return items
}

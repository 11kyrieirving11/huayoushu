// 阶段 2B：检查结果与确认导入
// 这里只负责「把服务端的结论摆出来 + 收集用户的决定」，不做任何金额计算。
// 所有数字都来自 `/api/import/check` 的返回；用户改主意后重新检查一次即可。

import { Link } from 'react-router-dom'
import { Note, Tag, Empty } from '../components/ui.jsx'
import { formatCents } from '../format.js'

const STATUS_TONES = {
  new: 'teal',
  duplicate: 'ghost',
  conflict: 'rouge',
  suspected: 'demo',
  invalid: 'demo',
  skip: 'ghost',
}

export function StatusTag({ status, label }) {
  return <Tag tone={STATUS_TONES[status] || 'ghost'}>{label || status}</Tag>
}

function money(cents) {
  return cents === null || cents === undefined ? '—' : formatCents(cents)
}

function issueList(issues) {
  if (!issues || issues.length === 0) return null
  return (
    <ul className="issue-list">
      {issues.map((issue, index) => (
        <li key={`${issue.code}-${index}-${issue.field || ''}`} className={`issue issue-${issue.level}`}>
          {issue.message}
        </li>
      ))}
    </ul>
  )
}

export function ReviewStep({
  summary,
  keepRows,
  ownRows,
  onToggleKeep,
  onToggleOwn,
  onRecheck,
  onConfirm,
  onBack,
  busy,
  pageIndex,
  setPageIndex,
}) {
  const rows = summary.rows || []
  const totals = summary.totals || {}
  const pageSize = 50
  const pageRows = rows.slice(pageIndex * pageSize, pageIndex * pageSize + pageSize)
  const pageCount = Math.max(1, Math.ceil(rows.length / pageSize))
  const budget = summary.budget || {}

  const decidedRows = rows.filter((row) => row.include)
  const decidedTotal = decidedRows.reduce((sum, row) => sum + (row.values?.amount_cents || 0), 0)

  return (
    <>
      <section className="section">
        <div className="section-head">
          <h2 className="section-title">检查结果</h2>
          <span className="section-note">
            {summary.file?.filename} · {summary.sheet} · 表头第 {summary.header_row} 行 · 来源：
            {summary.platform?.label}
          </span>
        </div>

        <div className="trio">
          <div className="trio-cell">
            <span className="trio-label">这次实际会导入</span>
            <span className="trio-value ok">{totals.included} 行</span>
          </div>
          <div className="trio-cell">
            <span className="trio-label">重复 / 冲突 / 疑似</span>
            <span className="trio-value gap">
              {totals.duplicate} / {totals.conflict} / {totals.suspected}
            </span>
          </div>
          <div className="trio-cell">
            <span className="trio-label">待处理 / 跳过</span>
            <span className="trio-value">
              {totals.invalid} / {totals.skipped}
            </span>
          </div>
        </div>

        <div className="reconcile" style={{ marginTop: 12 }}>
          <div className="reconcile-row">
            <span>导入金额（支出）</span>
            <span className="value">{money(summary.amounts?.included_expense_cents)}</span>
          </div>
          <div className="reconcile-row">
            <span>导入金额（收入 / 退款 / 转账）</span>
            <span className="value">
              {money(summary.amounts?.included_income_cents)} / {money(summary.amounts?.included_refund_cents)} /{' '}
              {money(summary.amounts?.included_transfer_cents)}
            </span>
          </div>
          <div className="reconcile-row total">
            <span>已选行金额合计</span>
            <span className="value">{money(decidedTotal)}</span>
          </div>
        </div>

        <p className="section-note">{summary.platform?.note}</p>
        <p className="section-note">{summary.ownership?.note}</p>
        {summary.ownership?.applies ? (
          <p className="section-note">
            余额口径归属：{summary.ownership.rows} 行需要判断，其中默认「已包含在余额里」的{' '}
            {summary.ownership.excluded_default} 行。
          </p>
        ) : null}
      </section>

      {budget.has_plan ? (
        <section className="section">
          <div className="section-head">
            <h2 className="section-title">导入之后，预算会变成什么样</h2>
            <span className="section-note">只是预览，还没写入</span>
          </div>
          <div className="reconcile">
            <div className="reconcile-row">
              <span>已确认支出</span>
              <span className="value">
                {money(budget.spent_before_cents)} → {money(budget.spent_after_cents)}
              </span>
            </div>
            <div className="reconcile-row">
              <span>当前可用资金</span>
              <span className={`value ${budget.available_after_cents < 0 ? 'gap' : ''}`}>
                {money(budget.available_before_cents)} → {money(budget.available_after_cents)}
              </span>
            </div>
          </div>
          {budget.would_overspend ? (
            <Note tone="error" title="导入后可用资金会变成负数">
              程序不会替你抹平。可以先把这次的重复行排除，或者回到预算页调整分配。
            </Note>
          ) : (
            <Note tone="ok" title="账目对得上">
              导入后可用资金不会变成负数。
            </Note>
          )}
        </section>
      ) : (
        <Note tone="warn" title="还没有预算计划">
          可以先把账单导进来，之后建的计划会把它们算进去；余额归属要等有了计划再判断。
        </Note>
      )}

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">逐行决定</h2>
          <span className="section-note">
            共 {rows.length} 行 · 第 {pageIndex + 1} / {pageCount} 页
          </span>
        </div>

        {rows.length === 0 ? (
          <Empty title="没有可判断的行" text="回到上一步检查映射，或者换一份文件。" />
        ) : (
          <div className="table-wrap">
            <table className="table ledger preview-table">
              <thead>
                <tr>
                  <th style={{ width: 52 }}>行</th>
                  <th style={{ width: 112 }}>日期</th>
                  <th style={{ width: 100 }}>金额</th>
                  <th style={{ width: 86 }}>方向</th>
                  <th>商户 / 摘要</th>
                  <th style={{ width: 92 }}>分类</th>
                  <th style={{ width: 96 }}>结论</th>
                  <th style={{ width: 210 }}>你的决定</th>
                </tr>
              </thead>
              <tbody>
                {pageRows.map((row) => {
                  const values = row.values || {}
                  const basis = row.basis || {}
                  const owned = ownRows[row.row_no]
                  const ownershipValue =
                    owned === undefined ? row.ownership?.excluded : owned
                  const kept = keepRows.has(row.row_no)
                  const canKeep = row.status === 'conflict' || row.status === 'suspected'
                  return (
                    <tr key={row.row_no} className={row.status === 'skip' ? 'row-skip' : ''}>
                      <td className="cell-sub">{row.row_no}</td>
                      <td>{values.trade_date || '—'}</td>
                      <td className="num">{money(values.amount_cents)}</td>
                      <td>{values.direction || '—'}</td>
                      <td>
                        {values.merchant || '—'}
                        {basis.reason ? <div className="cell-sub">{basis.reason}</div> : null}
                        {basis.existing ? (
                          <div className="cell-sub">
                            账本里：{basis.existing.trade_date} · {money(basis.existing.amount_cents)} ·{' '}
                            {basis.existing.merchant || '—'}（{basis.existing.source}）
                          </div>
                        ) : null}
                        {issueList(row.issues)}
                      </td>
                      <td>{values.category || '—'}</td>
                      <td>
                        <StatusTag status={row.status} label={row.status_label} />
                        {row.include ? (
                          <div className="cell-sub">会导入</div>
                        ) : (
                          <div className="cell-sub">不导入</div>
                        )}
                      </td>
                      <td>
                        {row.status === 'new' ? (
                          <span className="cell-sub">正常行，默认导入</span>
                        ) : null}
                        {canKeep ? (
                          <button
                            type="button"
                            className={`btn btn-sm ${kept ? '' : 'btn-ghost'}`}
                            onClick={() => onToggleKeep(row.row_no)}
                          >
                            {kept ? '已选：当成另一笔导入' : '当成另一笔导入'}
                          </button>
                        ) : null}
                        {row.status === 'duplicate' ? (
                          <span className="cell-sub">和账本里完全一样，不用再导</span>
                        ) : null}
                        {row.ownership?.applies && row.status !== 'skip' && row.status !== 'invalid' ? (
                          <div className="choice-row" style={{ marginTop: 6 }}>
                            <button
                              type="button"
                              className={`choice ${ownershipValue === 1 ? 'selected' : ''}`}
                              onClick={() => onToggleOwn(row.row_no, 1)}
                            >
                              已含在余额里
                            </button>
                            <button
                              type="button"
                              className={`choice ${ownershipValue === 0 ? 'selected' : ''}`}
                              onClick={() => onToggleOwn(row.row_no, 0)}
                            >
                              余额之后，要扣款
                            </button>
                          </div>
                        ) : null}
                        {row.ownership?.note && !row.ownership?.applies ? (
                          <div className="cell-sub">{row.ownership.note}</div>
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
            onClick={() => setPageIndex(Math.max(0, pageIndex - 1))}
            disabled={pageIndex === 0}
          >
            上一页
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => setPageIndex(Math.min(pageCount - 1, pageIndex + 1))}
            disabled={pageIndex >= pageCount - 1}
          >
            下一页
          </button>
          <button type="button" className="btn btn-ghost" onClick={onRecheck} disabled={busy === 'check'}>
            {busy === 'check' ? '正在重新检查…' : '按现在的决定重新检查'}
          </button>
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">确认导入</h2>
          <span className="section-note">写进账单后，预算和统计会立刻重算</span>
        </div>
        <Note tone="info" title="点下去会发生什么">
          只会写入「会导入」的那 {totals.included} 行；重复的、你排除的都不会记账。
          整批要么全部成功，要么一条都不写（失败会回滚）。连点两次也只会记一次。
        </Note>
        <div className="btn-row">
          <button
            type="button"
            className="btn"
            onClick={onConfirm}
            disabled={busy === 'commit' || busy === 'check' || totals.included === 0}
            title={totals.included === 0 ? '没有可导入的行' : ''}
          >
            {busy === 'commit' ? '正在导入…' : `确认导入 ${totals.included} 笔`}
          </button>
          <button type="button" className="btn btn-ghost" onClick={onBack}>
            回到预览改几行
          </button>
        </div>
      </section>
    </>
  )
}

export function ResultStep({ result, onRestart }) {
  const inserted = result.inserted || []
  const skipped = result.skipped || []
  return (
    <section className="section">
      <div className="section-head">
        <h2 className="section-title">导入完成</h2>
        <span className="section-note">这一批已经写进账本</span>
      </div>
      <div className="trio">
        <div className="trio-cell">
          <span className="trio-label">新增</span>
          <span className="trio-value ok">{result.new_count} 笔</span>
        </div>
        <div className="trio-cell">
          <span className="trio-label">跳过</span>
          <span className="trio-value">{result.skipped_count} 笔</span>
        </div>
        <div className="trio-cell">
          <span className="trio-label">重复 / 冲突</span>
          <span className="trio-value gap">{result.conflict_count} 笔</span>
        </div>
      </div>

      {result.duplicate_request ? (
        <Note tone="warn" title="这次没有重复记账">
          这批账单之前已经导入过了。要是想补导新的行，请重新上传文件再检查一次。
        </Note>
      ) : null}

      {inserted.length > 0 ? (
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table className="table ledger">
            <thead>
              <tr>
                <th style={{ width: 60 }}>行</th>
                <th style={{ width: 120 }}>日期</th>
                <th style={{ width: 110 }}>金额</th>
                <th style={{ width: 90 }}>方向</th>
                <th>商户</th>
              </tr>
            </thead>
            <tbody>
              {inserted.map((item) => (
                <tr key={item.row_no}>
                  <td className="cell-sub">{item.row_no}</td>
                  <td>{item.trade_date}</td>
                  <td className="num">{formatCents(item.amount_cents)}</td>
                  <td>{item.direction}</td>
                  <td>{item.merchant || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {skipped.length > 0 ? (
        <div style={{ marginTop: 12 }}>
          <h3 className="section-title" style={{ fontSize: 14 }}>
            没导入的行
          </h3>
          <ul className="issue-list">
            {skipped.slice(0, 20).map((item) => (
              <li key={item.row_no} className="issue">
                第 {item.row_no} 行：{item.reason}
              </li>
            ))}
          </ul>
          {skipped.length > 20 ? <p className="cell-sub">还有 {skipped.length - 20} 行没列出来。</p> : null}
        </div>
      ) : null}

      <div className="btn-row">
        <Link className="btn" to="/bills">
          去看账单记录
        </Link>
        <Link className="btn btn-ghost" to="/">
          看消费概览
        </Link>
        <button type="button" className="btn btn-ghost" onClick={onRestart}>
          再导一份文件
        </button>
      </div>
    </section>
  )
}

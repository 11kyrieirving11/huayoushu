/**
 * AI 建议面板：所有页面共用的一个组件。
 *
 * 它只做三件事：显示"事实卡片"（后端算好的数字）、显示"AI 建议"（模型写的解释）、
 * 处理同意/额度/失败这些状态。金额永远来自 facts，模型返回的文字只放在 advice 里。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api.js'
import { Note, Loading } from './ui.jsx'

function money(cents) {
  const n = Number(cents || 0) / 100
  return `¥${n.toFixed(2)}`
}

function newKey() {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID()
  return `req-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export function useAiStatus() {
  const [status, setStatus] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let alive = true
    api
      .aiStatus()
      .then((data) => alive && setStatus(data))
      .catch((err) => alive && setError(err.message || '读不到 AI 状态'))
    return () => {
      alive = false
    }
  }, [])
  return { status, setStatus, error }
}

export function PersonaPill({ persona, fallback }) {
  if (!persona) return null
  return (
    <span className="ai-persona">
      人设：{persona.name}
      {fallback ? <em>（原来选的那个已停用，暂时用默认的）</em> : null}
    </span>
  )
}

export function AdviceCard({ data, stale, onRegenerate, busy }) {
  if (!data) return null
  const advice = data.advice || {}
  return (
    <div className="ai-answer">
      <div className="ai-answer-head">
        <PersonaPill persona={data.persona} fallback={data.persona_fallback?.fell_back} />
        <span className="ai-meta">
          {String(data.generated_at || '').replace('T', ' ').slice(0, 16)}
          {data.cached ? ' · 用的是刚才的结果' : ''}
        </span>
      </div>
      {advice.headline ? <p className="ai-headline">{advice.headline}</p> : null}
      {advice.points?.length ? (
        <ul className="ai-points">
          {advice.points.map((text, i) => (
            <li key={i}>{text}</li>
          ))}
        </ul>
      ) : null}
      {advice.suggestions?.length ? (
        <div className="ai-suggestions">
          <div className="ai-label">可以考虑</div>
          <ol>
            {advice.suggestions.map((text, i) => (
              <li key={i}>{text}</li>
            ))}
          </ol>
        </div>
      ) : null}
      {advice.data_note ? <p className="ai-note">{advice.data_note}</p> : null}
      <div className="ai-answer-foot">
        <span>上面这些文字来自模型，金额与风险等级仍以左边的数字为准。</span>
        {stale ? (
          <button type="button" className="btn btn-sm" onClick={onRegenerate} disabled={busy}>
            数据变了，重新生成
          </button>
        ) : null}
      </div>
    </div>
  )
}

/**
 * 通用 AI 区块。
 *
 * props:
 *  - kind: consumption | budget
 *  - facts: 后端算好的事实（用于判断"数据变了"）
 *  - dataVersion: 任何会让建议过期的字符串（日期区间+账本指纹）
 *  - onNeedPersona: 没有可用人设时的跳转
 */
export function AiPanel({ kind, title, intro, extraBody, dataVersion, disabledHint, onDone, start = null, end = null }) {
  const [status, setStatus] = useState(null)
  const [data, setData] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [askedAtVersion, setAskedAtVersion] = useState('')
  const keyRef = useRef(newKey())

  useEffect(() => {
    api
      .aiStatus()
      .then(setStatus)
      .catch((err) => setError(err.message || '读不到 AI 状态'))
  }, [])

  const consent = Boolean(status?.preferences?.consent)
  const persona = status?.preferences?.effective_persona
  const aiReady = Boolean(status?.ai?.configured)
  const quota = status?.quota
  const usedUp = quota && quota.user_used >= quota.user_limit
  const stale = Boolean(data && dataVersion && askedAtVersion !== dataVersion)

  async function grant() {
    setBusy(true)
    setError('')
    try {
      const next = await api.aiSavePreferences({ consent: true })
      setStatus((old) => (old ? { ...old, preferences: next.preferences, quota: next.quota } : old))
    } catch (err) {
      setError(err.message || '保存失败')
    } finally {
      setBusy(false)
    }
  }

  async function run() {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      // 概览页会把它当前筛选的日期范围传进来：模型拿到的事实必须和图表上的数字同源，
      // 否则「AI 说本月」而图表是「上月」。'全部' 时不传边界，由后端自己解释。
      const payload = { kind, request_key: keyRef.current }
      if (start) payload.start = start
      if (end) payload.end = end
      const result = await api.aiAnalyze(payload)
      setData(result)
      setAskedAtVersion(dataVersion || '')
      keyRef.current = newKey()
      if (status) {
        setStatus({ ...status, quota: result.quota })
      }
      if (onDone) onDone(result)
    } catch (err) {
      setError(err.message || '生成失败')
      if (err.code && status) {
        api.aiStatus().then(setStatus).catch(() => {})
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="section ai-section">
      <div className="section-head">
        <h2 className="section-title">{title || 'AI 建议'}</h2>
        <span className="section-note">
          {persona ? `当前人设：${persona.name}` : '还没有可用的人设'}
          {quota ? ` · 今天还可以用 ${Math.max(0, quota.user_limit - quota.user_used)} 次` : ''}
        </span>
      </div>

      {intro ? <p className="section-lede">{intro}</p> : null}

      {!status ? <Loading label="正在读 AI 配置…" /> : null}

      {status && !aiReady ? (
        <Note tone="warn" title="AI 暂不可用">
          后端没有配置文本模型（`backend/.env` 里的 TEXT_AI_BASE_URL / TEXT_AI_MODEL / TEXT_AI_API_KEY）。
          上面这些数字和规则建议照常可用，不受影响。
        </Note>
      ) : null}

      {status && aiReady && !consent ? (
        <div className="ai-consent">
          <Note tone="info" title="要不要把必要的数据发给模型服务商？">
            <p>
              点「生成建议」时，程序会把下面这些**已经算好的数字和摘要**发给你配置的模型服务商，
              让它用中文解释一遍。不发原始 Excel、不发订单号、不发账号密码和邀请码。
            </p>
            <ul className="ai-field-list">
              {(status.sent_fields?.[kind] || []).map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
            <p className="ai-hint">不同意也没关系：记账、导入、预算计算和规则建议都照常可用。</p>
            <div className="btn-row">
              <button type="button" className="btn" onClick={grant} disabled={busy}>
                同意并继续
              </button>
            </div>
          </Note>
        </div>
      ) : null}

      {status && aiReady && consent ? (
        <>
          <div className="btn-row">
            <button
              type="button"
              className="btn"
              onClick={run}
              disabled={busy || usedUp || Boolean(disabledHint)}
            >
              {busy ? '正在生成…' : kind === 'budget' ? '请 AI 解释这份预算' : '生成 AI 建议'}
            </button>
            <button
              type="button"
              className="btn btn-quiet"
              onClick={() => api.aiSavePreferences({ consent: false }).then(() => api.aiStatus().then(setStatus))}
              disabled={busy}
            >
              撤回同意
            </button>
            {disabledHint ? <span className="ai-hint">{disabledHint}</span> : null}
            {usedUp ? <span className="ai-hint ai-warn">今天的额度用完了，明天再来。</span> : null}
          </div>
          {extraBody}
        </>
      ) : null}

      {error ? (
        <Note tone="error" title="这次没生成出来">
          {error}
          {aiReady && consent ? (
            <button type="button" className="btn btn-sm" onClick={run} disabled={busy}>
              再试一次
            </button>
          ) : null}
        </Note>
      ) : null}

      <AdviceCard data={data} stale={stale} onRegenerate={run} busy={busy} />
    </section>
  )
}

/** 购买页专用：把购买参数交给后端，拿到"程序算的影响 + 模型解释"。 */
export function PurchaseAiPanel({ item, disabledHint }) {
  const [data, setData] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState(null)
  const keyRef = useRef(newKey())

  useEffect(() => {
    api.aiStatus().then(setStatus).catch(() => {})
  }, [])

  const consent = Boolean(status?.preferences?.consent)
  const aiReady = Boolean(status?.ai?.configured)

  async function grant() {
    setBusy(true)
    try {
      const next = await api.aiSavePreferences({ consent: true })
      setStatus((old) => ({ ...old, preferences: next.preferences, quota: next.quota }))
    } catch (err) {
      setError(err.message || '保存失败')
    } finally {
      setBusy(false)
    }
  }

  async function run() {
    if (busy || !item) return
    setBusy(true)
    setError('')
    try {
      const result = await api.aiPurchase({ ...item, request_key: keyRef.current })
      setData(result)
      keyRef.current = newKey()
    } catch (err) {
      setError(err.message || '生成失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="section ai-section">
      <div className="section-head">
        <h2 className="section-title">AI 解释这笔购买</h2>
        <span className="section-note">
          风险等级由程序判断，AI 只负责把它说清楚
        </span>
      </div>

      {!aiReady ? (
        <Note tone="warn" title="AI 暂不可用">
          后端没有配置文本模型。上面的购买影响仍然由程序算得准，不会受影响。
        </Note>
      ) : null}

      {aiReady && !consent ? (
        <Note tone="info" title="要不要让模型看这一次的数据？">
          <p>
            会发出去的是：商品名、价格、类别、用途、你选的紧迫程度，以及程序已经算好的影响。
            不发订单号、账号、其它账单明细。
          </p>
          <div className="btn-row">
            <button type="button" className="btn" onClick={grant} disabled={busy}>
              同意并继续
            </button>
          </div>
        </Note>
      ) : null}

      {aiReady && consent ? (
        <div className="btn-row">
          <button type="button" className="btn" onClick={run} disabled={busy || Boolean(disabledHint)}>
            {busy ? '正在问…' : '请 AI 解释一下'}
          </button>
          {disabledHint ? <span className="ai-hint">{disabledHint}</span> : null}
        </div>
      ) : null}

      {error ? (
        <Note tone="error" title="这次没生成出来">
          {error}
        </Note>
      ) : null}

      {data ? (
        <>
          {data.facts?.analysis ? (
            <div className="ai-facts">
              <div className="ai-label">程序算出来的</div>
              <ul>
                <li>结论：{data.facts.analysis.verdict_label || '信息不足'}</li>
                {data.facts.analysis.available_after_cents != null ? (
                  <li>
                    买完可用资金：{money(data.facts.analysis.available_before_cents)} →{' '}
                    {money(data.facts.analysis.available_after_cents)}
                  </li>
                ) : null}
              </ul>
            </div>
          ) : null}
          <AdviceCard data={data} />
        </>
      ) : null}
    </section>
  )
}

export function useAdviceVersion(parts) {
  return useMemo(() => parts.filter(Boolean).join('|'), parts)
}

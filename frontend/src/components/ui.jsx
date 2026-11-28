// 页面共用的小组件：提示条、空状态、加载态、确认弹窗、字段包装。
import { useEffect } from 'react'

export function PageHead({ title, lede, actions, aside }) {
  return (
    <header className="page-head">
      <div>
        <h1 className="page-title">{title}</h1>
        {lede ? <p className="page-lede">{lede}</p> : null}
      </div>
      {actions || aside ? (
        <div className="page-actions">
          {actions}
          {aside}
        </div>
      ) : null}
    </header>
  )
}

export function Note({ tone = 'info', children, title }) {
  return (
    <div className={`note ${tone}`} role={tone === 'error' ? 'alert' : undefined}>
      <div>
        {title ? <strong>{title}</strong> : null}
        {title ? <br /> : null}
        {children}
      </div>
    </div>
  )
}

export function Field({ label, hint, children, htmlFor }) {
  return (
    <div className="field">
      {label ? (
        <label htmlFor={htmlFor} className="field-label">
          {label}
        </label>
      ) : null}
      {children}
      {hint ? <span className="field-hint">{hint}</span> : null}
    </div>
  )
}

export function MoneyInput({ id, value, onChange, placeholder = '0.00', disabled }) {
  return (
    <div className="money-wrap">
      <span className="money-prefix">¥</span>
      <input
        id={id}
        className="money-input"
        inputMode="decimal"
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  )
}

export function Tag({ tone, children }) {
  return <span className={`tag ${tone || ''}`}>{children}</span>
}

export function DemoTag({ show }) {
  if (!show) return null
  return <Tag tone="demo">模拟数据</Tag>
}

export function Loading({ label = '正在读取…' }) {
  return (
    <span className="loading">
      <span className="spinner" aria-hidden="true" />
      {label}
    </span>
  )
}

export function Empty({ title, text, action }) {
  return (
    <div className="empty">
      <div className="empty-title">{title}</div>
      {text ? <p className="empty-text">{text}</p> : null}
      {action}
    </div>
  )
}

export function ConfirmModal({ open, title, text, confirmLabel = '确认', cancelLabel = '取消', danger, busy, onConfirm, onCancel }) {
  useEffect(() => {
    if (!open) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') onCancel()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onCancel])

  if (!open) return null
  return (
    <div className="modal-backdrop" onClick={onCancel} role="presentation">
      <div className="modal" role="dialog" aria-modal="true" aria-label={title} onClick={(event) => event.stopPropagation()}>
        <h3>{title}</h3>
        <p>{text}</p>
        <div className="btn-row">
          <button className={`btn ${danger ? 'btn-danger' : ''}`} onClick={onConfirm} disabled={busy}>
            {busy ? '处理中…' : confirmLabel}
          </button>
          <button className="btn btn-ghost" onClick={onCancel} disabled={busy}>
            {cancelLabel}
          </button>
        </div>
      </div>
    </div>
  )
}

export function Segmented({ options, value, onChange }) {
  return (
    <div className="segment">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          className={value === option.value ? 'active' : ''}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

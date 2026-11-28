import { useState } from 'react'
import { api } from '../api.js'
import { useAuth } from '../auth.jsx'
import { useAsync } from '../hooks.js'
import { ConfirmModal, Loading, Note, PageHead, Tag } from '../components/ui.jsx'
import { formatDate } from '../format.js'

// 管理员页：只管邀请码和账号列表。刻意不显示任何人的账单金额。
export default function AdminInvites() {
  const auth = useAuth()
  const invites = useAsync(() => api.adminInvites(), [])
  const users = useAsync(() => api.adminUsers(), [])
  const [form, setForm] = useState({ max_uses: '1', valid_days: '7', note: '' })
  const [created, setCreated] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [askRevoke, setAskRevoke] = useState(null)

  const reload = () => {
    invites.reload()
    users.reload()
  }

  const create = async (event) => {
    event.preventDefault()
    setError(null)
    const maxUses = Number(form.max_uses)
    const validDays = Number(form.valid_days)
    if (!Number.isInteger(maxUses) || maxUses < 1 || maxUses > 500) {
      return setError('使用次数要是 1 到 500 之间的整数')
    }
    if (!Number.isInteger(validDays) || validDays < 1 || validDays > 365) {
      return setError('有效期要是 1 到 365 天')
    }
    setBusy(true)
    try {
      const data = await api.adminCreateInvite({ max_uses: maxUses, valid_days: validDays, note: form.note.trim() })
      setCreated(data.invite)
      setForm({ max_uses: '1', valid_days: '7', note: '' })
      reload()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const revoke = async () => {
    if (!askRevoke) return
    setBusy(true)
    try {
      await api.adminRevokeInvite(askRevoke.id)
      setAskRevoke(null)
      reload()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  if (!auth.isAdmin) {
    return (
      <div className="page">
        <PageHead title="邀请码管理" lede="只有管理员能进这一页。" />
        <Note tone="warn" title="当前账号不是管理员">
          这一页用来发邀请码。需要的话找组织者要管理员账号。
        </Note>
      </div>
    )
  }

  return (
    <div className="page">
      <PageHead
        title="邀请码管理"
        lede="注册是关闭的，只有拿到有效邀请码的人才能建账号。这里能看到谁能注册、用了多少次、还能不能撤销。"
        aside={
          <button className="btn btn-ghost" onClick={reload} disabled={busy}>
            刷新
          </button>
        }
      />

      <Note tone="info" title="邀请码只显示一次">
        创建成功后明文只出现这一次，数据库里只存哈希。没记下来的话就撤销重发一个。
      </Note>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">发一个新邀请码</h2>
          <span className="section-note">默认 1 次、7 天有效</span>
        </div>
        <form onSubmit={create}>
          <div className="form-grid">
            <div className="field">
              <label className="field-label" htmlFor="max-uses">
                可用次数
              </label>
              <input
                id="max-uses"
                className="input"
                inputMode="numeric"
                value={form.max_uses}
                onChange={(event) => setForm((prev) => ({ ...prev, max_uses: event.target.value }))}
              />
              <div className="field-hint">想给一个小组共用就填 3、5 这样的数</div>
            </div>
            <div className="field">
              <label className="field-label" htmlFor="valid-days">
                有效天数
              </label>
              <input
                id="valid-days"
                className="input"
                inputMode="numeric"
                value={form.valid_days}
                onChange={(event) => setForm((prev) => ({ ...prev, valid_days: event.target.value }))}
              />
              <div className="field-hint">到期后自动失效，可以提前撤销</div>
            </div>
            <div className="field">
              <label className="field-label" htmlFor="note">
                备注（选填）
              </label>
              <input
                id="note"
                className="input"
                value={form.note}
                maxLength={120}
                onChange={(event) => setForm((prev) => ({ ...prev, note: event.target.value }))}
                placeholder="例如：计科 2 班第 3 组"
              />
            </div>
          </div>
          {error ? (
            <Note tone="error" title="没能创建">
              {error}
            </Note>
          ) : null}
          <div className="btn-row">
            <button className="btn" type="submit" disabled={busy}>
              {busy ? '正在创建…' : '创建邀请码'}
            </button>
          </div>
        </form>

        {created ? (
          <Note tone="ok" title="邀请码创建好了（只显示这一次）">
            <div className="invite-code">{created.code}</div>
            <div className="cell-sub">
              可用 {created.max_uses} 次 · {created.expires_at ? `有效期到 ${formatDate(created.expires_at)}` : '长期有效'}
              {created.note ? ` · ${created.note}` : ''}
            </div>
          </Note>
        ) : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">邀请码记录</h2>
          <span className="section-note">数据库里只有哈希，这里显示的是尾号</span>
        </div>
        {invites.loading ? <Loading label="正在读邀请码…" /> : null}
        {invites.error ? <Note tone="error">{invites.error}</Note> : null}
        {invites.data ? (
          <div className="table-wrap">
            <table className="ledger">
              <thead>
                <tr>
                  <th>尾号</th>
                  <th>用量</th>
                  <th>有效期</th>
                  <th>备注</th>
                  <th>状态</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {invites.data.invites.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="empty-row">
                      还没有发过邀请码。
                    </td>
                  </tr>
                ) : (
                  invites.data.invites.map((item) => (
                    <tr key={item.id}>
                      <td className="mono">{item.code_hint}</td>
                      <td className="num">
                        {item.used_count} / {item.max_uses}
                      </td>
                      <td>{item.expires_at ? formatDate(item.expires_at) : '长期'}</td>
                      <td>{item.note || <span className="cell-sub">—</span>}</td>
                      <td>
                        {item.usable ? (
                          <Tag tone="teal">可用</Tag>
                        ) : (
                          <Tag tone="ghost">{item.unusable_reason || '不可用'}</Tag>
                        )}
                      </td>
                      <td className="num">
                        {item.usable ? (
                          <button className="btn btn-sm btn-quiet" onClick={() => setAskRevoke(item)}>
                            撤销
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">账号列表</h2>
          <span className="section-note">只有账号信息，看不到任何账单</span>
        </div>
        {users.loading ? <Loading label="正在读账号…" /> : null}
        {users.error ? <Note tone="error">{users.error}</Note> : null}
        {users.data ? (
          <div className="table-wrap">
            <table className="ledger">
              <thead>
                <tr>
                  <th>账号</th>
                  <th>角色</th>
                  <th>注册时间</th>
                  <th>最近登录</th>
                </tr>
              </thead>
              <tbody>
                {users.data.users.map((item) => (
                  <tr key={item.id}>
                    <td>{item.username}</td>
                    <td>{item.role === 'admin' ? '管理员' : '普通用户'}</td>
                    <td>{formatDate(item.created_at)}</td>
                    <td>{item.last_login_at ? formatDate(item.last_login_at) : <span className="cell-sub">还没登录过</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        <Note tone="info" title="管理员看不到别人的账单">
          这一页只能管邀请码和账号本身。想核对某个同学的数据，只能让他自己登录后看。
        </Note>
      </section>

      <ConfirmModal
        open={Boolean(askRevoke)}
        title="撤销这个邀请码？"
        text={`撤销之后${askRevoke?.code_hint || ''} 立刻不能用，已经注册的账号不受影响。`}
        confirmLabel="撤销"
        danger
        busy={busy}
        onConfirm={revoke}
        onCancel={() => setAskRevoke(null)}
      />
    </div>
  )
}

import { useEffect, useState } from 'react'

import { api } from '../api.js'
import { useAsync } from '../hooks.js'
import { ConfirmModal, Field, Loading, Note, PageHead, Tag } from '../components/ui.jsx'

const EMPTY_FORM = {
  name: '',
  summary: '',
  prompt: '',
  is_active: true,
  sort_order: 50,
}

function formFrom(item) {
  return {
    name: item.name || '',
    summary: item.summary || '',
    prompt: item.prompt || '',
    is_active: Boolean(item.is_active),
    sort_order: Number(item.sort_order) || 50,
  }
}

export default function AdminPersonas() {
  const { loading, data, error, reload } = useAsync(() => api.adminPersonas(), [])
  const [form, setForm] = useState(EMPTY_FORM)
  const [editing, setEditing] = useState(null)
  const [busy, setBusy] = useState('')
  const [status, setStatus] = useState(null)
  const [failure, setFailure] = useState('')
  const [askDelete, setAskDelete] = useState(null)

  const items = data?.items || []

  useEffect(() => {
    setStatus(null)
    setFailure('')
  }, [data])

  function setField(key, value) {
    setForm((old) => ({ ...old, [key]: value }))
  }

  function startEdit(item) {
    setEditing(item)
    setForm(formFrom(item))
    setFailure('')
    setStatus(null)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  function cancelEdit() {
    setEditing(null)
    setForm(EMPTY_FORM)
  }

  async function submit(event) {
    event.preventDefault()
    if (busy) return
    const name = form.name.trim()
    const prompt = form.prompt.trim()
    if (!name) {
      setFailure('先给这个人设起个名字。')
      return
    }
    if (!prompt) {
      setFailure('提示词不能为空，它决定了 AI 用什么口吻说话。')
      return
    }
    setBusy('save')
    setFailure('')
    setStatus(null)
    try {
      const payload = {
        name,
        summary: form.summary.trim(),
        prompt,
        is_active: Boolean(form.is_active),
        sort_order: Number(form.sort_order) || 50,
      }
      const result = editing
        ? await api.adminUpdatePersona(editing.id, payload)
        : await api.adminCreatePersona(payload)
      setStatus(result.message || '已保存。')
      cancelEdit()
      reload()
    } catch (err) {
      setFailure(err.message || '保存失败')
    } finally {
      setBusy('')
    }
  }

  async function setDefault(item) {
    setBusy(`default-${item.id}`)
    setFailure('')
    try {
      const result = await api.adminDefaultPersona(item.id)
      setStatus(result.message || '已设为默认人设。')
      reload()
    } catch (err) {
      setFailure(err.message || '设置默认失败')
    } finally {
      setBusy('')
    }
  }

  async function toggleActive(item) {
    setBusy(`toggle-${item.id}`)
    setFailure('')
    try {
      const result = await api.adminUpdatePersona(item.id, { is_active: !item.is_active })
      setStatus(result.message || '已保存。')
      reload()
    } catch (err) {
      setFailure(err.message || '修改失败')
    } finally {
      setBusy('')
    }
  }

  async function confirmDelete() {
    const target = askDelete
    if (!target) return
    setBusy('delete')
    setFailure('')
    try {
      const result = await api.adminDeletePersona(target.id)
      setStatus(result.message || '人设已删除。')
      setAskDelete(null)
      reload()
    } catch (err) {
      setFailure(err.message || '删除失败')
      setAskDelete(null)
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="page">
      <PageHead
        title="AI 人设"
        lede="这里决定 AI 用什么口吻说话。人设只影响说话方式与侧重点，不影响任何金额——金额始终由程序算好再交给 AI 解释。"
        aside={
          <button className="btn btn-ghost" type="button" onClick={reload} disabled={loading}>
            刷新
          </button>
        }
      />

      <Note tone="info" title="提示词不会给普通用户看到">
        用户只能看到人设的名称和简介，然后从中选一个；提示词只在管理员这里保存与编辑，也不会写进日志。
      </Note>

      {status ? (
        <Note tone="ok" title="已保存">
          {status}
        </Note>
      ) : null}

      {failure ? (
        <Note tone="error" title="没有成功">
          {failure}
        </Note>
      ) : null}

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">{editing ? `编辑：${editing.name}` : '新建一个人设'}</h2>
          <span className="section-note">
            {editing ? '保存后旧建议会自动失效，用户下次生成会用新版本' : '建议 2–3 个就够，太多用户反而挑不动'}
          </span>
        </div>

        <form onSubmit={submit}>
          <div className="form-grid">
            <Field label="名称" hint="用户会在选择框里看到这个名字">
              <input
                id="persona-name"
                maxLength={40}
                value={form.name}
                onChange={(event) => setField('name', event.target.value)}
                placeholder="例如：温和伙伴"
              />
            </Field>
            <Field label="简介" hint="一两句话，说你希望它怎么跟你说话">
              <input
                id="persona-summary"
                maxLength={120}
                value={form.summary}
                onChange={(event) => setField('summary', event.target.value)}
                placeholder="例如：语气温和，先肯定再提醒"
              />
            </Field>
            <Field label="排序" hint="数字小的排前面">
              <input
                id="persona-order"
                type="number"
                min={0}
                max={999}
                value={form.sort_order}
                onChange={(event) => setField('sort_order', event.target.value)}
              />
            </Field>
            <Field label="状态" hint="停用后人设不再出现在用户的选择里">
              <div className="choice-row">
                <button
                  type="button"
                  className={`choice${form.is_active ? ' selected' : ''}`}
                  onClick={() => setField('is_active', true)}
                >
                  启用
                </button>
                <button
                  type="button"
                  className={`choice${form.is_active ? '' : ' selected'}`}
                  onClick={() => setField('is_active', false)}
                >
                  停用
                </button>
              </div>
            </Field>
          </div>

          <Field
            label="提示词"
            hint="只写说话方式与侧重点。不要在这里写金额规则——金额由程序算，AI 不允许改。"
          >
            <textarea
              id="persona-prompt"
              rows={6}
              maxLength={1200}
              value={form.prompt}
              onChange={(event) => setField('prompt', event.target.value)}
              placeholder="例如：你是一位说话温和的伙伴。先用一句话回应对方的感受，再给出不超过三条具体建议，每条都要提到上面的数字。不要评判人格，不要制造焦虑。"
            />
          </Field>

          <div className="btn-row">
            <button className="btn" type="submit" disabled={busy === 'save'}>
              {busy === 'save' ? '正在保存…' : editing ? '保存修改' : '创建人设'}
            </button>
            {editing ? (
              <button className="btn btn-quiet" type="button" onClick={cancelEdit}>
                取消编辑
              </button>
            ) : null}
          </div>
        </form>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">现在的人设</h2>
          <span className="section-note">启用中的才有下拉可见；默认人设用于没有选择过的用户</span>
        </div>

        {loading ? <Loading label="正在读取人设…" /> : null}
        {error ? (
          <Note tone="error" title="读取失败">
            {error}
            <div className="btn-row" style={{ marginTop: 10 }}>
              <button className="btn btn-ghost btn-sm" onClick={reload}>
                重试
              </button>
            </div>
          </Note>
        ) : null}

        {!loading && !error && items.length === 0 ? (
          <div className="empty">
            <div className="empty-title">还没有人设</div>
            <p className="empty-text">用上面的表单创建第一个，创建后记得设成默认。</p>
          </div>
        ) : null}

        {items.length ? (
          <div className="table-wrap">
            <table className="ledger">
              <thead>
                <tr>
                  <th>名称</th>
                  <th>简介</th>
                  <th className="num">版本</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <b>{item.name}</b>
                      <span className="cell-sub">#{item.id} · 排序 {item.sort_order}</span>
                    </td>
                    <td className="cell-sub">{item.summary || '（没有简介）'}</td>
                    <td className="num">v{item.version}</td>
                    <td>
                      {item.is_default ? <Tag tone="teal">默认</Tag> : null}
                      {item.is_active ? (
                        <Tag tone="ghost">启用中</Tag>
                      ) : (
                        <Tag tone="demo">已停用</Tag>
                      )}
                    </td>
                    <td>
                      <div className="btn-row" style={{ margin: 0 }}>
                        <button
                          className="btn btn-sm btn-ghost"
                          type="button"
                          onClick={() => startEdit(item)}
                        >
                          编辑
                        </button>
                        {item.is_default ? null : (
                          <button
                            className="btn btn-sm btn-ghost"
                            type="button"
                            onClick={() => setDefault(item)}
                            disabled={busy === `default-${item.id}`}
                          >
                            设为默认
                          </button>
                        )}
                        <button
                          className="btn btn-sm btn-quiet"
                          type="button"
                          onClick={() => toggleActive(item)}
                          disabled={busy === `toggle-${item.id}`}
                        >
                          {item.is_active ? '停用' : '启用'}
                        </button>
                        <button
                          className="btn btn-sm btn-danger"
                          type="button"
                          onClick={() => setAskDelete(item)}
                        >
                          删除
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>

      <ConfirmModal
        open={Boolean(askDelete)}
        title={`删除人设「${askDelete?.name || ''}」`}
        text="删除后，选过这个人设的用户下次生成建议时会自动换到默认人设。已经生成的旧建议会保留在设置页的调用记录里。"
        confirmLabel="删除"
        danger
        busy={busy === 'delete'}
        onConfirm={confirmDelete}
        onCancel={() => setAskDelete(null)}
      />
    </div>
  )
}

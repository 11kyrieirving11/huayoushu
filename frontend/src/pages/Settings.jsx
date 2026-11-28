import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth } from '../auth.jsx'
import { useAsync } from '../hooks.js'
import { useMeta } from '../meta.js'
import { formatCents } from '../format.js'
import { Field, Loading, Note, PageHead, Tag } from '../components/ui.jsx'

const SCOPES = [
  {
    value: 'bills',
    label: '只清空账单记录',
    detail:
      '删除手动录入、Excel 导入与截图导入产生的记录，以及导入批次。「确认购买」生成的支出会保留，预算计划和分类记忆也不动，避免预算和购买记录对不上。',
  },
  {
    value: 'plan',
    label: '只清空预算计划',
    detail: '删除生活费、必要支出、分类预算与储蓄目标，账单记录全部保留。',
  },
  {
    value: 'all',
    label: '清空全部数据',
    detail:
      '删除账单、购买记录、预算计划、导入批次、分类记忆和 AI 建议缓存。但已经发生的 AI 调用记录会保留——今天的调用次数和额度不会因为清空而恢复。',
  },
]

export default function Settings() {
  const auth = useAuth()
  const meta = useMeta()
  const ai = useAsync(() => api.aiStatus(), [])
  const personaList = useAsync(() => api.aiPersonas(), [])
  const [personaPick, setPersonaPick] = useState(null)
  const [aiBusy, setAiBusy] = useState('')
  const [aiError, setAiError] = useState('')
  // 后端一定会给 text/vision，但响应少字段时页面不该整页崩掉，这里兜一层空对象
  const aiText = ai.data?.text || { configured: false, status_text: '未配置模型服务' }
  const aiVision = ai.data?.vision || { configured: false, status_text: '未配置图片识别服务' }
  const stats = useAsync(() => api.dataStats(), [])
  const consumptionPrefs = useAsync(() => api.consumptionPreferences(), [])
  const [consumptionDraft, setConsumptionDraft] = useState(null)
  const [consumptionBusy, setConsumptionBusy] = useState(false)
  const [consumptionError, setConsumptionError] = useState('')
  const memory = useAsync(() => api.listMemory(), [])
  const health = useAsync(() => api.health(), [])
  const isTailnet = health.data?.access?.mode === 'tailnet'
  const [memoryBusy, setMemoryBusy] = useState('')
  const [memoryError, setMemoryError] = useState('')
  const [memoryNote, setMemoryNote] = useState('')
  const [memoryAskClear, setMemoryAskClear] = useState(false)
  const [memoryAskDelete, setMemoryAskDelete] = useState(null)
  const [status, setStatus] = useState(null)
  const [busy, setBusy] = useState(null)
  const [accountBusy, setAccountBusy] = useState('')
  const [clearScope, setClearScope] = useState(null)
  const [confirmText, setConfirmText] = useState('')
  const [deleteOpen, setDeleteOpen] = useState(false)
  const [deletePassword, setDeletePassword] = useState('')
  const [deleteConfirm, setDeleteConfirm] = useState('')
  const [deleteError, setDeleteError] = useState(null)

  useEffect(() => {
    if (consumptionPrefs.data?.preferences) {
      setConsumptionDraft(consumptionPrefs.data.preferences)
    }
  }, [consumptionPrefs.data])

  const reloadAll = () => {
    stats.reload()
    setStatus(null)
  }

  const handleLogout = async () => {
    setAccountBusy('logout')
    setStatus(null)
    try {
      await auth.logout()
      // AuthProvider 已经确认服务端会话清掉、本地也变成了未登录，这里才敢说成功。
      // 页面马上会被路由守卫切到登录页，所以提示交给登录页显示。
      try {
        window.sessionStorage.setItem('huayoushu.logoutNotice', '已经退出登录。')
      } catch {
        /* 隐私模式下不可用就算了，不影响退出本身 */
      }
      setStatus({ tone: 'ok', text: '已经退出登录。' })
    } catch (err) {
      setStatus({
        tone: 'error',
        text: `没有退出成功：${err.message || '请检查网络后再试一次'}。你现在还是登录状态。`,
      })
    } finally {
      setAccountBusy('')
    }
  }

  const handleDemo = async (mode) => {
    setBusy(mode)
    setStatus(null)
    try {
      const result = mode === 'load' ? await api.loadDemo() : await api.removeDemo()
      setStatus({ tone: 'ok', text: result.message || '已完成' })
      reloadAll()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
    } finally {
      setBusy(null)
    }
  }

  const handleMemoryCategory = async (rule, category) => {
    setMemoryBusy(`edit-${rule.id}`)
    setMemoryError('')
    try {
      await api.updateMemory(rule.id, { category })
      setMemoryNote('这条记忆已经改好，以后同一商户的记录会按新分类预填。')
      memory.reload()
    } catch (err) {
      setMemoryError(err.message)
    } finally {
      setMemoryBusy('')
    }
  }

  const handleMemoryDelete = async (rule) => {
    setMemoryBusy(`del-${rule.id}`)
    setMemoryError('')
    try {
      await api.deleteMemory(rule.id)
      setMemoryNote('删掉了一条记忆，以后不会再用它预填。')
      memory.reload()
    } catch (err) {
      setMemoryError(err.message)
    } finally {
      setMemoryBusy('')
    }
  }

  const handleMemoryClear = async () => {
    setMemoryBusy('clear-all')
    setMemoryError('')
    try {
      const result = await api.clearMemory()
      setMemoryNote(result.message || '已经清空全部分类记忆。')
      setMemoryAskClear(false)
      memory.reload()
    } catch (err) {
      setMemoryError(err.message)
    } finally {
      setMemoryBusy('')
    }
  }

  const handleClear = async () => {
    if (!clearScope) return
    setBusy('clear')
    try {
      const result = await api.clearData(clearScope)
      setStatus({ tone: 'ok', text: result.message })
      setClearScope(null)
      setConfirmText('')
      reloadAll()
    } catch (err) {
      setStatus({ tone: 'error', text: err.message })
    } finally {
      setBusy(null)
    }
  }

  const aiPrefs = ai.data?.preferences || {}
  const aiQuota = ai.data?.quota || {}
  const aiLimits = ai.data?.limits || {}
  const aiConfigured = Boolean(aiText.configured)
  const personas = personaList.data?.items || []
  const currentPersonaId = personaPick ?? aiPrefs.persona_id ?? ''
  const consentOn = Boolean(aiPrefs.consent)

  const reloadAi = () => {
    ai.reload()
    personaList.reload()
    setAiError('')
  }

  const saveAiPrefs = async (payload, label) => {
    if (aiBusy) return
    setAiBusy(label)
    setAiError('')
    try {
      await api.aiSavePreferences(payload)
      setPersonaPick(null)
      reloadAi()
      setStatus({ tone: 'ok', text: 'AI 偏好已保存。' })
    } catch (err) {
      setAiError(err.message || '保存失败')
    } finally {
      setAiBusy('')
    }
  }

  const updateConsumptionPreference = async (key, checked) => {
    if (consumptionBusy) return
    const previous = consumptionDraft || consumptionPrefs.data?.preferences || {
      include_income: false,
      include_transfer: false,
    }
    const next = { ...previous, [key]: checked }
    setConsumptionDraft(next)
    setConsumptionBusy(true)
    setConsumptionError('')
    try {
      const result = await api.saveConsumptionPreferences(next)
      setConsumptionDraft(result.preferences)
    } catch (err) {
      setConsumptionDraft(previous)
      setConsumptionError(err.message || '保存消费统计口径失败')
    } finally {
      setConsumptionBusy(false)
    }
  }

  const counts = stats.data?.counts

  return (
    <div className="page">
      <PageHead
        title="数据设置"
        lede="这里能看到模型连得上没有、数据放在哪、以及怎么把东西删干净。所有数据都在本机，不上传云端。"
      />

      {status ? (
        <Note tone={status.tone} title={status.tone === 'error' ? '没有成功' : undefined}>
          {status.text}
        </Note>
      ) : null}

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">账号与管理</h2>
          <span className="section-note">手机上没有侧栏，账号和后台入口都在这里</span>
        </div>

        {auth.loading ? <Loading label="正在读取账号…" /> : null}
        {!auth.loading && auth.error && !auth.me ? (
          <Note tone="error" title="读取失败">
            {auth.error}
          </Note>
        ) : null}

        {!auth.loading && auth.loginRequired && !auth.authenticated ? (
          <Note tone="warn" title="这个环境要登录">
            当前环境需要账号才能看数据。<Link to="/login">去登录</Link>。
          </Note>
        ) : null}

        {auth.authenticated ? (
          <div className="reconcile">
            <div className="reconcile-row">
              <span>当前账号</span>
              <span className="value">
                {auth.user?.username}
                {auth.isAdmin ? <Tag tone="teal">管理员</Tag> : <Tag tone="ghost">普通用户</Tag>}
              </span>
            </div>

            {auth.isAdmin ? (
              <>
                <div className="reconcile-row">
                  <span>
                    AI 人设
                    <span className="cell-sub">决定 AI 用什么口吻说话，提示词只有管理员能改</span>
                  </span>
                  <span className="value">
                    <Link className="btn btn-ghost btn-sm" to="/admin/personas">
                      打开
                    </Link>
                  </span>
                </div>
                <div className="reconcile-row">
                  <span>
                    邀请码管理
                    <span className="cell-sub">谁可以注册、每张邀请码还能用几次</span>
                  </span>
                  <span className="value">
                    <Link className="btn btn-ghost btn-sm" to="/admin/invites">
                      打开
                    </Link>
                  </span>
                </div>
              </>
            ) : null}

            <div className="reconcile-row">
              <span>
                退出登录
                <span className="cell-sub">退出后这台设备要重新输入账号密码</span>
              </span>
              <span className="value">
                <button
                  type="button"
                  className="btn btn-quiet btn-sm"
                  onClick={handleLogout}
                  disabled={accountBusy === 'logout'}
                >
                  {accountBusy === 'logout' ? '正在退出…' : '退出登录'}
                </button>
              </span>
            </div>
          </div>
        ) : null}

        {!auth.loading && !auth.loginRequired ? (
          <Note tone="info" title="本机单人模式，不需要账号">
            这一份是本地原型：服务只监听本机、按单个人使用，没有登录，也没有可退出的账号。
            部署成试用环境（邀请码注册）之后，这里会出现当前账号、管理员入口和「退出登录」。
          </Note>
        ) : null}
      </section>

      <section className="section" id="consumption-preferences">
        <div className="section-head">
          <h2 className="section-title">消费统计口径</h2>
          <span className="section-note">只影响概览统计，不改变账单性质或预算扣减</span>
        </div>

        {consumptionPrefs.loading ? <Loading label="正在读取统计口径…" /> : null}
        {consumptionPrefs.error ? (
          <Note tone="error" title="读取消费统计口径失败">
            {consumptionPrefs.error}
          </Note>
        ) : null}
        {consumptionError ? (
          <Note tone="error" title="保存没有成功">
            {consumptionError}
          </Note>
        ) : null}
        {(consumptionDraft || consumptionPrefs.data?.preferences) ? (
          <div className="consumption-pref-list">
            <label className="consumption-pref-row">
              <input
                type="checkbox"
                checked={Boolean(consumptionDraft?.include_income ?? consumptionPrefs.data?.preferences?.include_income)}
                onChange={(event) => updateConsumptionPreference('include_income', event.target.checked)}
                disabled={consumptionBusy}
              />
              <span>
                <strong>把收入计入消费统计</strong>
                <small>概览总额、分类和趋势图会增加成功的收入记录。</small>
              </span>
            </label>
            <label className="consumption-pref-row">
              <input
                type="checkbox"
                checked={Boolean(consumptionDraft?.include_transfer ?? consumptionPrefs.data?.preferences?.include_transfer)}
                onChange={(event) => updateConsumptionPreference('include_transfer', event.target.checked)}
                disabled={consumptionBusy}
              />
              <span>
                <strong>把转账计入消费统计</strong>
                <small>概览总额、分类和趋势图会增加成功的转入与转出记录；与收入同时开启也只计一次。</small>
              </span>
            </label>
            {consumptionBusy ? <span className="field-hint">正在保存…</span> : null}
          </div>
        ) : null}
        <p className="field-hint">
          默认都不计入。此设置按账号保存；本机免登录模式保存在本机。生活费余额和预算仍按原始收支规则计算。
        </p>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">访问方式</h2>
          <span className="section-note">别的设备能不能连上你</span>
        </div>

        {health.loading ? <Loading label="正在读取访问方式…" /> : null}
        {health.error ? (
          <Note tone="error" title="读取失败">
            {health.error}
          </Note>
        ) : null}

        {health.data ? (
          <>
            <div className="reconcile">
              <div className="reconcile-row">
                <span>当前模式</span>
                <span className="value">
                  {isTailnet ? (
                    <Tag tone="demo">私人网络试用（Tailscale）</Tag>
                  ) : (
                    <Tag tone="ghost">仅本机（127.0.0.1）</Tag>
                  )}
                </span>
              </div>
              <div className="reconcile-row">
                <span>运行环境</span>
                <span className="value">{health.data.env_label || health.data.env}</span>
              </div>
            </div>

            {isTailnet ? (
              <Note tone="warn" title="这是私人网络，不是公网服务">
                只有被拉进<strong>同一条 Tailscale 网络</strong>、并且拿到邀请码注册过账号的人才能访问；
                仍然是邀请制，没有公开注册。管理员在技术上可以打开这台电脑上的数据库文件，
                所以不要把别人的账单放进来。别把链接转发给 Tailscale 网络之外的人——
                那个地址在外部打不开，但转发本身说明你可能想公开它，那需要另做公网部署。
              </Note>
            ) : (
              <Note tone="info" title="现在只有本机能访问">
                服务只监听 127.0.0.1，别的电脑和手机都连不上。要让组员试用，需要安装 Tailscale、
                按 `docs\阶段3C_Tailscale私人网络试用记录.md` 开启私人网络模式（开发环境不允许开远程）。
              </Note>
            )}

            <ul className="plain-list">
              <li>远程访问也仍然需要邀请码注册，登录后才能看到自己的账单。</li>
              <li>账号之间互相看不到对方的账单、预算、购买记录、分类记忆和导入批次。</li>
              <li>AI 建议依旧默认关闭：只有你自己在「AI 建议与隐私」里点了同意才会调用。</li>
              <li>截图识别要单独同意：同意之后，你选的那几张<strong>原图</strong>会发给配置的视觉模型服务商；没同意时一张都不发。</li>
            </ul>
          </>
        ) : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">模型连接</h2>
          <span className="section-note">文本建议与图片识别分开配置，互不影响</span>
        </div>

        {ai.loading ? <Loading label="正在检查配置…" /> : null}
        {ai.error ? (
          <Note tone="error" title="读取失败">
            {ai.error}
          </Note>
        ) : null}

        {ai.data ? (
          <>
            <div className="reconcile">
              <div className="reconcile-row">
                <span>文本模型（写建议）</span>
                <span className="value">
                  {aiText.configured ? (
                    <Tag tone="teal">{aiText.status_text}</Tag>
                  ) : (
                    <Tag tone="ghost">{aiText.status_text}</Tag>
                  )}
                </span>
              </div>
              <div className="reconcile-row">
                <span>模型名称 / 接口地址</span>
                <span className="value">
                  {aiText.configured
                    ? `${aiText.model} · ${aiText.base_url}`
                    : '未填写（后端 .env 里的 TEXT_AI_* 三项）'}
                </span>
              </div>
              <div className="reconcile-row">
                <span>图片识别模型（读截图）</span>
                <span className="value">
                  {aiVision.configured ? (
                    <Tag tone="teal">{aiVision.status_text}</Tag>
                  ) : (
                    <Tag tone="ghost">{aiVision.status_text}</Tag>
                  )}
                </span>
              </div>
              <div className="reconcile-row">
                <span>图片模型名称 / 接口地址</span>
                <span className="value">
                  {aiVision.configured
                    ? `${aiVision.model} · ${aiVision.base_url}`
                    : '未填写（后端 .env 里的 VISION_AI_* 三项）'}
                </span>
              </div>
              <div className="reconcile-row">
                <span>每日调用上限</span>
                <span className="value">{ai.data.daily_call_limit ?? 0} 次</span>
              </div>
            </div>

            <Note tone="warn" title="服务端还没配置模型，或者这里还没同意">
              上面显示「未配置」时，说明 <code>backend\.env</code> 里还没有可用的模型地址、模型名和密钥；
              配好之后要重启一次服务才会生效。没有配置、或者你还没点同意时，程序不会调用模型，
              概览与购买页显示的都是程序按你的数字拼出来的说明。<br />
              截图识别已经可以用了，但要走单独的「图片发送同意」：那一项在
              <strong>截图导入</strong>页面里单独确认（因为发出去的是原图，不是汇总数字）。
              文本建议是可选功能，不用它也能记账、做预算、看统计。
            </Note>
          </>
        ) : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">AI 建议与隐私</h2>
          <span className="section-note">
            金额永远由程序算；AI 只负责把算好的数字讲成话
          </span>
        </div>

        {ai.loading || personaList.loading ? <Loading label="正在读取 AI 设置…" /> : null}

        {aiError ? (
          <Note tone="error" title="没有保存成功">
            {aiError}
          </Note>
        ) : null}

        {!aiConfigured ? (
          <Note tone="warn" title="现在还不能用 AI 建议">
            后端还没有配置文本模型（`backend\.env` 里的 `TEXT_AI_*` 三项）。配置之前，概览、预算、购买页的
            「请 AI 讲一讲」按钮会显示「未配置模型服务」，其他功能一切照常。
          </Note>
        ) : (
          <Note tone="info" title="AI 只拿到下面这些字段">
            <ul className="ai-field-list">
              {Object.entries(ai.data?.sent_fields || {}).map(([kind, labels]) => (
                <li key={kind}>
                  <b>{kind}</b>：{(labels || []).join('、') || '（无）'}
                </li>
              ))}
            </ul>
            <p className="ai-hint">
              不会发送：{(ai.data?.not_sent || []).join('、') || '—'}。
            </p>
          </Note>
        )}

        <div className="form-grid">
          <Field label="用哪种口吻" hint="由管理员维护，你只能从启用中的里面选">
            <select
              id="ai-persona"
              value={currentPersonaId || ''}
              onChange={(event) => setPersonaPick(event.target.value || null)}
              disabled={!personas.length}
            >
              <option value="">用默认人设</option>
              {personas.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                  {item.summary ? ` — ${item.summary}` : ''}
                </option>
              ))}
            </select>
          </Field>

          <Field label="今天还能问几次" hint="按自然日计算；清空账单不会重置">
            <div className="reconcile">
              <div className="reconcile-row">
                <span>你今天的次数</span>
                <span className="value">
                  {aiQuota.user_used ?? 0} / {aiLimits.user_daily ?? 0}
                </span>
              </div>
              <div className="reconcile-row">
                <span>全服务今天已用</span>
                <span className="value">
                  {aiQuota.global_used ?? 0} / {aiLimits.global_daily ?? 0}
                </span>
              </div>
              <div className="reconcile-row">
                <span>每次最多发多少字</span>
                <span className="value">{aiLimits.cache_minutes ? '已截断到安全长度' : '—'}</span>
              </div>
            </div>
          </Field>
        </div>

        <div className="btn-row">
          <button
            className="btn btn-ghost"
            type="button"
            onClick={() => saveAiPrefs({ persona_id: currentPersonaId || null }, 'persona')}
            disabled={aiBusy === 'persona' || !personas.length}
          >
            {aiBusy === 'persona' ? '正在保存…' : '保存人设选择'}
          </button>
          {consentOn ? (
            <button
              className="btn btn-quiet"
              type="button"
              onClick={() => saveAiPrefs({ consent: false }, 'consent-off')}
              disabled={aiBusy === 'consent-off'}
            >
              {aiBusy === 'consent-off' ? '正在撤回…' : '撤回同意'}
            </button>
          ) : (
            <button
              className="btn"
              type="button"
              onClick={() => saveAiPrefs({ consent: true }, 'consent-on')}
              disabled={aiBusy === 'consent-on' || !aiConfigured}
            >
              {aiBusy === 'consent-on' ? '正在保存…' : '同意并启用 AI 建议'}
            </button>
          )}
        </div>

        <p className="ai-hint">
          当前状态：{consentOn ? '已同意把上面这些字段发送给配置的模型服务' : '还没有同意，AI 建议不会发送任何数据'}
          。撤回同意后，后端也会拒绝再调用模型。
        </p>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">分类记忆</h2>
          <button className="btn btn-quiet" onClick={() => memory.reload()}>
            刷新
          </button>
        </div>

        <Note title="这些规则只作用于你自己">
          只有你明确做过的分类决定才会记在这里：手动改分类、确认 AI 的建议、导入时自己改过的行。
          AI 猜的、Excel 文件里写的分类、平台分类都不会自动变成记忆。
          同一份记忆在支付宝和微信之间共用；商户名和商品名只做「去空格、统一大小写和标点」这种保守处理，不做相似匹配。
        </Note>

        {memory.loading ? <Loading label="正在读分类记忆…" /> : null}
        {memory.error ? (
          <Note tone="error" title="读不到分类记忆">
            {memory.error}
          </Note>
        ) : null}
        {memoryError ? (
          <Note tone="warn" title="操作没有完成">
            {memoryError}
          </Note>
        ) : null}
        {memoryNote ? <Note tone="ok">{memoryNote}</Note> : null}

        {memory.data ? (
          <>
            <p className="ai-hint">
              目前有 {memory.data.summary?.total || 0} 条记忆，其中商户+商品{' '}
              {memory.data.summary?.merchant_product || 0} 条、只按商户{' '}
              {memory.data.summary?.merchant || 0} 条。
              只按商户的那类，在导入预览里会标注「这个商户以前的分类」，你可以当场选择不采用。
            </p>
            {(memory.data.rules || []).length ? (
              <table className="ledger">
                <thead>
                  <tr>
                    <th>规则</th>
                    <th>分类</th>
                    <th>来源</th>
                    <th>更新时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {(memory.data.rules || []).map((rule) => (
                    <tr key={rule.id}>
                      <td>
                        {rule.scope === 'merchant_product' ? '商户 + 商品' : '只按商户'}
                        <span className="cell-sub">
                          {rule.merchant_raw}
                          {rule.product_raw ? ` · ${rule.product_raw}` : ''}
                        </span>
                      </td>
                      <td>
                        <select
                          value={rule.category}
                          onChange={(event) => handleMemoryCategory(rule, event.target.value)}
                          disabled={memoryBusy === `edit-${rule.id}`}
                        >
                          {(meta.categories || []).map((item) => (
                            <option key={item.key} value={item.key}>
                              {item.key}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td className="cell-sub">
                        {memory.data.source_labels?.[rule.source] || rule.source}
                      </td>
                      <td className="cell-sub">{rule.updated_at?.slice(0, 16).replace('T', ' ')}</td>
                      <td>
                        {memoryAskDelete === rule.id ? (
                          <>
                            <span className="field-hint">删掉这条？</span>
                            <button
                              className="btn btn-danger btn-sm"
                              type="button"
                              onClick={() => {
                                setMemoryAskDelete(null)
                                handleMemoryDelete(rule)
                              }}
                              disabled={memoryBusy === `del-${rule.id}`}
                            >
                              {memoryBusy === `del-${rule.id}` ? '删除中…' : '确定删除'}
                            </button>{' '}
                            <button
                              className="btn btn-quiet btn-sm"
                              type="button"
                              onClick={() => setMemoryAskDelete(null)}
                            >
                              取消
                            </button>
                          </>
                        ) : (
                          <button
                            className="btn btn-danger btn-sm"
                            type="button"
                            onClick={() => setMemoryAskDelete(rule.id)}
                          >
                            删除
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="ai-hint">还没有任何分类记忆。你手动改过一次分类之后，这里就会多一条。</p>
            )}

            <div className="btn-row">
              {memoryAskClear ? (
                <>
                  <span className="field-hint">
                    清空后所有自动预填都会消失，已有账单的分类不会变。确定要清空吗？
                  </span>
                  <button
                    className="btn btn-danger"
                    type="button"
                    onClick={handleMemoryClear}
                    disabled={memoryBusy === 'clear-all'}
                  >
                    {memoryBusy === 'clear-all' ? '正在清空…' : '确定清空全部记忆'}
                  </button>
                  <button className="btn btn-quiet" type="button" onClick={() => setMemoryAskClear(false)}>
                    取消
                  </button>
                </>
              ) : (
                <button
                  className="btn btn-quiet"
                  type="button"
                  onClick={() => setMemoryAskClear(true)}
                  disabled={!(memory.data.rules || []).length}
                >
                  清空全部分类记忆
                </button>
              )}
            </div>
          </>
        ) : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">数据概况</h2>
          <button className="btn btn-quiet" onClick={() => stats.reload()}>
            刷新
          </button>
        </div>

        {stats.loading ? <Loading label="正在统计…" /> : null}
        {stats.error ? (
          <Note tone="error" title="读取失败">
            {stats.error}
          </Note>
        ) : null}

        {counts ? (
          <>
            <div className="reconcile">
              <div className="reconcile-row">
                <span>账单记录</span>
                <span className="value">
                  {counts.transactions} 笔（其中模拟数据 {counts.demo_transactions} 笔）
                </span>
              </div>
              <div className="reconcile-row">
                <span>预算计划</span>
                <span className="value">{counts.plans} 份</span>
              </div>
              <div className="reconcile-row">
                <span>购买记录</span>
                <span className="value">{counts.purchases} 条</span>
              </div>
              <div className="reconcile-row">
                <span>已确认支出合计</span>
                <span className="value">{formatCents(counts.expense_cents)}</span>
              </div>
              <div className="reconcile-row">
                <span>数据存在哪</span>
                <span className="value" style={{ fontWeight: 400, fontSize: 12.5 }}>
                  运行服务的那台电脑
                </span>
              </div>
            </div>
            <Note tone="info" title="数据怎么保存">
              {stats.data.storage?.note ||
                '账单保存在运行服务的这台电脑上。原始 Excel 只在内存里放 30 分钟，不写磁盘；截图识别成功后删原图，失败的留在本机目录里到期自动清。'}
              <div className="field-hint" style={{ marginTop: 6 }}>
                主机管理员在技术上可以打开数据库文件。文本 AI 建议与截图识别各有各的同意：没同意都不会调用模型，
                文本功能不会发送原图，截图识别则必须把选定原图发给配置的视觉服务商。
              </div>
            </Note>
          </>
        ) : null}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">演示数据</h2>
          <span className="section-note">全部标记为模拟数据，用来熟悉流程</span>
        </div>
        <Note tone="warn" title="这份数据不是真实账单">
          演示账单由程序生成，只用于体验「记一笔 → 看预算 → 分析购买 → 确认购买」这条链路，
          页面里会一直挂着「模拟数据」标签。汇报或截图时请不要把它当成真实消费记录。
        </Note>
        <div className="btn-row">
          <button className="btn" onClick={() => handleDemo('load')} disabled={busy !== null}>
            {busy === 'load' ? '正在装载…' : '装载演示账单'}
          </button>
          <button className="btn btn-ghost" onClick={() => handleDemo('remove')} disabled={busy !== null}>
            {busy === 'remove' ? '正在移除…' : '移除演示数据'}
          </button>
          <span className="field-hint">
            有一份你自己填的预算计划时，装载演示数据会先被拦下来，避免覆盖你的参数。
          </span>
        </div>
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">账号与隐私</h2>
          <span className="section-note">
            {auth.authenticated ? `已登录：${auth.user?.username}` : '本机单人模式，未登录'}
          </span>
        </div>
        <Note tone="info" title="你的账单存在哪">
          账单保存在运行服务的这台电脑上（SQLite 文件）。主机管理员在技术上可以打开数据库文件，
          所以请不要在这台机器上保存你不想让组织者看到的内容。
          <strong>文本 AI 建议</strong>默认关闭：只有你在「AI 建议与隐私」里点了同意，才会把该功能需要的有限字段
          （汇总数字、少量商户或商品名）发给配置的模型服务商；文本功能<strong>不会</strong>发送原始 Excel 文件。
          <strong>截图识别</strong>是另一项独立的同意：同意之后，你选的那几张原图会发给配置的视觉模型服务商；
          没同意时不会发送。
        </Note>
        {auth.authenticated ? (
          <>
            <div className="reconcile">
              <div className="reconcile-row">
                <span>
                  删除我的账号
                  <span className="cell-sub">连同账单、预算、购买记录与导入批次一起删除，不能撤销</span>
                </span>
                <span className="value">
                  <button
                    className="btn btn-danger btn-sm"
                    onClick={() => {
                      setDeleteOpen(true)
                      setDeletePassword('')
                      setDeleteConfirm('')
                      setDeleteError(null)
                    }}
                  >
                    删除账号
                  </button>
                </span>
              </div>
            </div>
          </>
        ) : (
          <Note tone="info" title="开发环境不要求登录">
            本机 development 环境按单人使用，没有账号可删。部署成试用环境后，这一块会出现「删除我的账号」。
          </Note>
        )}
      </section>

      <section className="section">
        <div className="section-head">
          <h2 className="section-title">清空数据</h2>
          <span className="section-note">删除后不可恢复，需要输入确认文字</span>
        </div>
        <div className="reconcile">
          {SCOPES.map((scope) => (
            <div className="reconcile-row" key={scope.value}>
              <span>
                {scope.label}
                <span className="cell-sub">{scope.detail}</span>
              </span>
              <span className="value">
                <button
                  className="btn btn-danger btn-sm"
                  onClick={() => {
                    setClearScope(scope.value)
                    setConfirmText('')
                  }}
                >
                  清空
                </button>
              </span>
            </div>
          ))}
        </div>
      </section>

      {clearScope ? (
        <div className="modal-backdrop" onClick={() => (busy === 'clear' ? null : setClearScope(null))} role="presentation">
          <div className="modal" role="dialog" aria-modal="true" onClick={(event) => event.stopPropagation()}>
            <h3>{SCOPES.find((item) => item.value === clearScope)?.label}</h3>
            <p>{SCOPES.find((item) => item.value === clearScope)?.detail} 这个操作不能撤销。</p>
            <div className="field">
              <label className="field-label" htmlFor="confirm-text">
                请输入「清空」两个字确认
              </label>
              <input
                id="confirm-text"
                value={confirmText}
                onChange={(event) => setConfirmText(event.target.value)}
                placeholder="清空"
                autoFocus
              />
            </div>
            <div className="btn-row">
              <button
                className="btn btn-danger"
                onClick={handleClear}
                disabled={confirmText.trim() !== '清空' || busy === 'clear'}
              >
                {busy === 'clear' ? '正在清空…' : '确认清空'}
              </button>
              <button className="btn btn-ghost" onClick={() => setClearScope(null)} disabled={busy === 'clear'}>
                取消
              </button>
            </div>
          </div>
        </div>
      ) : null}
      {deleteOpen ? (
        <div className="modal-backdrop" onClick={() => (busy === 'delete' ? null : setDeleteOpen(false))} role="presentation">
          <div className="modal" role="dialog" aria-modal="true" onClick={(event) => event.stopPropagation()}>
            <h3>删除账号与全部数据？</h3>
            <p>
              会删除这个账号的账单、预算、购买记录、导入批次与设置，删完不能恢复。
              其他账号的数据不会被碰。确定要继续，请输入密码与「删除」两个字。
            </p>
            <div className="field">
              <label className="field-label" htmlFor="delete-password">
                当前密码
              </label>
              <input
                id="delete-password"
                type="password"
                value={deletePassword}
                onChange={(event) => setDeletePassword(event.target.value)}
                autoFocus
              />
            </div>
            <div className="field">
              <label className="field-label" htmlFor="delete-confirm">
                请输入「删除」两个字确认
              </label>
              <input
                id="delete-confirm"
                value={deleteConfirm}
                onChange={(event) => setDeleteConfirm(event.target.value)}
                placeholder="删除"
              />
            </div>
            {deleteError ? (
              <Note tone="error" title="没有删除">
                {deleteError}
              </Note>
            ) : null}
            <div className="btn-row">
              <button
                className="btn btn-danger"
                disabled={!deletePassword || deleteConfirm.trim() !== '删除' || busy === 'delete'}
                onClick={async () => {
                  setBusy('delete')
                  setDeleteError(null)
                  try {
                    await auth.deleteAccount(deletePassword, '删除')
                    setDeleteOpen(false)
                  } catch (err) {
                    setDeleteError(err.message)
                  } finally {
                    setBusy(null)
                  }
                }}
              >
                {busy === 'delete' ? '正在删除…' : '确认删除账号'}
              </button>
              <button className="btn btn-ghost" onClick={() => setDeleteOpen(false)} disabled={busy === 'delete'}>
                取消
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
}

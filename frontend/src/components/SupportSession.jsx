import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../lib/api.js';
import { useSupportSession } from '../support-hooks.js';
import { SUPPORT_STATUS, supplementError, supportTime } from '../lib/support.js';
import { Elapsed, Icon, Notice, Spinner } from './Ui.jsx';
import SupportReport from './SupportReport.jsx';
import SupportProgress from './SupportProgress.jsx';

const DEMO_SAMPLE = {
  product_version: 'v1.4.2 (Caddy / Docker)',
  reproduction: '切到新反代后 POST /api/questions 返回 403',
  log_text: '2026-12-07T06:18:22Z WARN guard POST /api/questions missing X-Requested-With\nAuthorization: Bearer sk-demoSampleAutoRedactedKey123456789\n',
};

function SupplementForm({ session, settings, demo, disabled, busy, onSubmit }) {
  const [error, setError] = useState('');
  const [logBytes, setLogBytes] = useState(0);
  const formRef = useRef(null);
  const fillDemo = () => {
    const form = formRef.current;
    if (!form) return;
    form.elements.product_version.value = DEMO_SAMPLE.product_version;
    form.elements.reproduction.value = DEMO_SAMPLE.reproduction;
    form.elements.log_text.value = DEMO_SAMPLE.log_text;
    setLogBytes(new TextEncoder().encode(DEMO_SAMPLE.log_text).length);
    setError('');
  };
  const submit = async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const payload = Object.fromEntries(['product_version', 'reproduction', 'log_text'].map(name => [name, String(data.get(name) || '').trim()]));
    const invalid = supplementError(payload, settings.log_limit);
    setError(invalid);
    if (!invalid && await onSubmit('supplement', payload)) { form.reset(); setLogBytes(0); }
  };
  const missing = session.pending?.missing || [];
  return <section className="support-card support-materials">
    <div className="support-section-heading">
      <h2>{session.report ? '补充新线索' : '补充环境与日志'}</h2>
      {demo && <button type="button" className="button secondary demo-fill-btn" disabled={disabled} onClick={fillDemo}>填入示例</button>}
    </div>
    <form ref={formRef} aria-label="补充排查材料" onSubmit={submit}>
      <div className="support-material-grid">
        <div>
          <div className="support-field">
            <label htmlFor="support-version">版本环境 {missing.includes('product_version') && <span>待填</span>}</label>
            <input id="support-version" name="product_version" maxLength={200} defaultValue={session.product_version || ''} placeholder="例如 v1.4.0 (Docker)" />
          </div>
          <div className="support-field">
            <label htmlFor="support-reproduction">复现步骤 {missing.includes('reproduction') && <span>待填</span>}</label>
            <textarea id="support-reproduction" name="reproduction" maxLength={4000} rows={3} defaultValue={session.reproduction || ''} placeholder="触发动作与实际表现…" />
          </div>
        </div>
        <div className="support-field">
          <label htmlFor="support-log">故障日志 <span>{logBytes} / {settings.log_limit} B</span></label>
          <textarea id="support-log" name="log_text" rows={5} className="support-log-input" onInput={event => setLogBytes(new TextEncoder().encode(event.currentTarget.value).length)} placeholder="粘贴错误栈（凭据自动脱敏）…" />
        </div>
      </div>
      <Notice>{error}</Notice>
      <button className="button primary" type="submit" disabled={disabled || !settings.model_configured}>{busy === 'supplement' ? <Spinner label="分析中" /> : <>提交分析<Icon name="arrow" size={15} /></>}</button>
    </form>
  </section>;
}

const NODE_LABELS = { collect: '采集断点', retrieve: '取证检索', analyze: '模型分析', feedback: '人工核验', save_case: '案例归档', end: '完成' };

function CheckpointDrawer({ threadId, session, settings, disabled, onForked, onUnauthorized }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [selectedId, setSelectedId] = useState('');
  const [forkBusy, setForkBusy] = useState(false);
  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const next = await api(`/support/sessions/${encodeURIComponent(threadId)}/checkpoints`);
      setData(next);
    } catch (failure) {
      if (failure.status === 401) onUnauthorized();
      setError(failure.message);
    } finally { setLoading(false); }
  }, [threadId, onUnauthorized]);
  useEffect(() => { if (open) load(); }, [open, session?.latest_checkpoint_id, load]);
  const submitFork = async event => {
    event.preventDefault();
    if (!selectedId || forkBusy) return;
    const formData = new FormData(event.currentTarget);
    const payload = {
      checkpoint_id: selectedId,
      product_version: String(formData.get('product_version') || '').trim() || undefined,
      reproduction: String(formData.get('reproduction') || '').trim() || undefined,
      log_text: String(formData.get('log_text') || '').trim() || undefined,
    };
    if (payload.log_text && new TextEncoder().encode(payload.log_text).length > settings.log_limit) {
      setError(`日志最多 ${settings.log_limit} UTF-8 字节`);
      return;
    }
    setForkBusy(true);
    setError('');
    try {
      const child = await api(`/support/sessions/${encodeURIComponent(threadId)}/fork`, { method: 'POST', body: payload, timeoutMs: settings.analysis_timeout_ms });
      setSelectedId('');
      onForked(child);
    } catch (failure) {
      if (failure.status === 401) onUnauthorized();
      setError(failure.message);
    } finally { setForkBusy(false); }
  };
  const items = data?.checkpoints || [];
  const backend = (data?.backend || session?.checkpoint_backend || 'sqlite').toUpperCase();
  return <details className="support-card support-checkpoints" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><Icon name="branch" size={16} /><span>检查点分叉</span><code className="checkpoint-backend">{backend}</code><Icon name="chevron" size={14} /></summary>
    <div className="checkpoint-body">
      <Notice>{error}</Notice>
      {loading && !items.length ? <Spinner label="读取中" /> : !items.length ? <p className="support-muted">暂无检查点</p> : <ol className="checkpoint-list">
        {items.map(item => {
          const active = selectedId === item.checkpoint_id;
          return <li key={item.checkpoint_id} className={active ? 'selected' : ''}>
            <div className="checkpoint-row">
              <span className="checkpoint-step">#{item.step}</span>
              <strong>{NODE_LABELS[item.node] || item.node}</strong>
              <code>{item.checkpoint_id.slice(0, 8)}</code>
              <span className="checkpoint-meta">{SUPPORT_STATUS[item.status] || item.status}{item.evidence_count ? ` · ${item.evidence_count} 证据` : ''}</span>
              {item.forkable && <button type="button" className="button secondary checkpoint-fork-toggle" disabled={disabled || forkBusy || !settings.model_configured} onClick={() => setSelectedId(active ? '' : item.checkpoint_id)}>{active ? '收起' : '选点分叉'}</button>}
            </div>
            {active && <form className="checkpoint-fork-form" aria-label="从检查点分叉重跑" onSubmit={submitFork}>
              <div className="support-material-grid">
                <div className="support-field"><label>版本环境</label><input name="product_version" maxLength={200} defaultValue={item.product_version || session.product_version || ''} placeholder="修改版本号对比" /></div>
                <div className="support-field"><label>复现条件</label><input name="reproduction" maxLength={4000} defaultValue={session.reproduction || ''} placeholder="修改触发条件" /></div>
              </div>
              <div className="support-field"><label>替换日志 <span>可选</span></label><textarea name="log_text" rows={2} className="support-log-input" placeholder="留空则继承原节点日志" /></div>
              <div className="support-actions"><button type="submit" className="button primary" disabled={forkBusy}>{forkBusy ? <Spinner label="分叉中" /> : <><Icon name="branch" size={15} />分叉重跑</>}</button></div>
            </form>}
          </li>;
        })}
      </ol>}
    </div>
  </details>;
}

function Confirmation({ disabled, busy, onConfirm }) {
  const form = useRef(null);
  const confirm = resolved => onConfirm('confirm', { resolved, resolution_note: String(new FormData(form.current).get('resolution_note') || '').trim() });
  return <section className="support-card support-confirmation" aria-label="确认排查结果">
    <h2>核验归档</h2>
    <form ref={form} onSubmit={event => event.preventDefault()}>
      <div className="support-field"><label htmlFor="support-resolution">复测记录 <span>可选</span></label><input id="support-resolution" name="resolution_note" maxLength={2000} placeholder="记录实际修复动作或遗留现象…" /></div>
      <div className="support-actions">
        <button className="button primary" type="button" disabled={disabled} onClick={() => confirm(true)}>{busy === 'confirm' ? <Spinner label="保存中" /> : '确认已解决'}</button>
        <button className="button secondary" type="button" disabled={disabled} onClick={() => confirm(false)}>仍有问题</button>
      </div>
    </form>
  </section>;
}

export default function SupportSession({ threadId, demo = false, settings, onUpdate, onSelectThread, onUnauthorized }) {
  const state = useSupportSession(threadId, settings, onUpdate, onUnauthorized);
  const { session, loading, busy, error, needsCheck, refresh, write } = state;
  const disabled = Boolean(busy || needsCheck);
  const project = settings.projects.find(item => item.id === session?.project_id);
  return <div className="support-detail" aria-busy={Boolean(busy)}>
    {error && <Notice action={<button className="inline-button" disabled={Boolean(busy || loading)} onClick={refresh}>检查最新状态</button>}>{error}</Notice>}
    {!session && (loading ? <div className="support-card support-placeholder"><Spinner label="读取中" /></div> : <div className="support-card support-placeholder"><h2>会话读取失败</h2><button className="button secondary" onClick={refresh}>检查最新状态</button></div>)}
    {session && <>
      <header className="support-ticket-heading">
        <div className="support-ticket-meta">
          {project?.name && <span className="ticket-project-tag">{project.name}</span>}
          <span className={`support-status ${session.status}`}>{SUPPORT_STATUS[session.status] || session.status}</span>
          {session.product_version && <span className="ticket-version">{session.product_version}</span>}
          {session.parent_thread_id && <button type="button" className="inline-button fork-origin-chip" onClick={() => onSelectThread?.(session.parent_thread_id)}>源自 #{(session.parent_checkpoint_id || session.parent_thread_id).slice(0, 8)}</button>}
          <time>{supportTime(session.created_at)}</time>
          <button className="button subtle ticket-refresh-btn" disabled={Boolean(busy || loading)} onClick={refresh}><Icon name="refresh" size={14} />检查最新状态</button>
        </div>
        <h1>{session.symptom}</h1>
      </header>
      <SupportProgress status={session.status} />
      {busy && <div className="support-processing" role="status"><Spinner label="正在执行分析" /><Elapsed /></div>}
      {session.status === 'processing' && !busy && <Notice tone="info" action={<button className="inline-button" disabled={disabled || !settings.model_configured} onClick={() => write('retry')}>恢复处理</button>}>正在后台分析</Notice>}
      {session.status === 'failed' && <Notice action={<button className="inline-button" disabled={disabled || !settings.model_configured} onClick={() => write('retry')}>重试分析</button>}>{session.error || '分析未完成'}</Notice>}
      {session.status === 'unresolved' && <Notice tone="warning">未解决，请补充新线索。</Notice>}
      <SupportReport session={session} />
      {session.status === 'awaiting_confirmation' && <Confirmation disabled={disabled} busy={busy} onConfirm={write} />}
      {session.status === 'awaiting_confirmation'
        ? <details className="support-additional"><summary><Icon name="plus" size={15} /><span>补充新线索</span><Icon name="chevron" size={14} /></summary><SupplementForm key={session.updated_at || 'materials'} session={session} settings={settings} demo={demo} disabled={disabled} busy={busy} onSubmit={write} /></details>
        : ['awaiting_info', 'unresolved', 'failed'].includes(session.status) && <SupplementForm key={session.updated_at || 'materials'} session={session} settings={settings} demo={demo} disabled={disabled} busy={busy} onSubmit={write} />}
      <CheckpointDrawer threadId={threadId} session={session} settings={settings} disabled={disabled} onForked={child => { onUpdate(child); onSelectThread?.(child.thread_id); }} onUnauthorized={onUnauthorized} />
      {(session.reproduction || session.masked_log) && <details className="support-card support-saved"><summary>已提交材料</summary>{session.reproduction && <><h3>复现步骤</h3><p>{session.reproduction}</p></>}{session.masked_log && <><h3>脱敏日志</h3><pre>{session.masked_log}</pre></>}</details>}
    </>}
  </div>;
}

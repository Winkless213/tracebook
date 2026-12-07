import React, { useEffect, useRef, useState } from 'react';
import { api } from '../lib/api.js';
import { needsStatusCheck, SUPPORT_STATUS, supportTime } from '../lib/support.js';
import { useSupportCatalog } from '../support-hooks.js';
import { Brand, Icon, Notice, Spinner } from './Ui.jsx';
import SupportSession from './SupportSession.jsx';
import SupportChat from './SupportChat.jsx';

const NEW_DEMO_PRESET = {
  symptom: '切换反代后 POST /api/questions 返回 403',
  product_version: 'v1.4.2 (Nginx / Docker)',
  reproduction: '浏览器提交提问请求立即返回 403 请求缺少来源校验',
  log_text: '2026-12-07T06:18:22Z WARN guard POST /api/questions missing X-Requested-With\nAuthorization: Bearer sk-demoAutoRedactedSecret987654321\n',
};

function NewIssue({ settings, demo, onCreated, onCheck, onUnauthorized, seed }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [uncertain, setUncertain] = useState(false);
  const formRef = useRef(null);
  const scope = useRef(null);
  useEffect(() => { scope.current = new AbortController(); return () => scope.current.abort(); }, []);
  const initialProject = new URLSearchParams(window.location.search).get('project');
  const project = settings.projects.find(item => item.id === seed?.projectId || item.name === initialProject) || settings.projects[0];

  const fillPreset = () => {
    const form = formRef.current;
    if (!form) return;
    form.elements.symptom.value = NEW_DEMO_PRESET.symptom;
    form.elements.product_version.value = NEW_DEMO_PRESET.product_version;
    form.elements.reproduction.value = NEW_DEMO_PRESET.reproduction;
    form.elements.log_text.value = NEW_DEMO_PRESET.log_text;
    setError('');
  };

  const submit = async event => {
    event.preventDefault();
    if (busy || uncertain) return;
    const data = new FormData(event.currentTarget);
    const symptom = String(data.get('symptom') || '').trim();
    if (Array.from(symptom).length < 8) { setError('问题现象至少 8 个字符'); return; }
    const productVersion = String(data.get('product_version') || '').trim();
    const reproduction = String(data.get('reproduction') || '').trim();
    const logText = String(data.get('log_text') || '').trim();
    if (logText && new TextEncoder().encode(logText).length > settings.log_limit) {
      setError(`日志最多 ${settings.log_limit} UTF-8 字节`);
      return;
    }
    const body = {
      symptom,
      project_id: data.get('project_id') || null,
      ...(productVersion ? { product_version: productVersion } : {}),
      ...(reproduction ? { reproduction } : {}),
      ...(logText ? { log_text: logText } : {}),
    };
    const signal = scope.current.signal;
    setBusy(true);
    setError('');
    try {
      const next = await api('/support/sessions', { method: 'POST', body, signal, timeoutMs: settings.analysis_timeout_ms });
      if (!signal.aborted) onCreated(next);
    } catch (failure) {
      if (signal.aborted) return;
      if (failure.status === 401) onUnauthorized();
      setUncertain(needsStatusCheck(failure));
      setError(failure.status === 0 ? '创建结果未确认，请先刷新列表核对' : failure.message);
    } finally { if (!signal.aborted) setBusy(false); }
  };

  return <section className="support-card support-new">
    <div className="support-section-heading">
      <h1>新建排查</h1>
      {demo && <button type="button" className="button secondary" disabled={busy} onClick={fillPreset}>填入示例</button>}
    </div>
    <form ref={formRef} aria-label="创建客服问题" onSubmit={submit}>
      <div className="support-material-grid">
        <div className="support-field">
          <label htmlFor="support-project">关联项目</label>
          <select key={project?.id || 'none'} id="support-project" name="project_id" defaultValue={project?.id || ''}>
            <option value="">通用问题</option>
            {settings.projects.map(item => <option key={item.id} value={item.id}>{item.name}{item.knowledge_available === false ? '（待归纳）' : ''}</option>)}
          </select>
        </div>
        <div className="support-field">
          <label htmlFor="new-version">版本环境 <span>可选</span></label>
          <input id="new-version" name="product_version" maxLength={200} placeholder="填齐可直接出报告；留空则测试断点追问" />
        </div>
      </div>
      <div className="support-field">
        <label htmlFor="support-symptom">问题现象</label>
        <textarea id="support-symptom" name="symptom" required minLength={8} maxLength={4000} rows={3} defaultValue={seed?.symptom || ''} placeholder="描述报错现象或异常行为（至少 8 字）…" />
      </div>
      <div className="support-material-grid">
        <div className="support-field">
          <label htmlFor="new-repro">复现条件 <span>可选</span></label>
          <textarea id="new-repro" name="reproduction" maxLength={4000} rows={3} placeholder="触发操作与频率…" />
        </div>
        <div className="support-field">
          <label htmlFor="new-log">故障日志 <span>可选 · 自动脱敏</span></label>
          <textarea id="new-log" name="log_text" rows={3} className="support-log-input" placeholder="粘贴错误码或调用栈…" />
        </div>
      </div>
      <Notice>{error}</Notice>
      {uncertain && <div className="support-actions"><button className="button secondary" type="button" onClick={onCheck}>刷新列表</button><button className="button subtle" type="button" onClick={() => setUncertain(false)}>重新提交</button></div>}
      <button className="button primary" disabled={busy || uncertain}>{busy ? <Spinner label="运行中" /> : <>开始排查<Icon name="arrow" size={16} /></>}</button>
    </form>
  </section>;
}

function SupportHistory({ catalog, threadId, onSelect }) {
  const [tab, setTab] = useState('sessions');
  const items = tab === 'cases' ? catalog.cases : catalog.sessions;
  return <div className="support-history support-card">
    <div className="support-history-tabs" role="group" aria-label="客服历史视图">
      <button aria-pressed={tab === 'sessions'} onClick={() => setTab('sessions')}>工单 <b>{catalog.sessions.length}</b></button>
      <button aria-pressed={tab === 'cases'} onClick={() => setTab('cases')}>案例 <b>{catalog.cases.length}</b></button>
      <button aria-label="刷新最近问题" className="icon-button" disabled={catalog.loading} onClick={catalog.refresh}><Icon name="refresh" size={14} /></button>
    </div>
    {catalog.loading && !items.length
      ? <div className="support-history-empty"><Spinner label="读取中" /></div>
      : !items.length
        ? <div className="support-history-empty"><strong>{catalog.error ? '读取失败' : tab === 'cases' ? '暂无案例' : '暂无工单'}</strong></div>
        : <ul className="support-history-list">{items.map(item => <li key={item.thread_id}><button aria-current={threadId === item.thread_id ? 'page' : undefined} onClick={() => onSelect(item.thread_id)}><strong>{item.symptom}</strong><span><span>{SUPPORT_STATUS[item.status] || (tab === 'cases' ? '已确认解决' : item.status)}</span><time>{supportTime(item.created_at)}</time></span></button></li>)}</ul>}
  </div>;
}

export default function Support({ demo = false, onUnauthorized, onLogout }) {
  const [threadId, setThreadId] = useState(() => new URLSearchParams(window.location.search).get('thread'));
  const [conversationId, setConversationId] = useState(() => new URLSearchParams(window.location.search).get('conversation'));
  const [mode, setMode] = useState(() => {
    const query = new URLSearchParams(window.location.search);
    if (query.get('conversation') || query.get('mode') === 'chat') return 'chat';
    if (demo || query.get('thread') || query.get('mode') === 'diagnose') return 'diagnose';
    return 'chat';
  });
  const [creatingNew, setCreatingNew] = useState(false);
  const catalog = useSupportCatalog(onUnauthorized, mode === 'chat');
  const [issueSeed, setIssueSeed] = useState(null);
  const [logoutBusy, setLogoutBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const sync = () => {
      const query = new URLSearchParams(window.location.search);
      setThreadId(query.get('thread'));
      setConversationId(query.get('conversation'));
      if (query.get('conversation') || query.get('mode') === 'chat') setMode('chat');
      else if (demo || query.get('thread') || query.get('mode') === 'diagnose') setMode('diagnose');
      else setMode('chat');
    };
    window.addEventListener('popstate', sync);
    return () => window.removeEventListener('popstate', sync);
  }, [demo]);

  useEffect(() => {
    if (demo && mode === 'diagnose' && !threadId && !creatingNew && catalog.sessions.length > 0) {
      const preferred = catalog.sessions.find(item => item.status === 'awaiting_confirmation') || catalog.sessions[0];
      const first = preferred.thread_id;
      const query = new URLSearchParams(window.location.search);
      query.set('view', 'support');
      query.set('mode', 'diagnose');
      query.set('thread', first);
      window.history.replaceState({}, '', `?${query}`);
      setThreadId(first);
    }
  }, [demo, mode, threadId, creatingNew, catalog.sessions]);

  const select = (id, target = 'diagnose', explicitNew = false) => {
    setCreatingNew(explicitNew);
    const query = new URLSearchParams({ view: 'support' });
    const project = new URLSearchParams(window.location.search).get('project');
    if (project) query.set('project', project);
    query.set('mode', target);
    if (id) query.set(target === 'diagnose' ? 'thread' : 'conversation', id);
    window.history.pushState({}, '', `?${query}`);
    setThreadId(target === 'diagnose' ? id : null);
    setConversationId(target === 'chat' ? id : null);
    setMode(target);
  };

  const logout = async () => { setLogoutBusy(true); try { await onLogout(); } catch (failure) { setError(failure.message); } finally { setLogoutBusy(false); } };

  return <div className="knowledge-shell support-shell">
    <a className="skip-link" href="#support-main">跳到排查内容</a>
    <header className="knowledge-topbar">
      <Brand />
      <nav className="support-topnav" aria-label="工作台导航">
        {demo && <span className="demo-pill">演示沙盒</span>}
        <a className="button subtle" href="/"><Icon name="books" size={16} />知识库</a>
        <a className="button subtle" href="?view=diagnostics"><Icon name="search" size={16} />快照问答</a>
        <a className="button subtle" href="?view=support&mode=diagnose" aria-current="page"><Icon name="support" size={16} />技术客服</a>
        <button className="button subtle" disabled={logoutBusy} onClick={logout}><Icon name="logout" size={16} />{demo ? '退出沙盒' : '退出'}</button>
      </nav>
    </header>
    <main className="support-main">
      <Notice>{error}</Notice>
      <Notice action={<button className="inline-button" disabled={catalog.loading} onClick={catalog.refresh}>重新连接</button>}>{catalog.error}</Notice>
      {!catalog.loading && !catalog.settings.model_configured && <Notice tone="warning">模型未配置，可先保存问题记录。</Notice>}
      <div className="support-layout">
        <aside className="support-sidebar">
          <div className="support-mode-switch" role="group" aria-label="客服方式">
            <button aria-pressed={mode === 'diagnose'} onClick={() => { setIssueSeed(null); select(threadId, 'diagnose', !threadId); }}><Icon name="bug" size={15} />故障排查</button>
            <button aria-pressed={mode === 'chat'} onClick={() => select(null, 'chat')}><Icon name="chat" size={15} />日常答疑</button>
          </div>
          <button className="button primary support-new-button" onClick={() => { setIssueSeed(null); select(null, mode, true); }}><Icon name="plus" size={16} />{mode === 'chat' ? '新建对话' : '新建排查'}</button>
          {mode === 'chat'
            ? <div className="support-history support-card">
                <div className="support-history-tabs"><span>对话 <b>{catalog.conversations.length}</b></span><button className="icon-button" aria-label="刷新记录" disabled={catalog.loading} onClick={catalog.refresh}><Icon name="refresh" size={14} /></button></div>
                {catalog.conversations.length
                  ? <ul className="support-history-list">{catalog.conversations.map(item => <li key={item.id}><button aria-current={conversationId === item.id ? 'page' : undefined} onClick={() => select(item.id, 'chat')}><strong>{item.title}</strong><span><span>答疑</span><time>{supportTime(item.updated_at)}</time></span></button></li>)}</ul>
                  : <div className="support-history-empty"><strong>{catalog.loading ? '读取中' : '暂无对话'}</strong></div>}
              </div>
            : <SupportHistory catalog={catalog} threadId={threadId} onSelect={id => select(id, 'diagnose', false)} />}
        </aside>
        <div id="support-main" className="support-content" tabIndex={-1}>
          {mode === 'chat'
            ? <SupportChat key={conversationId || 'new-chat'} conversationId={conversationId} settings={catalog.settings} onUpdate={catalog.updateConversation} onOpen={id => select(id, 'chat')} onDiagnose={seed => { setIssueSeed(seed); select(null, 'diagnose', true); }} onUnauthorized={onUnauthorized} />
            : threadId
              ? <SupportSession key={threadId} threadId={threadId} demo={demo} settings={catalog.settings} onUpdate={catalog.updateSession} onSelectThread={id => select(id, 'diagnose', false)} onUnauthorized={onUnauthorized} />
              : <NewIssue seed={issueSeed} demo={demo} settings={catalog.settings} onCreated={next => { catalog.updateSession(next); select(next.thread_id, 'diagnose', false); }} onCheck={catalog.refresh} onUnauthorized={onUnauthorized} />}
        </div>
      </div>
    </main>
  </div>;
}

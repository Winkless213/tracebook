import React, { useEffect, useRef, useState } from 'react';
import { useSupportSession } from '../support-hooks.js';
import { Elapsed, Icon, Notice, Spinner } from './Ui.jsx';

function AnswerSources({ sources }) {
  if (!sources.length) return null;
  return <details className="chat-sources"><summary><Icon name="link" size={14} />引用 · {sources.length}</summary><div>{sources.map(source => <details className="chat-source" key={source.id}><summary><span>{source.kind === 'web' ? source.title : source.path}</span><small>{source.kind === 'web' ? '公开网页' : '项目源码'}</small></summary><p>{source.content}</p>{source.kind === 'web' ? <a href={source.url} target="_blank" rel="noreferrer">查看原文<Icon name="arrow" size={13} /></a> : <small>快照 {source.snapshot_id} · 第 {source.start_line} 行</small>}</details>)}</div></details>;
}

function ChatTurn({ turn, projectId, onDiagnose }) {
  const answer = turn.response;
  return <article className="chat-turn"><div className="chat-question"><span>提问</span><p>{turn.message}</p></div>{answer && <div className="chat-answer"><span className="chat-avatar"><Icon name="support" size={18} /></span><div className="chat-answer-body"><p className="chat-reply">{answer.reply}</p>{answer.search.status !== 'not_requested' && <div className="chat-search-record"><Icon name="search" size={13} /><span>{answer.search.status === 'found' ? '已检索' : '未命中'} · {answer.search.query}</span></div>}
    <Notice tone="warning">{answer.search.notice}</Notice><AnswerSources sources={answer.sources} />
    {answer.warnings.length > 0 && <details className="chat-knowledge-note"><summary>边界提示</summary>{answer.warnings.map((warning, index) => <p key={index}>{warning}</p>)}</details>}
    {answer.needs_diagnosis && <button className="button subtle chat-diagnose" onClick={() => onDiagnose({ symptom: turn.message, projectId })}><Icon name="bug" size={15} />带着问题继续排查<Icon name="arrow" size={14} /></button>}
  </div></div>}</article>;
}

export default function SupportChat({ conversationId, settings, onUpdate, onOpen, onDiagnose, onUnauthorized }) {
  const [draftId] = useState(() => crypto.randomUUID());
  const id = conversationId || draftId;
  const state = useSupportSession(id, settings, onUpdate, onUnauthorized, { resource: 'conversations', draft: !conversationId });
  const form = useRef(null);
  const request = useRef(null);
  const [web, setWeb] = useState(true);
  const [validation, setValidation] = useState('');
  const turns = state.session?.turns || [];
  const latest = turns.at(-1);
  const chosenName = new URLSearchParams(window.location.search).get('project');
  const initialProject = settings.projects.find(item => item.name === chosenName)?.id || settings.projects[0]?.id || '';
  const awaiting = state.busy || state.session?.status === 'processing';
  const retryable = ['failed', 'interrupted'].includes(state.session?.status);
  const disabled = state.loading || awaiting || state.needsCheck || retryable || !settings.model_configured;
  useEffect(() => {
    if (latest?.status !== 'completed' || latest.request_id !== request.current?.request_id) return;
    form.current?.reset();
    request.current = null;
    if (!conversationId) onOpen(id);
  }, [latest, conversationId, id, onOpen]);
  const submit = async event => {
    event.preventDefault();
    if (disabled) return;
    const data = new FormData(event.currentTarget);
    const message = String(data.get('message') || '').trim();
    const searchQuery = web ? String(data.get('search_query') || '').trim() : '';
    if (!message) { setValidation('请输入问题'); return; }
    setValidation('');
    const payload = { message, allow_web: web, search_query: searchQuery, project_id: state.session?.project_id || data.get('project_id') || null };
    if (!request.current || request.current.message !== message || request.current.allow_web !== web || request.current.search_query !== searchQuery) request.current = { ...payload, request_id: crypto.randomUUID() };
    const query = new URLSearchParams(window.location.search);
    query.set('conversation', id);
    window.history.replaceState({}, '', `?${query}`);
    await state.write('messages', request.current);
  };
  return <section className="support-card support-chat">
    <header className="chat-heading"><h1>技术答疑</h1>{(turns.length > 0 || state.needsCheck || state.error) && <button className="button subtle" disabled={Boolean(awaiting || state.loading)} onClick={state.refresh}><Icon name="refresh" size={14} />检查最新状态</button>}</header>
    <Notice>{state.error || validation}</Notice>
    {state.loading && <div className="chat-loading"><Spinner label="读取中" /></div>}
    <div className="chat-transcript" aria-label="咨询记录">{turns.map(turn => <ChatTurn key={turn.request_id} turn={turn} projectId={state.session.project_id} onDiagnose={onDiagnose} />)}</div>
    {awaiting && <div className="chat-loading" role="status"><Spinner label="生成中" /><Elapsed /></div>}
    {retryable && <div className="chat-retry"><Notice tone="warning">{state.session.status === 'interrupted' ? '上次回复已中断' : state.session.error}</Notice><button className="button secondary" disabled={Boolean(state.busy || state.needsCheck)} onClick={() => state.write('retry')}>重试</button></div>}
    {!state.loading && <form ref={form} aria-label="发送咨询" className="chat-composer" onSubmit={submit}>
      {!turns.length ? <div className="support-field chat-project"><label htmlFor="chat-project">关联项目</label><select key={initialProject} id="chat-project" name="project_id" defaultValue={initialProject} disabled={Boolean(disabled)}><option value="">通用咨询</option>{settings.projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></div> : <p className="chat-project-label"><Icon name="books" size={13} />{settings.projects.find(item => item.id === state.session.project_id)?.name || '通用咨询'}</p>}
      <div className="support-field chat-message-field"><label htmlFor="chat-message">{turns.length ? '追问' : '问题'}</label><textarea id="chat-message" name="message" maxLength={4000} rows={3} required disabled={Boolean(disabled)} placeholder="输入技术问题…" /></div>
      <div className="chat-composer-actions">
        <label className="chat-web-toggle"><input type="checkbox" checked={web} disabled={Boolean(disabled)} onChange={event => setWeb(event.target.checked)} /><Icon name="search" size={15} />联网查证</label>
        {web && <input id="chat-search" className="chat-search-inline" name="search_query" maxLength={160} disabled={Boolean(disabled)} placeholder="搜索关键词（可选）" />}
        <button className="button primary" disabled={Boolean(disabled)}>发送<Icon name="arrow" size={15} /></button>
      </div>
    </form>}
  </section>;
}

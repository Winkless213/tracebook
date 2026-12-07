import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../lib/api.js';
import { Brand, Icon, Notice, Spinner } from './Ui.jsx';

const documentNames = {
  'CODEBASE.md': '开发指南',
  'MODULES.md': '模块详解',
  'SESSION-TOPICS.md': '会话主题',
  'SESSIONS.md': '开发经验',
};

function historyDescription(project) {
  if (project.history_status === 'ready') return `${project.history_sessions} 份会话 · ${project.history_items} 条开发经验`;
  if (project.history_status === 'reviewed') return `${project.history_sessions} 份会话 · 0 条经验`;
  if (project.history_status === 'no_sources') return '无关联会话';
  if (project.topics_status === 'ready') return `${project.history_sessions} 份会话 · 待归纳`;
  if (project.history_sessions) return `${project.history_sessions} 份会话 · 待分类`;
  return '会话核对中';
}

export function KnowledgeOverview({ data }) {
  const projects = data.projects || [];
  return <>
    <div className="knowledge-totals" aria-label="知识覆盖情况">
      <div><span>已接入项目</span><strong>{projects.length}</strong></div>
      <div><span>代码已归纳</span><strong>{data.ready || 0}</strong></div>
      <div><span>会话归纳完成</span><strong>{data.history_ready || 0}</strong></div>
    </div>
    {!projects.length ? <section className="knowledge-empty"><h2>暂无项目</h2></section> :
      <section className="knowledge-projects" aria-label="项目列表">{projects.map((project) => <article className="knowledge-project" key={project.name}>
        <div className="knowledge-project-heading">
          <h2>{project.name}</h2>
          <span className={`knowledge-state ${project.status === 'ready' ? 'ready' : ''}`}>
            {project.status === 'ready' ? '知识可用' : project.status === 'unavailable' ? '读取异常' : '待归纳'}
          </span>
        </div>
        <div className="knowledge-meta-row">
          <code><Icon name="branch" size={13} />{project.branch || 'main'}</code>
          {project.status === 'ready' && <span>{project.input_files} 份文件</span>}
          <span>{historyDescription(project)}</span>
        </div>
        {!!project.documents?.length && <div className="knowledge-doc-chips">
          {project.documents.map(name => <a key={name} href={`/api/developer-knowledge/${encodeURIComponent(project.name)}/documents/${encodeURIComponent(name)}`}>{documentNames[name] || name}<Icon name="download" size={13} /></a>)}
        </div>}
        <div className="knowledge-card-actions">
          <a className="knowledge-support-link" href={`?view=support&mode=diagnose&project=${encodeURIComponent(project.name)}`}><Icon name="bug" size={15} /><span>故障排查</span><Icon name="arrow" size={14} /></a>
        </div>
      </article>)}</section>}
  </>;
}

export default function ProjectKnowledge({ demo = false, onUnauthorized, onLogout }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(async signal => {
    try {
      const result = await api('/developer-knowledge', { signal });
      setData(result);
      setError('');
    } catch (failure) {
      if (failure.status === 401) onUnauthorized();
      if (failure.name !== 'AbortError') setError(failure.message);
    }
  }, [onUnauthorized]);
  useEffect(() => {
    const controller = new AbortController();
    refresh(controller.signal);
    const timer = setInterval(() => refresh(controller.signal), 30000);
    return () => { clearInterval(timer); controller.abort(); };
  }, [refresh]);
  const logout = async () => {
    setBusy(true);
    try { await onLogout(); } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  };
  return <div className="knowledge-shell">
    <header className="knowledge-topbar"><Brand /><nav className="support-topnav" aria-label="工作台导航">{demo && <span className="demo-pill">演示沙盒</span>}<a className="button subtle" href="/" aria-current="page"><Icon name="books" size={16} />知识库</a><a className="button subtle" href="?view=diagnostics"><Icon name="search" size={16} />快照问答</a><a className="button subtle" href="?view=support&mode=diagnose"><Icon name="support" size={16} />技术客服</a><button className="button subtle" disabled={busy} onClick={logout}><Icon name="logout" size={16} />{demo ? '退出沙盒' : '退出'}</button></nav></header>
    <main className="knowledge-main">
      <header className="knowledge-intro"><h1>项目知识索引</h1><a className="button primary" href="?view=support&mode=diagnose"><Icon name="bug" size={16} />新建排查</a></header>
      {error && <div className="knowledge-error"><Notice>{error}</Notice><button className="button secondary" onClick={() => refresh()}>重新连接</button></div>}
      {!data && !error ? <Spinner label="读取中" /> : data && <KnowledgeOverview data={data} />}
    </main>
  </div>;
}

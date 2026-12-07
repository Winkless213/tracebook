import React from 'react';
import { Icon } from './Ui.jsx';
import { supportPath } from '../lib/support.js';

const kinds = { user: '用户材料', log: '日志片段', knowledge: '项目源码', case: '历史案例' };
const kindIcons = { user: 'chat', log: 'terminal', knowledge: 'books', case: 'verified' };

function EvidenceItem({ item }) {
  return <details className="support-evidence" id={`support-evidence-${item.id}`}>
    <summary>
      <Icon name={kindIcons[item.kind] || 'file'} size={17} />
      <span>{kinds[item.kind] || '引用'}<small>{item.path || item.case_id || '现场描述'}{item.start_line ? ` : ${item.start_line}–${item.end_line}` : ''}</small></span>
      <span className="support-reference">{item.id}</span>
      <Icon name="chevron" size={14} />
    </summary>
    <div className="support-evidence-body"><pre>{item.content}</pre>
      {item.kind === 'knowledge' && <dl className="support-provenance">
        {item.published_project && <div><dt>项目</dt><dd>{item.published_project}</dd></div>}
        <div><dt>提交</dt><dd><code>{item.commit || (item.origin === 'published' ? '发布目录' : '会话归档')}</code></dd></div>
        <div><dt>快照</dt><dd><code>{item.snapshot_id}</code></dd></div>
        <div><dt>SHA-256</dt><dd><code>{item.sha256}</code></dd></div>
      </dl>}
    </div>
  </details>;
}

export default function SupportReport({ session }) {
  const report = session.report;
  if (!report) return null;
  const confirmed = session.status === 'resolved' && report.confirmation?.resolved;
  const showEvidence = event => {
    const item = document.getElementById(event.currentTarget.hash.slice(1));
    if (!item) return;
    item.open = true;
    const reduce = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    item.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
    if (!reduce) { item.classList.add('support-evidence-flash'); setTimeout(() => item.classList.remove('support-evidence-flash'), 700); }
  };
  return <section className="support-report support-card" aria-label="排查报告">
    <div className="support-section-heading support-report-heading">
      <h2>分析报告</h2>
      <a className="button secondary" href={`/api${supportPath(session.thread_id, 'export')}`} download><Icon name="download" size={15} />导出 Markdown</a>
    </div>
    {confirmed && <p className="support-confirmed"><Icon name="check" size={16} />已保存为确认案例</p>}
    <div className="support-report-grid">
      <div className="support-analysis">
        <h3>原因假设</h3>
        {report.hypotheses?.length
          ? <ul className="support-hypotheses">{report.hypotheses.map((hypothesis, index) => <li key={index}><p>{hypothesis.text}</p><div className="support-references">{hypothesis.basis.map(item => <a key={item.id} className="support-reference" href={`#support-evidence-${item.id}`} onClick={showEvidence}>依据 {item.id}</a>)}</div></li>)}</ul>
          : <p className="support-insufficient">{report.verification?.reason || '现有材料不足以定位根因。'}</p>}
        {!!report.suggestions?.length && <><h3>核查动作</h3><ol className="support-suggestions">{report.suggestions.map((suggestion, index) => <li key={index}>{suggestion}</li>)}</ol></>}
      </div>
      <aside className="support-report-sources" aria-label="本次引用">
        <h3>引用依据 <span className="support-count">{report.evidence?.length || 0}</span></h3>
        <div className="support-evidence-list">{report.evidence?.map(item => <EvidenceItem key={item.id} item={item} />)}</div>
      </aside>
    </div>
    {!!report.confirmation?.resolution_note && <div className="support-feedback"><h3>复测记录</h3><p>{report.confirmation.resolution_note}</p></div>}
    {!!report.verification?.limitations?.length && <details className="support-limitations"><summary>分析边界</summary><ul>{report.verification.limitations.map((text, index) => <li key={index}>{text}</li>)}</ul></details>}
  </section>;
}

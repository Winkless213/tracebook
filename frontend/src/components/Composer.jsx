import React, { useRef } from 'react';
import { Icon, Notice, Spinner } from './Ui.jsx';

export default function Composer({ draft, setDraft, samples, busy, disabled, providerConfigured, onAsk, onSearch, error, onDismissError, hasProject }) {
  const input = useRef(null);
  const length = Array.from(draft).length;
  const fill = (question) => { setDraft(question); input.current?.focus(); };
  return <section className="composer card" aria-labelledby="composer-title">
    <div className="section-topline">
      <h2 id="composer-title">快照检索与提问</h2>
      {samples.length > 0 && <div className="sample-inline-chips">{samples.slice(0, 4).map((sample) => <button type="button" className="sample-chip" key={sample.id} onClick={() => fill(sample.question)} disabled={busy}>{sample.title}</button>)}</div>}
    </div>
    <form onSubmit={(event) => { event.preventDefault(); onAsk(); }}>
      <textarea ref={input} id="question-input" aria-label="输入代码或架构问题" value={draft} onChange={(event) => setDraft(event.target.value)} placeholder="输入问题检索源码依据（至少 8 字）…" rows={3} aria-describedby="question-help" aria-invalid={Boolean(error)} disabled={busy} />
      <div className="composer-bottom">
        <span id="question-help" className={`character-count ${length > 2000 ? 'over-limit' : ''}`}>{length} / 2000</span>
        <div className="composer-actions">
          <button type="button" className="button secondary" onClick={onSearch} disabled={busy || disabled || !draft.trim()}>{busy === 'search' ? <Spinner label="检索中" /> : <><Icon name="search" size={15} />仅检索</>}</button>
          <button type="submit" className="button primary" disabled={busy || disabled || !providerConfigured || !draft.trim()}>{busy === 'ask' ? <Spinner label="生成中" /> : <>生成回答<Icon name="arrow" size={15} /></>}</button>
        </div>
      </div>
    </form>
    <Notice onDismiss={onDismissError}>{error}</Notice>
    {!hasProject && <p className="composer-hint">请先导入项目快照。</p>}
    {hasProject && !providerConfigured && <p className="composer-hint">模型未配置，仅检索可用。</p>}
  </section>;
}

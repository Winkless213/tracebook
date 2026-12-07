import React, { useState } from 'react';
import { api } from '../lib/api.js';
import { Brand, Icon, Notice, Spinner } from './Ui.jsx';

export default function Login({ onSuccess, info }) {
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  async function submit(event) {
    event.preventDefault();
    setBusy('login');
    setError('');
    try { await api('/login', { method: 'POST', body: { password } }); onSuccess({ demo: false }); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(''); }
  }
  async function enterDemo() {
    setBusy('demo');
    setError('');
    try { await api('/demo/enter', { method: 'POST', body: {} }); onSuccess({ demo: true }); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(''); }
  }
  return <main className="login-page">
    <div className="login-brand"><Brand /><span className="login-private"><Icon name="lock" size={16} />私人工作空间</span></div>
    <div className="login-layout">
      <section className="login-intro">
        <h1>开发者知识工作台</h1>
        <p>查看项目资料，记录问题与排查过程。<br />代码结构、开发经验和已验证的案例，集中在这里。</p>
        <div className="login-proof"><span><Icon name="branch" size={18} />项目代码</span><span><Icon name="books" size={18} />开发知识</span><span><Icon name="verified" size={18} />排查案例</span></div>
      </section>
      <section className="login-card">
        <div className="lock-mark"><Icon name="lock" size={23} /></div>
        <h2>登录工作空间</h2>
        <p>输入密码，继续查看项目与排查记录。</p>
        <form onSubmit={submit}>
          <label htmlFor="password">访问密码</label>
          <input id="password" name="password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required autoFocus placeholder="输入访问密码" disabled={Boolean(busy)} />
          <Notice>{error}</Notice>
          <button className="button primary login-submit" disabled={Boolean(busy) || !password}>{busy === 'login' ? <Spinner label="验证中" /> : <>进入工作台<Icon name="arrow" /></>}</button>
        </form>
        {info?.demo_enabled !== false && <div className="login-demo-box">
          <button id="demo-enter-btn" type="button" className="button secondary login-demo-button" disabled={Boolean(busy)} onClick={enterDemo}>{busy === 'demo' ? <Spinner label="加载沙盒" /> : <><Icon name="terminal" size={16} />体验演示沙盒<Icon name="arrow" size={15} /></>}</button>
          <span>免密体验快照证据问答、LangGraph 断点续跑与检查点分叉</span>
        </div>}
        <div className="login-note"><Icon name="lock" size={14} /><span>私人项目资料仅在登录后可访问；演示沙盒物理隔离。</span></div>
      </section>
    </div>
    <footer className="login-footer"><span>Tracebook · 开发者项目知识助手</span><span>{info?.release ? `版本 ${info.release}` : '独立项目工作空间'}</span></footer>
  </main>;
}

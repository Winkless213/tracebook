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
    try {
      await api('/login', { method: 'POST', body: { password } });
      onSuccess({ demo: false });
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  }

  async function enterDemo() {
    setBusy('demo');
    setError('');
    try {
      await api('/demo/enter', { method: 'POST', body: {} });
      if (typeof window !== 'undefined' && !new URLSearchParams(window.location.search).get('view')) {
        window.history.replaceState({}, '', '?view=support&mode=diagnose');
      }
      onSuccess({ demo: true });
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  }

  return <main className="login-page">
    <section className="login-card">
      <div className="login-head">
        <Brand />
        <h1>项目知识与排障台</h1>
      </div>
      <form onSubmit={submit}>
        <label htmlFor="password">访问密码</label>
        <input
          id="password"
          name="password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          required
          autoFocus
          placeholder="输入访问密码"
          disabled={Boolean(busy)}
        />
        <Notice>{error}</Notice>
        <button className="button primary login-submit" disabled={Boolean(busy) || !password}>
          {busy === 'login' ? <Spinner label="验证中" /> : <>进入工作台<Icon name="arrow" size={16} /></>}
        </button>
      </form>
      {info?.demo_enabled !== false && <div className="login-demo-box">
        <button id="demo-enter-btn" type="button" className="button secondary login-demo-button" disabled={Boolean(busy)} onClick={enterDemo}>
          {busy === 'demo' ? <Spinner label="加载中" /> : <><Icon name="terminal" size={16} />体验演示沙盒<Icon name="arrow" size={15} /></>}
        </button>
      </div>}
    </section>
  </main>;
}

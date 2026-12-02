import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { Beaker, Lock, LockKeyhole, UnlockKeyhole } from 'lucide-react';
import './thesis.css';
import { THESIS_LOCK_EVENT, THESIS_SESSION_KEY } from '../../lib/thesisSession';

const ThesisEvidence = lazy(() => import('./ThesisEvidence'));
const EXPECTED_DIGEST = '71b4c3e06eb861d31c8ccd191c33f36175ceed0071e4fada5faed845bfd00217';

async function matchesDigest(input: string) {
  const bytes = new TextEncoder().encode('axis-evo-thesis::' + input.trim());
  const actual = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  let difference = 0;
  for (let index = 0; index < actual.length; index++) {
    difference |= actual[index] ^ Number.parseInt(EXPECTED_DIGEST.slice(index * 2, index * 2 + 2), 16);
  }
  return difference === 0;
}

function unlockedForSession() {
  try { return sessionStorage.getItem(THESIS_SESSION_KEY) === '1'; } catch { return false; }
}

export default function ThesisVaultView() {
  const [unlocked, setUnlocked] = useState(unlockedForSession);
  const [input, setInput] = useState('');
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const attempt = useRef(0);

  const lock = useCallback(() => {
    attempt.current += 1;
    try { sessionStorage.removeItem(THESIS_SESSION_KEY); } catch { /* Only the current view was unlocked. */ }
    setInput('');
    setError('');
    setChecking(false);
    setUnlocked(false);
  }, []);
  useEffect(() => {
    window.addEventListener(THESIS_LOCK_EVENT, lock);
    return () => {
      attempt.current += 1;
      window.removeEventListener(THESIS_LOCK_EVENT, lock);
    };
  }, [lock]);

  async function unlock() {
    if (checking) return;
    const id = ++attempt.current;
    setChecking(true);
    setError('');
    try {
      const matches = await matchesDigest(input);
      if (attempt.current !== id) return;
      if (matches) {
        try { sessionStorage.setItem(THESIS_SESSION_KEY, '1'); } catch { /* This view can still be unlocked. */ }
        setUnlocked(true);
      } else setError('密码不匹配，请重新输入。');
    } catch {
      if (attempt.current === id) setError('此环境无法使用 Web Crypto 校验。请从本地 Axis-Evo 工作台打开。');
    } finally {
      if (attempt.current === id) {
        setInput('');
        setChecking(false);
      }
    }
  }

  return <div className={`thesis-page${unlocked ? '' : ' locked'}`}>
    {unlocked ? <>
      <header className="thesis-header">
        <div><span className="thesis-kicker"><Beaker size={16} /> Axis-Evo / 论文实证</span>
          <h1>论文实证实验室</h1></div>
        <button className="button" onClick={lock}><Lock size={15} aria-hidden /> 立即锁定</button>
      </header>
      <Suspense fallback={<p role="status">正在载入脱敏实证数据…</p>}><ThesisEvidence /></Suspense>
    </> : <form className="thesis-lock" onSubmit={event => { event.preventDefault(); void unlock(); }}>
      <span className="thesis-lock-mark"><LockKeyhole size={26} aria-hidden /></span>
      <h1>论文实证实验室</h1>
      <label htmlFor="thesis-access">访问密码</label>
      <input id="thesis-access" type="password" autoComplete="off" required value={input}
        onChange={event => { setInput(event.target.value); setError(''); }} />
      {error && <div role="alert" className="thesis-error">{error}</div>}
      <button className="button primary" disabled={checking || !input.trim()}>
        <UnlockKeyhole size={16} aria-hidden /> {checking ? '校验中…' : '解锁实证'}
      </button>
    </form>}
  </div>;
}

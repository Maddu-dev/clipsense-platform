import { useEffect, useState } from 'react';
import { NavLink, Outlet } from 'react-router-dom';
import { api } from '../api';

export function Layout() {
  const [gpuOnline, setGpuOnline] = useState<boolean | null>(null);
  const [version, setVersion] = useState('');

  useEffect(() => {
    let cancelled = false;
    const load = () =>
      api
        .dashboard()
        .then((d) => {
          if (!cancelled) {
            setGpuOnline(d.live_gpu_enabled);
            setVersion(d.app_version);
          }
        })
        .catch(() => {
          if (!cancelled) setGpuOnline(null);
        });
    load();
    const t = setInterval(load, 15000);
    return () => {
      cancelled = true;
      clearInterval(t);
    };
  }, []);

  return (
    <>
      <header className="topbar">
        <div className="container topbar-inner">
          <NavLink to="/" className="brand" aria-label="ClipSense AI home">
            <span className="brand-mark">▶</span>
            <span>ClipSense AI</span>
          </NavLink>
          <nav className="nav" aria-label="Primary navigation">
            <NavLink to="/" end>
              Home
            </NavLink>
            <NavLink to="/library">Library</NavLink>
            <NavLink to="/dashboard">Dashboard</NavLink>
            <NavLink to="/upload" className="cta-nav">
              Upload
            </NavLink>
          </nav>
        </div>
      </header>
      <main className="container main">
        <Outlet />
      </main>
      <footer className="footer">
        <div className="container footer-inner">
          <span>
            ClipSense AI v{version || '…'} · Asynchronous GPU video intelligence on AWS EKS
          </span>
          <span>
            {gpuOnline === null
              ? 'API unreachable'
              : gpuOnline
                ? 'Live GPU processing: online'
                : 'Live GPU processing: offline · Samples fully available'}
          </span>
        </div>
      </footer>
    </>
  );
}

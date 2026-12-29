// Shared chrome for every view: top nav, a "where am I in the flow" strip, and the footer.
// Include with: <script src="/static/nav.js?v=3" defer></script> (it carries its own styles, so the pitch page can use it without the theme).
//
// The demo is one flow in four steps. Evidence is produced on the left and reviewed on the right:
//   1 Facility uploads its invoice → 2 Staff log care with photos → 3 Family confirms or disputes → 4 Investigator reviews.
(function () {
  const VERSION = 'v0.3';
  const steps = [
    { n: 1, href: '/facility',     label: 'Facility',     match: p => p.startsWith('/facility'),
      what: 'The nursing home uploads its monthly pharmacy invoice and signs it on-chain.' },
    { n: 2, href: '/staff',        label: 'Staff',        match: p => p.startsWith('/staff'),
      what: 'Care staff log each task with a photo, so the family sees it at once.' },
    { n: 3, href: '/guardian',     label: 'Guardian',     match: p => p.startsWith('/guardian'),
      what: 'The family checks the day of care and reports anything that did not happen.' },
    { n: 4, href: '/investigator', label: 'Investigator', match: p => p.startsWith('/investigator'),
      what: 'State investigators review every Arizona home against public records and the evidence from steps 1 to 3.' },
  ];
  const path = location.pathname;
  const isPitch = path.startsWith('/pitch');
  const current = steps.find(s => s.match(path));

  const style = document.createElement('style');
  style.textContent = `
#vc-nav, #vc-flow, #vc-foot { --vc-canvas:#FAFAF9; --vc-line:#E5E5E4; --vc-navy:#0B2545; --vc-text:#0F172A; --vc-text-2:#475569; --vc-text-3:#94A3B8;
  color: var(--vc-text); font-family: Inter, system-ui, -apple-system, sans-serif; text-align: left; }
#vc-nav { position: sticky; top: 0; z-index: 40; background: #fff; border-bottom: 1px solid var(--vc-line); }
#vc-nav .in { max-width: 1440px; margin: 0 auto; height: 56px; padding: 0 24px; display: flex; align-items: center; gap: 24px; overflow-x: auto; white-space: nowrap; }
#vc-nav .brand { display: flex; align-items: baseline; gap: 10px; text-decoration: none; color: var(--vc-text); }
#vc-nav .brand b { font: 600 17px "IBM Plex Sans", sans-serif; letter-spacing: -0.02em; }
#vc-nav .brand span { font: 500 10px Inter, sans-serif; letter-spacing: .1em; color: var(--vc-text-2); }
#vc-nav .links { display: flex; align-items: stretch; height: 100%; gap: 4px; margin: 0 auto; }
#vc-nav .links a { display: flex; align-items: center; gap: 8px; padding: 0 12px; height: 100%; text-decoration: none;
  font: 500 14px Inter, sans-serif; color: var(--vc-text-2); border-bottom: 2px solid transparent; margin-bottom: -1px; }
#vc-nav .links a:hover { color: var(--vc-text); }
#vc-nav .links a.on { color: var(--vc-text); border-bottom-color: var(--vc-navy); }
#vc-nav .links a i { font: 500 11px "JetBrains Mono", monospace; font-style: normal; width: 18px; height: 18px; display: inline-flex;
  align-items: center; justify-content: center; border: 1px solid var(--vc-line); border-radius: 4px; color: var(--vc-text-2); }
#vc-nav .links a.on i { background: var(--vc-navy); border-color: var(--vc-navy); color: #fff; }
#vc-nav .side { font: 500 13px Inter, sans-serif; color: var(--vc-text-2); text-decoration: none; border: 1px solid var(--vc-line); border-radius: 4px; padding: 6px 12px; }
#vc-nav .side:hover { color: var(--vc-text); background: var(--vc-canvas); }

#vc-flow { background: var(--vc-canvas); border-bottom: 1px solid var(--vc-line); }
#vc-flow .in { max-width: 1440px; margin: 0 auto; padding: 10px 24px; display: flex; align-items: center; gap: 16px; flex-wrap: wrap;
  font: 400 13px/20px Inter, sans-serif; color: var(--vc-text-2); }
#vc-flow .step { font: 500 11px "JetBrains Mono", monospace; letter-spacing: .06em; text-transform: uppercase; color: var(--vc-text); }
#vc-flow .next { margin-left: auto; color: var(--vc-navy); font-weight: 500; text-decoration: none; }
#vc-flow .next:hover { text-decoration: underline; }
#vc-flow .bar { display: flex; gap: 4px; } #vc-flow .bar span { width: 24px; height: 3px; background: var(--vc-line); }
#vc-flow .bar span.on { background: var(--vc-navy); }

#vc-foot { border-top: 1px solid var(--vc-line); background: var(--vc-canvas); margin-top: 48px; }
#vc-foot .in { max-width: 1200px; margin: 0 auto; padding: 32px 24px 24px; }
#vc-foot .row { display: flex; justify-content: space-between; align-items: flex-start; gap: 24px; flex-wrap: wrap; }
#vc-foot b { font: 600 15px "IBM Plex Sans", sans-serif; color: var(--vc-text); }
#vc-foot p { font: 400 13px Inter, sans-serif; color: var(--vc-text-2); margin-top: 4px; }
#vc-foot nav a { font: 400 13px Inter, sans-serif; color: var(--vc-text-2); margin-left: 20px; text-decoration: none; }
#vc-foot nav a:hover { color: var(--vc-text); }
#vc-foot .c { border-top: 1px solid var(--vc-line); margin-top: 24px; padding-top: 16px; text-align: center;
  font: 400 11px "JetBrains Mono", monospace; letter-spacing: .08em; color: var(--vc-text-3); }

@media (max-width: 720px) {
  #vc-nav .in { flex-wrap: wrap; height: auto; padding: 10px 16px 0; gap: 0 12px; }
  #vc-nav .brand span { display: none; }
  #vc-nav .side { margin-left: auto; padding: 4px 10px; }
  #vc-nav .links { order: 3; width: 100%; margin: 6px 0 0; height: 40px; overflow-x: auto; justify-content: space-between; }
  #vc-nav .links { scrollbar-width: none; }
  #vc-nav .links::-webkit-scrollbar { display: none; }
  #vc-nav .links a { padding: 0 2px; font-size: 13px; gap: 4px; }
  #vc-nav .links a i { width: 16px; height: 16px; font-size: 10px; }
  #vc-flow .in { padding: 8px 16px; gap: 6px 12px; }
  #vc-flow .in > span:nth-child(3) { flex-basis: 100%; order: 4; }
  #vc-foot nav a { margin: 0 16px 0 0; }
}
@media print { #vc-nav, #vc-flow, #vc-foot { display: none; } }`;
  document.head.appendChild(style);

  const nav = document.createElement('nav');
  nav.id = 'vc-nav'; nav.setAttribute('aria-label', 'Switch view');
  nav.innerHTML = `<div class="in">
    <a class="brand" href="/"><b>Verity Care</b><span>EVIDENCE GRADE · ${VERSION}</span></a>
    <div class="links">
      ${steps.map(s => `<a href="${s.href}" class="${s.match(path) ? 'on' : ''}"${s.match(path) ? ' aria-current="page"' : ''}><i>${s.n}</i>${s.label}</a>`).join('')}
    </div>
    <a class="side" href="/pitch">Pitch</a>
  </div>`;
  document.body.prepend(nav);

  if (current) {
    const next = steps[current.n] || null;
    const flow = document.createElement('div');
    flow.id = 'vc-flow';
    flow.innerHTML = `<div class="in">
      <span class="step">Step ${current.n} of 4</span>
      <span class="bar">${steps.map(s => `<span class="${s.n <= current.n ? 'on' : ''}"></span>`).join('')}</span>
      <span>${current.what}</span>
      ${next ? `<a class="next" href="${next.href}">Next: ${next.label} →</a>` : `<a class="next" href="/">Back to start</a>`}
    </div>`;
    nav.after(flow);
  }

  // Footer on content pages (the Investigator is a full-height app shell, the pitch has its own).
  if (!isPitch && !path.startsWith('/investigator')) {
    const foot = document.createElement('footer');
    foot.id = 'vc-foot';
    foot.innerHTML = `<div class="in">
      <div class="row">
        <div><b>Verity Care</b><p>Built for state Medicaid Fraud Control Units.</p></div>
        <nav>${steps.map(s => `<a href="${s.href}">${s.label}</a>`).join('')}<a href="/pitch">Pitch</a></nav>
      </div>
      <div class="c">© 2026 VERITY CARE · EVIDENCE GRADE · ${VERSION.toUpperCase()}</div>
    </div>`;
    document.body.appendChild(foot);
  }

  // ---- Chain-write lock ----
  // Buttons marked data-chain-write (sign / record on-chain, log care with a photo, case file)
  // are locked until the server says CHAIN_WRITES_ENABLED=true. Locked by default, so a
  // missing or slow answer never leaves them open. The server refuses these writes too.
  const lockCss = document.createElement('style');
  lockCss.textContent = `
    body.vc-locked [data-chain-write]{opacity:.45 !important;cursor:not-allowed !important;}
    body.vc-locked [data-chain-write]::before{content:"\\1F512  Locked · ";}
    #vc-lock{background:#FEF2F2;border-bottom:1px solid #FECACA;color:#991B1B;font:500 12px/1.4 Inter,system-ui,sans-serif;}
    #vc-lock .in{max-width:1200px;margin:0 auto;padding:6px 24px;}
    @media print{#vc-lock{display:none}}`;
  document.head.appendChild(lockCss);
  document.body.classList.add('vc-locked');
  const isLocked = () => document.body.classList.contains('vc-locked');
  const stop = (e) => {
    if (!isLocked()) return;
    const t = e.type === 'submit' ? e.target.querySelector('[data-chain-write]') : e.target.closest && e.target.closest('[data-chain-write]');
    if (!t) return;
    e.preventDefault(); e.stopImmediatePropagation();
  };
  document.addEventListener('click', stop, true);
  document.addEventListener('submit', stop, true);
  fetch('/chain/lock', { cache: 'no-store' }).then(r => r.json()).then(j => {
    if (j.writes_enabled) { document.body.classList.remove('vc-locked'); return; }
    document.querySelectorAll('[data-chain-write]').forEach(b => b.title = j.message || 'Locked');
    if (!isPitch) {
      const bar = document.createElement('div');
      bar.id = 'vc-lock';
      bar.innerHTML = '<div class="in">On-chain writing is locked for now. Existing records and proofs stay readable.</div>';
      (document.getElementById('vc-flow') || nav).after(bar);
    }
  }).catch(() => {});
})();

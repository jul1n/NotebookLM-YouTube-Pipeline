// ==UserScript==
// @name         YouTube → NotebookLM : Copier les liens (Recherche & Playlists)
// @namespace    notebooklm-pipeline-v15
// @version      1.1.0
// @description  Ajoute un bouton simple sur les pages de recherche YouTube, "À regarder plus tard" (WL) et playlists pour copier tous les liens vidéo propres (1 par ligne) dans le presse-papiers pour NotebookLM, avec auto-scroll pausable.
// @match        https://www.youtube.com/*
// @grant        GM_setClipboard
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const VID_RE = /^[A-Za-z0-9_-]{11}$/;
  let includeShorts = false;
  let autoScrollTimer = null;
  let lastCount = 0;
  let stagnantTicks = 0;

  function getScope() {
    if (location.pathname.startsWith('/results')) {
      return document.querySelector('ytd-search #contents') || document.querySelector('ytd-search') || document;
    }
    if (location.pathname.startsWith('/playlist')) {
      return (
        document.querySelector('ytd-playlist-video-list-renderer #contents') ||
        document.querySelector('ytd-browse[page-subtype="playlist"] #contents') ||
        document
      );
    }
    return document;
  }

  function collectUrls() {
    const scope = getScope();
    const seen = new Set();
    const urls = [];
    const selector = includeShorts
      ? 'a[href*="/watch?v="], a[href*="/shorts/"]'
      : 'a[href*="/watch?v="]';

    for (const a of scope.querySelectorAll(selector)) {
      const href = a.getAttribute('href') || '';
      const m = href.match(/[?&]v=([A-Za-z0-9_-]{11})/) || (includeShorts ? href.match(/\/shorts\/([A-Za-z0-9_-]{11})/) : null);
      if (!m || !VID_RE.test(m[1]) || seen.has(m[1])) continue;
      seen.add(m[1]);
      urls.push(`https://www.youtube.com/watch?v=${m[1]}`);
    }
    return urls;
  }

  async function copyText(text) {
    if (typeof GM_setClipboard === 'function') {
      GM_setClipboard(text, 'text');
      return true;
    }
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return false;
    }
  }

  function stopAutoScroll() {
    if (autoScrollTimer) {
      clearInterval(autoScrollTimer);
      autoScrollTimer = null;
    }
    stagnantTicks = 0;
  }

  function toggleAutoScroll() {
    if (autoScrollTimer) {
      stopAutoScroll();
      renderWidget();
      return;
    }
    lastCount = collectUrls().length;
    stagnantTicks = 0;
    autoScrollTimer = setInterval(() => {
      window.scrollBy({ top: Math.round(window.innerHeight * 0.9), behavior: 'smooth' });
      const count = collectUrls().length;
      if (count > lastCount) {
        lastCount = count;
        stagnantTicks = 0;
      } else {
        stagnantTicks += 1;
        if (stagnantTicks >= 8) {
          stopAutoScroll();
        }
      }
      renderWidget();
    }, 900);
    renderWidget();
  }

  function renderWidget(feedback = '') {
    if (!location.pathname.startsWith('/results') && !location.pathname.startsWith('/playlist')) {
      stopAutoScroll();
      const old = document.getElementById('nlm-copy-links-box');
      if (old) old.remove();
      return;
    }

    let box = document.getElementById('nlm-copy-links-box');
    if (!box) {
      box = document.createElement('div');
      box.id = 'nlm-copy-links-box';
      Object.assign(box.style, {
        position: 'fixed',
        bottom: '18px',
        right: '18px',
        zIndex: '99999',
        background: '#18181b',
        color: '#f4f4f5',
        border: '1px solid #3f3f46',
        borderRadius: '10px',
        padding: '10px 12px',
        fontFamily: 'system-ui, sans-serif',
        fontSize: '12px',
        boxShadow: '0 4px 16px rgba(0,0,0,0.45)',
        display: 'flex',
        flexDirection: 'column',
        gap: '6px',
      });
      document.body.appendChild(box);
    }

    const urls = collectUrls();
    box.replaceChildren();

    const row = document.createElement('div');
    row.style.display = 'flex';
    row.style.alignItems = 'center';
    row.style.gap = '6px';

    const copyBtn = document.createElement('button');
    copyBtn.textContent = feedback || `Copier ${urls.length} liens (NotebookLM)`;
    Object.assign(copyBtn.style, {
      background: feedback ? '#15803d' : '#2563eb',
      color: '#fff',
      border: 'none',
      borderRadius: '6px',
      padding: '6px 10px',
      cursor: 'pointer',
      fontWeight: '600',
      fontSize: '12px',
    });
    copyBtn.onclick = async () => {
      const list = collectUrls();
      if (!list.length) return;
      const ok = await copyText(list.join('\n'));
      renderWidget(ok ? `✓ ${list.length} liens copiés !` : 'Erreur presse-papiers');
      setTimeout(() => renderWidget(), 2000);
    };
    row.appendChild(copyBtn);

    const scrollBtn = document.createElement('button');
    scrollBtn.textContent = autoScrollTimer ? 'Pause ⏸' : 'Auto-scroll ▼';
    Object.assign(scrollBtn.style, {
      background: autoScrollTimer ? '#d97706' : '#0284c7',
      color: '#fff',
      border: 'none',
      borderRadius: '6px',
      padding: '6px 8px',
      cursor: 'pointer',
      fontWeight: '600',
      fontSize: '11px',
    });
    scrollBtn.onclick = toggleAutoScroll;
    row.appendChild(scrollBtn);

    const shortsBtn = document.createElement('button');
    shortsBtn.textContent = includeShorts ? 'Shorts: ON' : 'Shorts: OFF';
    Object.assign(shortsBtn.style, {
      background: includeShorts ? '#7c3aed' : '#3f3f46',
      color: '#fff',
      border: 'none',
      borderRadius: '6px',
      padding: '6px 8px',
      cursor: 'pointer',
      fontSize: '11px',
    });
    shortsBtn.onclick = () => {
      includeShorts = !includeShorts;
      renderWidget();
    };
    row.appendChild(shortsBtn);

    box.appendChild(row);
  }

  let lastUrl = location.href;
  setTimeout(() => renderWidget(), 1200);
  window.addEventListener('yt-navigate-finish', () => {
    stopAutoScroll();
    setTimeout(() => renderWidget(), 1000);
  });
  window.addEventListener('scroll', () => {
    clearTimeout(window.__nlmCopyScroll);
    window.__nlmCopyScroll = setTimeout(() => renderWidget(), 400);
  }, { passive: true });
  setInterval(() => {
    if (location.href !== lastUrl) {
      lastUrl = location.href;
      stopAutoScroll();
      setTimeout(() => renderWidget(), 1000);
    }
  }, 1500);
})();

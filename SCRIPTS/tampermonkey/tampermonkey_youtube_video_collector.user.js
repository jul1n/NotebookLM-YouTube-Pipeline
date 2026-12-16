// ==UserScript==
// @name         NotebookLM Pipeline - Collecteur de vidéos YouTube
// @namespace    notebooklm-pipeline-v15
// @version      1.0.1
// @description  Lit les vidéos affichées sur l'onglet /videos des chaînes configurées, avec bouton "Enregistrer & Suivante" et export discovered_videos.json.
// @match        https://www.youtube.com/*
// @grant        GM_getValue
// @grant        GM_setValue
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const VIDEOS_KEY = 'nlm_collected_videos_v1';
  const DONE_CHANS_KEY = 'nlm_video_done_channels_v1';
  const VID_RE = /^[A-Za-z0-9_-]{11}$/;
  const UC_RE = /^UC[A-Za-z0-9_-]{22}$/;

  // Remplir la file locale avec des objets au format {"id":1,"prefix":"Exemple","url":"https://www.youtube.com/@Exemple/videos"}
  const QUEUE = [];

  function loadJson(key, fallback) {
    try { return JSON.parse(GM_getValue(key, JSON.stringify(fallback))); }
    catch { return fallback; }
  }
  function saveJson(key, val) { GM_setValue(key, JSON.stringify(val)); }

  function extractHandle(url) {
    const m = String(url || '').match(/\/@([^/?#]+)/i);
    return m ? m[1].toLowerCase() : null;
  }

  function currentQueueItem() {
    const h = extractHandle(location.href);
    return h ? QUEUE.find((q) => extractHandle(q.url) === h) || null : null;
  }

  function extractUcId() {
    const metaId = document.querySelector('meta[itemprop="identifier"]');
    if (metaId && UC_RE.test(metaId.content || '')) return metaId.content.trim();
    try {
      const id = window.ytInitialData?.metadata?.channelMetadataRenderer?.externalId;
      if (id && UC_RE.test(id)) return id;
    } catch {}
    return null;
  }

  function extractVisibleVideos() {
    const q = currentQueueItem();
    const uc = extractUcId();
    const handle = extractHandle(location.href);
    const scope =
      document.querySelector('ytd-browse[page-subtype="channels"] ytd-rich-grid-renderer') ||
      document.querySelector('ytd-browse[page-subtype="channels"] #contents') ||
      document.querySelector('ytd-two-column-browse-results-renderer') ||
      document;
    const byId = new Map();
    const links = scope.querySelectorAll('a[href*="/watch?v="]');
    for (const a of links) {
      const href = a.getAttribute('href') || '';
      const m = href.match(/[?&]v=([A-Za-z0-9_-]{11})/);
      if (!m || !VID_RE.test(m[1])) continue;
      const vid = m[1];
      const candidateTitle = (
        a.getAttribute('title') ||
        a.getAttribute('aria-label') ||
        a.textContent ||
        ''
      ).replace(/\s+/g, ' ').trim();
      const existing = byId.get(vid);
      if (!existing) {
        byId.set(vid, {
          youtube_id: vid,
          title: candidateTitle,
          channel_db_id: q ? q.id : undefined,
          channel_uc_id: uc || undefined,
          prefix: q ? q.prefix : undefined,
          handle: handle ? '@' + handle : undefined,
          channel_url: location.href,
        });
      } else if (!existing.title && candidateTitle) {
        existing.title = candidateTitle;
      } else if (candidateTitle.length > existing.title.length && candidateTitle.length < 180) {
        existing.title = candidateTitle;
      }
    }
    return Array.from(byId.values());
  }

  function downloadJson(map) {
    const videos = Object.values(map);
    const blob = new Blob([JSON.stringify({ videos }, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'discovered_videos.json';
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function makeBtn(label, bg, onClick) {
    const btn = document.createElement('button');
    btn.textContent = label;
    Object.assign(btn.style, {
      background: bg,
      color: '#fff',
      border: 'none',
      borderRadius: '6px',
      padding: '5px 8px',
      cursor: 'pointer',
      marginRight: '6px',
      marginTop: '4px',
      fontSize: '12px',
    });
    btn.onclick = onClick;
    return btn;
  }

  function renderWidget() {
    let box = document.getElementById('nlm-video-collector');
    if (!box) {
      box = document.createElement('div');
      box.id = 'nlm-video-collector';
      Object.assign(box.style, {
        position: 'fixed',
        bottom: '16px',
        left: '16px',
        zIndex: '99999',
        background: '#0f172a',
        color: '#f8fafc',
        border: '1px solid #334155',
        borderRadius: '10px',
        padding: '10px 12px',
        fontFamily: 'system-ui, sans-serif',
        fontSize: '12px',
        boxShadow: '0 4px 16px rgba(0,0,0,0.45)',
        maxWidth: '340px',
      });
      document.body.appendChild(box);
    }

    const savedMap = loadJson(VIDEOS_KEY, {});
    const doneIds = loadJson(DONE_CHANS_KEY, []);
    const doneSet = new Set(doneIds);
    const remaining = QUEUE.filter((c) => !doneSet.has(c.id));
    const totalSaved = Object.keys(savedMap).length;
    const visible = extractVisibleVideos();
    const q = currentQueueItem();

    box.replaceChildren();

    const title = document.createElement('div');
    title.style.fontWeight = '600';
    title.style.marginBottom = '4px';
    title.textContent = `NotebookLM Vidéos — ${doneIds.length}/${QUEUE.length} chaînes (${totalSaved} vidéos)`;
    box.appendChild(title);

    const sub = document.createElement('div');
    sub.style.color = '#94a3b8';
    sub.style.marginBottom = '6px';
    sub.textContent = q
      ? `${q.prefix} : ${visible.length} vidéos chargées (scrollez jusqu'en mai 2026)`
      : `Page actuelle : ${visible.length} vidéos chargées`;
    box.appendChild(sub);

    const nextAfterCurrent = remaining.find((c) => !q || c.id !== q.id);

    if (visible.length > 0) {
      box.appendChild(makeBtn(
        nextAfterCurrent ? `Enregistrer (${visible.length}) & Suivante →` : `Enregistrer (${visible.length}) ✓`,
        '#2563eb',
        () => {
          const m = loadJson(VIDEOS_KEY, {});
          for (const v of visible) m[v.youtube_id] = v;
          saveJson(VIDEOS_KEY, m);
          if (q) {
            const d = loadJson(DONE_CHANS_KEY, []);
            if (!d.includes(q.id)) d.push(q.id);
            saveJson(DONE_CHANS_KEY, d);
          }
          if (nextAfterCurrent) location.href = nextAfterCurrent.url;
          else renderWidget();
        }
      ));
    } else if (remaining.length > 0) {
      box.appendChild(makeBtn(`Ouvrir suivante → (${remaining[0].prefix})`, '#2563eb', () => {
        location.href = remaining[0].url;
      }));
    }

    if (q && nextAfterCurrent) {
      box.appendChild(makeBtn('Passer →', '#475569', () => {
        const d = loadJson(DONE_CHANS_KEY, []);
        if (!d.includes(q.id)) d.push(q.id);
        saveJson(DONE_CHANS_KEY, d);
        location.href = nextAfterCurrent.url;
      }));
    }

    if (totalSaved > 0) {
      box.appendChild(makeBtn(`Exporter JSON (${totalSaved})`, '#15803d', () => downloadJson(loadJson(VIDEOS_KEY, {}))));
      box.appendChild(makeBtn('Vider', '#7f1d1d', () => {
        saveJson(VIDEOS_KEY, {});
        saveJson(DONE_CHANS_KEY, []);
        renderWidget();
      }));
    }
  }

  let lastUrl = location.href;
  setTimeout(renderWidget, 1500);
  window.addEventListener('yt-navigate-finish', () => setTimeout(renderWidget, 1200));
  window.addEventListener('scroll', () => {
    clearTimeout(window.__nlmScrollTimer);
    window.__nlmScrollTimer = setTimeout(renderWidget, 400);
  }, { passive: true });
  setInterval(() => {
    if (location.href !== lastUrl) {
      lastUrl = location.href;
      setTimeout(renderWidget, 1200);
    }
  }, 1500);
})();

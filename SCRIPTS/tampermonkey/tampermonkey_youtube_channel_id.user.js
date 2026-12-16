// ==UserScript==
// @name         NotebookLM Pipeline - Collecteur d'IDs de chaînes YouTube (UC...)
// @namespace    notebooklm-pipeline-v15
// @version      1.1.0
// @description  Extrait manuellement l'ID canonique UC... avec bouton "Enregistrer & Suivante" pour parcourir votre liste de 52 chaînes et exporter channel_ids.json.
// @match        https://www.youtube.com/*
// @grant        GM_getValue
// @grant        GM_setValue
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const STORAGE_KEY = 'nlm_collected_uc_channels_v1';
  const SKIPPED_KEY = 'nlm_skipped_uc_channels_v1';
  const UC_RE = /^UC[A-Za-z0-9_-]{22}$/;

  // Remplir la file locale avec des objets au format {"id":1,"prefix":"Exemple","url":"https://www.youtube.com/@Exemple/videos"}
  const QUEUE = [];

  function loadJson(key, fallback) {
    try {
      return JSON.parse(GM_getValue(key, JSON.stringify(fallback)));
    } catch {
      return fallback;
    }
  }

  function saveJson(key, val) {
    GM_setValue(key, JSON.stringify(val));
  }

  function extractHandle(url) {
    const m = String(url || '').match(/\/@([^/?#]+)/i);
    return m ? m[1].toLowerCase() : null;
  }

  function isCollected(item, map) {
    const targetHandle = extractHandle(item.url);
    return Object.values(map).some((v) => {
      if (v.id && v.id === item.id) return true;
      const h = (v.handle || '').replace(/^@/, '').toLowerCase() || extractHandle(v.url);
      return Boolean(targetHandle && h && h === targetHandle);
    });
  }

  function getRemaining(map, skipped) {
    const skipSet = new Set(skipped);
    return QUEUE.filter((item) => !skipSet.has(item.id) && !isCollected(item, map));
  }

  function currentQueueItem() {
    const h = extractHandle(location.href);
    return h ? QUEUE.find((q) => extractHandle(q.url) === h) || null : null;
  }

  function extractChannelInfo() {
    let uc = null;
    let handle = null;
    let name = null;

    const metaId = document.querySelector('meta[itemprop="identifier"]');
    if (metaId && UC_RE.test(metaId.content || '')) uc = metaId.content.trim();

    if (!uc) {
      const canonical = document.querySelector('link[rel="canonical"]');
      const m = canonical && canonical.href.match(/\/channel\/(UC[A-Za-z0-9_-]{22})/);
      if (m) uc = m[1];
    }
    if (!uc) {
      const rss = document.querySelector('link[type="application/rss+xml"]');
      const m = rss && rss.href.match(/channel_id=(UC[A-Za-z0-9_-]{22})/);
      if (m) uc = m[1];
    }
    try {
      const data = window.ytInitialData;
      const meta = data && data.metadata && data.metadata.channelMetadataRenderer;
      if (meta) {
        if (!uc && UC_RE.test(meta.externalId || '')) uc = meta.externalId;
        if (meta.title) name = meta.title;
        if (meta.vanityChannelUrl) {
          const hm = meta.vanityChannelUrl.match(/\/@([^/?#]+)/);
          if (hm) handle = '@' + hm[1];
        }
      }
    } catch {
      // ignore
    }
    if (!handle) {
      const hm = location.pathname.match(/^\/@([^/?#]+)/);
      if (hm) handle = '@' + hm[1];
    }
    if (!name) {
      const ogTitle = document.querySelector('meta[property="og:title"]');
      name = (ogTitle && ogTitle.content) || document.title.replace(/\s*-\s*YouTube$/, '').trim();
    }
    const q = currentQueueItem();
    return uc ? {
      id: q ? q.id : undefined,
      youtube_channel_id: uc,
      handle,
      prefix: q ? q.prefix : name,
      url: location.href,
    } : null;
  }

  function downloadJson(map) {
    const items = Object.values(map);
    const blob = new Blob([JSON.stringify({ channels: items }, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'channel_ids.json';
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
    let box = document.getElementById('nlm-uc-collector');
    const info = extractChannelInfo();
    const map = loadJson(STORAGE_KEY, {});
    const skipped = loadJson(SKIPPED_KEY, []);
    const remaining = getRemaining(map, skipped);
    const count = Object.keys(map).length;

    if (!box) {
      box = document.createElement('div');
      box.id = 'nlm-uc-collector';
      Object.assign(box.style, {
        position: 'fixed',
        bottom: '16px',
        right: '16px',
        zIndex: '99999',
        background: '#18181b',
        color: '#f4f4f5',
        border: '1px solid #3f3f46',
        borderRadius: '10px',
        padding: '10px 12px',
        fontFamily: 'system-ui, sans-serif',
        fontSize: '12px',
        boxShadow: '0 4px 16px rgba(0,0,0,0.45)',
        maxWidth: '320px',
      });
      document.body.appendChild(box);
    }

    box.replaceChildren();

    const title = document.createElement('div');
    title.style.fontWeight = '600';
    title.style.marginBottom = '4px';
    title.textContent = `NotebookLM UC Collector — ${count}/${QUEUE.length} (reste ${remaining.length})`;
    box.appendChild(title);

    if (info) {
      const detail = document.createElement('div');
      detail.style.color = '#a1a1aa';
      detail.style.marginBottom = '6px';
      detail.textContent = `${info.handle || info.prefix} → ${info.youtube_channel_id}`;
      box.appendChild(detail);

      const saved = Boolean(map[info.youtube_channel_id]);
      const nextAfterSave = remaining.find((item) => {
        const h = extractHandle(item.url);
        return h !== (info.handle || '').replace(/^@/, '').toLowerCase();
      });

      if (nextAfterSave) {
        box.appendChild(makeBtn(
          saved ? `Suivante → (${nextAfterSave.prefix})` : 'Enregistrer & Suivante →',
          '#2563eb',
          () => {
            const m = loadJson(STORAGE_KEY, {});
            m[info.youtube_channel_id] = info;
            saveJson(STORAGE_KEY, m);
            location.href = nextAfterSave.url;
          }
        ));
      } else {
        box.appendChild(makeBtn(saved ? 'Enregistré ✓ (Terminé !)' : 'Enregistrer (Dernière)', '#166534', () => {
          const m = loadJson(STORAGE_KEY, {});
          m[info.youtube_channel_id] = info;
          saveJson(STORAGE_KEY, m);
          renderWidget();
        }));
      }
    } else if (remaining.length > 0) {
      const next = remaining[0];
      box.appendChild(makeBtn(`Ouvrir suivante → (${next.prefix})`, '#2563eb', () => {
        location.href = next.url;
      }));
    }

    const q = currentQueueItem();
    if (q && remaining.length > 1) {
      box.appendChild(makeBtn('Passer →', '#52525b', () => {
        const sk = loadJson(SKIPPED_KEY, []);
        if (!sk.includes(q.id)) sk.push(q.id);
        saveJson(SKIPPED_KEY, sk);
        const rem = getRemaining(loadJson(STORAGE_KEY, {}), sk);
        if (rem.length > 0) location.href = rem[0].url;
        else renderWidget();
      }));
    }

    if (count > 0) {
      box.appendChild(makeBtn(`Exporter JSON (${count})`, '#15803d', () => downloadJson(loadJson(STORAGE_KEY, {}))));
      box.appendChild(makeBtn('Vider', '#7f1d1d', () => {
        saveJson(STORAGE_KEY, {});
        saveJson(SKIPPED_KEY, []);
        renderWidget();
      }));
    }
  }

  let lastUrl = location.href;
  setTimeout(renderWidget, 1500);
  window.addEventListener('yt-navigate-finish', () => setTimeout(renderWidget, 1200));
  setInterval(() => {
    if (location.href !== lastUrl) {
      lastUrl = location.href;
      setTimeout(renderWidget, 1200);
    }
  }, 1500);
})();

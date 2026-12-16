// ==UserScript==
// @name         NotebookLM — Helper Transcription YouTube (UI Officielle)
// @namespace    notebooklm-pipeline
// @version      1.2
// @description  Lit le panneau officiel "Afficher la transcription" sur les vidéos PENDING restantes et exporte en JSON.
// @match        https://www.youtube.com/*
// @grant        GM_getValue
// @grant        GM_setValue
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  // Remplir la file locale avec des objets au format {"id":"abcdefghijk","ch":"Exemple","t":"Titre"}
  const QUEUE = [];
  const KEY_DATA = 'nlm_tm_transcripts_v3';
  const KEY_SKIP = 'nlm_tm_skipped_v3';
  const KEY_DEFER = 'nlm_tm_deferred_v3';
  const KEY_AUTO = 'nlm_tm_autocapture_v1';

  const loadObj = (k) => { try { return JSON.parse(GM_getValue(k, '{}')); } catch { return {}; } };
  const saveObj = (k, o) => GM_setValue(k, JSON.stringify(o));
  const loadArr = (k) => { try { const a = JSON.parse(GM_getValue(k, '[]')); return Array.isArray(a) ? a : []; } catch { return []; } };
  const saveArr = (k, a) => GM_setValue(k, JSON.stringify(a));

  let collected = loadObj(KEY_DATA);
  let skipped = loadObj(KEY_SKIP);
  let deferred = loadArr(KEY_DEFER);
  let autoCapture = GM_getValue(KEY_AUTO, true);

  function deferVideo(vid) {
    if (!vid || collected[vid] || skipped[vid]) return;
    deferred = deferred.filter(id => id !== vid);
    deferred.push(vid);
    saveArr(KEY_DEFER, deferred);
  }

  function currentVideoId() {
    return new URLSearchParams(location.search).get('v') || '';
  }

  function nextPending(afterId = '') {
    // Always prioritize fresh (non-deferred) videos first; deferred videos only come at the very end!
    const fresh = QUEUE.filter(q => !collected[q.id] && !skipped[q.id] && !deferred.includes(q.id));
    if (fresh.length) {
      if (afterId) {
        const idx = fresh.findIndex(q => q.id === afterId);
        if (idx >= 0 && idx + 1 < fresh.length) return fresh[idx + 1];
      }
      return fresh[0];
    }
    const defItems = deferred
      .filter(id => !collected[id] && !skipped[id])
      .map(id => QUEUE.find(q => q.id === id))
      .filter(Boolean);
    if (!defItems.length) return null;
    if (afterId) {
      const idx = defItems.findIndex(q => q.id === afterId);
      if (idx >= 0 && idx + 1 < defItems.length) return defItems[idx + 1];
    }
    return defItems[0];
  }

  const sleep = (ms) => new Promise(r => setTimeout(r, ms));

  function cleanTranscriptText(raw) {
    const lines = String(raw || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    const filtered = lines.filter(l => {
      if (/^\d{1,2}:\d{2}(?::\d{2})?$/.test(l)) return false;
      const low = l.toLowerCase();
      if (low === 'transcription' || low === 'transcript') return false;
      if (low.startsWith('rechercher dans la transcription') || low.startsWith('search in video')) return false;
      return true;
    });
    return filtered.join(' ').replace(/\s+/g, ' ').trim();
  }

  function extractSegments() {
    // 1. Classic & modern segment selectors
    const selectors = [
      'ytd-transcript-segment-renderer .segment-text',
      'ytd-transcript-segment-renderer yt-formatted-string.segment-text',
      'transcript-segment-view-model span.yt-core-attributed-string',
      'ytd-transcript-segment-list-renderer yt-formatted-string',
      'ytd-macro-markers-list-item-renderer #details'
    ];
    for (const sel of selectors) {
      const nodes = document.querySelectorAll(sel);
      if (nodes.length > 0) {
        const parts = [];
        nodes.forEach(n => {
          const txt = (n.textContent || '').replace(/\s+/g, ' ').trim();
          if (txt && !/^\d{1,2}:\d{2}(?::\d{2})?$/.test(txt)) parts.push(txt);
        });
        const joined = parts.join(' ').trim();
        if (joined.length > 20) return joined;
      }
    }

    // 2. Bulletproof fallback: read open Transcript engagement panel directly (2026 Modern UI)
    const panels = Array.from(document.querySelectorAll('ytd-engagement-panel-section-list-renderer'));
    for (const p of panels) {
      const tid = (p.getAttribute('target-id') || '').toLowerCase();
      const vis = (p.getAttribute('visibility') || '').toUpperCase();
      const headerTxt = (p.querySelector('#header, ytd-engagement-panel-title-header-renderer')?.textContent || '').toLowerCase();
      const isTranscriptPanel = tid.includes('transcript') || headerTxt.includes('transcription') || headerTxt.includes('transcript');
      if (isTranscriptPanel && (vis === 'ENGAGEMENT_PANEL_VISIBILITY_EXPANDED' || p.offsetParent !== null)) {
        const body = p.querySelector('#content, #body') || p;
        const cleaned = cleanTranscriptText(body.innerText || body.textContent || '');
        if (cleaned.length > 20) return cleaned;
      }
    }
    return '';
  }

  function findTranscriptButton() {
    const btns = Array.from(document.querySelectorAll('button, tp-yt-paper-button, yt-button-shape button'));
    return btns.find(b => {
      const label = ((b.getAttribute('aria-label') || '') + ' ' + (b.textContent || '')).toLowerCase();
      return label.includes('afficher la transcription') || label.includes('show transcript');
    }) || null;
  }

  async function captureCurrent(statusEl) {
    const vid = currentVideoId();
    if (!vid) {
      statusEl.textContent = 'Ouvrez une vidéo de la file avec "Suivante →".';
      return false;
    }
    statusEl.textContent = 'Recherche du panneau de transcription…';

    // 1. Check if already open
    let text = extractSegments();
    if (!text) {
      // Expand description if collapsed
      const expand = document.querySelector('#expand, tp-yt-paper-button#expand, #description-inline-expander #expand');
      if (expand && expand.offsetParent !== null) {
        expand.click();
        await sleep(700);
      }
      // Click "Afficher la transcription" / "Show transcript"
      let btn = findTranscriptButton();
      if (!btn) {
        await sleep(1000);
        btn = findTranscriptButton();
      }
      if (!btn) {
        deferVideo(vid);
        statusEl.textContent = '⚠ Sans transcription (repoussée en fin de file). Cliquez "Suivante →".';
        return false;
      }
      btn.click();
      // Wait up to 8s for segments to populate
      for (let i = 0; i < 16; i++) {
        await sleep(500);
        text = extractSegments();
        if (text && text.length > 20) break;
      }
    }

    if (!text || text.length < 15) {
      deferVideo(vid);
      statusEl.textContent = '⚠ Transcription vide (repoussée en fin de file). Cliquez "Suivante →".';
      return false;
    }

    const title = (document.querySelector('h1.ytd-watch-metadata yt-formatted-string, h1.title')?.textContent || document.title || '').trim();
    const words = text.split(/\s+/).filter(Boolean).length;
    collected[vid] = {
      youtube_id: vid,
      title,
      text,
      words,
      captured_at: new Date().toISOString()
    };
    saveObj(KEY_DATA, collected);
    statusEl.textContent = `✓ Capturée : ${words} mots (${vid}). Cliquez "Suivante →".`;
    renderCounts();
    return true;
  }

  function exportJson() {
    const payload = {
      exported_at: new Date().toISOString(),
      collected_count: Object.keys(collected).length,
      skipped_count: Object.keys(skipped).length,
      transcripts: collected,
      skipped
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    const ts = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 12);
    a.href = URL.createObjectURL(blob);
    a.download = `tm_transcripts_${ts}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  // Build floating panel using pure DOM (Trusted Types compliant on Edge/Chrome)
  function el(tag, css, text) {
    const node = document.createElement(tag);
    if (css) node.style.cssText = css;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const panel = el('div', [
    'position:fixed', 'bottom:16px', 'left:16px', 'z-index:2147483647',
    'background:#111827', 'color:#f9fafb', 'border:1px solid #374151',
    'border-radius:10px', 'padding:12px 14px', 'width:330px',
    'font-family:system-ui,sans-serif', 'font-size:13px',
    'box-shadow:0 10px 25px rgba(0,0,0,0.45)'
  ].join(';'));
  panel.id = 'nlm-tm-panel';

  const headerRow = el('div', 'display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;');
  headerRow.appendChild(el('strong', 'font-size:13px;', 'NotebookLM — Transcriptions'));
  const countsEl = el('span', 'font-size:11px;color:#93c5fd;', '');
  headerRow.appendChild(countsEl);

  const currentEl = el('div', 'font-size:11px;color:#9ca3af;margin-bottom:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;', '');
  const statusEl = el('div', 'font-size:12px;color:#fcd34d;margin-bottom:10px;min-height:18px;', 'Prêt.');

  const btnCapNext = el('button', 'width:100%;padding:8px 10px;margin-bottom:6px;border:none;border-radius:6px;background:#059669;color:#fff;font-weight:700;cursor:pointer;font-size:13px;', '⚡ Capturer & Suivante →');

  const row1 = el('div', 'display:flex;gap:6px;flex-wrap:wrap;margin-bottom:6px;');
  const btnCapture = el('button', 'flex:1;padding:6px 8px;border:none;border-radius:6px;background:#10b981;color:#fff;font-weight:600;cursor:pointer;', 'Capturer');
  const btnNext = el('button', 'flex:1;padding:6px 8px;border:none;border-radius:6px;background:#2563eb;color:#fff;font-weight:600;cursor:pointer;', 'Suivante →');
  row1.appendChild(btnCapture);
  row1.appendChild(btnNext);

  const row2 = el('div', 'display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;');
  const btnSkip = el('button', 'flex:1;padding:5px 8px;border:1px solid #4b5563;border-radius:6px;background:#1f2937;color:#d1d5db;cursor:pointer;', 'Ignorer');
  const btnExport = el('button', 'flex:1;padding:5px 8px;border:none;border-radius:6px;background:#7c3aed;color:#fff;font-weight:600;cursor:pointer;', 'Exporter JSON');
  row2.appendChild(btnSkip);
  row2.appendChild(btnExport);

  const autoLabel = el('label', 'display:flex;align-items:center;gap:6px;font-size:11px;color:#d1d5db;cursor:pointer;');
  const autoCheck = document.createElement('input');
  autoCheck.type = 'checkbox';
  autoCheck.checked = !!autoCapture;
  autoLabel.appendChild(autoCheck);
  autoLabel.appendChild(document.createTextNode("Auto-capturer à l'ouverture d'une vidéo de la file"));

  panel.appendChild(headerRow);
  panel.appendChild(currentEl);
  panel.appendChild(statusEl);
  panel.appendChild(btnCapNext);
  panel.appendChild(row1);
  panel.appendChild(row2);
  panel.appendChild(autoLabel);
  document.body.appendChild(panel);

  function goNext(afterId) {
    const nxt = nextPending(afterId);
    if (!nxt) {
      statusEl.textContent = '🎉 File terminée ! Cliquez "Exporter JSON".';
      return;
    }
    location.href = `https://www.youtube.com/watch?v=${nxt.id}`;
  }

  function renderCounts() {
    const done = Object.keys(collected).length;
    const sk = Object.keys(skipped).length;
    const rem = QUEUE.filter(q => !collected[q.id] && !skipped[q.id]).length;
    countsEl.textContent = `✓${done} | ⊘${sk} | reste ${rem}`;
    const vid = currentVideoId();
    const item = QUEUE.find(q => q.id === vid);
    currentEl.textContent = item ? `[${item.ch}] ${item.t}` : (vid ? `Hors file (${vid})` : 'Aucune vidéo ouverte');
  }

  btnCapNext.addEventListener('click', async () => {
    const vid = currentVideoId();
    const ok = await captureCurrent(statusEl);
    if (ok) {
      await sleep(300);
      goNext(vid);
    }
  });
  btnCapture.addEventListener('click', () => captureCurrent(statusEl));
  btnNext.addEventListener('click', () => {
    const vid = currentVideoId();
    if (vid && !collected[vid] && !skipped[vid]) deferVideo(vid);
    goNext(vid);
  });
  btnSkip.addEventListener('click', () => {
    const vid = currentVideoId();
    if (vid) {
      skipped[vid] = { reason: 'manual_skip', at: new Date().toISOString() };
      saveObj(KEY_SKIP, skipped);
      renderCounts();
    }
    const nxt = nextPending(vid);
    if (nxt) location.href = `https://www.youtube.com/watch?v=${nxt.id}`;
    else statusEl.textContent = '🎉 File terminée ! Cliquez "Exporter JSON".';
  });
  btnExport.addEventListener('click', exportJson);
  autoCheck.addEventListener('change', (e) => {
    autoCapture = e.target.checked;
    GM_setValue(KEY_AUTO, autoCapture);
  });

  // React to YouTube SPA navigation
  let lastVid = '';
  async function onNavigate() {
    renderCounts();
    const vid = currentVideoId();
    if (!vid || vid === lastVid) return;
    lastVid = vid;
    const inQueue = QUEUE.some(q => q.id === vid);
    if (inQueue && collected[vid]) {
      statusEl.textContent = `Déjà capturée (${collected[vid].words} mots). Cliquez "Suivante →".`;
      return;
    }
    if (inQueue && autoCapture) {
      await sleep(2200);
      if (currentVideoId() === vid) {
        await captureCurrent(statusEl);
      }
    }
  }

  window.addEventListener('yt-navigate-finish', onNavigate);
  setInterval(onNavigate, 1500);
  renderCounts();
  onNavigate();
})();

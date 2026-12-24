// ==UserScript==
// @name         NotebookLM — Capture Universelle v5.0 (File Dynamique + SQLite Temps Réel)
// @namespace    notebooklm-pipeline
// @version      5.1
// @description  Script universel sans file codée en dur : récupère la file en direct depuis votre app NotebookLM RAG (/api/queue), envoie chaque transcription en temps réel (/api/ingest) et marque définitivement les vidéos sans sous-titres (/api/skip).
// @match        https://www.youtube.com/*
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @connect      localhost
// @connect      *
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const KEY_DATA      = 'nlm_v5u_fallback_buf';
  const KEY_DONE_IDS  = 'nlm_v5u_done_ids';
  const KEY_SKIP      = 'nlm_v5u_skipped';
  const KEY_DEFER     = 'nlm_v5u_deferred';
  const KEY_FAILS     = 'nlm_v5u_failures';
  const MAX_FAILS     = 4; // lectures ratées avant d'écarter une vidéo pour toujours
  const KEY_CFG       = 'nlm_v5u_config';
  const KEY_BATCH_CNT = 'nlm_v5u_batch_count';
  const KEY_PAUSE_END = 'nlm_v5u_pause_until_ms';

  const loadObj = (k, def = {}) => { try { return JSON.parse(GM_getValue(k, JSON.stringify(def))); } catch { return def; } };
  const saveObj = (k, o) => GM_setValue(k, JSON.stringify(o));
  const loadArr = (k) => { try { const a = JSON.parse(GM_getValue(k, '[]')); return Array.isArray(a) ? a : []; } catch { return []; } };
  const saveArr = (k, a) => GM_setValue(k, JSON.stringify(a));

  let QUEUE     = [];
  let collected = loadObj(KEY_DATA, {});
  let doneIds   = new Set(loadArr(KEY_DONE_IDS));
  Object.keys(collected).forEach(id => doneIds.add(id));
  let skipped   = loadObj(KEY_SKIP, {});
  let deferred  = loadArr(KEY_DEFER);
  let failures  = loadObj(KEY_FAILS);
  let cfg = Object.assign({
    serverUrl: 'http://127.0.0.1:8765',
    authToken: '',
    batchSize: 150,
    pauseMin: 3,
    delayMin: 2,
    delayMax: 4,
    autoCapture: true,
    autoNext: false,
    channelFilter: 'ALL'
  }, loadObj(KEY_CFG, {}));

  let batchCount = Number(GM_getValue(KEY_BATCH_CNT, 0)) || 0;
  let pauseUntilMs = Number(GM_getValue(KEY_PAUSE_END, 0)) || 0;
  let liveSentCount = 0;
  let queueLoaded = false;

  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const saveCfg = () => saveObj(KEY_CFG, cfg);
  const saveDoneIds = () => saveArr(KEY_DONE_IDS, Array.from(doneIds));
  const baseUrl = () => (cfg.serverUrl || 'http://127.0.0.1:8765').trim().replace(/\/+$/, '');

  function el(tag, css, text) {
    const node = document.createElement(tag);
    if (css) node.style.cssText = css;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function currentVideoId() {
    return new URLSearchParams(location.search).get('v') || '';
  }

  function apiHeaders() {
    const h = { 'Content-Type': 'application/json' };
    if (cfg.authToken && cfg.authToken.trim()) h['Authorization'] = 'Bearer ' + cfg.authToken.trim();
    return h;
  }

  function requestApi(method, path, payload = null, timeout = 15000) {
    return new Promise((resolve) => {
      if (typeof GM_xmlhttpRequest !== 'function') { resolve({ ok: false, error: 'no_gm_xhr' }); return; }
      GM_xmlhttpRequest({
        method,
        url: baseUrl() + path,
        headers: apiHeaders(),
        data: payload ? JSON.stringify(payload) : undefined,
        timeout,
        onload: (res) => {
          try {
            const j = JSON.parse(res.responseText || '{}');
            resolve(res.status >= 200 && res.status < 300 ? j : { ok: false, error: j.error || `HTTP ${res.status}` });
          } catch {
            resolve({ ok: false, error: `bad_resp_${res.status}` });
          }
        },
        onerror: () => resolve({ ok: false, error: 'offline' }),
        ontimeout: () => resolve({ ok: false, error: 'timeout' })
      });
    });
  }

  function filteredQueue() {
    if (!cfg.channelFilter || cfg.channelFilter === 'ALL') return QUEUE;
    return QUEUE.filter(q => q.ch === cfg.channelFilter);
  }

  function markPermanentSkip(vid, reason = 'no_transcript') {
    if (!vid) return;
    deferred = deferred.filter(id => id !== vid);
    saveArr(KEY_DEFER, deferred);
    skipped[vid] = { reason, at: new Date().toISOString() };
    saveObj(KEY_SKIP, skipped);
    const qItem = QUEUE.find(x => x.id === vid);
    requestApi('POST', '/api/skip', {
      youtube_id: vid,
      channel: qItem ? qItem.ch : '',
      title: qItem ? qItem.t : vid,
      reason
    });
    renderUI();
  }

  function deferVideo(vid, reason = 'no_transcript') {
    if (!vid || doneIds.has(vid) || skipped[vid]) return false;
    // Un report demandé à la main n'est pas un échec de lecture.
    if (reason !== 'manual_defer') {
      failures[vid] = (failures[vid] || 0) + 1;
      const giveUp = failures[vid] >= MAX_FAILS;
      if (giveUp) delete failures[vid];
      saveObj(KEY_FAILS, failures);
      if (giveUp) {
        markPermanentSkip(vid, reason);
        return true;
      }
    }
    deferred = deferred.filter(id => id !== vid);
    deferred.push(vid);
    saveArr(KEY_DEFER, deferred);
    return false;
  }

  function nextPending(afterId = '') {
    const q = filteredQueue();
    const fresh = q.filter(item => !doneIds.has(item.id) && !skipped[item.id] && !deferred.includes(item.id));
    if (fresh.length) {
      if (afterId) {
        const idx = fresh.findIndex(item => item.id === afterId);
        if (idx >= 0 && idx + 1 < fresh.length) return fresh[idx + 1];
      }
      return fresh[0];
    }
    const defItems = deferred
      .filter(id => !doneIds.has(id) && !skipped[id])
      .map(id => q.find(item => item.id === id))
      .filter(Boolean);
    if (!defItems.length) return null;
    if (afterId) {
      const idx = defItems.findIndex(item => item.id === afterId);
      if (idx >= 0 && idx + 1 < defItems.length) return defItems[idx + 1];
    }
    return defItems[0];
  }

  // --- Full-scroll virtualized transcript extractor with smart early-stop ---
  function findOpenTranscriptPanel() {
    const panels = Array.from(document.querySelectorAll('ytd-engagement-panel-section-list-renderer'));
    for (const p of panels) {
      const tid = (p.getAttribute('target-id') || '').toLowerCase();
      const vis = (p.getAttribute('visibility') || '').toUpperCase();
      const headerTxt = (p.querySelector('#header, ytd-engagement-panel-title-header-renderer')?.textContent || '').toLowerCase();
      const isTr = tid.includes('transcript') || headerTxt.includes('transcription') || headerTxt.includes('transcript');
      if (isTr && (vis === 'ENGAGEMENT_PANEL_VISIBILITY_EXPANDED' || p.offsetParent !== null)) return p;
    }
    return null;
  }

  function findScrollableInside(panel) {
    if (!panel) return null;
    const candidates = [
      panel.querySelector('#segments-container'),
      panel.querySelector('ytd-transcript-segment-list-renderer'),
      panel.querySelector('#content'),
      panel.querySelector('#body'),
      ...Array.from(panel.querySelectorAll('div, ytd-item-section-renderer, ytd-section-list-renderer'))
    ].filter(Boolean);
    let best = null, bestDelta = 0;
    for (const c of candidates) {
      const delta = (c.scrollHeight || 0) - (c.clientHeight || 0);
      if (delta > bestDelta && c.clientHeight > 80) { best = c; bestDelta = delta; }
    }
    return best;
  }

  function harvestVisibleLines(panel, seenMap) {
    const body = panel.querySelector('#content, #body') || panel;
    const raw = body.innerText || body.textContent || '';
    const lines = raw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    const tsRe = /^\d{1,2}:\d{2}(?::\d{2})?$/;
    let currentTs = '0:00';
    for (let i = 0; i < lines.length; i++) {
      const l = lines[i], low = l.toLowerCase();
      if (low === 'transcription' || low === 'transcript') continue;
      if (low.startsWith('rechercher dans la transcription') || low.startsWith('search in video')) continue;
      if (low === 'synchroniser avec la vidéo' || low === 'sync to video') continue;
      if (tsRe.test(l)) { currentTs = l; continue; }
      const key = `${currentTs}|${l.slice(0, 60)}`;
      if (!seenMap.has(key)) seenMap.set(key, l);
    }
  }

  async function extractFullTranscript(statusEl) {
    const panel = findOpenTranscriptPanel();
    if (!panel) return '';
    const seenMap = new Map();
    const scroller = findScrollableInside(panel);
    if (!scroller) {
      harvestVisibleLines(panel, seenMap);
      return Array.from(seenMap.values()).join(' ').replace(/\s+/g, ' ').trim();
    }
    scroller.scrollTop = 0;
    await sleep(120);
    harvestVisibleLines(panel, seenMap);
    const initialLines = seenMap.size;
    let samePosCount = 0, noGrowthCount = 0, step = 0;
    while (step < 320 && samePosCount < 3) {
      const prevTop = scroller.scrollTop, prevLines = seenMap.size;
      scroller.scrollTop = prevTop + Math.max(400, Math.floor(scroller.clientHeight * 0.85));
      await sleep(70);
      harvestVisibleLines(panel, seenMap);
      if (Math.abs(scroller.scrollTop - prevTop) < 5) samePosCount++; else samePosCount = 0;
      if (seenMap.size === prevLines) {
        noGrowthCount++;
        if (noGrowthCount >= 5 && seenMap.size > 0) break;
      } else {
        noGrowthCount = 0;
      }
      step++;
      if (step % 10 === 0 && statusEl) {
        const w = Array.from(seenMap.values()).join(' ').split(/\s+/).length;
        statusEl.textContent = `Lecture… ${w} mots (+${seenMap.size - initialLines} lignes)`;
      }
    }
    scroller.scrollTop = 0;
    return Array.from(seenMap.values()).join(' ').replace(/\s+/g, ' ').trim();
  }

  function findTranscriptButton() {
    const btns = Array.from(document.querySelectorAll('button, tp-yt-paper-button, yt-button-shape button'));
    return btns.find(b => {
      const label = ((b.getAttribute('aria-label') || '') + ' ' + (b.textContent || '')).toLowerCase();
      return label.includes('afficher la transcription') || label.includes('show transcript');
    }) || null;
  }

  async function flushFallbackBuffer() {
    const keys = Object.keys(collected);
    if (!keys.length) return;
    const res = await requestApi('POST', '/api/ingest', { items: Object.values(collected) });
    if (res.ok) {
      liveSentCount += keys.length;
      collected = {};
      saveObj(KEY_DATA, collected);
    }
  }

  async function captureCurrent(statusEl) {
    const vid = currentVideoId();
    if (!vid) { statusEl.textContent = 'Cliquez "Suivante →" pour démarrer.'; return false; }

    const errEl = document.querySelector('yt-player-error-message-renderer, .ytp-error, ytd-enforcement-message-view-model');
    const errTxt = (errEl?.innerText || '').toLowerCase();
    const isDead = errEl && errEl.offsetParent !== null && (
      errTxt.includes('non disponible') || errTxt.includes('unavailable') ||
      errTxt.includes('privée') || errTxt.includes('private') ||
      errTxt.includes('membres') || errTxt.includes('members-only') ||
      errTxt.includes('supprimée') || errTxt.includes('removed')
    );
    if (isDead) {
      markPermanentSkip(vid, 'unavailable_or_members_only');
      statusEl.textContent = '⏭ Indisponible/membres → marquée en base.';
      return false;
    }

    statusEl.textContent = 'Ouverture Transcription…';
    let panel = findOpenTranscriptPanel();
    if (!panel) {
      const expand = document.querySelector('#expand, tp-yt-paper-button#expand, #description-inline-expander #expand');
      if (expand && expand.offsetParent !== null) { expand.click(); await sleep(700); }
      let btn = findTranscriptButton();
      if (!btn) { await sleep(1000); btn = findTranscriptButton(); }
      if (!btn) {
        const autoSkipped = deferVideo(vid, 'no_transcript_button');
        statusEl.textContent = autoSkipped
          ? '⏭ Sans sous-titres → marquée définitivement en base.'
          : '⚠ Sans sous-titres (repoussée en fin de file).';
        return false;
      }
      btn.click();
      for (let i = 0; i < 16; i++) {
        await sleep(500);
        panel = findOpenTranscriptPanel();
        if (panel && (panel.innerText || '').length > 80) break;
      }
    }

    const text = await extractFullTranscript(statusEl);
    if (!text || text.length < 15) {
      const autoSkipped = deferVideo(vid, 'empty_transcript');
      statusEl.textContent = autoSkipped
        ? '⏭ Transcription vide → marquée définitivement en base.'
        : '⚠ Transcription vide (repoussée en fin de file).';
      return false;
    }

    const qItem = QUEUE.find(x => x.id === vid);
    const channelFromDom = (document.querySelector('ytd-channel-name a, #owner #channel-name a')?.textContent || '').trim();
    const title = (document.querySelector('h1.ytd-watch-metadata yt-formatted-string, h1.title')?.textContent || document.title || '').trim();
    const words = text.split(/\s+/).filter(Boolean).length;
    const isNew = !doneIds.has(vid);
    const record = {
      youtube_id: vid,
      channel: (qItem && qItem.ch) || channelFromDom,
      title,
      text,
      words,
      captured_at: new Date().toISOString()
    };

    const res = await requestApi('POST', '/api/ingest', record);
    doneIds.add(vid);
    saveDoneIds();
    if (isNew) { batchCount += 1; GM_setValue(KEY_BATCH_CNT, batchCount); }

    const durMinMatch = (qItem?.t || '').match(/^\[(\d+)m\]/);
    const durMin = durMinMatch ? parseInt(durMinMatch[1], 10) : 0;
    const wpm = durMin > 0 ? Math.round(words / durMin) : 0;
    if (durMin > 0) {
      qualLed.textContent = `📝 ${words} m (~${wpm}/min) ${wpm >= 90 ? '✓' : '⚠'}`;
      qualLed.style.color = wpm >= 90 ? '#4ade80' : '#fbbf24';
    } else {
      qualLed.textContent = `📝 ${words} mots ✓`;
      qualLed.style.color = '#4ade80';
    }

    if (res.ok) {
      liveSentCount += 1;
      setDbLed(true, res.db_total);
      if (Object.keys(collected).length > 0) await flushFallbackBuffer();
      statusEl.textContent = `✅ En base (${res.db_total || '?'}) : +${words} mots | session +${liveSentCount}`;
    } else {
      setDbLed(false, 0, res.error);
      collected[vid] = record;
      saveObj(KEY_DATA, collected);
      statusEl.textContent = `⚠ App hors-ligne (${res.error}) → secours (${Object.keys(collected).length})`;
    }
    renderUI();
    return true;
  }

  // --- Floating UI (Trusted Types safe pure DOM) ---
  const panel = el('div', [
    'position:fixed', 'bottom:16px', 'left:16px', 'z-index:2147483647',
    'background:#0f172a', 'color:#f8fafc', 'border:1px solid #334155',
    'border-radius:10px', 'padding:10px 12px', 'width:355px',
    'font-family:system-ui,sans-serif', 'font-size:12px',
    'box-shadow:0 10px 25px rgba(0,0,0,0.45)'
  ].join(';'));

  const headerRow = el('div', 'display:flex;justify-content:space-between;align-items:center;margin-bottom:5px;gap:6px;');
  headerRow.appendChild(el('strong', 'font-size:13px;color:#38bdf8;', 'NotebookLM — Universel v5.0'));
  const hdrBtns = el('div', 'display:flex;gap:4px;align-items:center;');
  const countsEl = el('span', 'font-size:11px;color:#93c5fd;', '');
  const btnRefreshQ = el('button', 'background:#1e293b;color:#cbd5e1;border:1px solid #475569;border-radius:4px;padding:2px 6px;cursor:pointer;font-size:11px;', '🔄');
  btnRefreshQ.title = 'Actualiser la file dynamique depuis l’app';
  const btnGear = el('button', 'background:#1e293b;color:#cbd5e1;border:1px solid #475569;border-radius:4px;padding:2px 6px;cursor:pointer;font-size:11px;', '⚙');
  btnGear.title = 'Configurer l’URL du serveur / Jeton';
  hdrBtns.appendChild(countsEl);
  hdrBtns.appendChild(btnRefreshQ);
  hdrBtns.appendChild(btnGear);
  headerRow.appendChild(hdrBtns);

  const healthBar = el('div', 'display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;padding:4px 7px;background:#1e293b;border-radius:6px;font-size:11px;');
  const dbLed = el('span', 'font-weight:700;color:#94a3b8;', '⚪ Connexion…');
  const qualLed = el('span', 'color:#94a3b8;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;', 'Dernière : —');
  healthBar.appendChild(dbLed);
  healthBar.appendChild(qualLed);

  // Collapsible server settings box
  const srvBox = el('div', 'display:none;margin-bottom:8px;padding:7px;background:#1e293b;border:1px solid #475569;border-radius:6px;');
  srvBox.appendChild(el('div', 'font-size:10px;color:#94a3b8;margin-bottom:3px;', 'URL App NotebookLM (local ou VPS) :'));
  const inpSrv = document.createElement('input');
  inpSrv.type = 'text'; inpSrv.value = cfg.serverUrl;
  inpSrv.style.cssText = 'width:100%;box-sizing:border-box;background:#0f172a;color:#f8fafc;border:1px solid #475569;border-radius:4px;padding:4px 6px;font-size:11px;margin-bottom:5px;';
  srvBox.appendChild(inpSrv);
  srvBox.appendChild(el('div', 'font-size:10px;color:#94a3b8;margin-bottom:3px;', 'Jeton Bearer (facultatif, pour VPS) :'));
  const inpTok = document.createElement('input');
  inpTok.type = 'password'; inpTok.value = cfg.authToken || ''; inpTok.placeholder = 'Vide en local';
  inpTok.style.cssText = 'width:100%;box-sizing:border-box;background:#0f172a;color:#f8fafc;border:1px solid #475569;border-radius:4px;padding:4px 6px;font-size:11px;margin-bottom:6px;';
  srvBox.appendChild(inpTok);
  const btnSaveSrv = el('button', 'width:100%;padding:4px;border:none;border-radius:4px;background:#2563eb;color:#fff;font-weight:600;cursor:pointer;font-size:11px;', 'Enregistrer & Recharger la file');
  srvBox.appendChild(btnSaveSrv);

  const infoEl = el('div', 'font-size:11px;color:#94a3b8;margin-bottom:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;', '');
  const statusEl = el('div', 'font-size:12px;color:#fcd34d;margin-bottom:8px;min-height:16px;', 'Chargement de la file dynamique…');

  const chanRow = el('div', 'display:flex;align-items:center;gap:6px;margin-bottom:8px;');
  chanRow.appendChild(el('span', 'color:#94a3b8;font-size:11px;', 'Chaîne :'));
  const chanSelect = document.createElement('select');
  chanSelect.style.cssText = 'flex:1;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:5px;padding:3px 6px;font-size:11px;';
  chanRow.appendChild(chanSelect);

  const cfgRow = el('div', 'display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px;margin-bottom:8px;padding:6px;background:#1e293b;border-radius:6px;');
  function makeNumField(labelTxt, val, minV, maxV, onChange) {
    const box = el('div', 'display:flex;flex-direction:column;gap:2px;');
    box.appendChild(el('span', 'font-size:10px;color:#94a3b8;', labelTxt));
    const inp = document.createElement('input');
    inp.type = 'number'; inp.min = String(minV); inp.max = String(maxV); inp.value = String(val);
    inp.style.cssText = 'width:100%;box-sizing:border-box;background:#0f172a;color:#f8fafc;border:1px solid #475569;border-radius:4px;padding:3px 5px;font-size:12px;';
    inp.addEventListener('change', () => {
      const n = Math.max(minV, Math.min(maxV, parseInt(inp.value, 10) || val));
      inp.value = String(n); onChange(n); saveCfg(); renderUI();
    });
    box.appendChild(inp);
    return box;
  }
  cfgRow.appendChild(makeNumField('Lot max', cfg.batchSize, 5, 500, v => { cfg.batchSize = v; }));
  cfgRow.appendChild(makeNumField('Pause (m)', cfg.pauseMin, 1, 240, v => { cfg.pauseMin = v; }));
  cfgRow.appendChild(makeNumField('Délai (s)', cfg.delayMax, 2, 120, v => { cfg.delayMax = v; cfg.delayMin = Math.max(2, Math.floor(v / 2)); }));

  const pauseBox = el('div', 'display:none;margin-bottom:8px;padding:7px;background:#451a03;border:1px solid #d97706;border-radius:6px;');
  const pauseTxt = el('div', 'font-size:11px;color:#fde68a;margin-bottom:5px;font-weight:600;', '');
  const btnResumeNow = el('button', 'width:100%;padding:5px;border:none;border-radius:5px;background:#d97706;color:#fff;font-weight:600;cursor:pointer;font-size:11px;', '▶ Reprendre maintenant');
  pauseBox.appendChild(pauseTxt);
  pauseBox.appendChild(btnResumeNow);

  const btnCapNext = el('button', 'width:100%;padding:7px 10px;margin-bottom:6px;border:none;border-radius:6px;background:#059669;color:#fff;font-weight:700;cursor:pointer;font-size:13px;', '⚡ Capturer & Suivante →');
  const row1 = el('div', 'display:flex;gap:6px;margin-bottom:8px;');
  const btnNext = el('button', 'flex:2;padding:6px 8px;border:none;border-radius:6px;background:#2563eb;color:#fff;font-weight:600;cursor:pointer;', 'Suivante →');
  const btnSkip = el('button', 'flex:1;padding:6px 8px;border:1px solid #475569;border-radius:6px;background:#1e293b;color:#cbd5e1;cursor:pointer;', 'Sans ST / Ignorer');
  row1.appendChild(btnNext);
  row1.appendChild(btnSkip);

  const autoLabel = el('label', 'display:flex;align-items:center;gap:6px;font-size:11px;color:#cbd5e1;cursor:pointer;margin-bottom:4px;');
  const autoCheck = document.createElement('input'); autoCheck.type = 'checkbox'; autoCheck.checked = !!cfg.autoCapture;
  autoLabel.appendChild(autoCheck); autoLabel.appendChild(document.createTextNode('Auto-capturer à l’ouverture'));

  const autoNextLabel = el('label', 'display:flex;align-items:center;gap:6px;font-size:11px;color:#34d399;cursor:pointer;font-weight:600;');
  const autoNextCheck = document.createElement('input'); autoNextCheck.type = 'checkbox'; autoNextCheck.checked = !!cfg.autoNext;
  autoNextLabel.appendChild(autoNextCheck); autoNextLabel.appendChild(document.createTextNode('Auto-enchaîner (avec pause de lot)'));

  panel.appendChild(headerRow);
  panel.appendChild(healthBar);
  panel.appendChild(srvBox);
  panel.appendChild(infoEl);
  panel.appendChild(statusEl);
  panel.appendChild(chanRow);
  panel.appendChild(cfgRow);
  panel.appendChild(pauseBox);
  panel.appendChild(btnCapNext);
  panel.appendChild(row1);
  panel.appendChild(autoLabel);
  panel.appendChild(autoNextLabel);
  document.body.appendChild(panel);

  function setDbLed(ok, dbTotal, errMsg = '') {
    if (ok) {
      dbLed.textContent = dbTotal ? `🟢 App OK (${dbTotal})` : '🟢 App OK';
      dbLed.style.color = '#4ade80';
    } else {
      dbLed.textContent = `🔴 App OFF (${errMsg || 'err'})`;
      dbLed.style.color = '#f87171';
    }
  }

  function rebuildChannelDropdown() {
    while (chanSelect.firstChild) chanSelect.removeChild(chanSelect.firstChild);
    const uniqueChans = ['ALL', ...Array.from(new Set(QUEUE.map(q => q.ch)))];
    if (!uniqueChans.includes(cfg.channelFilter)) cfg.channelFilter = 'ALL';
    uniqueChans.forEach(ch => {
      const opt = document.createElement('option');
      opt.value = ch;
      if (cfg.channelFilter === ch) opt.selected = true;
      chanSelect.appendChild(opt);
    });
  }

  async function loadDynamicQueue(silent = false) {
    if (!silent) statusEl.textContent = 'Synchronisation de la file depuis l’app…';
    const res = await requestApi('GET', '/api/queue', null, 10000);
    if (res && res.ok && Array.isArray(res.queue)) {
      QUEUE = res.queue;
      queueLoaded = true;
      setDbLed(true, res.db_total);
      rebuildChannelDropdown();
      renderUI();
      if (!silent) statusEl.textContent = `File à jour : ${QUEUE.length} vidéos en attente.`;
      if (Object.keys(collected).length > 0) await flushFallbackBuffer();
      return true;
    }
    setDbLed(false, 0, res?.error || 'offline');
    if (!silent) statusEl.textContent = `⚠ Impossible de joindre ${baseUrl()} (${res?.error || 'offline'}).`;
    return false;
  }

  async function pingHealth() {
    const res = await requestApi('GET', '/health', null, 4000);
    if (res && res.ok) setDbLed(true, res.db_total || res.vectors);
    else setDbLed(false, 0, res?.error || 'offline');
  }

  function goNext(afterId) {
    const nxt = nextPending(afterId);
    if (!nxt) { statusEl.textContent = '🎉 File terminée ! Clique 🔄 pour vérifier de nouvelles vidéos.'; return; }
    location.href = `https://www.youtube.com/watch?v=${nxt.id}`;
  }

  function renderUI() {
    const q = filteredQueue();
    const bufCnt = Object.keys(collected).length;
    const rem = q.filter(item => !doneIds.has(item.id) && !skipped[item.id]).length;
    countsEl.textContent = bufCnt > 0
      ? `+${liveSentCount} | Sec:${bufCnt} | r:${rem}`
      : `+${liveSentCount} | ${batchCount}/${cfg.batchSize} | r:${rem}`;
    const vid = currentVideoId();
    const item = QUEUE.find(x => x.id === vid);
    infoEl.textContent = item ? `[${item.ch}] ${item.t}` : (vid ? `Hors file (${vid})` : 'Cliquez "Suivante →" pour démarrer');
    for (const opt of Array.from(chanSelect.options)) {
      const ch = opt.value;
      const list = ch === 'ALL' ? QUEUE : QUEUE.filter(x => x.ch === ch);
      const left = list.filter(x => !doneIds.has(x.id) && !skipped[x.id]).length;
      opt.textContent = ch === 'ALL' ? `Toutes (${left} / ${list.length})` : `${ch} (${left} / ${list.length})`;
    }
  }

  function startBatchPause() {
    pauseUntilMs = Date.now() + cfg.pauseMin * 60 * 1000;
    GM_setValue(KEY_PAUSE_END, pauseUntilMs);
    updatePauseCountdown();
  }

  function resumeFromPause(autoGo = true) {
    pauseUntilMs = 0; batchCount = 0;
    GM_setValue(KEY_PAUSE_END, 0); GM_setValue(KEY_BATCH_CNT, 0);
    pauseBox.style.display = 'none';
    renderUI();
    if (autoGo) goNext(currentVideoId());
  }

  function updatePauseCountdown() {
    if (!pauseUntilMs) { pauseBox.style.display = 'none'; return false; }
    const leftMs = pauseUntilMs - Date.now();
    if (leftMs <= 0) { resumeFromPause(cfg.autoNext); return false; }
    const m = Math.floor(leftMs / 60000), s = Math.floor((leftMs % 60000) / 1000);
    pauseBox.style.display = 'block';
    pauseTxt.textContent = `⏸ Pause de lot — reprise auto dans ${m}m ${String(s).padStart(2, '0')}s`;
    return true;
  }

  btnGear.addEventListener('click', () => { srvBox.style.display = srvBox.style.display === 'none' ? 'block' : 'none'; });
  btnSaveSrv.addEventListener('click', () => {
    cfg.serverUrl = inpSrv.value.trim() || 'http://127.0.0.1:8765';
    cfg.authToken = inpTok.value.trim();
    saveCfg();
    srvBox.style.display = 'none';
    loadDynamicQueue(false);
  });
  btnRefreshQ.addEventListener('click', () => loadDynamicQueue(false));
  chanSelect.addEventListener('change', () => { cfg.channelFilter = chanSelect.value; saveCfg(); renderUI(); });
  btnResumeNow.addEventListener('click', () => resumeFromPause(true));
  btnCapNext.addEventListener('click', async () => {
    const vid = currentVideoId();
    if (vid && doneIds.has(vid)) { goNext(vid); return; }
    const ok = await captureCurrent(statusEl);
    if (ok) { await sleep(300); goNext(vid); }
  });
  btnNext.addEventListener('click', () => {
    const vid = currentVideoId();
    if (vid && !doneIds.has(vid) && !skipped[vid]) deferVideo(vid, 'manual_defer');
    goNext(vid);
  });
  btnSkip.addEventListener('click', () => {
    const vid = currentVideoId();
    if (vid) markPermanentSkip(vid, 'manual_no_subs');
    goNext(vid);
  });
  autoCheck.addEventListener('change', (e) => { cfg.autoCapture = e.target.checked; saveCfg(); });
  autoNextCheck.addEventListener('change', (e) => {
    cfg.autoNext = e.target.checked; saveCfg();
    if (cfg.autoNext && !updatePauseCountdown()) {
      const vid = currentVideoId();
      if (vid && doneIds.has(vid)) goNext(vid);
    }
  });

  let lastVid = '';
  async function onNavigate() {
    renderUI();
    if (!queueLoaded || updatePauseCountdown()) return;
    const vid = currentVideoId();
    if (!vid || vid === lastVid) return;
    lastVid = vid;
    const inQueue = filteredQueue().some(x => x.id === vid);
    if (inQueue && doneIds.has(vid)) { statusEl.textContent = `Déjà capturée (${vid}).`; return; }
    if (inQueue && cfg.autoCapture) {
      await sleep(2200);
      if (currentVideoId() !== vid) return;
      await captureCurrent(statusEl);
      if (cfg.autoNext && currentVideoId() === vid) {
        if (batchCount >= cfg.batchSize) {
          statusEl.textContent = `⏸ Pause de ${cfg.pauseMin} min après ${batchCount} vidéos…`;
          startBatchPause();
          return;
        }
        const minMs = Math.max(2000, cfg.delayMin * 1000);
        const maxMs = Math.max(minMs, cfg.delayMax * 1000);
        const waitMs = minMs + Math.floor(Math.random() * (maxMs - minMs + 1));
        statusEl.textContent += ` → Suivante (${Math.round(waitMs / 1000)}s)`;
        await sleep(waitMs);
        if (cfg.autoNext && !pauseUntilMs && currentVideoId() === vid) goNext(vid);
      }
    }
  }

  window.addEventListener('yt-navigate-finish', onNavigate);
  setInterval(() => { updatePauseCountdown(); onNavigate(); }, 1500);
  setInterval(pingHealth, 30000);

  loadDynamicQueue(false).then(() => {
    updatePauseCountdown();
    onNavigate();
  });
})();

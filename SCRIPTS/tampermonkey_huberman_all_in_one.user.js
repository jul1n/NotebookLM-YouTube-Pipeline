// ==UserScript==
// @name         NotebookLM — Huberman Lab (1. Liste vidéos + 2. Transcriptions)
// @namespace    notebooklm-pipeline
// @version      1.0
// @description  Sur @hubermanlab/videos : collecte les vidéos manquantes (hors 331 déjà en base). Sur watch?v= : capture les sous-titres une page à la fois et exporte en JSON.
// @match        https://www.youtube.com/*
// @grant        GM_getValue
// @grant        GM_setValue
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const EXISTING_IDS = new Set(["nm1TxQj9IsQ", "nwSkFq4tyC0", "ntfcfJ28eiU", "xaE9XyMMAHY", "xJ0IBzCjEPk", "GqPGXG5TlZw", "XLr2RKoD-oY", "VQLU7gpk_X8", "ObtW353d5i0", "Mwz8JprPeMc", "JVRyzYB9JSY", "aXvDEmo6uS4", "rW9QKc-iFoY", "xmhsWAqP_0Y", "Xu1FMCxoEFc", "2XGREPnlI8U", "hFL6qRIJZ_Y", "QmOF0crdyRU", "poOf8b2WE2g", "8IWDAqodDas", "KVjfFN89qvQ", "31wjVhCcI5Y", "RgAcOqVRfYA", "Wcs2PFz5q6g", "t1F7EEGPQwo", "Ze2pc6NwsHQ", "BwyZIWeBpRw", "gMRph_BvHB4", "15R2pMqU2ok", "IAnhFUUCq6c", "UF0nqolsNZc", "EQ3GjpGq5Y8", "RBK5KLA5Jjg", "szqPAPKE5tQ", "dzOvi0Aa2EA", "tkH2-_jMCSk", "OadokY8fcAA", "m_OazsImOiI", "h2aWYjSA1Jc", "2Ds1m5gflCI", "DkS1pkKpILY", "3_auLYOilb8", "yb5zpo5WDG4", "uXs-zPc63kM", "gXvuJu1kt48", "q1Ss8sTbFBY", "wTBSGgbIvsY", "lsODSDmY4CY", "TO0WUTq5zYI", "LTGGyQS1fZE", "iw97uvIge7c", "vZ4kOr38JhY", "uwWOc_RqTBA", "KPlJcD-o-4Q", "uak_dXHh6s4", "O1YRwWmue4Y", "CGjdgy0cwGk", "x4m_PdFbu-s", "S8nPJU9xkNw", "at37Y8rKDlA", "7R3-3HR6-u4", "ufsIA5NARIo", "cp9GXl9Qk_s", "K-TW2Chpz4k", "ulHrUVV3Kq4", "6ZrlsVx85ek", "3ZGItIAUQmI", "0RYyQRQFgFk", "uWV9a3zEaL4", "cS7cNaBrkxo", "eIxVfln02Ss", "x3MgDtZovks", "fcxjwA4C4Cw", "sxgCC4H1dl8", "dicP_kA-RA0", "S8jWFcDGz4Y", "slUCmZJDXrk", "doupx8SAs5Y", "FE0lTEUa7EY", "_ltcLEM-5HU", "LYYyQcAJZfk", "RI112zW8GDw", "aQDOU3hPci0", "X8Hw8zeCDTA", "HoH93judXmE", "VOfwbcveP84", "Rxmv7rT9leo", "F54qXuTpgfM", "29n0WG317tM", "eJU6Df_ffAE", "yixIc1Ai6jM", "tLRCS48Ens4", "z8c6EyMNd0A", "qPKd99Pa2iU", "gveDhZW-rUk", "eMqWH3LYiII", "qNzl12g0Dd8", "yOJvm_ri_hk", "7Ey_vTTgJGc", "q8CHXefn7B4", "cwakOgHIT0E", "FeRgqJVALMQ", "1Wo6SqLNmLk", "CJIXbibQ0jI", "qJ3uV7coZbA", "pkJi9Raxikg", "EhlIkzJwPlk", "eC9fiJBdMG0", "wAZn9dF3XTo", "3gtvNYa3Nd8", "xTtM2AvCRyA", "50BZQRT1dAg", "ccrbE0QHy94", "LRM5LutB538", "n28W4AmvMDE", "GpgqXCkRO-w", "zbpb1wd-wvs", "nDLb8_wgX50", "AtChcxeaukQ", "K9lORz2_XSU", "TG8VM5-CTfw", "CQlTmOFM4Qs", "j2sMqSDLd4k", "V0Sdgn0_kFM", "zVCaYyUWWSw", "HYVeP4F0GNU", "XT_6Lvkhxvo", "gE0_8AjTFaM", "gdUNjPijwA8", "p4ZfkezDTXQ", "oL3SkPV1_Ik", "ttNxNbqNQK4", "kpTJqwIfHcM", "zU5EYw06wtw", "-OBCwiPPfEU", "acgz0C-z-gc", "hvPGfcAgk9Y", "etEJrznE-c0", "4F_RBc1akC8", "GA89kjVY6Ik", "zlc4VrDx_qk", "F9KrZd_-ge0", "PVmQOLYckKQ", "jGZ1mR9uLU0", "S_SrHS8FvMM", "8qaBpM73NSk", "Jy4rJcYmtUM", "SyWC8ZFVxGo", "yOoVz9E9kfQ", "nqNEtdHVUjM", "SZSRgyl7pyQ", "6P8hrzjnetU", "-e9ErUozQo4", "csubiPlvFWk", "C5KpIXjpzdY", "WFcYF_pxLgA", "1CxJVdeyltw", "jouFvyRZntk", "mAlt_HKX4as", "pZX8ikmWvEU", "79p1X_7rAMo", "Gf-kC30SLtc", "nOgypsWKjm4", "CD0bRU1e1ZM", "wgUjIRtote8", "ddq8JIMhz7c", "U2BPitASUh0", "kG5Qb9sr0YQ", "ajneRM-ET1Q", "4RFEkGKKhdE", "jC8Pu9HBd48", "wRsX_ZkzxvQ", "kgr22uMsJ5o", "vfRtLI6cJrk", "SuR0DaYoe0Y", "i5611OvTFGM", "rZkMpVLcVsg", "HiyzzcuaAac", "etbfLTHD_VU", "lIo9FcrljDk", "Og56hmAspV8", "q-H_A_dQUxQ", "z5W74QC3v2I", "In9Bq4EJMZw", "8N7mdkrXgbc", "hF32FvBH4gI", "tR73Ny4Dt9s", "4AwyVTHEU3s", "Phm-Alz1Zjo", "jwChiek_aRY", "K0hkhbGYaGQ", "D97TQuy946k", "J2oqi41dCNc", "SjPJn4QP0dk", "qi4VwpEs3LE", "qUz93CyNIz0", "3-ukCGQJk2c", "Q4qWzbP0q7I", "wAnDWfEIwoE", "OLQRAMZi--c", "QYAgf_lfio4", "qdk7XuBgSjw", "Z3OpxT65fKw", "FCFQx3cA0Lg", "bAWUYuygS_U", "v4HRWgwjP_k", "N5DAW8mkJ6Y", "c9JmHOUp6VU", "KuuoLT-fq4s", "Nmo4bxfFzM0", "NtQ-kdLlQiU", "wFucddupQlk", "U3cSnzdyyXU", "5--yogtN6oM", "_oOEKKiwdDE", "VnEy78RL2YY", "hCyvqRq5YmM", "f4cdu-QiKHo", "lYK4UFf8mlc", "jgaoLdS82vw", "UyneMnERmnI", "7MEhDlw1e9k", "J7yn4tJEmJU", "ssmwxKPFMFU", "q-wRvsiGYIs", "6ck9fa6_C8c", "_eDg9yOvvrQ", "zpkwefXtbfk", "fSBgDq2ttCw", "9vQZT2igXN4", "RSnol_TVrzQ", "HTJ8lDtJOg4", "Pmd6knanPKw", "ijdpvG24IkE", "SCzecagKBjY", "inUkNZe5H3k", "2ZkJtIouKzE", "2Y_PxTxLFVg", "JaRGJVrJBQ8", "SsKkZTjUJEk", "vm1GbSPx48g", "CLbVW3Pj46A", "i4gvIeA3RcI", "zqANjUGarAw", "HWcphoKlbxY", "h_1zlead9ZU", "WxtxzRdJFTI", "ewnvjnuFTOY", "mJv1_esiJ8g", "gyE6Z4GLEeM", "OvHbhzArbfE", "k8SBJzsIWAo", "LAwBdRR4wQk", "Ibj1k3IZTNU", "aZklQpFa2kE", "rcAyjg-oy84", "XeN6eGO6FVQ", "H4mMZ0vliMo", "2XMb3MD6g6Q", "Whe2Jh9q6jI", "D61jJJPIQeo", "4TsOnsPDKKY", "alVWRl_X_AA", "cjAvD-U5so0", "cIla9axQRyM", "2t4vswC-3mY", "dy_iLCJggO0", "7SIjcX5B1Vs", "pN1UL1M9sqc", "MlmFj1-mOtg", "VqiPNN4Jblk", "WwRc2SEo-VI", "vXTK0Ac9i1Q", "xGmGBFpmdhQ", "-zI0ZgKM0xA", "cpKsogGdem4", "9gJLWk3W5GQ", "KBkl3I645c8", "Ykvkg2Jz3X8", "PCbD3hFyfCk", "tpntW9Tte4M", "tb6ApBIXr1k", "Y3NUEPNZDMA", "ZtTUfMHuioA", "25PtptE7mWk", "hMzfGZnaPN8", "SOo4yNoaAoc", "iT8W6kaD-RA", "HXuj7wAt7u8", "VnPQ4mLRG-c", "n_MVhE63ZQQ", "nMkQUlBtFlk", "zYuw-8pwnp8", "zHyvVajsqMw", "fYhY-vC000A", "qGb7hYMlA3o", "fh2dBmLN-ZM", "bdsc3Spm6Sw", "23t_ynq2tmk", "t6RCTP4fc9Q", "RmwbNdyrilk", "qzXU390N3vs", "iNL_BFlHYZ8", "lEULFeUVYf0", "BRG4_KfTxbs", "VPi_eWiaqdg", "JsICN9ZiSjA", "rAbJC-Qaw7Q", "NEkUNahduWY", "_Q4XT82yd-Q", "9GzlbLIU5dU", "Ew0-Lg_Evj0", "7UeojKTzeHE", "9G2MRFs4vac", "cru_4P6qVYQ", "u4VTFb4awrQ", "iuPQmw4Ax00", "hlOA8ObQJXo", "RECLTp_YxSU", "C0DMdUqF73Q", "hnzrPKvRBD8", "6-mEiwe2NhE", "0VSOoMuStvg", "Tmw2dW0a9DY", "xZ4I2aE8zQA", "RTPNJgHeZBI", "U6dnOVth7-I", "FBgM7jndkLQ", "3bnLgOxHMB8", "sQcS6f2qYoQ", "qUUfucHC7tU", "3-AkTQWoj4s", "kuKBOvGO_jg", "FKK-gwyFvz8", "XViYVrtQgYo", "93EWjJL_Lxg", "2MVPbYbZ7ao", "eUQrj0fTl8Y", "69dViygYEyI", "ZXWTTacxvJc", "MqVTEJSLqr0", "Ji-N7w1BhMw", "jZoTujYPduM", "KVDs3-zuTyo", "HrcT5tZyQ8E", "t09qO4lQ6y8", "brzkTni-nTQ", "8YHTMsy0bT8", "7mEK5wZHpto", "1rn_Clc-MM0", "wbJ_Q1xsDHg", "yUdg7drjrZY", "y-fRFiTrrg4", "arMMF0ISRRM", "NlVu0P1RdHs", "eYSOabR3YP0", "2oqBvTRYcv0", "YdIJW8RTptU", "PXHRYbr3mp4", "RqMWvhvt0DQ", "SFX8FIHFLE4", "8e3RC1L5V_Y", "nk15CT41MFc", "Gu04f6aFuBY", "ecjEM3NJ0lU", "VjaPWC4VPPU", "Gk2ArbsrZwE", "1_iNTFSw4Nc", "bv56Cuq-fyY", "f1NNmiz547U", "Uzoe1RYVjiA", "E56LSFCNdkI", "58-k4F7-AoA", "QP8Kpf1UQwM", "P-h5WSQG1Sw", "wbuPQPu-03Y", "N5AQFYtqx8Q", "xKvlK7OqZso", "s_tkMm5U9aY", "lxDf8uEypJU", "ssP31IenzYA", "LQI8tl8S2PE", "bPd9NnOzx78", "UTB5gAkjevk", "EIhilBpn8Ow", "AtU3EvMzZDY", "n_qKxNcMvtM", "O-groYMqrQw", "Zz8chJwh3S4", "WWe4up63hb4"]);
  const KEY_QUEUE = 'nlm_huberman_queue_v1';
  const KEY_DATA  = 'nlm_huberman_transcripts_v2';
  const KEY_SKIP  = 'nlm_huberman_skipped_v2';
  const KEY_DEFER = 'nlm_huberman_deferred_v2';
  const KEY_AUTO  = 'nlm_huberman_autocapture_v1';
  const KEY_AUTONEXT = 'nlm_huberman_autonext_v1';

  const loadObj = (k) => { try { return JSON.parse(GM_getValue(k, '{}')); } catch { return {}; } };
  const saveObj = (k, o) => GM_setValue(k, JSON.stringify(o));
  const loadArr = (k) => { try { const a = JSON.parse(GM_getValue(k, '[]')); return Array.isArray(a) ? a : []; } catch { return []; } };
  const saveArr = (k, a) => GM_setValue(k, JSON.stringify(a));

  let queue = loadArr(KEY_QUEUE);
  let collected = loadObj(KEY_DATA);
  let skipped = loadObj(KEY_SKIP);
  let deferred = loadArr(KEY_DEFER);
  let autoCapture = GM_getValue(KEY_AUTO, true);
  let autoNext = GM_getValue(KEY_AUTONEXT, false);
  let scrolling = false;
  let scrollTimer = null;

  const sleep = (ms) => new Promise(r => setTimeout(r, ms));

  function el(tag, css, text) {
    const node = document.createElement(tag);
    if (css) node.style.cssText = css;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function currentVideoId() {
    return new URLSearchParams(location.search).get('v') || '';
  }

  function isHubermanVideosPage() {
    const p = location.pathname.toLowerCase();
    return (p.includes('@hubermanlab') || p.includes('uc2d2cmwxmovwx7giw1n3lig')) && p.includes('/videos');
  }

  function deferVideo(vid) {
    if (!vid || collected[vid] || skipped[vid]) return;
    deferred = deferred.filter(id => id !== vid);
    deferred.push(vid);
    saveArr(KEY_DEFER, deferred);
  }

  function nextPending(afterId = '') {
    const fresh = queue.filter(q => !collected[q.id] && !skipped[q.id] && !deferred.includes(q.id));
    if (fresh.length) {
      if (afterId) {
        const idx = fresh.findIndex(q => q.id === afterId);
        if (idx >= 0 && idx + 1 < fresh.length) return fresh[idx + 1];
      }
      return fresh[0];
    }
    const defItems = deferred
      .filter(id => !collected[id] && !skipped[id])
      .map(id => queue.find(q => q.id === id))
      .filter(Boolean);
    if (!defItems.length) return null;
    if (afterId) {
      const idx = defItems.findIndex(q => q.id === afterId);
      if (idx >= 0 && idx + 1 < defItems.length) return defItems[idx + 1];
    }
    return defItems[0];
  }

  // --- STEP 1: Scan visible videos on @hubermanlab/videos ---
  function scanChannelVideos() {
    const container = document.querySelector('ytd-browse[page-subtype="channels"] ytd-rich-grid-renderer, ytd-rich-grid-renderer, ytd-two-column-browse-results-renderer') || document;
    const anchors = container.querySelectorAll('a[href*="/watch?v="]');
    const knownInQueue = new Set(queue.map(q => q.id));
    const seenThisScan = new Set();
    let added = 0;
    let seenTotal = 0;
    let seenAlreadyInDb = 0;

    anchors.forEach(a => {
      const href = a.getAttribute('href') || '';
      const m = href.match(/[?&]v=([A-Za-z0-9_-]{11})/);
      if (!m) return;
      const vid = m[1];
      if (seenThisScan.has(vid)) return;
      seenThisScan.add(vid);
      seenTotal++;
      if (EXISTING_IDS.has(vid)) {
        seenAlreadyInDb++;
        return;
      }
      if (knownInQueue.has(vid)) return;
      const card = a.closest('yt-lockup-view-model, ytd-rich-item-renderer, ytd-rich-grid-media') || a;
      const titleEl = card.querySelector('h3, #video-title, [aria-label]');
      const title = (a.getAttribute('title') || titleEl?.textContent || a.textContent || '').replace(/\s+/g, ' ').trim();
      queue.push({ id: vid, ch: 'Huberman Lab', t: (title || vid).slice(0, 120) });
      knownInQueue.add(vid);
      added++;
    });

    if (added > 0) saveArr(KEY_QUEUE, queue);
    return { added, seenTotal, seenAlreadyInDb, queueLen: queue.length };
  }

  // --- STEP 2: Extract FULL transcript from official YouTube 2026 virtualized UI ---
  function findOpenTranscriptPanel() {
    const panels = Array.from(document.querySelectorAll('ytd-engagement-panel-section-list-renderer'));
    for (const p of panels) {
      const tid = (p.getAttribute('target-id') || '').toLowerCase();
      const vis = (p.getAttribute('visibility') || '').toUpperCase();
      const headerTxt = (p.querySelector('#header, ytd-engagement-panel-title-header-renderer')?.textContent || '').toLowerCase();
      const isTr = tid.includes('transcript') || headerTxt.includes('transcription') || headerTxt.includes('transcript');
      if (isTr && (vis === 'ENGAGEMENT_PANEL_VISIBILITY_EXPANDED' || p.offsetParent !== null)) {
        return p;
      }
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
    let best = null;
    let bestDelta = 0;
    for (const c of candidates) {
      const delta = (c.scrollHeight || 0) - (c.clientHeight || 0);
      if (delta > bestDelta && c.clientHeight > 80) {
        best = c;
        bestDelta = delta;
      }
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
      const l = lines[i];
      const low = l.toLowerCase();
      if (low === 'transcription' || low === 'transcript') continue;
      if (low.startsWith('rechercher dans la transcription') || low.startsWith('search in video')) continue;
      if (tsRe.test(l)) {
        currentTs = l;
        continue;
      }
      // Deduplicate by timestamp + text prefix so virtualized re-renders never duplicate
      const key = `${currentTs}|${l.slice(0, 60)}`;
      if (!seenMap.has(key)) {
        seenMap.set(key, l);
      }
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
    await sleep(150);
    harvestVisibleLines(panel, seenMap);

    let samePosCount = 0;
    let step = 0;
    const maxSteps = 250; // enough for 4+ hour podcasts
    while (step < maxSteps && samePosCount < 3) {
      const prevTop = scroller.scrollTop;
      const jump = Math.max(250, Math.floor(scroller.clientHeight * 0.75));
      scroller.scrollTop = prevTop + jump;
      await sleep(90);
      harvestVisibleLines(panel, seenMap);
      if (Math.abs(scroller.scrollTop - prevTop) < 5) {
        samePosCount++;
      } else {
        samePosCount = 0;
      }
      step++;
      if (step % 10 === 0 && statusEl) {
        const w = Array.from(seenMap.values()).join(' ').split(/\s+/).length;
        statusEl.textContent = `Lecture complète… ${w} mots (scroll ${step})`;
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

  async function captureCurrent(statusEl) {
    const vid = currentVideoId();
    if (!vid) {
      statusEl.textContent = 'Ouvrez une vidéo de la file avec "Suivante →".';
      return false;
    }
    statusEl.textContent = 'Ouverture du panneau Transcription…';

    let panel = findOpenTranscriptPanel();
    if (!panel) {
      const expand = document.querySelector('#expand, tp-yt-paper-button#expand, #description-inline-expander #expand');
      if (expand && expand.offsetParent !== null) {
        expand.click();
        await sleep(700);
      }
      let btn = findTranscriptButton();
      if (!btn) {
        await sleep(1000);
        btn = findTranscriptButton();
      }
      if (!btn) {
        deferVideo(vid);
        statusEl.textContent = '⚠ Sans transcription (repoussée en fin de file).';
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
      deferVideo(vid);
      statusEl.textContent = '⚠ Transcription vide (repoussée en fin de file).';
      return false;
    }

    const title = (document.querySelector('h1.ytd-watch-metadata yt-formatted-string, h1.title')?.textContent || document.title || '').trim();
    const words = text.split(/\s+/).filter(Boolean).length;
    collected[vid] = { youtube_id: vid, channel: 'Huberman Lab', title, text, words, captured_at: new Date().toISOString() };
    saveObj(KEY_DATA, collected);
    statusEl.textContent = `✓ Capturée (complète) : ${words} mots (${vid}).`;
    renderUI();
    return true;
  }

  function exportJson() {
    const payload = {
      channel: 'Huberman Lab',
      exported_at: new Date().toISOString(),
      queue_count: queue.length,
      collected_count: Object.keys(collected).length,
      skipped_count: Object.keys(skipped).length,
      queue,
      transcripts: collected,
      skipped
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    const ts = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 12);
    a.href = URL.createObjectURL(blob);
    a.download = `huberman_transcripts_${ts}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  // --- Build Floating Panel (Trusted Types safe pure DOM) ---
  const panel = el('div', [
    'position:fixed', 'bottom:16px', 'left:16px', 'z-index:2147483647',
    'background:#0f172a', 'color:#f8fafc', 'border:1px solid #334155',
    'border-radius:10px', 'padding:12px 14px', 'width:345px',
    'font-family:system-ui,sans-serif', 'font-size:13px',
    'box-shadow:0 10px 25px rgba(0,0,0,0.45)'
  ].join(';'));

  const headerRow = el('div', 'display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;');
  headerRow.appendChild(el('strong', 'font-size:13px;color:#38bdf8;', 'Huberman Lab — Pipeline'));
  const countsEl = el('span', 'font-size:11px;color:#93c5fd;', '');
  headerRow.appendChild(countsEl);

  const infoEl = el('div', 'font-size:11px;color:#94a3b8;margin-bottom:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;', '');
  const statusEl = el('div', 'font-size:12px;color:#fcd34d;margin-bottom:10px;min-height:18px;', 'Prêt.');

  // Step 1 section (Channel Collector)
  const step1Box = el('div', 'margin-bottom:8px;padding-bottom:8px;border-bottom:1px solid #1e293b;');
  const s1Row = el('div', 'display:flex;gap:6px;margin-bottom:6px;');
  const btnOpenChan = el('button', 'flex:1;padding:6px 8px;border:none;border-radius:6px;background:#0284c7;color:#fff;font-weight:600;cursor:pointer;font-size:12px;', '1. Ouvrir @hubermanlab');
  const btnScroll = el('button', 'flex:1;padding:6px 8px;border:none;border-radius:6px;background:#d97706;color:#fff;font-weight:600;cursor:pointer;font-size:12px;', 'Auto-scroll');
  s1Row.appendChild(btnOpenChan);
  s1Row.appendChild(btnScroll);
  const btnScan = el('button', 'width:100%;padding:6px 8px;border:1px solid #38bdf8;border-radius:6px;background:#1e293b;color:#e0f2fe;font-weight:600;cursor:pointer;font-size:12px;', 'Scanner les nouvelles vidéos visibles');
  step1Box.appendChild(s1Row);
  step1Box.appendChild(btnScan);

  // Step 2 section (Transcript Capture)
  const btnCapNext = el('button', 'width:100%;padding:8px 10px;margin-bottom:6px;border:none;border-radius:6px;background:#059669;color:#fff;font-weight:700;cursor:pointer;font-size:13px;', '⚡ Capturer & Suivante →');

  const row1 = el('div', 'display:flex;gap:6px;margin-bottom:6px;');
  const btnCapture = el('button', 'flex:1;padding:6px 8px;border:none;border-radius:6px;background:#10b981;color:#fff;font-weight:600;cursor:pointer;', 'Capturer');
  const btnNext = el('button', 'flex:1;padding:6px 8px;border:none;border-radius:6px;background:#2563eb;color:#fff;font-weight:600;cursor:pointer;', 'Suivante →');
  row1.appendChild(btnCapture);
  row1.appendChild(btnNext);

  const row2 = el('div', 'display:flex;gap:6px;margin-bottom:8px;');
  const btnSkip = el('button', 'flex:1;padding:5px 8px;border:1px solid #475569;border-radius:6px;background:#1e293b;color:#cbd5e1;cursor:pointer;', 'Ignorer');
  const btnExport = el('button', 'flex:1;padding:5px 8px;border:none;border-radius:6px;background:#7c3aed;color:#fff;font-weight:600;cursor:pointer;', 'Exporter JSON');
  row2.appendChild(btnSkip);
  row2.appendChild(btnExport);

  const autoLabel = el('label', 'display:flex;align-items:center;gap:6px;font-size:11px;color:#cbd5e1;cursor:pointer;margin-bottom:4px;');
  const autoCheck = document.createElement('input');
  autoCheck.type = 'checkbox';
  autoCheck.checked = !!autoCapture;
  autoLabel.appendChild(autoCheck);
  autoLabel.appendChild(document.createTextNode("Auto-capturer à l'ouverture d'une vidéo"));

  const autoNextLabel = el('label', 'display:flex;align-items:center;gap:6px;font-size:11px;color:#86efac;cursor:pointer;');
  const autoNextCheck = document.createElement('input');
  autoNextCheck.type = 'checkbox';
  autoNextCheck.checked = !!autoNext;
  autoNextLabel.appendChild(autoNextCheck);
  autoNextLabel.appendChild(document.createTextNode('Auto-passer à "Suivante →" après capture (3-6s)'));

  panel.appendChild(headerRow);
  panel.appendChild(infoEl);
  panel.appendChild(statusEl);
  panel.appendChild(step1Box);
  panel.appendChild(btnCapNext);
  panel.appendChild(row1);
  panel.appendChild(row2);
  panel.appendChild(autoLabel);
  panel.appendChild(autoNextLabel);
  document.body.appendChild(panel);

  function goNext(afterId) {
    const nxt = nextPending(afterId);
    if (!nxt) {
      statusEl.textContent = '🎉 File terminée ! Cliquez "Exporter JSON".';
      return;
    }
    location.href = `https://www.youtube.com/watch?v=${nxt.id}`;
  }

  function renderUI() {
    const done = Object.keys(collected).length;
    const sk = Object.keys(skipped).length;
    const rem = queue.filter(q => !collected[q.id] && !skipped[q.id]).length;
    countsEl.textContent = `File:${queue.length} | ✓${done} | reste ${rem}`;
    const vid = currentVideoId();
    if (isHubermanVideosPage()) {
      infoEl.textContent = `Page chaîne Huberman (${EXISTING_IDS.size} déjà en base)`;
    } else if (vid) {
      const item = queue.find(q => q.id === vid);
      infoEl.textContent = item ? item.t : `Vidéo (${vid})`;
    } else {
      infoEl.textContent = `${EXISTING_IDS.size} vidéos Huberman déjà en base`;
    }
  }

  btnOpenChan.addEventListener('click', () => {
    location.href = 'https://www.youtube.com/@hubermanlab/videos';
  });

  btnScroll.addEventListener('click', () => {
    scrolling = !scrolling;
    btnScroll.textContent = scrolling ? '⏸ Pause scroll' : 'Auto-scroll';
    btnScroll.style.background = scrolling ? '#dc2626' : '#d97706';
    if (scrolling) {
      scrollTimer = setInterval(() => {
        window.scrollBy(0, 1200);
        const r = scanChannelVideos();
        statusEl.textContent = `Scroll actif : ${r.queueLen} nouvelles trouvées (${r.seenAlreadyInDb} déjà en base).`;
        renderUI();
        if (r.seenAlreadyInDb >= 10) {
          scrolling = false;
          clearInterval(scrollTimer);
          btnScroll.textContent = 'Auto-scroll';
          btnScroll.style.background = '#d97706';
          statusEl.textContent = `✓ Jonction atteinte (${r.seenAlreadyInDb} connues) ! ${r.queueLen} nouvelles prêtes → cliquez "Suivante →".`;
        }
      }, 1200);
    } else if (scrollTimer) {
      clearInterval(scrollTimer);
    }
  });

  btnScan.addEventListener('click', () => {
    const r = scanChannelVideos();
    statusEl.textContent = `Scan : +${r.added} ajoutées (${r.queueLen} nouvelles en file, ${r.seenAlreadyInDb} déjà en base).`;
    renderUI();
  });

  btnCapNext.addEventListener('click', async () => {
    const vid = currentVideoId();
    if (vid && collected[vid]) {
      goNext(vid);
      return;
    }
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
      renderUI();
    }
    goNext(vid);
  });
  btnExport.addEventListener('click', exportJson);
  autoCheck.addEventListener('change', (e) => {
    autoCapture = e.target.checked;
    GM_setValue(KEY_AUTO, autoCapture);
  });
  autoNextCheck.addEventListener('change', (e) => {
    autoNext = e.target.checked;
    GM_setValue(KEY_AUTONEXT, autoNext);
  });

  let lastVid = '';
  async function onNavigate() {
    renderUI();
    if (isHubermanVideosPage()) {
      const r = scanChannelVideos();
      if (r.added > 0) {
        statusEl.textContent = `${r.queueLen} nouvelles vidéos détectées (${r.seenAlreadyInDb} déjà en base).`;
        renderUI();
      }
      return;
    }
    const vid = currentVideoId();
    if (!vid || vid === lastVid) return;
    lastVid = vid;
    const inQueue = queue.some(q => q.id === vid);
    if (inQueue && collected[vid]) {
      statusEl.textContent = `Déjà capturée (${collected[vid].words} mots). Cliquez "Suivante →".`;
      return;
    }
    if (inQueue && autoCapture) {
      await sleep(2200);
      if (currentVideoId() === vid) {
        await captureCurrent(statusEl);
        if (autoNext && currentVideoId() === vid) {
          const waitMs = 3000 + Math.floor(Math.random() * 3000);
          statusEl.textContent += ` → Suivante dans ${Math.round(waitMs / 1000)}s…`;
          await sleep(waitMs);
          if (autoNext && currentVideoId() === vid) goNext(vid);
        }
      }
    }
  }

  window.addEventListener('yt-navigate-finish', onNavigate);
  setInterval(onNavigate, 1500);
  renderUI();
  onNavigate();
})();

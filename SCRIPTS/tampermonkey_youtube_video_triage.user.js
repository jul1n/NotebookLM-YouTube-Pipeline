// ==UserScript==
// @name         NotebookLM Pipeline - Triage & Vérification Vidéos (Shorts / Sous-titres)
// @namespace    notebooklm-pipeline-v15
// @version      1.0.0
// @description  Diagnostique instantanément la durée (Short <60s) et les pistes de sous-titres FR/EN de la vidéo ouverte, et exporte video_triage.json pour `python SCRIPTS/pipeline_core.py apply-video-triage --file video_triage.json`.
// @match        https://www.youtube.com/watch*
// @match        https://www.youtube.com/shorts/*
// @grant        GM_getValue
// @grant        GM_setValue
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const STORAGE_KEY = 'nlm_video_triage_decisions_v1';
  const VID_RE = /^[A-Za-z0-9_-]{11}$/;

  function loadMap() {
    try { return JSON.parse(GM_getValue(STORAGE_KEY, '{}')); }
    catch { return {}; }
  }
  function saveMap(m) { GM_setValue(STORAGE_KEY, JSON.stringify(m)); }

  function currentVideoId() {
    const qm = location.search.match(/[?&]v=([A-Za-z0-9_-]{11})/);
    if (qm) return qm[1];
    const sm = location.pathname.match(/^\/shorts\/([A-Za-z0-9_-]{11})/);
    return sm ? sm[1] : null;
  }

  function inspectCurrentVideo() {
    const vid = currentVideoId();
    if (!vid || !VID_RE.test(vid)) return null;
    const isShortsUrl = location.pathname.startsWith('/shorts/');
    let durationSec = null;
    let title = document.title.replace(/\s*-\s*YouTube$/, '').trim();
    let langs = [];

    try {
      const pr = window.ytInitialPlayerResponse;
      if (pr?.videoDetails?.videoId === vid) {
        if (pr.videoDetails.lengthSeconds) durationSec = parseInt(pr.videoDetails.lengthSeconds, 10);
        if (pr.videoDetails.title) title = pr.videoDetails.title;
        const tracks = pr.captions?.playerCaptionsTracklistRenderer?.captionTracks || [];
        langs = tracks.map((t) => t.languageCode).filter(Boolean);
      }
    } catch {}

    if (durationSec === null) {
      const v = document.querySelector('video');
      if (v && Number.isFinite(v.duration) && v.duration > 0) {
        durationSec = Math.round(v.duration);
      }
    }

    const isShort = isShortsUrl || (durationSec !== null && durationSec > 0 && durationSec < 60);
    const hasFrEn = langs.some((l) => /^(fr|en)(-|$)/i.test(l));
    return { youtube_id: vid, title, durationSec, isShort, langs, hasFrEn };
  }

  function fmtDur(sec) {
    if (sec === null || Number.isNaN(sec)) return 'inconnue';
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return m > 0 ? `${m}m ${String(s).padStart(2, '0')}s` : `${s}s`;
  }

  function downloadJson(map) {
    const decisions = Object.values(map);
    const blob = new Blob([JSON.stringify({ decisions }, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'video_triage.json';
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
    const info = inspectCurrentVideo();
    let box = document.getElementById('nlm-video-triage');
    if (!info) {
      if (box) box.remove();
      return;
    }
    if (!box) {
      box = document.createElement('div');
      box.id = 'nlm-video-triage';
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
        maxWidth: '340px',
      });
      document.body.appendChild(box);
    }

    const map = loadMap();
    const count = Object.keys(map).length;
    const existing = map[info.youtube_id];

    box.replaceChildren();

    const title = document.createElement('div');
    title.style.fontWeight = '600';
    title.style.marginBottom = '4px';
    title.textContent = `NotebookLM Triage — ${count} exclues`;
    box.appendChild(title);

    const diag = document.createElement('div');
    diag.style.marginBottom = '6px';
    diag.style.color = info.isShort || !info.hasFrEn ? '#fca5a5' : '#86efac';
    const subTxt = info.langs.length ? info.langs.join(', ') : 'aucun détecté';
    diag.textContent = `ID: ${info.youtube_id} | Durée: ${fmtDur(info.durationSec)}${info.isShort ? ' (SHORT)' : ''} | Subs: ${subTxt}`;
    box.appendChild(diag);

    if (existing) {
      const tag = document.createElement('div');
      tag.style.color = '#fde047';
      tag.style.marginBottom = '4px';
      tag.textContent = `Marquée : ${existing.status}`;
      box.appendChild(tag);
    }

    const record = (status) => {
      const m = loadMap();
      m[info.youtube_id] = { youtube_id: info.youtube_id, status, title: info.title, duration: info.durationSec };
      saveMap(m);
      renderWidget();
    };

    box.appendChild(makeBtn('Exclure Short', '#dc2626', () => record('SKIPPED_SHORT')));
    box.appendChild(makeBtn('Exclure Musique', '#b45309', () => record('SKIPPED_MUSIC')));
    box.appendChild(makeBtn('Sans sous-titres', '#475569', () => record('SKIPPED_NO_SUBS')));

    if (count > 0) {
      box.appendChild(makeBtn(`Exporter JSON (${count})`, '#15803d', () => downloadJson(loadMap())));
      box.appendChild(makeBtn('Vider', '#7f1d1d', () => { saveMap({}); renderWidget(); }));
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

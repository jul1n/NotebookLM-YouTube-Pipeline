// L'imprimerie en 3D. Elle ne fait que montrer l'état calculé par modele.js.
// Deux régimes : la presse libre (le visiteur lance, attrape, règle) et le récit, piloté par le défilement.
import * as T from "./vendor/three.module.min.js";
import { POSTES, ARTICLE, VIDEOS, nettoyer, vttAutomatique, couper } from "./modele.js";

const TITRE = 'Bahnschrift, "Arial Narrow", "Segoe UI", sans-serif', TEXTE = 'Didot, "Bodoni MT", "Times New Roman", serif';
export const ENCRES = [["#0091c8", "#ffffff"], ["#c81e64", "#ffffff"], ["#f2b600", "#141414"]];
const PAPIER = "#f6f3ea", SOL = -0.6, HAUT = 2.1;
const TEINTES = { clair: { fonte: "#23282a", ombre: 0.24, ciel: 2.35, soleil: 1.9 }, sombre: { fonte: "#6f7b80", ombre: 0.5, ciel: 1.7, soleil: 1.7 } };
const borne = (x, a, b) => Math.min(b, Math.max(a, x)), doux = (x) => { x = borne(x, 0, 1); return x * x * (3 - 2 * x); }, mixe = (a, b, t) => a + (b - a) * t;

function toile(l, h) { const c = document.createElement("canvas"); c.width = l; c.height = h; return [c, c.getContext("2d")]; }
function texture(c) { const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; t.anisotropy = 8; return t; }
function ajuster(x, texte, large, taille, police = TITRE, gras = 700) { do x.font = `${gras} ${taille}px ${police}`; while (x.measureText(texte).width > large && --taille > 12); }
const charger = (src) => new Promise((ok) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => ok(null); i.src = src; });
export const duree = (s) => (s < 60 ? `${s} s` : `${Math.round(s / 60)} min`);

/* Une feuille : la vraie page numérisée, et son étiquette */
function dessinerFeuille(x, v, image) {
  const [fond, encre] = ENCRES[v.chaine];
  x.fillStyle = PAPIER; x.fillRect(0, 0, 320, 448);
  if (image) { const e = Math.max(320 / image.width, 336 / image.height); x.save(); x.beginPath(); x.rect(0, 0, 320, 336); x.clip(); x.drawImage(image, (320 - image.width * e) / 2, 0, image.width * e, image.height * e); x.restore(); }
  else { x.fillStyle = "#141414"; x.font = `italic 34px ${TEXTE}`; v.lignes.slice(0, 6).forEach((l, i) => x.fillText(l, 18, 60 + i * 46, 284)); }
  x.fillStyle = fond; x.fillRect(0, 336, 320, 112);
  x.fillStyle = encre; x.textBaseline = "alphabetic"; ajuster(x, v.titre, 292, 37); x.fillText(v.titre, 14, 383);
  x.font = `400 32px ${TITRE}`; x.fillText(duree(v.duree), 14, 430);
  if (v.tampon) { x.save(); x.translate(160, 170); x.rotate(-0.12); x.fillStyle = "#141414"; x.fillRect(-150, -38, 300, 76); x.fillStyle = "#ffd21f"; x.textAlign = "center"; ajuster(x, v.tampon, 280, 46); x.fillText(v.tampon, 0, 16); x.restore(); }
}

export async function creerScene(hote, chaine, { reduit, surFeuille }) {
  const rendu = new T.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
  const images = Object.fromEntries(await Promise.all(VIDEOS.map(async (v) => [v.id, await charger(`images/${v.id}.webp`)])));
  rendu.setPixelRatio(Math.min(devicePixelRatio || 1, 2));
  rendu.shadowMap.enabled = true; rendu.shadowMap.type = T.PCFShadowMap;
  rendu.domElement.setAttribute("aria-hidden", "true");
  const monde = new T.Scene(), libre = new T.Group(), temoin = new T.Group(), camera = new T.PerspectiveCamera(24, 1, 0.5, 140);
  const ciel = new T.HemisphereLight(0xffffff, 0xd4d8d6, 2.3), soleil = new T.DirectionalLight(0xffffff, 1.9);
  soleil.position.set(-5, 14, 8); soleil.castShadow = true; soleil.shadow.mapSize.set(2048, 2048); soleil.shadow.bias = -0.0005; soleil.shadow.normalBias = 0.03;
  Object.assign(soleil.shadow.camera, { left: -11, right: 11, top: 9, bottom: -9, near: 1, far: 34 });
  const sol = new T.Mesh(new T.PlaneGeometry(90, 90), new T.ShadowMaterial({ color: "#101820", opacity: 0.24 }));
  sol.rotation.x = -Math.PI / 2; sol.position.y = SOL; sol.receiveShadow = true;
  monde.add(ciel, soleil, sol, libre, temoin); temoin.visible = false;

  const mat = (color, plus) => new T.MeshLambertMaterial({ color, ...plus });
  const mFonte = mat("#23282a"), mAcier = new T.MeshStandardMaterial({ color: "#c9d0d3", metalness: 0.35, roughness: 0.42 }), mPapier = mat(PAPIER), mAlerte = mat("#ffd21f"), mCopie = mat("#c9c6bd"), mTrait = new T.LineBasicMaterial({ color: "#23282a" });
  const mailles = (g, m, parent) => { const o = new T.Mesh(g, m); o.castShadow = o.receiveShadow = true; parent.add(o); return o; };

  // La bande de papier porte le vrai texte de l'article premier et de l'article XI
  const [cb, xb] = toile(1024, 256);
  xb.fillStyle = PAPIER; xb.fillRect(0, 0, 1024, 256); xb.fillStyle = "#57534a";
  ["La libre communication des pensées et des opinions est un des droits", "les plus précieux de l’Homme : tout Citoyen peut donc parler, écrire,", "imprimer librement, sauf à répondre de l’abus de cette liberté,", "dans les cas déterminés par la Loi."].forEach((l, i) => { xb.font = `36px ${TEXTE}`; xb.fillText(l, 24, 62 + i * 52, 976); });
  const tBande = texture(cb); tBande.wrapS = tBande.wrapT = T.RepeatWrapping; tBande.repeat.set(0.25, 1);
  const mBande = mat("#ffffff", { map: tBande, side: T.DoubleSide }), mRail = mat("#23282a", { side: T.DoubleSide });

  let W = 4, etroit = false, decor = null, visible = true, image = 0, avant = 0, ouverture = reduit ? 1 : 0, sombre = false, tours = 0;
  const lieu = (p, o = new T.Vector3()) => {
    const k = Math.min(4, Math.floor(p)), t = p - k, a = Math.PI * t;
    if (k === 0) return o.set(-W + 2 * W * t, 1.5, -3);
    if (k === 1) return o.set(W + 1.5 * Math.sin(a), 1.5 - 0.75 * t, -1.5 - 1.5 * Math.cos(a));
    if (k === 2) return o.set(W - 2 * W * t, 0.75, 0);
    if (k === 3) return o.set(-W - 1.5 * Math.sin(a), 0.75 - 0.75 * t, 1.5 - 1.5 * Math.cos(a));
    return o.set(-W + 2 * W * t, 0, 3);
  };
  function bande(z0, z1, haut, bas, m) {
    const pos = [], uv = [], idx = [], N = 170, a = new T.Vector3(), b = new T.Vector3(), d = new T.Vector3();
    let long = 0;
    for (let i = 0; i <= N; i++) {
      const p = (i / N) * POSTES.fin; lieu(p, a); lieu(Math.min(p + 0.004, 4.999), b);
      const dx = b.x - a.x, dz = b.z - a.z, n = Math.hypot(dx, dz) || 1, nx = -dz / n, nz = dx / n;
      if (i) long += Math.hypot(a.x - d.x, a.z - d.z);
      d.copy(a);
      for (const [l, y] of [[z0, haut], [z1, haut], [z1, bas], [z0, bas]]) { pos.push(a.x + nx * l, a.y + y, a.z + nz * l); uv.push(long, l < (z0 + z1) / 2 ? 1 : 0); }
      if (i) for (let k = 0; k < 4; k++) { const q = (k + 1) % 4, A = (i - 1) * 4, B = i * 4; idx.push(A + k, A + q, B + q, A + k, B + q, B + k); }
    }
    const g = new T.BufferGeometry();
    g.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); g.setAttribute("uv", new T.Float32BufferAttribute(uv, 2)); g.setIndex(idx);
    const plat = g.toNonIndexed(); plat.computeVertexNormals(); g.dispose();
    const o = mailles(plat, m, decor); o.userData.n = plat.attributes.position.count;
    return o;
  }

  const faces = new Set();
  function plaque(parent, x, y, z, l = 2) {
    const [c, ctx] = toile(512, 128), t = texture(c), o = new T.Mesh(new T.PlaneGeometry(l, l / 4), new T.MeshBasicMaterial({ map: t }));
    o.position.set(x, y, z); parent.add(o); faces.add(o);
    let dernier = "";
    return { o, ecrire(texte, fond = "#ffd21f", encre = "#141414") {
      if (dernier === texte + fond) return; dernier = texte + fond;
      ctx.fillStyle = fond; ctx.fillRect(0, 0, 512, 128); ctx.strokeStyle = "#141414"; ctx.lineWidth = 8; ctx.strokeRect(4, 4, 504, 120);
      ctx.fillStyle = encre; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ajuster(ctx, texte, 460, 72); ctx.fillText(texte, 256, 68); t.needsUpdate = true;
    } };
  }

  /* ---- Machines ---- */
  let bandes = [], machines = {}, tambour, rouleaux = [], packsX = [0, 1], fil;
  function machine(p, haut) {
    const g = new T.Group(); lieu(p, g.position); decor.add(g);
    for (const z of [-1.08, 1.08]) {
      const h = g.position.y - SOL + haut; mailles(new T.BoxGeometry(0.5, h, 0.13), mFonte, g).position.set(0, haut - h / 2, z);
      mailles(new T.BoxGeometry(0.95, 0.14, 0.3), mFonte, g).position.set(0, SOL - g.position.y + 0.07, z);
      const axe = mailles(new T.CylinderGeometry(0.17, 0.17, 0.08, 20), mAcier, g); axe.rotation.x = Math.PI / 2; axe.position.set(0, haut - 0.24, z * 1.09);
    }
    for (const [x, r] of [[-0.15, 0.19], [0.2, 0.13]]) { const c = mailles(new T.CylinderGeometry(r, r, 2.04, 28), mAcier, g); c.rotation.x = Math.PI / 2; c.position.set(x, haut - 0.24, 0); rouleaux.push(c); }
    const dessous = mailles(new T.CylinderGeometry(0.2, 0.2, 2.04, 28), mAcier, g); dessous.rotation.x = Math.PI / 2; dessous.position.y = -0.25; rouleaux.push(dessous);
    return { g, s: plaque(g, 0, haut + 0.32, 0.2, etroit ? 2.25 : 2), haut };
  }
  function batir() {
    if (decor) { monde.remove(decor); decor.traverse((o) => { o.geometry?.dispose(); faces.delete(o); }); }
    decor = new T.Group(); monde.add(decor); rouleaux = [];
    chaine.longueurs = [2 * W, 4.8, 2 * W, 4.8, 2 * W];
    bandes = [bande(-0.7, 0.7, 0, -0.03, mBande), bande(-0.86, -0.74, 0.09, -0.2, mRail), bande(0.74, 0.86, 0.09, -0.2, mRail)];
    for (const p of [0.02, 1.25, 1.75, 2.95, 3.5, 4.2]) { const v = lieu(p); mailles(new T.BoxGeometry(0.2, v.y - SOL - 0.1, 0.2), mFonte, decor).position.set(v.x, (v.y + SOL) / 2 - 0.05, v.z); }
    // Bobine de papier vierge au départ
    const bob = mailles(new T.CylinderGeometry(0.62, 0.62, 1.4, 40), mPapier, decor); bob.rotation.x = Math.PI / 2; bob.position.copy(lieu(0)).add(new T.Vector3(-0.25, -0.62, 0)); rouleaux.push(bob);
    const axe = mailles(new T.CylinderGeometry(0.16, 0.16, 1.7, 20), mFonte, decor); axe.rotation.x = Math.PI / 2; axe.position.copy(bob.position);
    machines = { duree: machine(POSTES.duree, 1.85), capture: machine(POSTES.capture, 1.85), nettoyage: machine(POSTES.nettoyage, 2.95) };
    machines.duree.barre = mailles(new T.BoxGeometry(0.08, 0.1, 2.05), mAlerte, machines.duree.g);
    const volet = mailles(new T.BoxGeometry(0.08, 1.5, 2.02), mAlerte, machines.capture.g); machines.capture.volet = volet;
    // Racleur du nettoyage : des lames entre lesquelles passent les lignes
    for (let i = 0; i < 9; i++) mailles(new T.BoxGeometry(0.03, 0.55, 0.05), mAcier, machines.nettoyage.g).position.set(0.05, machines.nettoyage.haut - 0.7, -0.88 + i * 0.22);
    tambour = new T.Group(); tambour.position.set(-W + 0.1, SOL, 1.5); decor.add(tambour);
    mailles(new T.CylinderGeometry(0.78, 0.84, 0.24, 40), mFonte, tambour).position.y = 0.12;
    tambour.signe = plaque(tambour, 0, 1.2, 0.9, 1.6); tambour.disques = [];
    const x = etroit ? 3.75 : 5.7, y = etroit ? 5.1 : 4.05;
    fil = [0, 1].map((r) => { const f = mailles(new T.CylinderGeometry(0.02, 0.02, 2 * x, 6), mFonte, decor); f.rotation.z = Math.PI / 2; f.position.set(0, y - r * 1.75 + 0.02, -5 + r * 0.35); f.visible = !r || etroit; return f; });
    for (const s of [-1, 1]) mailles(new T.BoxGeometry(0.12, y - SOL, 0.12), mFonte, decor).position.set(s * x, (y + SOL) / 2, -5);
    packsX = [-W + 2 * W * (POSTES.fin - 4) + 0.7, W + (etroit ? 1.75 : 2.2)];
  }

  /* ---- Feuilles, lignes et ballots ---- */
  const gFeuille = new T.BoxGeometry(1.2, 1.68, 0.025), gBoite = new T.BoxGeometry(1, 1, 1), gAretes = new T.EdgesGeometry(gBoite);
  const objets = new Map(), copies = [], couches = new Map(), palettes = [];
  const rampe = (o, cle, but, k) => { const e = but - o[cle]; if (Math.abs(e) < 0.002) { o[cle] = but; return false; } o[cle] += e * k; return true; };
  function feuille(v, parent) {
    const [c, x] = toile(320, 448), t = texture(c); dessinerFeuille(x, v, images[v.id]);
    const m = mailles(gFeuille, [mPapier, mPapier, mPapier, mPapier, mat("#ffffff", { map: t }), mPapier], parent);
    return { m, x, t };
  }
  function objet(v) {
    let o = objets.get(v.id);
    if (o && o.v !== v) { retirer(o); o = null; }
    if (o) return o;
    const g = new T.Group(), f = feuille(v, g); libre.add(g);
    for (const x of [-0.32, 0.32]) mailles(new T.BoxGeometry(0.07, 0.16, 0.09), mAlerte, g).position.set(x, 0.84, 0);
    o = { v, g, ...f, tampon: v.tampon, lignes: null, place: false, leve: 0, s: 1 };
    f.m.userData.id = v.id; objets.set(v.id, o);
    return o;
  }
  function retirer(o) { libre.remove(o.g); if (o.lignes) libre.remove(o.lignes); o.t.dispose(); objets.delete(o.v.id); }

  function deplier(l, parent) {
    const H = 64, [c, x] = toile(568, H * l.length), t = texture(c), g = new T.Group();
    l.forEach((ligne, i) => {
      x.fillStyle = ligne.jetee ? "#d9d5ca" : "#fffdf6"; x.fillRect(0, i * H, 568, H);
      x.fillStyle = ligne.jetee ? "#5d594f" : "#141414"; x.textBaseline = "middle"; ajuster(x, ligne.texte, 540, 46, TEXTE, 400); x.fillText(ligne.texte, 14, i * H + H / 2 + 2);
      const geo = new T.BoxGeometry(2.75, 0.31, 0.07), uv = geo.attributes.uv;
      for (let k = 16; k < 20; k++) uv.setY(k, 1 - (i + (uv.getY(k) > 0.5 ? 0 : 1)) / l.length);
      const cote = ligne.jetee ? mCopie : mPapier, m = mailles(geo, [cote, cote, cote, cote, mat("#ffffff", { map: t }), cote], g);
      m.userData = { jetee: ligne.jetee, rang: i, garde: l.slice(i + 1).filter((z) => !z.jetee).length, total: l.length };
      m.position.y = 0.19; m.position.z = (hasard(i) - 0.5) * 0.05; m.scale.x = 0.4;
    });
    parent.add(g);
    return g;
  }
  const hasard = (n) => { const s = Math.sin(n * 91.7 + 3.3) * 4371.3; return s - Math.floor(s); };
  function jeter(o) {
    for (const m of [...o.lignes.children]) if (m.userData.jetee) {
      const r = hasard(copies.length + m.userData.rang * 3.1 + m.position.y);
      libre.attach(m); copies.push(m);
      Object.assign(m.userData, { vx: (r - 0.62) * 3, vy: 1.6 + r * 2, vz: 2 + hasard(r) * 1.6, rx: -4 - r * 5, rz: (r - 0.5) * 5, lit: SOL + 0.05 + (copies.length % 9) * 0.035 });
    }
    while (copies.length > 44) { const m = copies.shift(); libre.remove(m); m.geometry.dispose(); }
  }

  /* ---- Le témoin : la Déclaration de 1789, dont la place dépend du seul défilement ---- */
  const LIGNES = nettoyer(vttAutomatique(couper(ARTICLE, 34, 5))).lignes, t0 = feuille(VIDEOS[0], temoin), tLignes = deplier(LIGNES, temoin);
  const ballot = new T.Group(); temoin.add(ballot);
  mailles(gBoite, mPapier, ballot).scale.set(1.15, 0.55, 0.95);
  for (const z of [0.36, -0.12]) mailles(gBoite, mat(ENCRES[0][0]), ballot).scale.set(1.17, 0.57, 0.1), (ballot.children.at(-1).position.z = z);
  const etiquette = plaque(temoin, 0, 0, 0, 2.6); etiquette.ecrire("Déclaration · 850 mots", "#ffffff");
  const PAS = [[0, 0.04], [0.1, 0.04], [0.24, 0.34], [0.38, 0.88], [0.48, 1.55], [0.57, 2.4], [0.74, 2.95], [0.85, 3.55], [0.94, 4.4], [1, 4.75]];
  function placerTemoin(q) {
    let i = 1; while (i < PAS.length - 1 && PAS[i][0] < q) i++;
    const [a, pa] = PAS[i - 1], [b, pb] = PAS[i], p = mixe(pa, pb, borne((q - a) / (b - a), 0, 1)), ici = lieu(Math.min(p, POSTES.fin)), face = vue.a * 0.75;
    const ouvre = doux((p - 0.88) / 0.25), serre = doux((p - 3) / 0.4);
    t0.m.visible = ouvre < 0.98; t0.m.position.set(ici.x, ici.y + 0.88, ici.z); t0.m.rotation.y = face; t0.m.scale.set(1 + ouvre * 0.6, 1 - ouvre * 0.95, 1);
    tLignes.visible = ouvre > 0.05 && serre < 0.72; tLignes.position.copy(ici); tLignes.rotation.y = face; tLignes.scale.setScalar(etroit ? 0.85 : 1);
    for (const m of tLignes.children) {
      const u = m.userData, r = hasard(u.rang), chute = Math.max(0, (p - POSTES.nettoyage - 0.07) * 2 - u.rang * 0.03), propre = doux((p - POSTES.nettoyage - 0.12) / 0.3);
      const debout = 0.19 + (u.total - 1 - u.rang) * 0.33 * ouvre;
      m.scale.x = mixe(0.4, 1, ouvre) * (1 - serre * 0.55);
      if (u.jetee) {
        const s = chute * 1.5, y = debout + 1.8 * s - 5.5 * s * s, bas = SOL - ici.y + 0.05 + u.rang * 0.03;
        m.visible = p < 3.3;
        // Une fois tombée, la copie reste au sol pendant que la bande avance
        const recul = p > POSTES.nettoyage ? lieu(POSTES.nettoyage).x - ici.x : 0;
        m.position.set(recul + (r - 0.4) * 1.8 * Math.min(1, s), Math.max(bas, y), 1.7 * Math.min(1, s) + (r - 0.5) * 0.3); m.rotation.set(-Math.min(Math.PI / 2, s * 3), 0, (r - 0.5) * Math.min(1, s));
      } else m.position.y = mixe(debout, 0.19 + u.garde * 0.33, propre) * (1 - serre * 0.5);
    }
    const fin = doux((q - 0.94) / 0.05); ballot.visible = serre > 0.5; ballot.scale.setScalar(doux((serre - 0.5) * 2.2) || 0.01);
    ballot.position.set(ici.x + fin * 1.5, ici.y + 0.32 + Math.sin(fin * Math.PI) * 0.9 - fin * 0.6, ici.z); ballot.rotation.y = face * 0.4;
    etiquette.o.visible = p > 3.45; etiquette.o.position.copy(ballot.position).add(new T.Vector3(0, 0.95, 0));
    return { p, x: ballot.visible && p > 3.4 ? ballot.position.x : ici.x, y: ici.y, z: ici.z, haut: ouvre * (1 - doux((p - POSTES.nettoyage - 0.15) / 0.4)) };
  }

  /* ---- Une image ---- */
  const recit = { q: 0, but: 0 };
  function dessiner(t) {
    image = 0;
    const reel = Math.min(0.1, (t - avant) / 1000 || 0.016), k = reduit ? 1 : 1 - Math.exp(-reel * 9); avant = t;
    const conte = recit.but > 0.03 || recit.q > 0.03;
    if (!reduit && !conte) chaine.avancer(reel);
    let bouge = !reduit && !conte && chaine.active;
    const va = (o, c, b, f = k) => { if (rampe(o, c, b, Math.min(1, f))) bouge = true; };
    if (Math.abs(recit.but - recit.q) > 0.0002) { recit.q += (recit.but - recit.q) * Math.min(1, k * 1.2); bouge = true; } else recit.q = recit.but;
    if (ouverture < 1) { ouverture = Math.min(1, ouverture + reel / 1.5); bouge = true; }
    const deroule = 1 - (1 - ouverture) ** 3;
    for (const b of bandes) b.geometry.setDrawRange(0, Math.floor((b.userData.n * deroule) / 24) * 24);
    const roule = conte ? recit.q * 34 : tours; if (!conte && chaine.active && !chaine.blocage) tours += reel * 4.2;
    tBande.offset.x = -roule * 0.25; for (const r of rouleaux) r.rotation.y = -roule * 1.6;

    const { duree: mD, capture: mC, nettoyage: mN } = machines, b = conte ? null : chaine.blocage;
    [mD, mC, mN].forEach((c, i) => c.g.scale.setScalar(Math.max(0.001, borne(deroule * 3.4 - i * 0.8, 0, 1))));
    va(mD.barre.position, "y", 0.25 + borne(Math.log2(chaine.minDuree / 60) / 5, 0, 1) * 1.05);
    mD.s.ecrire(`Au moins ${chaine.minDuree / 60} min`); mN.s.ecrire("Nettoyer");
    va(mC.volet.position, "y", b ? 0.8 : 2.2); va(mC.volet.scale, "y", b ? 1 : 0.02); mC.volet.visible = mC.volet.scale.y > 0.05;
    mC.s.ecrire(b ? (b.arret ? "Lot arrêté" : `Pause ${Math.max(0, Math.ceil(b.reste))} min`) : "Capturer", b ? "#141414" : "#ffd21f", b ? "#ffd21f" : "#141414");
    const gardees = conte ? [] : chaine.videos.filter((v) => v.garde);
    for (const d of [...tambour.disques]) if (!gardees.some((v) => v.id === d.userData.id)) { tambour.remove(d); tambour.disques.splice(tambour.disques.indexOf(d), 1); }
    gardees.forEach((v, i) => {
      let d = tambour.disques.find((c) => c.userData.id === v.id);
      if (!d) { d = mailles(new T.CylinderGeometry(0.68, 0.68, 0.1, 40), mat(ENCRES[v.chaine][0]), tambour); d.userData.id = v.id; d.position.y = 2.4; tambour.disques.push(d); }
      va(d.position, "y", 0.3 + i * 0.125);
    });
    tambour.signe.ecrire(conte ? "Base" : `Base : ${gardees.length}`); va(tambour.signe.o.position, "y", 0.72 + gardees.length * 0.125);

    libre.visible = !conte; temoin.visible = conte;
    const cible = conte ? placerTemoin(recit.q) : null;
    if (!conte) bouge = libreImage(k, reel, va) || bouge;

    va(vue, "a", vue.ba, k * 0.45); va(vue, "e", vue.be, k * 0.45);
    cadrer(cible); for (const f of faces) f.quaternion.copy(camera.quaternion);
    rendu.render(monde, camera);
    apres?.();
    if (bouge) demander();
  }

  function libreImage(k, reel, va) {
    let bouge = false;
    const file = chaine.videos.filter((v) => v.etat === "file"), parRang = etroit ? 5 : 9, but = new T.Vector3();
    for (const o of [...objets.values()]) if (!chaine.videos.includes(o.v)) retirer(o);
    chaine.videos.forEach((v, n) => {
      const o = objet(v), g = o.g;
      if (o.tampon !== v.tampon) { o.tampon = v.tampon; dessinerFeuille(o.x, v, images[v.id]); o.t.needsUpdate = true; }
      let rx = 0, rz = 0, s = 1;
      const seul = v.etat !== "file" && v.etat !== "route" && v.etat !== "requete";
      if (v.etat === "file") {
        const i = file.indexOf(v), rang = Math.floor(i / parRang), nb = Math.min(parRang, file.length - rang * parRang), ecart = etroit ? 1.42 : Math.min(1.34, 11 / nb), f = fil[rang];
        but.set(((i % parRang) - (nb - 1) / 2) * ecart, f.position.y - 0.86, f.position.z + 0.04);
        const court = v.duree < chaine.minDuree, vise = survol === v.id ? 1 : 0;
        rz = court ? 0.2 : 0; if (court) but.y -= 0.16;
        if (Math.abs(vise - o.leve) > 0.01) { o.leve += (vise - o.leve) * k; bouge = true; } else o.leve = vise;
        but.z += o.leve * 0.7; rx = -o.leve * 0.08;
        if (tenu?.id === v.id && tenu.pos) { but.copy(tenu.pos); rz = -0.08; }
        if (!o.place) { g.position.copy(but); if (!reduit) { g.position.y += 1.8 + n * 0.5; g.rotation.z = (n % 2 ? 1 : -1) * 0.5; } o.place = true; }
      } else if (v.etat === "courte" || v.etat === "tard") {
        const place = chaine.videos.filter((x) => x.etat === v.etat).indexOf(v), x = lieu(v.etat === "courte" ? POSTES.duree : POSTES.capture).x;
        but.set(v.etat === "courte" ? x + 0.7 + place * 0.55 : x - 1.6, SOL + 0.6 + place * 0.05, -1.5 + place * 0.1); rx = -0.7; rz = 0.1 - place * 0.12;
      } else { lieu(Math.min(v.p, POSTES.fin), but); but.y += 0.88 + (v.etat === "requete" ? Math.abs(Math.sin(v.t * 11)) * 0.06 : 0); s = v.nettoye ? 0.001 : 1; }
      const f = v.etat === "file" || seul ? k * 0.75 : k;
      va(g.position, "x", but.x, f); va(g.position, "y", but.y, f); va(g.position, "z", but.z, f);
      va(g.rotation, "x", rx); va(g.rotation, "z", rz, k * 0.6); g.rotation.y = seul ? 0 : vue.a * 0.7; va(o, "s", s); g.scale.setScalar(o.s); g.visible = o.s > 0.02;

      if (v.nettoye && v.etat !== "pack") {
        if (!o.lignes) o.lignes = deplier(v.nettoye.lignes, libre);
        const serre = borne((v.p - 3.1) / 0.35, 0, 1);
        lieu(v.p, o.lignes.position); o.lignes.rotation.y = vue.a * 0.75; o.lignes.scale.setScalar(etroit ? 0.82 : 1);
        if (v.propre && !o.jete) { o.jete = true; o.lignes.updateMatrixWorld(true); jeter(o); }
        for (const m of o.lignes.children) { const u = m.userData; va(m.position, "y", 0.19 + (v.propre ? u.garde : u.total - 1 - u.rang) * 0.33 * (1 - serre * 0.6)); va(m.scale, "x", 1 - serre * 0.55); }
      } else if (o.lignes) { libre.remove(o.lignes); o.lignes.traverse((m) => m.geometry?.dispose()); o.lignes = null; }
    });

    if (!chaine.videos.some((v) => v.propre)) while (copies.length) libre.remove(copies.pop());
    for (const m of copies) {
      const u = m.userData; if (u.pose) continue;
      u.vy -= 13 * reel; m.position.x += u.vx * reel; m.position.y += u.vy * reel; m.position.z = Math.min(1.85, m.position.z + u.vz * reel);
      m.rotation.x += u.rx * reel; m.rotation.z += u.rz * reel; bouge = true;
      if (m.position.y <= u.lit) { m.position.y = u.lit; m.rotation.set(-Math.PI / 2, 0, m.rotation.z % 0.5); u.pose = true; }
    }

    // Packs : chaque couche a l'épaisseur de ses mots, le cadre a la hauteur de la limite
    const n = chaine.packs.length, ecart = Math.min(etroit ? 1.35 : 1.6, (packsX[1] - packsX[0]) / Math.max(1, n)), taille = Math.min(1.2, ecart * 0.84), vues = new Set();
    while (palettes.length < n) { const g = new T.Group(), v = new T.LineSegments(gAretes, mTrait), socle = mailles(gBoite, mFonte, g); g.add(v); libre.add(g); g.scale.setScalar(0.01); g.position.set(packsX[1], SOL, 3); palettes.push({ g, v, socle, s: plaque(g, 0, 0, 0, 1.2) }); }
    palettes.forEach((c, i) => {
      va(c.g.scale, "x", i < n ? 1 : 0.001); c.g.scale.y = c.g.scale.z = c.g.scale.x; c.g.visible = c.g.scale.x > 0.02;
      if (i >= n) return;
      va(c.g.position, "x", packsX[0] + taille / 2 + i * ecart);
      c.v.scale.set(taille, HAUT, 1.1); c.v.position.y = 0.12 + HAUT / 2; c.socle.scale.set(taille + 0.08, 0.12, 1.2); c.socle.position.y = 0.06;
      c.s.o.scale.setScalar(taille / 1.2); c.s.o.position.set(0, HAUT + 0.36, 0.3); c.s.ecrire(`Pack ${i + 1}`, "#ffffff");
      let y = 0.13;
      chaine.packs[i].parts.forEach((part) => {
        const cle = `${part.id}/${chaine.packs.slice(0, i).filter((p) => p.parts.some((q) => q.id === part.id)).length}`, h = Math.max(0.025, (part.mots / chaine.limite) * HAUT);
        vues.add(cle);
        let m = couches.get(cle);
        if (!m) {
          const cote = mat(ENCRES[part.chaine][0]); m = mailles(gBoite, [cote, cote, mPapier, mPapier, cote, cote], libre); couches.set(cle, m);
          const d = lieu(POSTES.fin); m.position.set(d.x, 0.5, 3); m.scale.set(0.8, 0.2, 0.5); m.userData.vol = 1;
        }
        va(m.userData, "vol", 0, k * 0.8);
        va(m.position, "x", c.g.position.x, k * 0.9); va(m.position, "y", SOL + y + h / 2 + (m.userData.vol > 0.05 ? m.userData.vol * 2.6 : 0), k * 1.1); m.position.z = 3;
        va(m.scale, "x", taille * 0.9); va(m.scale, "y", Math.max(0.02, h - 0.025)); va(m.scale, "z", 0.98);
        y += h;
      });
    });
    for (const [cle, m] of couches) if (!vues.has(cle)) { libre.remove(m); couches.delete(cle); }
    return bouge;
  }
  let apres = null;
  const demander = () => { if (!image && visible && !document.hidden) image = requestAnimationFrame(dessiner); };

  /* ---- Cadrage : l'atelier entier dans la zone libre, ou gros plan sur le témoin ---- */
  const vue = reduit ? { a: 0.2, e: 0.62, ba: 0.2, be: 0.62 } : { a: 0.95, e: 0.45, ba: 0.2, be: 0.62 }, centre = new T.Vector3(0, 1.45, -0.6), pt = new T.Vector3(), dir = new T.Vector3(), vise = new T.Vector3(), large = new T.Vector3();
  let coins = [], marges = { haut: 0, bas: 0, cote: 0 };
  function cadrer(cible) {
    const l = hote.clientWidth, h = hote.clientHeight, utile = Math.max(120, h - marges.haut - marges.bas), mx = (l - 2 * marges.cote) / l, my = (utile / h) * 0.98;
    camera.clearViewOffset();
    const oriente = (e) => dir.set(Math.sin(vue.a) * Math.cos(e), Math.sin(e), Math.cos(vue.a) * Math.cos(e));
    oriente(vue.e);
    let min = 5, max = 90;
    for (let i = 0; i < 14; i++) {
      const d = (min + max) / 2; camera.position.copy(centre).addScaledVector(dir, d); camera.lookAt(centre); camera.updateMatrixWorld();
      coins.every((c) => { pt.copy(c).project(camera); return Math.abs(pt.x) < mx && Math.abs(pt.y) < my; }) ? (max = d) : (min = d);
    }
    large.copy(centre).addScaledVector(dir, max);
    const s = cible ? doux((recit.q - 0.03) / 0.09) : 0;
    camera.position.copy(large); vise.copy(centre);
    if (s) {
      pt.set(cible.x, cible.y + (etroit ? 0.4 : 1) + cible.haut * 0.85, cible.z); vise.lerp(pt, s);
      oriente(vue.e * 0.72); camera.position.lerp(pt.addScaledVector(dir, Math.max(9.5 + cible.haut * 3.2, 3.9 / (0.425 * camera.aspect))), s);
    }
    camera.lookAt(vise); camera.setViewOffset(l, h, 0, (-(marges.haut - marges.bas) / 2) * (1 - s), l, h); camera.updateMatrixWorld();
  }
  function disposer() {
    const l = hote.clientWidth, h = hote.clientHeight; if (!l || !h) return;
    const r = (l - 2 * marges.cote) / Math.max(120, h - marges.haut - marges.bas), e = r < 1.25, w = e ? 2.6 : borne(1.3 + r * 1.55, 3.7, 5);
    if (!decor || e !== etroit || Math.abs(w - W) > 0.15) { etroit = e; W = w; batir(); teindre(); }
    const x = W + 2.25, X = e ? 3.75 : 5.7, Y = e ? 5.2 : 4.15;
    coins = [[-x, 0, 1.5], [x, 1, -1.5], [x, 0, 3.6], [-W, -0.2, 3.8], [W, SOL, 3.7], [-X, Y, -5], [X, Y, -5]].map((c) => new T.Vector3(...c));
    camera.aspect = l / h; camera.updateProjectionMatrix(); rendu.setSize(l, h, false); demander();
  }
  function teindre() {
    const p = TEINTES[sombre ? "sombre" : "clair"];
    mFonte.color.set(p.fonte); mRail.color.set(p.fonte); mTrait.color.set(p.fonte); sol.material.opacity = p.ombre; ciel.intensity = p.ciel; soleil.intensity = p.soleil; demander();
  }

  /* ---- Souris et doigt : décrocher une feuille, ou tourner autour de la presse ---- */
  let survol = null, tenu = null, tour = null;
  const rayon = new T.Raycaster(), point = new T.Vector2(), plan = new T.Plane();
  const viser = (e) => {
    const r = hote.getBoundingClientRect(); point.set(((e.clientX - r.left) / r.width) * 2 - 1, 1 - ((e.clientY - r.top) / r.height) * 2);
    rayon.setFromCamera(point, camera); if (!libre.visible) return;
    return rayon.intersectObjects([...objets.values()].filter((o) => o.v.etat === "file").map((o) => o.m), false)[0];
  };
  hote.addEventListener("touchstart", (e) => { if (viser(e.touches[0])) e.preventDefault(); }, { passive: false });
  hote.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    const v = viser(e);
    if (v) { tenu = { id: v.object.userData.id, x: e.clientX, y: e.clientY }; plan.setFromNormalAndCoplanarPoint(camera.getWorldDirection(new T.Vector3()), v.point); }
    else tour = { x: e.clientX, y: e.clientY, a: vue.ba, e: vue.be };
    hote.setPointerCapture(e.pointerId);
  });
  hote.addEventListener("pointermove", (e) => {
    if (tenu) { viser(e); if (tenu.pos || Math.hypot(e.clientX - tenu.x, e.clientY - tenu.y) > 6) { const q = rayon.ray.intersectPlane(plan, new T.Vector3()); if (q) tenu.pos = q; } return demander(); }
    if (tour) { vue.ba = borne(tour.a - (e.clientX - tour.x) * 0.005, -0.9, 0.9); vue.be = borne(tour.e + (e.clientY - tour.y) * 0.004, 0.3, 1.2); return demander(); }
    const id = viser(e)?.object.userData.id ?? null;
    if (id !== survol) { survol = id; hote.style.cursor = id ? "grab" : ""; demander(); }
  });
  const lacher = (e) => {
    if (tenu && e.type === "pointerup" && (!tenu.pos || Math.hypot(e.clientX - tenu.x, e.clientY - tenu.y) > 45)) surFeuille(tenu.id);
    tenu = tour = survol = null; demander();
  };
  hote.addEventListener("pointerup", lacher); hote.addEventListener("pointercancel", lacher);
  hote.addEventListener("pointerleave", () => { if (!tenu) { survol = null; demander(); } });

  new ResizeObserver(disposer).observe(hote);
  new IntersectionObserver(([e]) => { visible = e.isIntersecting; avant = performance.now(); demander(); }).observe(hote);
  document.addEventListener("visibilitychange", () => { avant = performance.now(); demander(); });
  hote.append(rendu.domElement); disposer();
  return {
    demander, recit: (q) => { recit.but = q; demander(); }, marges: (m) => { marges = m; disposer(); },
    theme: (s) => { sombre = s; teindre(); }, apres: (f) => { apres = f; },
    tourner: (a, e = 0) => { vue.ba = borne(vue.ba + a, -0.9, 0.9); vue.be = borne(vue.be + e, 0.3, 1.2); demander(); },
    ecran: (id) => { const o = objets.get(id); if (!o) return null; pt.copy(o.g.position).project(camera); return [(pt.x + 1) / 2, (1 - pt.y) / 2]; },
  };
}

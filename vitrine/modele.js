// Les règles du programme, reprises de SCRIPTS/pipeline_core.py et SCRIPTS/pending_runner.py.
// Aucun affichage ici : la scène et la page lisent l'état de la chaîne.

/* ---- Nettoyage des sous-titres : clean_captions_detailed ---- */
const HORAIRE = String.raw`(?:(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3})`;
const ENTITES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0" };
const entites = (t) => t.replace(/&(?:#(\d+)|#x([\da-f]+)|(\w+));/gi, (tout, d, h, n) => {
  if (n) return ENTITES[n.toLowerCase()] ?? tout;
  const code = d ? +d : parseInt(h, 16);
  return code > 0 && code < 0x110000 ? String.fromCodePoint(code) : tout;
});
const mots = (t) => t.split(/\s+/).filter(Boolean);

function sansBalises(texte) {
  if (!/[<&]/.test(texte)) return texte;
  for (let i = 0; i < 3; i++) texte = entites(texte)
    .replace(/<\/?(?:br|p|div)\b[^>]*>/gi, " ")
    .replace(/<(?:\d+:)?\d{2}:\d{2}[.,]\d{3}>/g, "")
    .replace(/<\/?(?:c(?:\.[\w.-]+)*|v|lang|b|i|u|ruby|rt|font|span)(?:\s[^<>]*)?>/gi, "");
  return texte;
}

export function nettoyer(brut) {
  brut = brut.replace(/\r\n?/g, "\n");
  const bornes = [...brut.matchAll(new RegExp(`^${HORAIRE}\\s*-->\\s*${HORAIRE}[^\\n]*(?:\\n|$)`, "gm"))].map((m) => ({ de: m.index, a: m.index + m[0].length, tete: m[0] }));
  const prefixe = bornes.length ? brut.slice(0, bornes[0].de).trim() : "", premier = Number(prefixe);
  const numerote = /^\d+$/.test(prefixe) && bornes.slice(0, 3).every((b, n) => n + 1 >= bornes.length || brut.slice(b.a, bornes[n + 1].de).trim().split("\n").at(-1) === String(premier + n + 1));
  const blocs = bornes.map((b, n) => {
    const lignes = brut.slice(b.a, bornes[n + 1]?.de ?? brut.length).split("\n");
    if (numerote && n + 1 < bornes.length) {
      while (lignes.length && !lignes.at(-1).trim()) lignes.pop();
      if (lignes.at(-1)?.trim() === String(premier + n + 1)) lignes.pop();
    }
    const [debut, fin] = [...b.tete.matchAll(/(?:(\d{2,}):)?(\d{2}):(\d{2})[.,](\d{3})/g)].map(([, h, m, s, ms]) => +(h || 0) * 3600 + +m * 60 + +s + +ms / 1000);
    return { debut, fin, lignes: lignes.map((l) => ({ texte: mots(sansBalises(l)).join(" "), horodatee: /<(?:\d+:)?\d{2}:\d{2}[.,]\d{3}>/.test(entites(l)) })).filter((l) => l.texte) };
  });

  const colles = (a, b) => a.debut <= b.debut && Math.abs(a.fin - b.debut) <= 0.051;
  const bref = (c) => c.fin - c.debut >= 0 && c.fin - c.debut <= 0.051;
  const reportee = (i) => {
    if (!i) return false;
    const a = blocs[i - 1], c = blocs[i];
    return colles(a, c) && a.lignes.length > 0 && c.lignes.length >= 2 && !c.lignes[0].horodatee && a.lignes.at(-1).texte === c.lignes[0].texte;
  };
  const cliche = (i) => {
    if (!(i > 0 && i < blocs.length - 1)) return false;
    const a = blocs[i - 1], c = blocs[i];
    return c.lignes.length === 1 && !c.lignes[0].horodatee && bref(c) && a.lignes.length > 0 && colles(a, c) && colles(c, blocs[i + 1]) && reportee(i + 1) && c.lignes[0].texte === a.lignes.at(-1).texte;
  };
  const ancres = blocs.filter((c, i) => reportee(i) && c.lignes.slice(1).some((l) => l.horodatee)).length;
  const cliches = new Set(blocs.filter((_, i) => cliche(i)).map((c) => c.lignes[0].texte));
  const roulant = (ancres >= 2 || cliches.size >= 3) && !blocs.some((c, i) => i && c.debut < blocs[i - 1].debut);

  const sortie = [], vues = [];
  let avant = [], finAvant = -1;
  blocs.forEach((c, i) => {
    let garde = c.lignes, jetees = 0;
    if (roulant && reportee(i)) { garde = garde.slice(1); jetees = 1; }
    else if (roulant && cliche(i)) { garde = []; jetees = 1; }
    else if (roulant && i === blocs.length - 1 && i > 0 && garde.length === 1 && !garde[0].horodatee && bref(c) && blocs[i - 1].lignes.length && colles(blocs[i - 1], c) && garde[0].texte === blocs[i - 1].lignes.at(-1).texte) { garde = []; jetees = 1; }
    c.lignes.forEach((l, k) => vues.push({ texte: l.texte, jetee: k < jetees }));
    const m = garde.flatMap((l) => mots(l.texte));
    let commun = 0;
    if (c.debut < finAvant) for (let n = Math.min(avant.length, m.length); n > 0; n--) if (avant.slice(-n).join(" ") === m.slice(0, n).join(" ")) { commun = n; break; }
    sortie.push(...m.slice(commun));
    avant = m; finAvant = c.fin;
  });
  return { texte: sortie.join(" "), blocs: blocs.length, lignes: vues, retirees: vues.filter((l) => l.jetee).length, roulant };
}

/* Sous-titres d'exemple. Les automatiques affichent chaque ligne jusqu'à trois fois. */
const horaire = (s) => `00:${String(Math.floor(s / 60)).padStart(2, "0")}:${(s % 60).toFixed(3).padStart(6, "0")}`;
export function vttAutomatique(lignes) {
  let t = 0, avant = "";
  const blocs = lignes.flatMap((ligne, i) => {
    const m = mots(ligne), fin = t + 2.4, pas = 2 / m.length;
    const marquee = m[0] + m.slice(1).map((x, k) => `<${horaire(t + (k + 1) * pas)}><c> ${x}</c>`).join("");
    const out = [`${horaire(t)} --> ${horaire(fin)} align:start position:0%\n${avant || " "}\n${m.length > 1 ? marquee : `${marquee}<${horaire(fin)}>`}`];
    if (i < lignes.length - 1) out.push(`${horaire(fin)} --> ${horaire(fin + 0.01)} align:start position:0%\n${ligne}\n `);
    t = fin + 0.01; avant = ligne;
    return out;
  });
  return `WEBVTT\nKind: captions\nLanguage: fr\n\n${blocs.join("\n\n")}\n`;
}
export const vttHumain = (lignes) => `WEBVTT\n\n${lignes.map((l, i) => `${horaire(i * 3)} --> ${horaire(i * 3 + 2.6)}\n${l}`).join("\n\n")}\n`;

export function couper(phrase, large = 24, max = 5) {
  if (!phrase) return [];
  const out = [""];
  for (const m of mots(phrase)) `${out.at(-1)} ${m}`.trim().length > large && out.at(-1) ? out.push(m) : (out[out.length - 1] = `${out.at(-1)} ${m}`.trim());
  return out.slice(0, max);
}

/* ---- Packs : _write_channel et packs(), sur les nombres de mots ---- */
export function empaqueter(videos, chaines, limite) {
  const packs = [];
  const neuf = () => ({ parts: [], mots: 0 });
  const ecrire = (p, nom) => { packs.push({ nom, mots: p.mots, parts: p.parts }); };
  let courts = neuf(), numero = 1;
  chaines.forEach((chaine, c) => {
    const base = `${c + 1}_${chaine.nom.replace(/[^\p{L}\p{N}_.-]+/gu, "_")}_PACK_`;
    let pack = neuf(), ecrits = 0;
    for (const v of videos.filter((x) => x.chaine === c && x.mots).sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0))) {
      const entete = mots(v.titre).length + 5; // --- VIDEO: titre (date) lien ---
      for (let fait = 0; fait < v.mots;) {
        if (pack.mots + entete >= limite) { ecrire(pack, `${base}${++ecrits}.txt`); pack = neuf(); }
        const fin = Math.min(v.mots, fait + limite - pack.mots - entete);
        pack.parts.push({ id: v.id, chaine: c, mots: fin - fait + entete });
        pack.mots += entete + fin - fait; fait = fin;
      }
    }
    if (!pack.parts.length) return;
    const taille = mots(chaine.nom).length + 3 + pack.mots; // === CHANNEL: nom ===
    if (!ecrits && taille <= limite) {
      if (courts.mots + taille > limite) { ecrire(courts, `00_SHORT_CHANNELS_PACK_${numero++}.txt`); courts = neuf(); }
      courts.parts.push(...pack.parts); courts.mots += taille;
    } else ecrire(pack, `${base}${++ecrits}.txt`);
  });
  if (courts.parts.length) ecrire(courts, `00_SHORT_CHANNELS_PACK_${numero}.txt`);
  return packs;
}

/* adaptive_no_sub_cooldown_hours, pour une chaîne sans historique (taux 0,5) */
export const delaiSansTexte = (age, autresLangues) => (age < 2 ? 24 : age >= 7 && autresLangues ? 720 : 168);
/* rate_limit : 62 minutes, doublées à chaque blocage de suite, 12 heures au plus */
export const minutesDePause = (serie) => Math.min(720, 62 * 2 ** Math.min(serie, 4));

/* ---- Exemples : textes authentiques, lus par des chaînes imaginées ---- */
// Mots comptés sur le texte de Wikisource (voir CREDITS.md). Durées estimées à 150 mots par minute.
export const CHAINES = [{ nom: "Textes de droits" }, { nom: "Lire Zola" }, { nom: "Lire Hugo" }];
const V = (id, chaine, titre, nbMots, date, phrase, plus = {}) => ({ id, chaine, titre, duree: Math.round(nbMots * 0.4), mots: nbMots, date, lignes: couper(phrase, 27, 5), ...plus });
export const ARTICLE = "Les hommes naissent et demeurent libres et égaux en droits. Les distinctions sociales ne peuvent être fondées que sur l’utilité commune.";
export const VIDEOS = [
  V("ddhc", 0, "Déclaration de 1789", 850, "20261218", "Les hommes naissent et demeurent libres et égaux en droits. Les distinctions sociales"),
  V("demain", 2, "Demain, dès l’aube", 104, "20261216", "Demain, dès l’aube, à l’heure où blanchit la campagne,"),
  V("aurore", 1, "J’accuse…!", 4574, "20261211", "la vérité est en marche, et rien ne l’arrêtera. C’est d’aujourd’hui seulement que l’affaire commence"),
  V("gouges", 0, "Droits de la femme, 1791", 933, "20261204", "La Femme naît libre et demeure égale à l’homme en droits."),
  V("magna", 0, "Magna Carta, en latin", 3562, "20261115", "", { langue: "la", age: 40 }),
  V("decret", 0, "Abolition de l’esclavage", 448, "20261108", "l’esclavage est un attentat contre la dignité humaine", { humain: true }),
  V("misere", 2, "La misère, 1849", 3538, "20261020", "je suis de ceux qui pensent et qui affirment qu’on peut détruire la misère."),
  V("paix", 2, "Congrès de la paix, 1849", 2768, "20261002", "Un jour viendra où les armes vous tomberont des mains, à vous aussi !"),
];

/* ---- La chaîne ---- */
// Position p : 0 à 1 première rampe, 1 à 2 virage, 2 à 3 deuxième rampe, 3 à 4 virage, puis dernière rampe.
export const POSTES = { duree: 0.5, capture: 0.93, nettoyage: 2.5, base: 3.5, fin: 4.42 };
const VITESSE = 4.2, REQUETE = 0.55, ATTENTE = 4.2;

export class Chaine {
  constructor(dire) { this.dire = dire; this.minDuree = 60; this.limite = 4000; this.longueurs = [9, 5, 9, 5, 9]; this.vider(); }
  vider() {
    this.videos = VIDEOS.map((v) => ({ ...v, etat: "file", p: 0, t: 0 }));
    this.commandes = []; this.enPause = false; this.blocage = null; this.panne = false; this.serie = 0; this.deSuite = 0; this.version = 0;
    this.calculer();
  }
  calculer() { this.packs = empaqueter(this.videos.filter((v) => v.etat === "pack"), CHAINES, this.limite); this.version++; }
  trouver(id) { return this.videos.find((v) => v.id === id); }
  get enCours() { return this.commandes.length > 0 || this.videos.some((v) => v.etat === "route" || v.etat === "requete"); }
  get active() { return this.enCours && !this.enPause && !this.blocage?.arret; }
  get enFile() { return this.videos.filter((v) => v.etat === "file" && !this.commandes.includes(v.id)); }

  lancer() { this.commandes.push(...this.enFile.map((v) => v.id)); this.enPause = false; }
  envoyer(id) {
    if (this.trouver(id)?.etat !== "file") return false;
    this.commandes = [id, ...this.commandes.filter((x) => x !== id)]; this.enPause = false;
    return true;
  }
  ajouter(phrase) {
    this.videos = this.videos.filter((v) => v.id !== "moi" || v.etat === "route" || v.etat === "requete");
    if (this.trouver("moi")) return false;
    this.videos.push({ ...V("moi", 0, "Votre phrase", mots(phrase).length, "20261225", ""), lignes: couper(phrase), duree: 120 });
    Object.assign(this.videos.at(-1), { etat: "file", p: 0, t: 0 });
    this.calculer();
    return this.envoyer("moi");
  }
  regler(cle, valeur) { this[cle] = valeur; if (cle === "limite") this.calculer(); }

  bloquer() {
    this.panne = true;
    if (!this.enCours) this.lancer();
    this.dire("panne", "Le prochain appel sera refusé avec une erreur HTTP 429.");
  }
  reprendre() { if (this.blocage?.arret) { this.blocage.arret = false; this.dire("panne", `Reprise demandée : le programme attend d’abord la fin des ${this.blocage.minutes} minutes.`); } }

  refuser(v, etat, tampon, message) { v.etat = etat; v.tampon = tampon; this.dire("refus", message); }

  repondre(v) {
    if (this.panne) {
      this.panne = false;
      const minutes = minutesDePause(this.serie++), arret = this.deSuite >= 2;
      if (!arret) this.deSuite++;
      this.blocage = { minutes, reste: minutes, arret, id: v.id };
      this.dire("panne", arret ? `Troisième refus de suite : le lot s’arrête. « ${v.titre} » reste en tête, rien n’est perdu.` : `HTTP 429 : tout s’arrête pendant ${minutes} minutes, puis « ${v.titre} » sera redemandée.`);
      v.t = 0;
      return;
    }
    this.serie = this.deSuite = 0;
    if (v.langue) {
      const h = delaiSansTexte(v.age, true);
      return this.refuser(v, "tard", `ESSAI DANS ${h / 24} J`, `« ${v.titre} » : ERR_NO_EN_FR, ni français ni anglais. Nouvel essai dans ${h / 24} jours.`);
    }
    v.nettoye = nettoyer(v.humain ? vttHumain(v.lignes) : vttAutomatique(v.lignes));
    v.etat = "route"; v.p = POSTES.capture + 0.001;
    this.dire("capture", `« ${v.titre} » : ${v.nettoye.lignes.length} lignes reçues, ${v.humain ? "écrites à la main" : "sous-titres automatiques"}.`);
  }

  avancer(dt) {
    if (this.enPause) return;
    const b = this.blocage;
    if (b && !b.arret) {
      b.reste -= (b.minutes * dt) / ATTENTE;
      if (b.reste <= 0) { this.blocage = null; this.dire("panne", `Pause terminée : on redemande « ${this.trouver(b.id)?.titre} ».`); }
    }
    for (const v of this.videos) {
      if (v.etat === "requete") { if (!this.blocage && (v.t += dt) > REQUETE) this.repondre(v); continue; }
      if (v.etat !== "route" || (this.blocage && v.p < POSTES.capture)) continue;
      const avant = v.p;
      v.p += (VITESSE * dt) / this.longueurs[Math.min(4, Math.floor(v.p))];
      const passe = (poste) => avant < POSTES[poste] && v.p >= POSTES[poste];
      if (passe("duree") && v.duree < this.minDuree) this.refuser(v, "courte", "TROP COURTE", `« ${v.titre} » dure moins de ${this.minDuree / 60} min : écartée (SKIPPED_SHORT).`);
      else if (passe("capture")) { v.p = POSTES.capture; v.etat = "requete"; v.t = 0; }
      else if (passe("nettoyage")) {
        v.propre = true;
        const { retirees: r, lignes } = v.nettoye;
        this.dire("nettoyage", r ? `« ${v.titre} » : ${r} ligne${r > 1 ? "s" : ""} en double retirée${r > 1 ? "s" : ""}, ${lignes.length - r} gardées.` : `« ${v.titre} » : aucune copie prouvée, tout est gardé.`);
      } else if (passe("base")) { v.garde = true; this.dire("base", `« ${v.titre} » : SUCCESS (fr), texte gardé sur l’ordinateur.`); }
      else if (passe("fin")) { v.etat = "pack"; this.calculer(); this.dire("pack", `« ${v.titre} » : rangée. ${this.packs.length} pack${this.packs.length > 1 ? "s" : ""} à déposer dans NotebookLM.`); }
    }
    const libre = !this.videos.some((v) => v.etat === "requete" || (v.etat === "route" && v.p < 1.35));
    if (libre && !this.blocage && this.commandes.length) {
      const v = this.trouver(this.commandes.shift());
      if (v?.etat === "file") { v.etat = "route"; v.p = 0; this.dire("duree", `« ${v.titre} » part sur la bande.`); }
    }
  }
}

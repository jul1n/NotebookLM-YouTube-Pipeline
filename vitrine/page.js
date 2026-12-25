// Interface : elle commande la presse et raconte ce qui s'y passe. La 3D se charge après le texte.
import { Chaine, ARTICLE, couper, minutesDePause, nettoyer, vttAutomatique, vttHumain } from "./modele.js";

const $ = (s) => document.querySelector(s), racine = document.documentElement;
const nombre = new Intl.NumberFormat("fr-FR"), reduit = matchMedia("(prefers-reduced-motion: reduce)").matches;
const TEINTES = ["#0091c8", "#c81e64", "#f2b600"];
const element = (nom, texte) => { const e = document.createElement(nom); if (texte !== undefined) e.textContent = texte; return e; };
let scene = null;

/* ---- Thème ---- */
const theme = $("#theme"), sombre = () => racine.dataset.theme === "sombre";
const montrerTheme = () => { theme.textContent = sombre() ? "Thème clair" : "Thème sombre"; $('meta[name="theme-color"]').content = sombre() ? "#1b1f21" : "#dfe2e1"; scene?.theme(sombre()); };
theme.addEventListener("click", () => {
  if (sombre()) delete racine.dataset.theme; else racine.dataset.theme = "sombre";
  try { localStorage.setItem("nlmpipe-theme", sombre() ? "sombre" : "clair"); } catch { /* le choix vaut pour cette visite */ }
  montrerTheme();
});
montrerTheme();

/* ---- Récit ---- */
const etat = $("#etat"), journal = $("#journal"), DEPART = etat.textContent;
let lignes = 0;
function dire(genre, message) {
  etat.textContent = message;
  if (genre === "duree") return;
  if (!lignes++) journal.textContent = "";
  journal.prepend(element("li", message));
  while (journal.children.length > 6) journal.lastChild.remove();
}
const chaine = new Chaine(dire);

/* ---- Marche de la chaîne, avec ou sans 3D ---- */
let version = -1, signe = "", boucle = 0, avant = 0;
function rafraichir() {
  const arret = chaine.blocage?.arret, reste = chaine.enFile.length;
  const texte = arret ? "Reprendre le lot" : chaine.enCours ? (chaine.enPause ? "Continuer" : "Pause") : reste ? "Lancer la presse" : "Recommencer";
  const cle = texte + chaine.videos.map((v) => v.id + v.etat);
  if (cle !== signe) {
    signe = cle; $("#lancer").textContent = texte;
    const choix = $("#video"), garde = choix.value;
    choix.replaceChildren(...chaine.enFile.map((v) => { const o = element("option", v.titre); o.value = v.id; return o; }));
    if ([...choix.options].some((o) => o.value === garde)) choix.value = garde;
    if (!reste) choix.append(element("option", "Fil vide"));
    choix.disabled = $("#envoyer").disabled = !reste;
    $("#panne").disabled = !!arret || (!chaine.enCours && !reste);
  }
  if (version !== chaine.version) { version = chaine.version; montrerPacks(); }
}
function montrerPacks() {
  const { packs, limite } = chaine;
  $("#packs").replaceChildren(...(packs.length ? packs.map((p) => {
    const li = element("li"), jauge = element("span"); jauge.className = "jauge";
    for (const q of p.parts) { const i = element("i"); i.style.cssText = `width:${(q.mots / limite) * 100}%;background:${TEINTES[q.chaine]}`; jauge.append(i); }
    li.append(element("code", p.nom), element("span", `${nombre.format(p.mots)} mots`), jauge);
    return li;
  }) : [element("li", "Aucun pack pour l’instant. Lancez la presse.")]));
}
function marcher() {
  if (reduit) for (let i = 0; i < 9000 && chaine.enCours && !chaine.blocage?.arret && !chaine.enPause; i++) chaine.avancer(0.03);
  rafraichir();
  if (scene) scene.demander();
  else if (!reduit && !boucle) { avant = performance.now(); boucle = requestAnimationFrame(sansScene); }
}
function sansScene(t) {
  boucle = 0;
  if (!scene) { chaine.avancer(Math.min(0.1, (t - avant) / 1000)); avant = t; if (chaine.active) boucle = requestAnimationFrame(sansScene); }
  rafraichir();
}

/* ---- Commandes ---- */
const vider = () => { chaine.vider(); lignes = 0; journal.replaceChildren(element("li", "Rien encore.")); etat.textContent = DEPART; marcher(); };
$("#lancer").addEventListener("click", () => {
  if (chaine.blocage?.arret) chaine.reprendre();
  else if (chaine.enCours) { chaine.enPause = !chaine.enPause; if (chaine.enPause) etat.textContent = "Presse arrêtée. Faites glisser le fond pour tourner autour."; }
  else if (chaine.enFile.length) chaine.lancer();
  else return vider();
  marcher();
});
$("#vider").addEventListener("click", vider);
const envoyer = (id) => { if (chaine.envoyer(id)) marcher(); };
$("#envoyer").addEventListener("click", () => envoyer($("#video").value));
$("#panne").addEventListener("click", () => { chaine.enPause = false; chaine.bloquer(); marcher(); });

const DUREES = [1, 2, 5, 10, 20, 32], LIMITES = [1500, 2000, 3000, 4000, 5000, 8000, 15000, 50000, 495000];
function regler(id, valeurs, ecrire, appliquer) {
  const c = $(`#${id}`), maj = () => { const v = valeurs[c.value], t = ecrire(v); $(`#v-${id}`).textContent = t; c.setAttribute("aria-valuetext", t); return v; };
  c.addEventListener("input", () => { appliquer(maj()); marcher(); }); chaine.regler(id === "duree" ? "minDuree" : "limite", id === "duree" ? maj() * 60 : maj());
}
regler("duree", DUREES, (v) => `${v} min`, (v) => {
  chaine.regler("minDuree", v * 60);
  const n = chaine.videos.filter((x) => x.etat === "file" && x.duree < v * 60).length;
  etat.textContent = n ? `${n} feuille${n > 1 ? "s" : ""} du fil ser${n > 1 ? "ont" : "a"} écartée${n > 1 ? "s" : ""}, sous ${v} min.` : `Aucune feuille du fil ne dure moins de ${v} min.`;
});
regler("limite", LIMITES, (v) => `${nombre.format(v)} mots`, (v) => {
  chaine.regler("limite", v); const n = chaine.packs.length;
  etat.textContent = n ? `${nombre.format(v)} mots au plus : ${n} pack${n > 1 ? "s" : ""}.${n === 1 ? " Les petites chaînes partagent le même fichier." : chaine.packs.some((p) => /^[1-9]/.test(p.nom)) ? " Une chaîne trop longue est coupée en plusieurs fichiers." : ""}` : `${nombre.format(v)} mots au plus par pack. Lancez la presse pour les remplir.`;
});
$("#phrase-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const p = $("#phrase").value.trim();
  if (!p) { etat.textContent = "Écrivez d’abord une phrase."; $("#phrase").focus(); return; }
  if (chaine.ajouter(p)) marcher(); else etat.textContent = "Votre phrase est déjà sous presse. Attendez qu’elle soit rangée.";
});
$("#gauche").addEventListener("click", () => scene?.tourner(-0.25));
$("#droite").addEventListener("click", () => scene?.tourner(0.25));

/* ---- Banc d'essai du nettoyage ---- */
const EXEMPLES = {
  auto: vttAutomatique(couper(ARTICLE, 34, 5)),
  refrain: vttHumain(["Sur le pont d’Avignon,", "L’on y danse, l’on y danse,", "Sur le pont d’Avignon,", "L’on y danse tout en rond."]),
  court: vttAutomatique(["Demain, dès l’aube,", "à l’heure où"]),
};
const vtt = $("#vtt");
function essayer() {
  const r = nettoyer(vtt.value);
  $("#bilan").textContent = !r.blocs ? "Aucun horaire reconnu" : r.retirees ? `${r.retirees} ligne${r.retirees > 1 ? "s" : ""} retirée${r.retirees > 1 ? "s" : ""} sur ${r.lignes.length}` : "Aucune copie prouvée : tout est gardé";
  $("#vues").replaceChildren(...r.lignes.slice(0, 200).map((l) => { const li = element("li"); li.append(l.jetee ? element("del", l.texte) : l.texte); return li; }));
  $("#propre").textContent = r.texte || "Collez un fichier de sous-titres avec ses horaires.";
}
vtt.addEventListener("input", essayer);
document.querySelectorAll("[data-exemple]").forEach((b) => b.addEventListener("click", () => { vtt.value = EXEMPLES[b.dataset.exemple]; vtt.scrollTop = 0; essayer(); }));
vtt.value = EXEMPLES.auto; essayer(); rafraichir();

/* ---- Compteur de refus : la vraie règle de pause ---- */
let refus = 0;
const montrerRefus = () => {
  $("#minutes").textContent = refus ? `${minutesDePause(refus - 1)} min` : "0 min";
  $("#serie").textContent = !refus ? "La suite des refus est oubliée. La file repart." : refus < 3 ? `de pause au refus n° ${refus}. Ensuite, la même vidéo est redemandée.` : `de pause au refus n° ${refus}. ${refus === 3 ? "Le lot s’arrête : à vous de le reprendre." : refus > 4 ? "C’est le maximum, 12 heures." : "Le lot repris s’arrête aussitôt."}`;
};
$("#encore").addEventListener("click", () => { refus = Math.min(refus + 1, 6); montrerRefus(); });
$("#accepte").addEventListener("click", () => { refus = 0; montrerRefus(); });

/* ---- La galée : lignes reçues pour l'article premier ---- */
const recu = nettoyer(EXEMPLES.auto).lignes, galee = $("#galee"), copies = recu.filter((l) => l.jetee).length;
galee.append(...recu.map((l) => { const li = element("li", l.texte); if (l.jetee) li.className = "copie"; return li; }));
$("#compte").textContent = `Reçu : ${recu.length} lignes. Gardé : ${recu.length - copies}.`;

/* ---- Réglages repliés sur petit écran ---- */
const reglages = $("#reglages"), plaques = $("#plaques"), pupitre = $("#pupitre");
const ouvrir = (oui) => { plaques.classList.toggle("ouvert", oui); reglages.setAttribute("aria-expanded", String(oui)); };
reglages.addEventListener("click", () => ouvrir(!plaques.classList.contains("ouvert")));
plaques.addEventListener("keydown", (e) => { if (e.key === "Escape" && plaques.classList.contains("ouvert")) { ouvrir(false); reglages.focus(); } });
$("#phrase-form").addEventListener("submit", () => ouvrir(false));

/* ---- Défilement : il ne fait que placer la scène, sans jamais être retenu ---- */
const entete = $("header"), borne = (x) => Math.min(1, Math.max(0, x)), atelier = $("#atelier"), epreuve = $(".epreuve"), rotative = $("#rotative"), etapes = [...$("#etapes").children];
const avancee = (e) => { const r = e.getBoundingClientRect(); return borne((entete.offsetHeight - r.top) / Math.max(1, r.height - innerHeight + entete.offsetHeight)); };
const SEUILS = [0.1, 0.24, 0.48, 0.76, 0.9];
let prevu = 0;
function defiler() {
  prevu = 0;
  if (!racine.classList.contains("anime")) return;
  const q = avancee(atelier); scene.recit(q);
  atelier.classList.toggle("recit", q > 0.03);
  const n = SEUILS.filter((s) => q >= s).length - 1; etapes.forEach((e, i) => e.classList.toggle("vu", i === n));
  const g = borne((avancee(epreuve) - 0.12) / 0.7); let rang = 0;
  for (const li of galee.querySelectorAll(".copie")) {
    const t = borne(g * (copies * 0.55 + 1) - rang * 0.55), s = rang++ % 2 ? 1 : -1;
    li.style.transform = t ? `translate(${s * t * 16}vw, ${t * t * 95}vh) rotate(${s * t * 38}deg)` : "";
    li.style.marginBottom = `${3 - borne((t - 0.45) * 2.2) * (li.offsetHeight + 3)}px`; li.style.visibility = t >= 1 ? "hidden" : "";
  }
  const tombees = Math.round(g * copies);
  $("#compte").textContent = g < 1 ? `${recu.length - tombees} lignes sur la galée` : `Reçu : ${recu.length} lignes. Gardé : ${recu.length - copies}.`;
  const r = rotative.getBoundingClientRect(), im = rotative.querySelector("img"), v = borne((innerHeight - r.top) / (innerHeight + r.height));
  im.style.transform = `translateX(${-v * Math.max(0, im.offsetWidth - innerWidth)}px)`;
}
const prevoir = () => { prevu ||= requestAnimationFrame(defiler); };

// Sans animation, les étapes du récit deviennent un simple texte sous la presse.
const recitFixe = () => atelier.after($("#etapes"));

/* ---- 3D ---- */
try {
  const { creerScene } = await import("./scene.js"), hote = $("#scene");
  scene = await creerScene(hote, chaine, { reduit, surFeuille: envoyer });
  const mesurer = () => {
    racine.style.setProperty("--h-tete", `${entete.offsetHeight}px`);
    pupitre.parentElement.style.setProperty("--pupitre", `${pupitre.offsetHeight}px`);
    scene.marges({ haut: $("#tete").offsetHeight + 6, bas: pupitre.offsetHeight + 6, cote: innerWidth > 1180 ? 170 : 0 });
  };
  if (reduit) recitFixe(); else racine.classList.add("anime");
  mesurer(); addEventListener("resize", () => { mesurer(); prevoir(); }); new ResizeObserver(mesurer).observe(pupitre);
  scene.apres(rafraichir); scene.theme(sombre());
  hote.classList.add("prete"); hote.tabIndex = 0; hote.setAttribute("role", "group"); hote.setAttribute("aria-label", "Presse en 3D. Les flèches gauche et droite tournent la vue.");
  hote.addEventListener("keydown", (e) => { const d = { ArrowLeft: -0.12, ArrowRight: 0.12 }[e.key]; if (d) { e.preventDefault(); scene.tourner(d); } });
  addEventListener("scroll", prevoir, { passive: true }); defiler();
  window.__presse = { chaine, scene };
} catch (e) {
  scene = null; racine.classList.remove("anime"); recitFixe(); $("#scene").classList.remove("prete"); $("#scene canvas")?.remove(); $("#scene").style.cursor = "default";
  $("#gauche").disabled = $("#droite").disabled = true;
  if (!/WebGL/i.test(String(e))) console.error(e);
}

'use strict';
const $ = id => document.getElementById(id);
const setz = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
const f = (v, d = 1) => v == null ? '–' : v.toFixed(d).replace('.', ',');
const FARBE = { grau: '#94a3b8', warm: '#f59e0b', heiss: '#f97316', rot: '#ef4444' };
let daten = null, uhr = null, sperrUhr = null, offen = {}, abfrageNr = 0;

/* ---------- Server ---------- */
async function ruf(pfad, body) {
  const abbruch = new AbortController(), t = setTimeout(() => abbruch.abort(), 15000);
  try {
    const r = await fetch(pfad, body === undefined ? { signal: abbruch.signal }
      : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: abbruch.signal });
    return await r.json();
  } catch (e) {
    return { ok: false, text: 'Keine Verbindung', netz: true };
  } finally { clearTimeout(t); }
}
function planen(ms) { clearTimeout(uhr); if (!document.hidden) uhr = setTimeout(laden, ms); }
async function laden() {
  const n = ++abfrageNr, fertig = Object.entries(offen).filter(([, o]) => o.fertig), d = await ruf('/api/status');
  if (n !== abfrageNr) return;
  if (d.gesperrt) {
    daten = null; offen = {};
    if ($('frage').open) $('frage').close();
    $('laden').textContent = d.text; zeig('laden');
    return planen(60000);
  }
  if (d.ok && !d.angemeldet) return zeigAnmeldung(d);
  if (d.ok) {
    for (const [k, o] of fertig) if (offen[k] === o) delete offen[k];
    daten = d; setz('verbindung', ''); zeig('seite'); malen();
  } else if (daten) setz('verbindung', d.text);
  else { $('laden').textContent = d.text + ', neuer Versuch …'; zeig('laden'); }
  planen(d.ok ? 10000 : 5000);
}
document.addEventListener('visibilitychange', () => document.hidden ? clearTimeout(uhr) : daten || !$('laden').hidden ? laden() : null);

/* ---------- Ansichten ---------- */
function zeig(id) { for (const x of ['laden', 'anmeldung', 'seite']) $(x).hidden = x !== id; }
function zeigAnmeldung(d) {
  clearTimeout(uhr); daten = null; offen = {};
  if ($('frage').open) $('frage').close();
  const neu = $('anmeldung').hidden;
  zeig('anmeldung');
  $('vertrauenzeile').hidden = !d.vertrauen_tage;
  $('vertrauentext').textContent = `${d.vertrauen_tage === 1 ? '1 Tag' : d.vertrauen_tage + ' Tage'} ohne PIN, nur auf eigenen Geräten`;
  if (!d.eingerichtet) { $('pin').disabled = $('pinknopf').disabled = true; $('pintext').textContent = 'Es ist noch keine PIN eingerichtet.'; return; }
  if (d.sperre_rest) return gesperrt(d.sperre_rest);
  if (neu) $('pin').focus();
}
function gesperrt(rest) {
  clearInterval(sperrUhr);
  const ende = Date.now() + rest * 1000;
  $('pin').disabled = $('pinknopf').disabled = true;
  const tick = () => {
    const s = Math.ceil((ende - Date.now()) / 1000);
    if (s <= 0) { clearInterval(sperrUhr); $('pin').disabled = $('pinknopf').disabled = false; $('pintext').textContent = ''; return; }
    $('pintext').textContent = `Zu viele falsche PINs. Neuer Versuch in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} min.`;
  };
  tick(); sperrUhr = setInterval(tick, 1000);
}
let hinweisUhr;
function hinweis(text) {
  $('hinweis').textContent = text; $('hinweis').hidden = false;
  clearTimeout(hinweisUhr); hinweisUhr = setTimeout(() => { $('hinweis').hidden = true; }, 4000);
}
$('pinform').addEventListener('submit', async e => {
  e.preventDefault();
  const pin = $('pin').value.trim();
  if (!pin) return;
  $('pinknopf').disabled = true; $('pintext').textContent = 'Wird geprüft …';
  const d = await ruf('/api/pin', { pin, vertrauen: $('vertrauen').checked });
  $('pin').value = ''; $('pinknopf').disabled = false;
  if (d.ok) { $('pintext').textContent = ''; $('pin').blur(); return laden(); }
  if (d.sperre_rest) return gesperrt(d.sperre_rest);
  $('pintext').textContent = d.text + (d.rest ? `. Noch ${d.rest} ${d.rest === 1 ? 'Versuch' : 'Versuche'}.` : '');
  $('pin').focus();
});
$('abmelden').addEventListener('click', async () => {
  const d = await ruf('/api/abmelden', {});
  d.ok ? laden() : hinweis(d.text);
});

/* ---------- Befehle: Auswahl sofort zeigen, bis der Server sie bestätigt oder ablehnt ---------- */
async function sende(key, wert, body, halten = 1000) {
  const o = offen[key] = { wert };
  malen();
  const d = await ruf('/api/aktion', body);
  if (d.angemeldet === false) return laden();
  if (!d.ok) hinweis(d.text);
  if (!d.ok) { if (offen[key] === o) { delete offen[key]; malen(); } return; }
  /* Erst eine Abfrage, die nach der Bestätigung beginnt, darf die Auswahl ablösen */
  setTimeout(() => { o.fertig = true; if (daten) laden(); }, halten);
}
const gilt = (key, wert) => offen[key] ? offen[key].wert : wert;

document.querySelectorAll('.raum').forEach(k => {
  k.innerHTML = `<div class="kopf"><div><h2>${k.dataset.raum === 'flur' ? 'Flur' : 'Küche'}</h2><small></small></div><span class="gross"></span></div>
    <div class="reihe drei fest"><button data-w="5" class="kalt">5°</button><button data-w="22">22°</button><button data-w="30" class="heiss">30°</button></div>
    <div class="reihe drei schritt"><button data-s="-1" aria-label="1 Grad kälter">−</button><b></b><button data-s="1" aria-label="1 Grad wärmer">+</button></div>`;
  k.addEventListener('click', e => {
    const b = e.target.closest('button'), r = k.dataset.raum;
    if (!b || !daten) return;
    const z = gilt(r, daten.raeume[r].ziel);
    if (b.dataset.s && z == null) return;
    const wert = b.dataset.w ? Number(b.dataset.w) : Math.max(5, Math.min(30, z + Number(b.dataset.s)));
    sende(r, wert, { art: 'soll', raum: r, wert });
  });
});
document.querySelectorAll('[data-gas]').forEach(b => b.addEventListener('click', () => sende('gas', b.dataset.gas, { art: 'gas', modus: b.dataset.gas })));
for (const [zeit, text] of [['Aus', 'Aus'], ['07:00', '7 Uhr'], ['08:00', '8 Uhr'], ['09:00', '9 Uhr']]) {
  const b = document.createElement('button');
  b.textContent = text; b.dataset.zeit = zeit; if (zeit === 'Aus') b.className = 'aus';
  b.addEventListener('click', () => sende('frueh', zeit, { art: 'fruehstueck', zeit }));
  $('frueh').append(b);
}
$('warmwasser').addEventListener('click', () => $('frage').showModal());
$('nein').addEventListener('click', () => $('frage').close());
$('ja').addEventListener('click', () => { $('frage').close(); sende('ww', true, { art: 'warmwasser' }, 60000); });

/* ---------- Anzeige ---------- */
const an = (b, ja) => { b.classList.toggle('an', ja); b.setAttribute('aria-pressed', ja); };
function malen() {
  $('abmelden').hidden = daten.heim;
  setz('adresse', (daten.heim ? 'Heimnetz, ohne PIN' : 'Angemeldet als ' + daten.name) + ' · Adresse ' + daten.adresse);
  document.querySelectorAll('.raum').forEach(k => {
    const d = daten.raeume[k.dataset.raum], z = gilt(k.dataset.raum, d.ziel);
    k.querySelector('.gross').textContent = d.da && d.ist != null ? f(d.ist) + '°' : '–';
    k.querySelector('.schritt b').textContent = z == null ? '–' : String(z).replace('.', ',') + '°';
    k.querySelector('small').textContent = !d.da ? 'nicht erreichbar' : z == null ? '' : d.regler != null && Math.abs(d.regler - z) > 0.1 ? 'sendet …'
      : z <= 5 ? 'Frostschutz' : 'Ziel ' + String(z).replace('.', ',') + '°' + (d.ist != null && d.ist >= z ? ' erreicht' : '');
    k.querySelectorAll('[data-w]').forEach(b => an(b, z != null && Math.abs(z - Number(b.dataset.w)) < 0.1));
  });

  const g = daten.gas, akt = gilt('gas', g.laeuft && g.wunsch ? g.wunsch : g.komfort ? 'komfort' : 'spar');
  const neu = (offen.gas || g.laeuft) && (akt !== 'spar') !== g.komfort;
  document.querySelectorAll('[data-gas]').forEach(b => { b.classList.toggle('spar', b.dataset.gas === 'spar'); an(b, g.da && akt === b.dataset.gas); });
  setz('gastext', !g.da ? 'nicht erreichbar' : neu ? { komfort90: 'Komfort 90 min', komfort: 'Komfort', spar: 'Sparbetrieb' }[akt] + ' wird übernommen …'
    : g.aus ? 'ausgeschaltet' : g.komfort ? 'Komfort · warm' + (akt === 'komfort90' ? ' für 90 min' : '') : 'Sparbetrieb · Heizkreis auf ' + f(g.ziel, 0) + ' °C');
  setz('brenner', g.da ? (g.brenner ? 'Brenner an' : 'Brenner aus') : ''); $('brenner').classList.toggle('an', g.brenner);

  const zeit = gilt('frueh', daten.fruehstueck), h = parseInt(zeit, 10);
  setz('fruehtext', isNaN(h) ? 'aus' : `täglich ${h - 1}:30 bis ${h + 1}:00`);
  document.querySelectorAll('[data-zeit]').forEach(b => an(b, b.dataset.zeit === zeit));

  const w = daten.warmwasser;
  setz('wwtext', (w.laedt ? 'wird aufgeheizt' : offen.ww ? 'wird gestartet …' : 'Speicher') + (w.ziel == null ? '' : ` · Ziel ${f(w.ziel, 0)} °C`));
  setz('wwist', w.ist == null ? '–' : f(w.ist) + '°');

  ofen(daten.ofen);
  setz('haustuer', { locked: 'Verriegelt', unlocked: 'Entriegelt', locking: 'Verriegelt …', unlocking: 'Entriegelt …', open: 'Offen', jammed: 'Klemmt' }[daten.haustuer] || '–');
  setz('verbrauch', daten.verbrauch == null ? '–' : f(daten.verbrauch, 0) + ' W');
  setz('akku', daten.akku == null ? '–' : f(daten.akku, 0) + ' %');
  setz('klima', [daten.temperatur == null ? '' : f(daten.temperatur) + ' °C', daten.feuchte == null ? '' : f(daten.feuchte, 0) + ' %'].filter(Boolean).join(' · '));
  setz('viper', viperText(daten.viper));
}
function viperText(v) {
  if (!v) return '–';
  if (!v.weg) return 'Daheim';
  const t = v.seit ? new Date(v.seit.replace(' ', 'T')) : null;
  if (!t || isNaN(t)) return 'Draußen';
  return 'Draußen seit ' + (t.toDateString() === new Date().toDateString() ? t.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' }) : t.toLocaleDateString('de-DE', { weekday: 'short' }));
}
/* Stufen wie auf dem Wallpanel: 30 / 60 / 85 / 90 Grad, Vorlauf-Warnung ab 80 Grad */
function ofen(o) {
  const t = o.temp, d = o.trend, ok = t != null;
  const farbe = !ok || t < 30 ? FARBE.grau : t >= 85 ? FARBE.rot : t >= 60 ? FARBE.heiss : FARBE.warm;
  setz('ofentext', !ok ? 'Fühler nicht erreichbar' : t >= 90 ? 'Zu heiß!' : t >= 85 ? 'Sehr heiß' : o.nachlegen ? 'Holz nachlegen?'
    : (o.kuehlt && t >= 30) || (t >= 30 && d != null && d < -1) ? 'Kühlt ab' : t >= 60 ? 'Heizt kräftig' : t >= 30 ? (d > 1 ? 'Wird warm' : 'Warm') : 'Ofen ist aus');
  setz('vorlauf', f(o.vorlauf, 0) + ' °C'); $('vorlauf').style.color = o.vorlauf >= 80 ? FARBE.rot : '';
  setz('ruecklauf', f(o.ruecklauf, 0) + ' °C');
  setz('trend', d == null ? '–' : (Math.abs(d) <= 1 ? '→' : d > 1 ? '↗' : '↘') + ' ' + (Math.round(d) > 0 ? '+' : '') + (Math.round(d) || 0) + '°');
  const P = w => { const a = (150 + w * 2.4) * Math.PI / 180; return (70 + 56 * Math.cos(a)).toFixed(1) + ' ' + (70 + 56 * Math.sin(a)).toFixed(1); };
  const bogen = (w, c, o2 = 1) => `<path d="M ${P(0)} A 56 56 0 ${w * 2.4 > 180 ? 1 : 0} 1 ${P(w)}" fill="none" stroke="${c}" stroke-opacity="${o2}" stroke-width="11" stroke-linecap="round"/>`;
  $('bogen').innerHTML = bogen(100, '#7f7f7f', 0.25) + (ok ? bogen(Math.max(1, Math.min(100, t)), farbe) : '') + `<text x="70" y="82">${f(t, 0)}°</text>`;
  const v = o.verlauf;
  if (v.length < 2) { $('kurve').innerHTML = ''; setz('kurventext', ''); return; }
  const mn = Math.min(...v), mx = Math.max(...v), s = Math.max(10, mx - mn);
  const p = v.map((x, i) => (i * 300 / (v.length - 1)).toFixed(1) + ',' + (38 - (x - mn) / s * 34).toFixed(1)).join(' ');
  $('kurve').innerHTML = `<polygon points="0,40 ${p} 300,40" fill="${farbe}" opacity="0.15"/><polyline points="${p}" fill="none" stroke="${farbe}" stroke-width="2.5" vector-effect="non-scaling-stroke"/>`;
  setz('kurventext', `6 Stunden · ${f(mn, 0)} bis ${f(mx, 0)} °C`);
}
laden();

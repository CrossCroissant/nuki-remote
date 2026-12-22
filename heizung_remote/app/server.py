"""Heizung Remote – kleine Webseite für Heizkörper, Gasheizung und Warmwasser.

Der Browser spricht nur mit diesem Server. Das HA-Token bleibt hier. Ohne gültige
Anmeldung gibt der Server keine Werte heraus und nimmt keine Befehle an. Erlaubt sind
ausschließlich die Entitäten in ENTITIES und die Befehle in befehl().
"""
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import ssl
import time

from aiohttp import ClientSession, ClientTimeout, web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("heizung_remote")

HERE = os.path.dirname(os.path.abspath(__file__))
OPTIONS_FILE = os.environ.get("OPTIONS_FILE", "/data/options.json")
SPERRE_FILE = os.environ.get("SPERRE_FILE", "/data/sperre.json")
GERAETE_FILE = os.environ.get("GERAETE_FILE", "/data/geraete.json")
HA_URL = os.environ.get("HA_URL", "http://supervisor/core/api")
S6_ENV_DIR = "/run/s6/container_environment"
PORT = int(os.environ.get("PORT", "8098"))
HOST = os.environ.get("HOST") or None

COOKIE = "__Host-heizung"
MIN_PIN_LAENGE = 6
MIN_PIN_ABSTAND = 2.0      # Sekunden zwischen PIN-Versuchen pro IP
MAX_SPERRE = 4 * 3600      # Obergrenze der wachsenden Sperre in Sekunden
MAX_SITZUNGEN = 50
CACHE_SEKUNDEN = 4.0       # so lange gilt eine HA-Abfrage für alle Browser
MAX_BEFEHLE = 60           # Befehle pro Minute und Sitzung
FREIGABE_SEKUNDEN = 10.0   # so lange gilt der gelesene Zustand des Freigabe-Schalters
FREIGABE_FRIST = 600.0     # so lange zählt ein "an" weiter, wenn HA gerade nicht antwortet
WARMWASSER_ABSTAND = 60.0  # Sekunden zwischen zwei Warmwasser-Ladungen

RAEUME = {
    "kueche": ("climate.heizkorperregler_pkuche_2", "input_number.tablet_soll_pkuche"),
    "flur": ("climate.heizkorperregler_pflur_2", "input_number.tablet_soll_pflur"),
}
GAS = "climate.vscotho1_200_11_heizung"
GAS_SKRIPT = "script.wallpanel_gasheizung"
GAS_WUNSCH = "input_text.wallpanel_gas_wunsch"
BRENNER = "binary_sensor.vscotho1_200_11_brenner"
FRUEHSTUECK = "input_select.wallpanel_fruhstuck"
WW_IST = "sensor.vscotho1_200_11_ww_speichertemperatur"
WW_ZIEL = "number.vscotho1_200_11_ww_temperatur"
WW_LAEDT = "binary_sensor.vscotho1_200_11_einmalige_ladung"
WW_TASTE = "button.vscotho1_200_11_einmalige_aufladung_aktivieren"
OFEN = {
    "temp": "sensor.ofen_sensor_ofen",
    "vorlauf": "sensor.ofen_sensor_vorlauf",
    "ruecklauf": "sensor.ofen_sensor_rucklauf",
    "trend": "sensor.ofen_sensor_ofen_anstieg_15_min",
}
OFEN_KUEHLT = "input_boolean.ofen_kuhlt_ab"
OFEN_NACHLEGEN = "input_boolean.ofen_nachlegen_hinweis"
OFEN_VERLAUF = "input_text.ofen_verlauf_roh"
HAUSTUER = "lock.nuki"
WERTE = {
    "verbrauch": "sensor.hausverbrauch",
    "akku": "sensor.maxxi1_batterie_ladestand",
    "temperatur": "sensor.rti_tek_sthzb_temperatur",
    "feuchte": "sensor.rti_tek_sthzb_luftfeuchtigkeit",
}
VIPER_WEG = "input_boolean.viper_ist_weg"
VIPER_SEIT = "input_datetime.viper_draussen_seit"
ENTITIES = [
    *(e for paar in RAEUME.values() for e in paar), GAS, GAS_SKRIPT, GAS_WUNSCH, BRENNER, FRUEHSTUECK,
    WW_IST, WW_ZIEL, WW_LAEDT, *OFEN.values(), OFEN_KUEHLT, OFEN_NACHLEGEN, OFEN_VERLAUF, HAUSTUER, *WERTE.values(),
    VIPER_WEG, VIPER_SEIT,
]
# Eine einzige Abfrage nur für die nötigen Entitäten statt /api/states mit allen
VORLAGE = (
    "{% set ns = namespace(d={}) %}{% for e in " + json.dumps(ENTITIES) + " %}"
    "{% set ns.d = dict(ns.d, **{e: {'s': states(e), 't': state_attr(e, 'temperature'), "
    "'c': state_attr(e, 'current_temperature'), 'p': state_attr(e, 'preset_mode')}}) %}"
    "{% endfor %}{{ ns.d | to_json }}"
)
GAS_MODI = ("komfort90", "komfort", "spar")
ZEITEN = ("Aus", "07:00", "08:00", "09:00")


def env(name):
    """Umgebungsvariable lesen; s6-overlay reicht sie nicht immer an CMD weiter."""
    value = os.environ.get(name)
    if value:
        return value
    try:
        with open(os.path.join(S6_ENV_DIR, name), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


HA_TOKEN = os.environ.get("HA_TOKEN") or env("SUPERVISOR_TOKEN")


def load_options():
    with open(OPTIONS_FILE, encoding="utf-8") as f:
        return json.load(f)


def current_options(app):
    """Optionen neu lesen, wenn sich die Datei geändert hat: (De-)Aktivieren wirkt ohne Neustart."""
    try:
        stand = os.stat(OPTIONS_FILE).st_mtime_ns
        if stand != app["options_stand"]:
            app["options"] = load_options()
            app["options_stand"] = stand
    except (OSError, ValueError) as e:
        log.warning("Optionen nicht lesbar, nutze letzte bekannte: %s", e)
    return app["options"]


def gueltige_pins(options):
    return [p for p in options.get("pins") or [] if p.get("aktiv") and len(str(p.get("pin", ""))) >= MIN_PIN_LAENGE]


def pin_kennung(eintrag):
    return hashlib.sha256(f"{eintrag.get('name')}\0{eintrag.get('pin')}".encode()).hexdigest()


def match_pin(eingabe, pins):
    """Vergleicht immer alle Einträge (konstante Laufzeit)."""
    treffer = None
    for eintrag in pins:
        if hmac.compare_digest(eingabe.encode(), str(eintrag.get("pin", "")).encode()) and treffer is None:
            treffer = eintrag
    return treffer


class Sperre:
    """Zählt Fehlversuche und sperrt; übersteht einen Neustart des Add-ons."""

    def __init__(self):
        self.fehler, self.stufe, self.bis = 0, 0, 0.0
        try:
            with open(SPERRE_FILE, encoding="utf-8") as f:
                d = json.load(f)
            self.fehler, self.stufe, self.bis = int(d["fehler"]), int(d["stufe"]), float(d["bis"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def rest(self):
        # Nie länger als die Obergrenze, falls die Uhr beim Start falsch ging
        return max(0, min(MAX_SPERRE, int(self.bis - time.time() + 0.999)))

    def _speichern(self):
        try:
            with open(SPERRE_FILE, "w", encoding="utf-8") as f:
                json.dump({"fehler": self.fehler, "stufe": self.stufe, "bis": self.bis}, f)
        except OSError as e:
            log.warning("Sperre nicht speicherbar: %s", e)

    def fehlversuch(self, options):
        """Zählt einen Fehlversuch; gibt True zurück, wenn dadurch gesperrt wurde."""
        self.fehler += 1
        gesperrt = self.fehler >= options["max_fehlversuche"]
        if gesperrt:
            dauer = min(MAX_SPERRE, options["sperre_minuten"] * 60 * 2 ** min(self.stufe, 10))
            self.bis, self.fehler, self.stufe = time.time() + dauer, 0, self.stufe + 1
        self._speichern()
        return gesperrt

    def erfolg(self):
        if self.fehler or self.stufe or self.bis:
            self.fehler, self.stufe, self.bis = 0, 0, 0.0
            self._speichern()


class HA:
    def __init__(self, session: ClientSession):
        self.s = session
        self.headers = {"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"}
        self.lock = asyncio.Lock()
        self.cache, self.cache_zeit, self.stand = None, 0.0, 0

    async def werte(self):
        async with self.lock:
            if self.cache is None or time.monotonic() - self.cache_zeit > CACHE_SEKUNDEN:
                stand = self.stand
                async with self.s.post(f"{HA_URL}/template", headers=self.headers, json={"template": VORLAGE}) as r:
                    r.raise_for_status()
                    werte = json.loads(await r.text())
                # Kam währenddessen ein Befehl, ist die Antwort womöglich schon alt: nicht aufheben
                self.cache = werte if stand == self.stand else None
                self.cache_zeit = time.monotonic()
                return werte
            return self.cache

    async def zustand(self, entity_id):
        vorlage = "{{ states(" + json.dumps(entity_id) + ") }}"
        async with self.s.post(f"{HA_URL}/template", headers=self.headers, json={"template": vorlage}) as r:
            r.raise_for_status()
            return (await r.text()).strip()

    async def dienst(self, name, data):
        async with self.s.post(f"{HA_URL}/services/{name}", headers=self.headers, json=data) as r:
            r.raise_for_status()
        self.cache, self.stand = None, self.stand + 1


class Freigabe:
    """Die Seite ist nur benutzbar, solange der Schalter aus nur_wenn_an eingeschaltet ist.

    Im Zweifel bleibt sie zu. Nur wenn HA kurz nicht antwortet, etwa bei einem Neustart,
    zählt ein zuvor gelesenes "an" noch FREIGABE_FRIST Sekunden weiter.
    """

    def __init__(self):
        self.lock = asyncio.Lock()
        self.entity, self.offen, self.gelesen, self.zuletzt_an = None, None, -1e9, -1e9

    async def pruefen(self, app):
        entity = str(current_options(app).get("nur_wenn_an") or "").strip()
        if not entity:
            return True
        async with self.lock:
            if entity != self.entity:
                self.entity, self.offen, self.gelesen, self.zuletzt_an = entity, None, -1e9, -1e9
            jetzt = time.monotonic()
            if jetzt - self.gelesen <= FREIGABE_SEKUNDEN:
                return self.offen
            zustand = "ungültiger Name"
            if re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", entity):
                try:
                    zustand = await app["ha"].zustand(entity)
                except Exception as e:  # noqa: BLE001
                    zustand = type(e).__name__
            jetzt = time.monotonic()
            if zustand == "on":
                self.zuletzt_an = jetzt
            elif zustand == "off":
                self.zuletzt_an = -1e9
            offen = jetzt - self.zuletzt_an <= FREIGABE_FRIST
            if offen != self.offen:
                log.info("Seite %s (%s: %s)", "freigegeben" if offen else "gesperrt", entity, zustand)
            self.offen, self.gelesen = offen, jetzt
            return offen


def zahl(wert):
    try:
        z = float(wert)
        return z if z == z and abs(z) != float("inf") else None
    except (TypeError, ValueError):
        return None


def aufbereiten(w):
    """Nur die Werte, die die Seite braucht, ohne Entitätsnamen."""
    s = lambda e: (w.get(e) or {}).get("s")  # noqa: E731
    weg = ("unavailable", "unknown", None)
    gas = w.get(GAS) or {}
    return {
        "raeume": {name: {
            "ist": zahl((w.get(regler) or {}).get("c")), "regler": zahl((w.get(regler) or {}).get("t")),
            "ziel": zahl(s(soll)), "da": s(regler) not in weg,
        } for name, (regler, soll) in RAEUME.items()},
        "ofen": {**{k: zahl(s(e)) for k, e in OFEN.items()}, "kuehlt": s(OFEN_KUEHLT) == "on",
                 "nachlegen": s(OFEN_NACHLEGEN) == "on",
                 "verlauf": [z for z in map(zahl, (s(OFEN_VERLAUF) or "").split(",")) if z is not None][-60:]},
        "gas": {"da": gas.get("s") not in weg, "aus": gas.get("s") == "off", "komfort": gas.get("p") == "comfort",
                "ziel": zahl(gas.get("t")), "laeuft": s(GAS_SKRIPT) == "on",
                "wunsch": s(GAS_WUNSCH) if s(GAS_WUNSCH) in GAS_MODI else None, "brenner": s(BRENNER) == "on"},
        "fruehstueck": s(FRUEHSTUECK) if s(FRUEHSTUECK) in ZEITEN else None,
        "warmwasser": {"ist": zahl(s(WW_IST)), "ziel": zahl(s(WW_ZIEL)), "laedt": s(WW_LAEDT) == "on"},
        "haustuer": s(HAUSTUER) if s(HAUSTUER) not in weg else None,
        "viper": None if s(VIPER_WEG) in weg else {
            "weg": s(VIPER_WEG) == "on",
            "seit": s(VIPER_SEIT) if s(VIPER_WEG) == "on" and s(VIPER_SEIT) not in weg else None},
        **{k: zahl(s(e)) for k, e in WERTE.items()},
    }


def befehl(data):
    """Übersetzt einen Befehl der Seite in genau einen erlaubten HA-Dienst, sonst None."""
    art = data.get("art")
    if art == "soll":
        raum, wert = data.get("raum"), data.get("wert")
        if not isinstance(raum, str) or raum not in RAEUME or isinstance(wert, bool) or not isinstance(wert, (int, float)):
            return None
        if not 5 <= wert <= 30 or wert * 2 != int(wert * 2):
            return None
        return "input_number/set_value", {"entity_id": RAEUME[raum][1], "value": wert}
    if art == "gas" and data.get("modus") in GAS_MODI:
        return "script/turn_on", {"entity_id": GAS_SKRIPT, "variables": {"modus": data["modus"]}}
    if art == "fruehstueck" and data.get("zeit") in ZEITEN:
        return "input_select/select_option", {"entity_id": FRUEHSTUECK, "option": data["zeit"]}
    if art == "warmwasser":
        return "button/press", {"entity_id": WW_TASTE}
    return None


def client_ip(request):
    return request.remote or "?"


def json_error(status, text, **extra):
    return web.json_response({"ok": False, "text": text, **extra}, status=status)


@web.middleware
async def security(request, handler):
    try:
        if request.method == "POST" and not (
            request.content_type == "application/json"
            and request.headers.get("Origin", "").split("://", 1)[-1] == request.host
        ):
            resp = json_error(403, "Anfrage abgelehnt")
        elif not await request.app["freigabe"].pruefen(request.app):
            text = "Zurzeit nicht verfügbar"
            resp = (json_error(403, text, gesperrt=True) if request.path.startswith("/api/")
                    else web.Response(status=403, text=text))
        else:
            resp = await handler(request)
    except web.HTTPException as e:
        resp = e
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    if isinstance(resp, web.HTTPException):
        raise resp
    return resp


async def read_json(request):
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def geraete_laden():
    """Vertrauenswürdige Geräte; gespeichert ist nur der Hash des Cookies, nie das Cookie selbst."""
    try:
        with open(GERAETE_FILE, encoding="utf-8") as f:
            return {k: {"name": str(v["name"]), "pin": str(v["pin"]), "bis": float(v["bis"]),
                        "vertraut": True, "befehle": []}
                    for k, v in json.load(f).items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def geraete_speichern(app):
    daten = {k: {f: v[f] for f in ("name", "pin", "bis")} for k, v in app["sitzungen"].items() if v["vertraut"]}
    try:
        with open(GERAETE_FILE + ".neu", "w", encoding="utf-8") as f:
            json.dump(daten, f)
        os.replace(GERAETE_FILE + ".neu", GERAETE_FILE)
    except OSError as e:
        log.warning("Geräte nicht speicherbar: %s", e)


def entfernen(app, schluessel):
    alt = app["sitzungen"].pop(schluessel, None)
    if alt and alt["vertraut"]:
        geraete_speichern(app)


def im_heimnetz(ip, options):
    """Nur echte Geräteadressen aus dem eingetragenen Netz.

    Die Adresse des Routers zählt nie: Leitet er Zugriffe aus dem Internet unter seiner eigenen
    Adresse weiter, käme sonst jeder ohne PIN hinein. Üblich sind die erste und die letzte Adresse.
    """
    if not options.get("heimnetz_ohne_pin") or not options.get("heimnetz"):
        return False
    try:
        netz, adresse = ipaddress.IPv4Network(options["heimnetz"]), ipaddress.ip_address(ip)
    except ValueError:
        return False
    adresse = getattr(adresse, "ipv4_mapped", None) or adresse
    if adresse.version != 4 or not netz.is_private or not 16 <= netz.prefixlen <= 29 or adresse not in netz:
        return False
    return netz.network_address + 1 < adresse < netz.broadcast_address - 1


def cookie_setzen(resp, token, dauer):
    resp.set_cookie(COOKIE, token, max_age=dauer, path="/", secure=True, httponly=True, samesite="Strict")


def sitzung(request):
    """Gültige Anmeldung dieses Browsers oder ein Gerät im Heimnetz, sonst None."""
    s = pin_sitzung(request)
    ip = client_ip(request)
    if s or not im_heimnetz(ip, current_options(request.app)):
        return s
    return request.app["heim"].setdefault(ip, {"name": f"Heimnetz ({ip})", "heim": True, "befehle": []})


def pin_sitzung(request):
    """Endet auch, wenn die PIN geändert oder deaktiviert wurde."""
    app = request.app
    schluessel = hashlib.sha256(request.cookies.get(COOKIE, "").encode()).hexdigest()
    eintrag = app["sitzungen"].get(schluessel)
    if not eintrag:
        return None
    pins = {pin_kennung(p) for p in gueltige_pins(current_options(app))}
    if eintrag["bis"] < time.time() or eintrag["pin"] not in pins:
        entfernen(app, schluessel)
        return None
    return eintrag


async def status(request):
    app = request.app
    s, options = sitzung(request), current_options(app)
    if not s:
        return web.json_response({"ok": True, "angemeldet": False, "sperre_rest": app["sperre"].rest(),
                                  "eingerichtet": bool(gueltige_pins(options)),
                                  "vertrauen_tage": options.get("vertrauen_tage", 0)})
    try:
        werte = aufbereiten(await app["ha"].werte())
    except Exception as e:  # noqa: BLE001
        log.warning("HA nicht erreichbar: %s", type(e).__name__)
        return json_error(502, "Home Assistant nicht erreichbar", angemeldet=True)
    return web.json_response({"ok": True, "angemeldet": True, "name": s["name"], "heim": bool(s.get("heim")),
                              "adresse": client_ip(request), **werte})


async def melden(app, text):
    try:
        await app["ha"].dienst("persistent_notification/create", {
            "title": "Heizung Remote", "message": text, "notification_id": "heizung_remote_sperre"})
    except Exception as e:  # noqa: BLE001
        log.warning("Meldung nicht zustellbar: %s", type(e).__name__)


async def pin(request):
    app, ip = request.app, client_ip(request)
    jetzt = time.monotonic()
    letzte = app["pin_letzte"]
    if jetzt - letzte.get(ip, -1e9) < MIN_PIN_ABSTAND:
        return json_error(429, "Bitte kurz warten")
    if len(letzte) > 1000:
        for k in [k for k, v in letzte.items() if jetzt - v > 60]:
            del letzte[k]
    letzte[ip] = jetzt
    data = await read_json(request)
    eingabe = str(data.get("pin", ""))[:64]

    async with app["pin_lock"]:
        options, sperre = current_options(app), app["sperre"]
        if sperre.rest():
            return json_error(423, "PIN-Eingabe gesperrt", sperre_rest=sperre.rest())
        pins = gueltige_pins(options)
        if not pins:
            return json_error(403, "Es ist noch keine PIN eingerichtet")
        treffer = match_pin(eingabe, pins)
        if not treffer:
            gesperrt = sperre.fehlversuch(options)
            log.warning("Falsche PIN von %s%s", ip, " -> gesperrt" if gesperrt else "")
            if gesperrt:
                minuten = max(1, round(sperre.rest() / 60))
                await melden(app, f"Zu viele falsche PINs auf der Heizungs-Webseite (zuletzt von {ip}). "
                                  f"Die PIN-Eingabe ist {minuten} Minuten gesperrt.")
                return json_error(423, "Zu viele falsche PINs", sperre_rest=sperre.rest())
            return json_error(401, "Falsche PIN", rest=options["max_fehlversuche"] - sperre.fehler)
        sperre.erfolg()
        sitzungen = app["sitzungen"]
        for k in [k for k, v in sitzungen.items() if v["bis"] < time.time()]:
            del sitzungen[k]
        while len(sitzungen) >= MAX_SITZUNGEN:
            sitzungen.pop(next((k for k, v in sitzungen.items() if not v["vertraut"]), next(iter(sitzungen))))
        vertraut = data.get("vertrauen") is True and options.get("vertrauen_tage", 0) > 0
        token = secrets.token_urlsafe(32)
        dauer = options["vertrauen_tage"] * 86400 if vertraut else options["sitzung_minuten"] * 60
        name = treffer.get("name") or "Unbenannt"
        sitzungen[hashlib.sha256(token.encode()).hexdigest()] = {
            "name": name, "pin": pin_kennung(treffer), "bis": time.time() + dauer,
            "vertraut": vertraut, "befehle": []}
        if vertraut:
            geraete_speichern(app)
        log.info("Angemeldet: %s von %s%s", name, ip, " (Gerät vertrauenswürdig)" if vertraut else "")
        resp = web.json_response({"ok": True, "name": name})
        cookie_setzen(resp, token, dauer)
        return resp


async def abmelden(request):
    entfernen(request.app, hashlib.sha256(request.cookies.get(COOKIE, "").encode()).hexdigest())
    resp = web.json_response({"ok": True})
    cookie_setzen(resp, "", 0)
    return resp


async def aktion(request):
    app = request.app
    s = sitzung(request)
    if not s:
        return json_error(401, "Bitte neu anmelden", angemeldet=False)
    data = await read_json(request)
    b = befehl(data)
    if not b:
        return json_error(400, "Unbekannter Befehl")
    jetzt = time.monotonic()
    s["befehle"] = [t for t in s["befehle"] if jetzt - t < 60]
    if len(s["befehle"]) >= MAX_BEFEHLE:
        return json_error(429, "Zu viele Befehle, bitte kurz warten")
    s["befehle"].append(jetzt)
    if data["art"] == "warmwasser":
        if jetzt - app["ww_letzte"] < WARMWASSER_ABSTAND:
            return json_error(429, "Warmwasser wurde gerade erst gestartet")
        app["ww_letzte"] = jetzt
    try:
        await app["ha"].dienst(*b)
    except Exception as e:  # noqa: BLE001
        log.error("Befehl %s fehlgeschlagen: %s", b[0], type(e).__name__)
        if data["art"] == "warmwasser":
            app["ww_letzte"] = -1e9
        return json_error(502, "Home Assistant hat den Befehl nicht angenommen")
    log.info("%s: %s %s", s["name"], b[0], {k: v for k, v in b[1].items() if k != "entity_id"} or "")
    return web.json_response({"ok": True})


STATISCH = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/icon.svg": "icon.svg",
            "/manifest.webmanifest": "manifest.webmanifest"}


async def statisch(request):
    name = STATISCH[request.path]
    kopf = {"Content-Type": "application/manifest+json"} if name.endswith(".webmanifest") else None
    return web.FileResponse(os.path.join(HERE, "static", name), headers=kopf)


def zertifikat_stand(options):
    return tuple(os.stat(os.path.join("/ssl", options[k])).st_mtime_ns for k in ("certfile", "keyfile"))


async def zertifikat_beobachten(app):
    """Erneuertes Let's-Encrypt-Zertifikat ohne Neustart übernehmen."""
    ctx, options = app["ssl_ctx"], app["options"]
    stand = zertifikat_stand(options)
    while True:
        await asyncio.sleep(3600)
        try:
            neu = zertifikat_stand(options)
            if neu != stand:
                ctx.load_cert_chain(*(os.path.join("/ssl", options[k]) for k in ("certfile", "keyfile")))
                stand = neu
                log.info("Erneuertes Zertifikat geladen")
        except (OSError, ssl.SSLError) as e:
            log.warning("Zertifikat nicht neu ladbar: %s", e)


async def lebenszyklus(app):
    app["http"] = ClientSession(timeout=ClientTimeout(total=15))
    app["ha"] = HA(app["http"])
    aufgabe = asyncio.create_task(zertifikat_beobachten(app)) if app["ssl_ctx"] else None
    yield
    if aufgabe:
        aufgabe.cancel()
    await app["http"].close()


def build_app(options, ssl_ctx=None):
    app = web.Application(middlewares=[security], client_max_size=4096)
    app["options"], app["options_stand"] = options, None
    app["ssl_ctx"], app["sperre"], app["freigabe"] = ssl_ctx, Sperre(), Freigabe()
    app["sitzungen"], app["heim"], app["pin_letzte"] = geraete_laden(), {}, {}
    app["pin_lock"], app["ww_letzte"] = asyncio.Lock(), -1e9
    app.cleanup_ctx.append(lebenszyklus)
    app.add_routes([web.get(pfad, statisch) for pfad in STATISCH])
    app.add_routes([
        web.get("/api/status", status),
        web.post("/api/pin", pin),
        web.post("/api/abmelden", abmelden),
        web.post("/api/aktion", aktion),
    ])
    return app


def main():
    options = load_options()
    zu_kurz = [p.get("name") for p in options.get("pins") or [] if len(str(p.get("pin", ""))) < MIN_PIN_LAENGE]
    if zu_kurz:
        log.warning("Ignoriert, weil kürzer als %d Zeichen: PIN von %s", MIN_PIN_LAENGE, ", ".join(map(str, zu_kurz)))
    log.info("%d gültige PIN(s)", len(gueltige_pins(options)))
    if not HA_TOKEN:
        raise SystemExit("Kein Zugriffstoken (SUPERVISOR_TOKEN) vorhanden – homeassistant_api aktiv?")
    ssl_ctx = None
    if options.get("ssl"):
        ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_ctx.load_cert_chain(*(os.path.join("/ssl", options[k]) for k in ("certfile", "keyfile")))
    log.info("Heizung Remote startet auf Port %s (%s)", PORT, "HTTPS" if ssl_ctx else "HTTP")
    web.run_app(build_app(options, ssl_ctx), host=HOST, port=PORT, ssl_context=ssl_ctx, access_log=None, print=None)


if __name__ == "__main__":
    main()

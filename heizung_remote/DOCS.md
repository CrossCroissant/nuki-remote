# Heizung Remote

Handy-Webseite für Heizkörper, Gasheizung, Frühstückszeit und Warmwasser, ohne Home-Assistant-Login,
geschützt mit PIN. Unabhängig vom Add-on „Nuki Remote“: eigene PINs, eigener Port, eigene Sperre.

## Einrichten

1. Add-on installieren, Reiter **Konfiguration** öffnen und unter ⋮ **Als YAML bearbeiten** eine PIN eintragen:

   ```yaml
   pins:
     - name: Beispiel
       pin: "hier-eigene-pin"
       aktiv: true
   ```

   Mindestens **6 Zeichen**, kürzere PINs werden ignoriert. Immer in Anführungszeichen schreiben,
   sonst gehen führende Nullen verloren. Nicht dieselbe PIN wie für die Haustür verwenden.
2. Speichern und das Add-on starten.
3. Am Router **TCP 8444** auf Port 8444 des Home-Assistant-Geräts freigeben.
4. Die Seite ist unter `https://<deine-domain>.duckdns.org:8444` erreichbar.

## Optionen

| Option | Standard | Bedeutung |
|---|---|---|
| `pins` | leer | Liste der PINs, je mit `name`, `pin` und `aktiv` |
| `sitzung_minuten` | `720` | So lange bleibt ein Browser ohne das Häkchen angemeldet |
| `vertrauen_tage` | `7` | Dauer für „Diesem Gerät vertrauen“, `0` blendet das Häkchen aus |
| `heimnetz_ohne_pin` | `false` | Geräte im Heimnetz brauchen keine PIN (siehe unten, vorher prüfen) |
| `heimnetz` | leer | Heimnetz, zum Beispiel `"192.168.1.0/24"` |
| `nur_wenn_an` | `input_boolean.mama_und_papa_daheim` | Seite nur benutzbar, solange dieser Schalter an ist, leer = immer (siehe unten) |
| `max_fehlversuche` | `5` | Falsche PINs bis zur Sperre |
| `sperre_minuten` | `15` | Dauer der ersten Sperre |
| `ssl`, `certfile`, `keyfile` | `true`, `fullchain.pem`, `privkey.pem` | HTTPS mit dem Zertifikat aus `/ssl` |

Eine PIN mit `aktiv: false` gilt sofort nicht mehr, auch auf bereits angemeldeten Handys.

## Schutz

- Die Anmeldung gilt nur für den Browser, in dem die PIN eingegeben wurde. Mit „Diesem Gerät vertrauen“ gilt sie
  7 Tage ab der PIN-Eingabe und übersteht einen Neustart des Add-ons, sonst endet sie dabei.
- Gespeichert wird ein zufälliges Cookie. Wer das Handy entsperrt in der Hand hat, kann die Seite benutzen.
  Bei Verlust die PIN ändern oder auf `aktiv: false` setzen: Alle damit angemeldeten Geräte sind sofort abgemeldet.
- Ohne Anmeldung zeigt die Seite keine Werte.
- Nach zu vielen falschen PINs ist die Eingabe für alle gesperrt. Jede weitere Sperre dauert doppelt so lange,
  höchstens 4 Stunden. Eine richtige PIN setzt das zurück. Angemeldete Handys funktionieren während der Sperre weiter.
  Home Assistant zeigt dazu eine Benachrichtigung in der Seitenleiste.
- Erlaubt sind nur: Sollwert von Küche und Flur (5 bis 30 °C), die drei Gasheizungstasten, die Frühstückszeit
  und das einmalige Aufheizen des Warmwassers. Die Haustür wird nur angezeigt.
- Das Zugriffstoken von Home Assistant verlässt das Add-on nie.

## Nur wenn jemand daheim war

Ist der Schalter aus `nur_wenn_an` aus, antwortet die Seite auf alles nur mit „Zurzeit nicht verfügbar“, auch auf richtige
PINs, auf vertrauenswürdigen Geräten und im WLAN. Der Schalter wird höchstens alle 10 Sekunden neu gelesen.

„Mama und Papa daheim“ schaltet sich ein, wenn Mama oder Papa mit ihrer PIN die Haustür öffnen, und 7 Tage nach dem letzten
Öffnen wieder aus. Von unterwegs lässt sich die Seite danach nur freigeben, indem jemand den Schalter in Home Assistant einschaltet.

Antwortet Home Assistant nicht, bleibt eine freigegebene Seite noch 10 Minuten offen. Ist der Schalter umbenannt oder
gelöscht, bleibt sie zu. Vertrauenswürdige Geräte bleiben gespeichert, ihre Frist läuft normal weiter.

## Heimnetz ohne PIN

Standardmäßig aus. Ganz unten auf der Seite steht, unter welcher Adresse der Server das Gerät sieht. Vor dem Einschalten prüfen:

1. Mit PIN **im WLAN** anmelden: Dort muss die eigene Adresse des Handys stehen, zum Beispiel `192.168.1.57`.
2. Mit PIN **über Mobilfunk** anmelden: Dort muss eine fremde, öffentliche Adresse stehen.

Nur wenn beides stimmt, `heimnetz` eintragen und `heimnetz_ohne_pin` auf `true` setzen.

Steht im WLAN die Adresse des Routers (meist `.1`) oder eine öffentliche Adresse, wird weiter nach der PIN gefragt.
Das Add-on vertraut der ersten und letzten Adresse des Netzes nie, denn unter der Router-Adresse könnten auch Zugriffe
aus dem Internet ankommen. Abhilfe: im Router den Namen der Domain im Heimnetz direkt auf das Home-Assistant-Gerät zeigen lassen.

Mit dieser Option kann **jedes** Gerät im WLAN die Heizung bedienen, auch das von Gästen.

## Voraussetzungen in Home Assistant

`input_number.tablet_soll_pkuche`, `input_number.tablet_soll_pflur`, `script.wallpanel_gasheizung`,
`input_text.wallpanel_gas_wunsch` und `input_select.wallpanel_fruhstuck`. Die übrigen Entitäten stehen oben in `app/server.py`.

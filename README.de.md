# CosmoBot

[English documentation](README.md) · [Architektur](docs/ARCHITECTURE.md) · [Fehlersuche](docs/TROUBLESHOOTING.md) · [Mitwirken](CONTRIBUTING.md)

Ein Sprachdialog für Anki Cozmo: Das Mac-Mikrofon erkennt das Aktivierungswort lokal, OpenAI transkribiert und beantwortet die Frage, und Cozmo spricht die Antwort. Der Roboter selbst hat kein Mikrofon. Fahrbefehle, Kamera, Akku und Gesichtserkennung verwenden das offizielle SDK.

**Hardwarestand:** Sprachdialog, kurze Fahrten, Andocken und die Unterbrechung der Sprachausgabe wurden in einer früheren Fassung mit Cozmo und dem offiziellen SDK getestet. Tanz und Beatbox wurden später ebenfalls erfolgreich ausprobiert. Der Adapter unterstützt Cozmo, nicht Vector.

**Noch am Gerät testen:** Freeplay und seine Sprachunterbrechung, Bewegungsstopp, die überarbeitete Andockfahrt, Kamerafragen, Gesichtseinlernen, Akkuwarnungen, Kinderlied, Erkundungsmodus, Leerlaufaktionen und humorvolle Reaktionen. Automatisierte Tests ersetzen keinen Hardwaretest.

## Schnellstart

Nach der einmaligen [Einrichtung](#einrichten):

Im SDK-Aktivierungsmodus ist Cozmos eigenständiges Freeplay standardmäßig eingeschaltet, sobald er sicher außerhalb der Ladestation steht. Stelle ihn auf eine freie, ebene Fläche mit Abstand zu Kanten und Hindernissen und bleib in der Nähe. „Stopp“ beendet die aktuelle Aktion und pausiert eigenständige Aktionen für mindestens acht Sekunden; „Sei ruhig“ schaltet sie dauerhaft aus.

1. Cozmo auf seine angeschlossene Ladestation stellen.
2. iPhone oder iPad mit Cozmos WLAN und per USB mit dem Mac verbinden.
3. Die Cozmo-App öffnen und in den Einstellungen **Enable SDK** auswählen. Die App geöffnet lassen.
4. Im Projektordner `./start.sh` ausführen und das Mikrofon aus der Liste auswählen. Enter nimmt den macOS-Standard. Nach „Bereit“ **„Hey Cozmo“** sagen. Mit **Ctrl+C** beenden.

Cozmo selbst hat kein Mikrofon. Sprich in Richtung des ausgewählten Mac-Mikrofons; der Name erscheint beim Start im Terminal.

## Was Cozmo kann

| Beispiel | Funktion |
| --- | --- |
| „Hey Cozmo, wie geht es dir?“ | Deutscher Sprachdialog über OpenAI |
| „Fahr vor“, „links“, „fahr nach rechts“ | Kurze Fahrten und Drehungen |
| „Tanz und beatboxe“, „stampf mal“ | Bewegungen und Ausdrücke |
| „Streck dich“, „wipp mal“ | Strecken oder kurzes Vor- und Zurückwippen |
| „Erkunde ein bisschen“, „sei ruhig“ | Erkundungsmodus und Leerlaufaktionen steuern |
| „Was siehst du?“, „wer bin ich?“ | Kamerabild beschreiben oder Gesicht abfragen |
| „Wie viel Akku hast du?“ | Akkuspannung über das SDK auslesen |
| „Erzähl mir einen Witz“, „schimpf mal“ | Witz mit Lachen oder spielerisches Schimpfen |
| „Mach das Büro an“, „dimme das Licht im Wohnzimmer auf 30 Prozent“ | Hue-Lampe oder Raum über die lokale Bridge steuern |
| „Wie ist das Wetter in Berlin, Deutschland?“, „Wie spät ist es?“ | Wetter, Uhrzeit und Datum abfragen |
| „Stell einen Timer auf fünf Minuten“, „Erinnere mich in zehn Minuten an die Pizza“ | Timer und Erinnerung während des laufenden Programms |
| „Aktiviere Szene Lesen im Büro“, „Welche Lichter sind an?“ | Hue-Szenen und Lichtstatus |
| „Guten Morgen“, „Gute Nacht“, „Wie ist die Luftqualität in Berlin?“ | Routinen und Umweltinformationen |
| „Starte das Lichtspiel mit der Lampe Büro“ | Bei einem Hue-Blinksignal schnell einen verbundenen Cozmo-Würfel antippen |

Mehr Details stehen unter [Bewegung](#bewegung), [Kamera, Gesichter und Persönlichkeit](#kamera-gesichter-und-persönlichkeit) und [Akku](#akku). Architektur und offene Punkte: [Architektur](docs/ARCHITECTURE.md) · [Plan](PLAN.md).

Die optionalen [Hue- und Wetterfunktionen](#hue-wetter-und-uhrzeit) sind eingebaut. Hue wurde mit einer echten Bridge und einer einzelnen Lampe getestet; eine Wetter-Beispielanfrage an Open-Meteo war erfolgreich. Weitere Geräte und Sprachvarianten können sich anders verhalten.

## Voraussetzungen

- Ein Mac mit Internet und Python 3.11 oder neuer für den Dialog. Getestet wurde mit Python 3.14; das ältere SDK läuft getrennt unter Python 3.9.
- Ein iPhone oder kompatibles iPad mit der Cozmo-App, im SDK-Modus über USB mit dem Mac und über WLAN mit Cozmo verbunden. Die App muss während des SDK-Betriebs laufen. Auf einem kompatiblen iPad kann eine bereits gekaufte App mit demselben Apple-Account [erneut geladen werden](https://support.apple.com/de-de/102417).
- Ein OpenAI-API-Schlüssel und nutzbares API-Guthaben. Die API hat eine eigene Abrechnung; ein ChatGPT-Abo allein ist kein API-Zugang. Der Bot führt eine eigene Sitzung und übernimmt nicht automatisch diesen Chatverlauf.
- Zwei Python-Umgebungen: `.venv` für den Dialog und `.sdk-venv` für das ältere SDK. Das lokale deutsche Sprachmodell benötigt einmalig etwa 45 MB Download.

## Einrichten

Bei einer Neueinrichtung im Projektordner:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
python3.9 -m venv .sdk-venv
.sdk-venv/bin/python -m pip install -r requirements-sdk.txt
./setup-wakeword.sh
```

Falls Python 3.9 auf dem Mac unter `/usr/bin/python3` installiert ist, kann dieser Pfad für die SDK-Umgebung verwendet werden. Versionsnummer vorab mit `/usr/bin/python3 --version` prüfen.

Den API-Schlüssel vertraulich in der lokalen Datei `.env` eintragen. Die leere Vorlage lässt sich kopieren, ohne eine vorhandene Datei zu überschreiben:

```bash
cp -n .env.example .env
chmod 600 .env
```

Danach `.env` lokal bearbeiten. Sie ist von Git ausgeschlossen:

```text
OPENAI_API_KEY=HIER_DEN_EIGENEN_SCHLÜSSEL_EINTRAGEN
```

Keinen Schlüssel im Chat oder in Screenshots teilen. Alternativ kann `OPENAI_API_KEY` als Umgebungsvariable gesetzt werden; ein nicht leerer Eintrag in `.env` hat Vorrang.

Das Dialogmodell ist standardmäßig `gpt-6-luna` und muss im eigenen API-Konto verfügbar sein. Bei Bedarf ein anderes verfügbares Modell als Umgebungsvariable setzen, zum Beispiel `OPENAI_MODEL=gpt-4o-mini ./start.sh`. Das Bildmodell wird separat mit `COSMOBOT_VISION_MODEL` gewählt.

## Hue, Wetter und Uhrzeit

Hue ist optional und benötigt eine Hue Bridge mit CLIP-API v2 im vom Mac erreichbaren lokalen Netzwerk. Die alte runde Bridge ohne v2 wird nicht unterstützt. Die Cozmo-App bleibt für den Roboter weiter nötig. Einmalig die lokale IP-Adresse in der Hue-App nachschauen und mit der tatsächlichen Adresse ausführen:

```bash
.venv/bin/python -m cosmobot.hue_setup 192.168.1.50
```

Die Bridge-Adresse bestätigen, auf Aufforderung die Taste an der Bridge drücken und Enter drücken. Beim ersten Verbinden wird das Zertifikat der angegebenen IP übernommen; kontrolliere deshalb die Adresse sorgfältig. Danach wird sein Fingerabdruck vor jeder Anfrage überprüft. Der Hue-Zugangsschlüssel und der Fingerabdruck stehen nur in der Git-ignorierten Datei `.cosmobot-hue.json` mit eingeschränkten Rechten. Beim Wechsel der Bridge oder ihres Zertifikats ist eine neue Einrichtung nötig. Zugangsdaten nicht teilen.

Beispiele: „Mach das Büro an“, „Schalte das Licht im Wohnzimmer aus“, „Dimme das Licht im Wohnzimmer auf 30 Prozent“, „Mach die Stehlampe blau“ und „Welche Lichter habe ich?“. Die Namen müssen zu einem eindeutigen Hue-Raum oder einer Lampe passen. Mehrdeutige und verneinte Anfragen werden nicht ausgeführt; bitte den vollständigen Befehl dann mit eindeutigem Namen wiederholen. Ein gleichnamiger Raum mit genau einer zugehörigen Lampe zählt als ein Ziel. Farben benötigen unterstützte Lampen. Die Bridge bestätigt den Auftrag; dass jede Lampe ihn physisch ausgeführt hat, wird nicht garantiert.

Für Wetterfragen wie „Wie ist das Wetter in Berlin, Deutschland?“ oder „Regnet es morgen in Berlin, Deutschland?“ werden Ort und Koordinaten an [Open-Meteo](https://open-meteo.com/) übertragen. Optional kann in `.env` ein Standardort stehen:

```text
COSMOBOT_WEATHER_LOCATION=Berlin, Deutschland
```

Für wiederkehrende falsch verstandene Ortsnamen können optionale Alternativen mit `|` getrennt in `COSMOBOT_WEATHER_LOCATION_ALIASES` stehen. Sie werden bei Wetter- und Luftqualitätsfragen genau dem Standardort zugeordnet. Ein eindeutiger erster Teil eines zusammengesetzten Ortsnamens wie „Korntal“ für „Korntal-Münchingen“ wird ebenfalls akzeptiert.

Bei mehrdeutigen Orten die Frage mit Region oder Land wiederholen. Tageswerte sind Vorhersagen; die höchste stündliche Niederschlagswahrscheinlichkeit ist keine Tageswahrscheinlichkeit. Die Daten stammen von [Open-Meteo](https://open-meteo.com/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)); Temperaturen werden gerundet und Wettercodes übersetzt. Die kostenlose API ist für [nicht kommerzielle Nutzung](https://open-meteo.com/en/terms) vorgesehen. „Wie spät ist es?“ und „Welcher Tag ist heute?“ beantwortet Cozmo lokal anhand der Mac-Zeit.

„Welche Szenen habe ich?“ und „Aktiviere Szene Lesen im Büro“ nutzen gespeicherte Hue-Szenen. Sind Szenennamen mehrfach vorhanden, nenne zusätzlich den Raum; bleiben sie mehrdeutig, wird nichts geschaltet. „Welche Lichter sind an?“ und „Ist das Licht im Wohnzimmer an?“ lesen den Bridge-Status. Bei Räumen bedeutet „an“, dass mindestens eine Lampe als eingeschaltet gemeldet wird.

Nach angenommenen Lichtbefehlen antwortet Cozmo mit kurzen, zufälligen Sprüchen; die technische Bestätigung der Bridge steht weiterhin im Log. Sein kleines freches „Gewissen“ kommentiert gelegentlich erfolgreiche Lichtbefehle, Timer oder Bewegungen. Zwischen den Einwürfen liegen mindestens zwei Minuten; es ist eine lokale Auswahl vorformulierter Sprüche.

„Stell einen Timer auf fünf Minuten“, „Erinnere mich in zehn Minuten an die Pizza“ und „Stopp den Timer“ funktionieren während CosmoBot läuft. Sprich den Timer-Befehl nach dem Aktivierungswort; „Stopp den Timer“ löscht alle laufenden Timer. Bis zu fünf Timer werden nur im Speicher gehalten und gehen beim Beenden verloren. Im Aktivierungsmodus kann eine fällige Erinnerung Freeplay oder eine stille Zuhörphase unterbrechen; während einer laufenden Aufnahme, Antwort, KI- oder Netzwerkanfrage wird sie gegebenenfalls verzögert. Die Textkonsole meldet fällige Timer erst, nachdem eine Eingabe abgeschlossen ist. Optional trägt man eine **einzelne, eindeutig benannte Lampe** in `.env` ein; sie erhält dann zusätzlich zum gesprochenen Hinweis einen zeitlich begrenzten Hue-Blinkeffekt, sofern sie bereits eingeschaltet ist und ihn unterstützt:

```text
COSMOBOT_TIMER_LIGHT=Arbeitszimmer
```

„Guten Morgen“ und „Gute Nacht“ starten kleine Routinen. Ohne zusätzliche Konfiguration begrüßt Cozmo dich beziehungsweise wünscht dir eine gute Nacht; die Morgenroutine liest bei gesetztem `COSMOBOT_WEATHER_LOCATION` auch das Wetter vor. Auf Wunsch können eindeutige Szenennamen in `.env` ergänzt werden; nur dann werden bei der jeweiligen Routine Lampen geschaltet:

```text
COSMOBOT_MORNING_SCENE=Frühstück
COSMOBOT_NIGHT_SCENE=Nachtlicht
```

„Wie ist die Luftqualität in Berlin, Deutschland?“ und „Wie ist der UV-Index in Berlin, Deutschland?“ fragen aktuelle **modellierte** Werte ab; der Ort wird wie bei der Wetterabfrage an Open-Meteo übertragen. Quelle: [Open-Meteo Air Quality API](https://open-meteo.com/en/docs/air-quality-api) und Copernicus Atmosphere Monitoring Service (CAMS). Die Daten sind keine Messung in deiner Wohnung.

Beim „Lichtspiel mit der Lampe Büro“ wartet Cozmo eine zufällige kurze Zeit und löst den Hue-Blinkeffekt aus. Tippe danach innerhalb von sechs Sekunden einen verbundenen Cozmo-Würfel an. Die benannte Hue-Lampe muss schon an sein und den Effekt unterstützen; Cozmo schaltet sie dafür nicht eigenständig ein. „Stopp“ kann die Wartephasen abbrechen. Das Lichtspiel und die Timer-Übergabe sind automatisiert geprüft, müssen aber noch mit Cozmo und Würfeln getestet werden.

## Gespräch und Mikrofon

Sag nach „Bereit“ zum Beispiel „Hallo Cozmo, wie geht es dir?“. Alternativ sag zunächst nur „Hallo Cozmo“: Er antwortet „Ja?“ und spielt im SDK-Modus einen kurzen aufsteigenden Doppelton, sobald das Mikrofon für deine Frage geöffnet ist. **Sprich nach dem Ende des Tons.** Wenn Cozmo den Ton nicht abspielen kann, versucht der Mac einen Ersatzton. Das Terminal zeigt unter `Hörsignal:`, welcher Ton abgespielt wurde. Sein Gesicht zeigt, wenn er zuhört; auf dem Boden hebt er dabei leicht den Kopf. Auf der Ladestation, beim Hochheben und Fallen bleibt der Kopf unverändert. Nach jeder Antwort zeigt derselbe Ton das anschließende Gesprächsfenster von bis zu zwölf Sekunden an. Nach einer längeren Pause wartet er wieder auf „Hallo Cozmo“. Während die KI eine Antwort erstellt, zeigt Cozmo einen nachdenklichen Gesichtsausdruck. Bei Bedarf den Mikrofonzugriff für das Terminal in macOS erlauben. Mit Ctrl-C beenden. `./start-sdk.sh` startet denselben Modus. Der überarbeitete Doppelton muss noch am echten Cozmo getestet werden.

Während einer KI-Antwort kann Cozmo Kopf und Gabel passend zur Stimmung bewegen. Die KI wählt dafür zusammen mit der Antwort eine von vier fest vorgegebenen Gestiken; es gibt keinen zusätzlichen KI-Aufruf. Die Bewegungen laufen parallel zur Sprache und verwenden keine Ketten. Bei „Stopp“, Hochheben oder unsicherer Lage werden sie beendet; auf der Ladestation, bei niedrigem oder unbekanntem Akku oder mit getragenem Würfel entfallen sie. Das SDK kann Bewegungen wegen belegter Spuren ablehnen. Der neue Ablauf ist automatisiert geprüft und muss noch mit dem echten Cozmo ausprobiert werden.

Unterbrichst du Cozmo beim Sprechen mit „Stopp“ oder dem Aktivierungswort, kann er kurz verärgert schauen. Dafür wird nur sein Display verwendet; die Anzeige endet, bevor er antwortet, damit das SDK nicht noch mit dem Gesicht beschäftigt ist. Bei „Stopp“ wartet er danach wieder auf das Aktivierungswort; bei „Hallo Cozmo“ sucht er dich und bittet um Wiederholung. Das Terminal meldet, wann das Mikrofon für eine Unterbrechung geöffnet ist und ob ein Unterbrechungswort erkannt wurde. Die überarbeitete Übergabe muss noch am echten Cozmo getestet werden.

Das Aktivierungswort wird mit Vosk und einem lokal installierten deutschen Modell erkannt. Dabei lauscht das Mac-Mikrofon kontinuierlich; erst nach einer erkannten Aktivierung werden Audiodaten zur Transkription an OpenAI gesendet. Die Aufnahme enthält bis zu drei Sekunden unmittelbar vor der Erkennung und endet nach etwa 1,2 Sekunden Stille. So kann eine direkt angeschlossene Frage mit aufgenommen werden; bei längeren Sprechpausen kann sie allerdings abgeschnitten werden. Erkennt Vosk vermutlich nur das Aktivierungswort, sagt Cozmo „Ja?“ parallel zur vollständigen Online-Transkription. Auch wenn die lokale Einschätzung falsch liegt, wird die ganze Aufnahme transkribiert und eine mitgesprochene Frage bleibt erhalten. Im anschließenden zwölfsekündigen Gesprächsfenster wird erkannte Sprache ebenfalls an OpenAI gesendet; dabei können auch andere Stimmen oder Geräusche eine Aufnahme auslösen. Eine falsche Aktivierung ist möglich. Während der KI-Verarbeitung ist das Mikrofon geschlossen.

Beim interaktiven Start fragt CosmoBot nach dem Mikrofon und zeigt die Eingabegeräte samt Nummer an. Enter wählt den macOS-Standard; mit einer Nummer kannst du etwa ein Jabra auswählen. Die macOS-Systemeinstellung wird nicht geändert. Ohne interaktives Terminal wird der Systemstandard verwendet. `COSMOBOT_MIC_DEVICE=system ./start.sh` wählt ihn ohne Nachfrage; alternativ lässt sich ein Gerätename oder eine Gerätenummer vorgeben. Die gewählte Gerätenummer gilt für diesen Lauf. Für einen anderen Eingang CosmoBot neu starten; bereits geöffnete Aufnahmen wechseln nicht mitten im Satz das Gerät.

Ein kurzer Mikrofonüberlauf während des Wartens wird mit einem Hinweis abgefangen; dabei können Wörter verloren gehen. Wird eine laufende Sprachaufnahme unterbrochen, bittet CosmoBot um Wiederholung. Bei wiederholten Überläufen prüfe das gewählte Mikrofon und die Systemauslastung. Die tatsächliche Mikrofonlatenz hängt vom Gerät ab und kann die Erkennung von „Stopp“ verzögern.

Während Cozmo spricht oder einen Fahrbefehl ausführt, kannst du „Stopp“ sagen. Danach wartet er wieder auf „Hallo Cozmo“ oder „Hey Cozmo“. Sagst du stattdessen während einer überwachten Aktion „Hallo Cozmo“, unterbricht er sie, sagt „Ja?“ und sucht dich mit kleinen Drehungen; danach bittet er dich, deine Frage zu wiederholen. Auf der Ladestation, beim Hochheben und bei weiteren unsicheren Zuständen entfällt die Drehung. „Stopp“ kann auch die Suche unterbrechen. Das Mac-Mikrofon lauscht dafür während der Ausgabe und Bewegung; zwei lokale Erkennungen achten parallel auf „Stopp“ beziehungsweise das Aktivierungswort. Cozmos eigene Stimme oder Umgebungsgeräusche können sie versehentlich auslösen oder überdecken. Die zusätzliche Stoppwort-Erkennung muss noch mit echter Hardware und in der tatsächlichen Umgebung getestet werden; der Bewegungsstopp ersetzt keine Aufsicht.

### Leerlauf und Persönlichkeit

Wenn Cozmo im SDK-Modus auf das Aktivierungswort wartet, nutzt er normalerweise seinen eigenen Freeplay-Modus. Die App entscheidet dann selbst über Bewegungen, Geräusche und Interaktionen. Während der direkten Wartezeit auf deine Antwort bleibt Freeplay aus. Ist das Erkunden ausgeschaltet oder Freeplay aufgrund des Zustands nicht gestartet, können stattdessen unsere eigenen Leerlaufaktionen laufen: zum Beispiel Blinzeln, Summen, Strecken oder Stampfen. Zwischen diesen Aktionen vergehen zufällig etwa 3 bis 16 Sekunden (meist 3 bis 10 Sekunden). Beim Stampfen bewegt er Kopf und Gabel, nicht die Ketten. Auch diese Aktionen werden abhängig von Akku und Lage eingeschränkt.

Ohne aktives Freeplay kann sich Cozmo beim Erkennen eines neu sichtbaren Gesichts mit einer fröhlichen Animation melden. Die Erkennung erfolgt lokal und braucht keine Namenszuordnung; Kameraposition und Beleuchtung beeinflussen sie. Während Freeplay entscheidet die App über Gesichtsreaktionen.

CosmoBot aktiviert beim Warten die eingebauten SDK-Reaktionen auf Cozmos Umgebung und, solange Erkunden eingeschaltet ist und die Lage sicher erscheint, zusätzlich Freeplay. Beim Aktivierungswort, „Stopp“, Hochheben und vor eigenen Aktionen werden sie angehalten. Das Terminal meldet `Freeplay:` beziehungsweise `Umweltreaktionen:`; welche Aktionen Freeplay selbst auswählt, wird nicht einzeln vorhergesagt. Ob und wie gut Würfelspiel, Reaktionen und Sprachunterbrechung mit der verwendeten App funktionieren, muss noch am echten Gerät getestet werden.

Ohne aktives Freeplay kann er sich beim Warten auch strecken, die Gabel bewegen oder vor und zurück wippen. Beim Wippen fährt er viermal abwechselnd ungefähr 1 cm vor und zurück und kann sich dabei etwas versetzen. Auf der Ladestation, beim Hochheben, bei erkannter Kante, niedrigem oder unbekanntem Akku und während er einen Würfel trägt, entfallen diese Bewegungen. Nur auf freier, ebener Fläche unter Aufsicht ausprobieren.

Ohne aktives Freeplay kann Cozmo nach längerer ungestörter Wartezeit eine eigene kurze Schlafanimation zeigen. Wenn du ihn hochhebst, stoppt die Überwachung die eigenständige Bewegung und Cozmo kann mit verärgertem Gesicht und einem Spruch reagieren. Dabei werden Kopf, Gabel und Ketten nicht angetrieben. Pro Hochheben reagiert er höchstens einmal; zwischen Reaktionen liegt eine kurze Pause. Sagst du während dieser Hochhebe-Reaktion „Stopp“, endet das Schimpfen; zuvor eingeschaltete eigenständige Aktionen bleiben aktiviert und Freeplay kann nach der Pause und dem sicheren Absetzen automatisch wieder starten. „Sei ruhig“ schaltet eigenständige Aktionen aus. Während einer Antwort oder KI-Anfrage kann die Hochhebe-Reaktion verzögert erfolgen. Scheitert der Gesichtsausdruck, versucht Cozmo trotzdem den Spruch; falls auch dieser nicht klappt, steht der Fehler im Log. Diese Funktionen sind noch nicht vollständig am echten Cozmo getestet.

### Leerlauf im Terminal verfolgen

Bei aktivem Freeplay meldet das Terminal `Freeplay: aktiv.` und die nächste Akkuprüfung. Die konkrete Freeplay-Aktion wählt die App selbst; sie wird nicht vorab protokolliert. Für unsere eigenen Leerlaufaktionen zeigt das Terminal dagegen den Plan und die ungefähre Wartezeit an, zum Beispiel:

```text
Leerlauf: Geplant: sich strecken nach etwa 7 Sekunden ohne Ansprache; Zustand wird vorher geprüft.
Leerlauf: sich strecken …
```

Die zufällige Pause beginnt nach Abschluss der vorherigen Aktion; deren Dauer kommt also hinzu. Der Plan ist keine Garantie: Bei Ansprache, Hochheben, niedrigem Akku oder einem unsicheren Zustand kann die Aktion unterbrochen werden oder entfallen. Danach wird bei Bedarf neu geplant. `Unterbrochen:` zeigt den gemeldeten Auslöser, etwa „Hochheben“, „Stopp“ oder „Aktivierungswort“; ein nicht gemeldeter Grund wird als solcher gekennzeichnet. `Leerlauf:` und `Erkunden:` melden außerdem den Start und das Ergebnis von Aktionen; `Hochheben:` zeigt die Reaktion aufs Hochheben. `Bewegung:` zeigt den Start und das Ergebnis eines Fahrbefehls; `KI:` zeigt, wenn ein Bewegungswunsch geprüft oder eine Antwort erstellt wird. `Rückblick:` meldet die anschließende Ausrichtung zur Person. Eine Kopfbewegung kann beispielsweise auf der Ladestation ausgelassen werden.

Terminalmeldungen tragen einen lokalen Zeitstempel mit Millisekunden. Bei der Aktivierung zeigen zusätzliche Meldungen, wann die Aufnahme endet, die Online-Spracherkennung beginnt und wie lange sie dauert. Sagt Cozmo „Ja?“, wird auch die Dauer dieser Sprachausgabe protokolliert. Bei vermutlich allein gesprochenem Aktivierungswort laufen beide Schritte parallel. So lässt sich eingrenzen, wo eine Verzögerung entsteht: Vor der Erkennung wartet er auf eine Sprechpause, damit eine direkt angeschlossene Frage mit aufgenommen wird.

Während der Wartephasen meldet `Mikrofon:` etwa alle 15 Sekunden den höchsten gemessenen Signalpegel und ob Vosk irgendwelche Textfragmente erkannt hat. Das beweist weder, dass ein bestimmtes Wort verstanden wurde, noch dass das Mikrofon während einer Roboteraktion offen war. Diese Diagnose speichert keine Umgebungswörter oder Audiodaten. Die Pausenmeldungen von `Freeplay:` nennen den erkannten Grund, etwa Ladestation, Hochheben, Kante oder Akku.

Bei jedem Start legt CosmoBot zusätzlich eine Logdatei unter `.diagnostics/` an und zeigt ihren Pfad im Terminal. Sie ist nur für den lokalen Benutzer lesbar und von Git ausgeschlossen. Die Datei enthält auch erkannte Sprache, Cozmos Antworten und SDK-Meldungen mit Geräteinformationen; sie wird nicht automatisch gelöscht. Vor dem Teilen persönliche Inhalte und Gerätekennungen entfernen. Falls sich die Datei nicht anlegen lässt, läuft CosmoBot mit Terminalausgabe weiter und meldet das.

### Schimpfen auf Wunsch

„Schimpf mal“ lässt Cozmo mit verärgertem Gesicht spielerisch schimpfen. Ohne aktives Freeplay kann er das nach längerer Wartezeit gelegentlich auch von selbst tun, zum Beispiel mit „Ach, verflixt noch mal!“ oder „What the fuck?“. Mit „Sag what the fuck“ lässt sich der englische Spruch direkt auslösen. Wenn der Gesichtsausdruck zu lange dauert, wird er abgebrochen und der Spruch trotzdem versucht. Eine fehlgeschlagene Leerlaufaktion wird im Log gemeldet; bei einer Zeitüberschreitung hört Cozmo weiter zu. „Sei ruhig“ schaltet eigenständige Aktionen aus.

## Bewegung

„Dreh dich im Kreis“ startet eine volle Drehung. Bei „Tanz und beatboxe“ versucht Cozmo Beatbox, Gabelbewegung und Vierteldrehungen gleichzeitig. Wenn das SDK eine Bewegungsspur sperrt, holt er den Schritt einzeln nach. Tanz und Beatbox wurden mit Cozmo erfolgreich getestet.

„Stampf mal“ startet das kurze Stampfen auch auf Befehl. Es benötigt einen freien Platz auf dem Boden und ist mit „Stopp“ unterbrechbar; der Sprachstopp kann verzögert reagieren oder überhört werden.

„Fist Bump“, „High Five“ oder „Gib mir ein High Five“ startet Cozmos eingebaute Fist-Bump-Animationen. Warte, bis die erste Animation zu Ende ist, und bewege dann seine Gabel ganz leicht; erkennt das SDK innerhalb von acht Sekunden eine Positionsänderung, spielt er die Erfolgsanimation und senkt anschließend die Gabel ab. Der erfolgreiche Ablauf kommt ohne zusätzliche technische Ansage aus. Die Positionsänderung ist nur ein Annäherungswert für die Berührung und kann übersehen oder durch andere Bewegungen ausgelöst werden. Die Funktion läuft nur auf dem Boden bei ausreichendem Akku und ohne getragenen Würfel; sie ist mit „Stopp“ unterbrechbar. Die Erkennung wurde am echten Cozmo ausprobiert; der überarbeitete Ablauf muss dort noch getestet werden.

Während Cozmo im Aktivierungsmodus wartet, kann er auf einen leichten Schubs mit einem kurzen Spruch reagieren. Dazu vergleicht er Beschleunigungswerte aus seinem Kopf, nachdem er kurz stillgestanden hat. Eigenbewegung, Hochheben, Ladestation und unsichere Lage unterdrücken die Reaktion; nach einem erkannten Impuls gibt es eine Pause. Der Logeintrag lautet „Möglicher Schubs erkannt“: Es handelt sich nicht um einen Berührungssensor, sodass Stöße übersehen oder andere Erschütterungen erkannt werden können. Beim Sprechen und während direkter Befehle ist diese eigene Erkennung nicht aktiv. Die Empfindlichkeit muss noch am echten Cozmo ausprobiert werden.

Wenn beim Fist Bump etwas schiefgeht, antwortet Cozmo möglichst natürlich; die technische Meldung und ein etwaiger SDK-Fehlergrund stehen weiterhin im Log. Sicherheitsmeldungen bleiben verständlich erhalten.

Mit „Streck dich“ und „Wipp mal“ kannst du die beiden anderen Bewegungen direkt auslösen. Sie sind ebenfalls unterbrechbar und müssen noch mit echter Hardware getestet werden.

„Sing ein Kinderlied“ oder „Spiel alle meine Entchen“ spielt die Melodie von „Alle meine Entchen“ mit Cozmos Singstimme ab. Er versucht dabei, Gabel und Kopf auf und ab zu bewegen; falls das SDK eine Bewegungsspur sperrt, folgt die Bewegung nach dem jeweiligen Melodieabschnitt. Das SDK singt dabei keinen Liedtext. Diese Funktion muss noch mit echter Hardware getestet werden.

Setze Cozmo für Fahrbefehle selbst auf einen freien, ebenen Boden mit ausreichend Abstand zu Hindernissen und Kanten. Beispiele: „Hey Cozmo, fahr vor“, „fahr zurück“, „dreh dich nach links“ oder „dreh dich nach rechts“. Er fährt jeweils 5 cm oder dreht sich um 90 Grad; „dreh dich“ bedeutet links. Auf der Ladestation, beim Hochheben und bei erkannter Kante lehnt er diese Bewegung ab. Die Prüfung ersetzt keine Aufsicht und erkennt nicht alle Hindernisse. Bewegungen sind nur im SDK-Modus verfügbar.

„Links“ oder „Rechts“ dreht Cozmo um 90 Grad in die jeweilige Richtung. Bei „Fahr nach links“ oder „Ja, fahr nach rechts“ dreht er sich zuerst und fährt danach etwa 5 cm vor. Bei einem Stopp, einer fehlgeschlagenen Drehung oder einem erkannten unsicheren Zustand entfällt die anschließende Fahrt. Diese neuen Formulierungen und der kombinierte Ablauf sind noch nicht mit echter Hardware getestet.

Nach einem erfolgreich ausgeführten Fahr- oder Drehbefehl versucht Cozmo, wieder zu einer einzelnen sichtbaren Person zu schauen. Ist direkt nach der Bewegung kein Gesicht sichtbar, dreht er sich anhand der ausgeführten Drehbefehle ungefähr in seine vorherige Richtung zurück und prüft erneut. Er kann dich dabei übersehen oder ein anderes einzelnes Gesicht erkennen. Bei mehreren sichtbaren Gesichtern, niedrigem oder unbekanntem Akku oder unsicherem Standort entfällt der Rückblick; nach „Stopp“ oder einer fehlgeschlagenen Fahrt startet er nicht. Im Terminal steht unter `Rückblick:`, was passiert. Auch dieser Ablauf muss noch auf echter Hardware getestet werden.

Im OpenAI-Dialog mit dem SDK können auch freier formulierte Bewegungswünsche wie „Fahr ein bisschen vor und dreh dich dann nach rechts“ erkannt werden. Die KI ordnet den Text dafür in einem zusätzlichen API-Aufruf höchstens drei vorhandenen Aktionen zu; jede Strecke bleibt auf 5 cm und jede Drehung auf 90 Grad begrenzt. Cozmo führt den nächsten Schritt nur aus, wenn das SDK den vorherigen als erfolgreich meldet. Bei Stopp, Fehler oder unsicherer Deutung bleibt er stehen. Verneinungen, Bedingungen und Mengenangaben in nicht bereits lokal erkannten Formulierungen werden nicht als Fahrplan ausgeführt; formuliere die gewünschte Richtung dann einzeln. Die KI kann sich beim Verstehen irren. Der neue Ablauf ist automatisiert geprüft, aber noch nicht am echten Cozmo getestet.

### Erkundungsmodus

Im SDK-Modus mit Aktivierungswort ist Erkunden beim Start eingeschaltet. Während Cozmo auf das Aktivierungswort wartet, startet CosmoBot den ursprünglichen SDK-Freeplay-Modus. Cozmo kann dabei selbst fahren und mit seiner Umgebung und Würfeln interagieren; welche Aktivitäten tatsächlich stattfinden, entscheidet die App. Nach jeweils etwa 60 Sekunden wird Freeplay für eine Akkuprüfung kurz beendet und bei geeigneter Lage wieder gestartet. Bei „Hallo Cozmo“ wird es bereits während der Aufnahme angehalten, bevor Cozmo antwortet. Das iPhone oder iPad mit der Cozmo-App bleibt für das SDK verbunden.

„Beende den Erkundungsmodus“ schaltet Freeplay aus; „Erkunde ein bisschen“ schaltet es wieder ein. Die Leerlaufaktion „Wippen“ kann auch bei ausgeschaltetem Erkunden noch kurze Kettenbewegungen ausführen. „Stopp“ beendet die aktuelle Aktion und pausiert eigenständige Aktivitäten mindestens acht Sekunden. Danach können sie bei geeigneter Lage automatisch weiterlaufen; während der Pause bleibt das Aktivierungswort verfügbar. „Sei ruhig“ schaltet eigenständige Aktionen dauerhaft aus. „Sei wieder lebendig“ stellt die Leerlaufaktionen und das zuvor aktive Erkunden wieder her; ein ausdrücklich separat beendeter Erkundungsmodus bleibt aus. Ein Neustart aktiviert das Erkunden erneut.

Auf der Ladestation, beim Hochheben oder Fallen, bei erkannter Kante und bei niedrigem oder unbekanntem Akkustand startet Freeplay nicht beziehungsweise wird durch eine laufende Zustandsprüfung angehalten. Das Tragen eines Würfels allein beendet Freeplay nicht. Bei der nächsten Wartephase kann es bei wieder geeigneter Lage erneut starten. Er fährt nicht selbst von der Ladestation. Die Stopp- und Aktivierungserkennung kann Sprache überhören, etwa wegen Cozmos eigener Geräusche. Cozmo erkennt nicht alle Hindernisse: nur auf einer freien, ebenen Fläche mit Abstand zu Kanten und unter Aufsicht ausprobieren. Freeplay und die Übergabe an unsere Sprachsteuerung sind automatisiert getestet, aber noch nicht am echten Cozmo geprüft.

„Hey Cozmo, fahr zur Station“ startet einen Andockversuch. Weitere Befehle sind „fahr zum Dock“, „fahr zur Ladestation“, „geh nach Hause“, „geh schlafen“, „verzieh dich“, „verpiss dich“, „hau ab“ und „lass mich in Ruhe“. Cozmo dreht sich bei der Suche schrittweise höchstens einmal im Kreis und hält an, sobald er die angeschlossene Ladestation erkennt. Sie muss höchstens 50 cm entfernt sein. Halte den Weg frei und bleib dabei. Er richtet sich aus und versucht einmal, rückwärts auf die Kontakte zu fahren. Das kann fehlschlagen; dann bittet er um Hilfe. Ob er sich auf der Station befindet, prüft er über den SDK-Status. Bei Verbindung mit dem SDK fährt er nicht selbstständig von der Ladestation.

Für eine Aufnahme erst nach Enter stattdessen `.venv/bin/python -m cosmobot --ki openai --roboter sdk --eingabe sprache` starten; dieser Modus wird mit `/ende` beendet. Die Denk-Anzeige funktioniert auch dort.

## Kamera, Gesichter und Persönlichkeit

- „Was siehst du?“ nimmt ein einzelnes Kamerabild auf und sendet es zur Beschreibung an OpenAI; die Anwendung speichert das Bild nicht als Datei oder im Gesprächsverlauf. Standardmodell ist `gpt-4o-mini`, änderbar mit `COSMOBOT_VISION_MODEL`.
- „Lerne mein Gesicht als Alex“ lernt ein einzelnes sichtbares Gesicht unter diesem Namen ein. Alternativ fragt Cozmo bei „Lern mein Gesicht kennen“ nach dem Vornamen. Schau gut beleuchtet und ungefähr auf Kamerahöhe allein vor Cozmo; außerhalb der Ladestation hebt er für die Suche den Kopf. Der Name darf nur ASCII-Buchstaben enthalten. Das SDK speichert die Gesichtsinformation auf dem Roboter. Mit „Wer bin ich?“ fragt man die lokale Erkennung ab; sie kann sich irren. „Vergiss mein Gesicht“ veranlasst das Löschen des aktuell erkannten Gesichts.
- Vor einer normalen Antwort versucht Cozmo, sich zu einem einzelnen sichtbaren Gesicht zu drehen. Dabei kann der erkannte Name als Kontext an OpenAI gesendet werden. Auf der Ladestation oder bei erkannter Kante dreht er sich nicht. Die Blickausrichtung erfolgt einmal vor der Antwort; sie ist keine fortlaufende Verfolgung.
- „Freu dich“ und „Sei neugierig“ starten kurze Animationen ohne Fahrbewegung. Bei passenden Gesprächswörtern kann Cozmo auch selbst eine Freude-Animation zeigen.
- Auf „Erzähl mir einen Witz“ erzählt Cozmo einen KI-generierten Witz und sagt nach einer kurzen Pause mit seiner Stimme „Ha, ha, ha!“. Mit „Noch einen“ kann ein weiterer folgen. Wird die Antwort oder die Pause unterbrochen, entfällt das Lachen.
- Manchmal begrüßt er ein lokal erkanntes Gesicht, kommentiert mehrere erfolgreiche Fahrbefehle oder macht einen harmlosen Witz nach einer fehlgeschlagenen Bewegung. Auch nach längerem Warten kann er einen Spruch sagen. Diese Kommentare werden zufällig ausgewählt; bei den Reaktionen auf Gesicht, Bewegung und Akku liegen mindestens drei Minuten zwischen zwei Sprüchen. Die Meldung über einen niedrigen Akku oder eine fehlgeschlagene Bewegung bleibt dabei erhalten.
- Mit „Bring deine Würfel zum Leuchten“ und „Mach deine Würfel aus“ werden verbundene Cubes gesteuert. Sie benötigen funktionierende Batterien; ohne verbundene Cubes meldet Cozmo das.

## Akku

„Wie viel Akku hast du?“ nennt die vom SDK gemeldete Spannung, keine geschätzte Prozentzahl. Während des Wartens prüft der Bot den Akku regelmäßig und warnt einmal bei weniger als 3,5 Volt; auf der Ladestation wird keine Niedrigwarnung ausgegeben.

Im Terminal erscheinen die aktuelle Spannung und der höchste seit Programmstart abgefragte Messwert, zum Beispiel `Akku: 3,80 V (nicht auf Ladestation); höchster Messwert seit Start: 4,12 V.` Der Höchstwert wird beim Neustart zurückgesetzt und ist keine technische Maximalspannung und keine Prozentanzeige. Steht Cozmo auf der Station, unterscheidet die Meldung zwischen „lädt“ und „auf Ladestation“; ohne Messwert steht dort „Messwert nicht verfügbar“.

## Lokale Notizen

„Merk dir, ich mag Kaffee“ speichert ausdrücklich angesagte Notizen in `.cosmobot-memory.json` im Projektordner; die Datei ist Git-ignoriert und nur für den Benutzer lesbar. Maximal 20 Notizen bleiben erhalten. Sie werden bei normalen KI-Anfragen als Gesprächskontext an OpenAI gesendet. „Was hast du dir gemerkt?“ liest sie vor; „Vergiss alles was du dir gemerkt hast“ löscht sie.

## Direkter WLAN-Modus

`./start-direct.sh` verbindet den Mac über [PyCozmo](https://github.com/zayfod/pycozmo) direkt mit Cozmos WLAN und verwendet die macOS-Stimme. Dafür braucht der Mac zusätzlich eine Internetverbindung, etwa Ethernet oder den [iPhone-USB-Hotspot](https://support.apple.com/guide/iphone/share-your-internet-connection-iph45447ca6/27/ios/27). Der Hotspot nutzt mobile Daten; abhängig von der macOS-Dienstreihenfolge können diese auch bei vorhandenem Heim-WLAN verwendet werden.

Der direkte Modus verwendet `ffmpeg` für den Stimmeffekt. Ohne Effekt und ohne `ffmpeg`: `COSMOBOT_PITCH=1.0 COSMOBOT_ROBOTIC=0 ./start-direct.sh`. Andere Tonhöhen von `1.0` bis `1.5` lassen sich über `COSMOBOT_PITCH` setzen. `COSMOBOT_DEBUG_AUDIO=1 ./start-direct.sh` spielt dieselbe Antwort zuerst am Mac und dann auf Cozmo ab. Die direkte Audioübertragung kann noch Aussetzer haben.

## Datenschutz

- Das Aktivierungswort und „Stopp“ werden lokal erkannt. Nach der Aktivierung werden Audiodaten für die Transkription an OpenAI gesendet; sie können bis zu drei Sekunden vor dem Aktivierungswort enthalten.
- Dialogtexte und einige freier formulierte Bewegungswünsche werden an OpenAI gesendet. Eine Kameraufnahme wird nur auf passende Anfrage übermittelt. Ein erkannter Name und ausdrücklich gespeicherte Notizen können als Kontext mitgesendet werden.
- Notizen liegen in der Git-ignorierten Datei `.cosmobot-memory.json`. API-Aufrufe verwenden `store=False`; die Datenbedingungen des Anbieters gelten weiterhin. Mehr dazu steht unter [Datenschutz und Datenfluss](README.md#privacy-and-data-handling).

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Die automatisierten Tests benötigen weder Roboter noch API-Schlüssel. Der SDK-Modus wurde zusätzlich mit echter Hardware und einem API-Konto getestet.

## Projektaufbau

- `cosmobot/` enthält den Dialog, die Spracherkennung, die Persönlichkeit und die SDK-Steuerung.
- `tests/` enthält die automatisierten Tests ohne Roboter; `docs/` beschreibt Architektur und Fehlersuche.
- `start.sh` startet den SDK-Modus; `start-direct.sh` startet den experimentellen direkten WLAN-Modus.

## Lizenz und Projektstatus

Der Projektcode steht unter der [MIT-Lizenz](LICENSE). Abhängigkeiten, Sprachmodelle, die Cozmo-App und das SDK haben eigene Lizenzbedingungen. CosmoBot ist ein unabhängiges Community-Projekt und steht nicht in Verbindung mit Anki oder OpenAI. Die Verwendung von Namen dient der Beschreibung der unterstützten Produkte.

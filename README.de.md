# CosmoBot

[English documentation](README.md) · [Architektur](docs/ARCHITECTURE.md) · [Fehlersuche](docs/TROUBLESHOOTING.md) · [Mitwirken](CONTRIBUTING.md)

Ein Sprachdialog für Anki Cozmo: Das Mac-Mikrofon erkennt das Aktivierungswort lokal, OpenAI transkribiert und beantwortet die Frage, und Cozmo spricht die Antwort. Der Roboter selbst hat kein Mikrofon. Fahrbefehle, Kamera, Akku und Gesichtserkennung verwenden das offizielle SDK.

**Stand:** Der Dialog wurde mit Cozmo, dem Mac-Mikrofon, OpenAI und dem offiziellen SDK über die iPhone-App erfolgreich getestet. Das SDK nutzt Cozmos eigene Stimme. Alternativ gibt es einen direkten WLAN-Modus mit PyCozmo; dort wurden gelegentliche Audioaussetzer beobachtet. Der Adapter setzt einen Cozmo voraus, keinen Vector.

Sprachdialog, kurze Fahrten, Andocken und die Unterbrechung der Sprachausgabe wurden in einer früheren Fassung mit Hardware getestet. Die neueren Änderungen für Bewegungs-Stopp, Kamerafragen, Gesichtseinlernen und automatische Warnungen sind automatisiert geprüft, benötigen aber noch weitere Hardwaretests. Besonders die überarbeitete Andockfahrt nach einem Stopp muss erneut auf dem Gerät geprüft werden.

Die [Recherche und der Umsetzungsplan](PLAN.md) dokumentieren Grundlagen und offene Punkte.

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

## Mit dem offiziellen SDK starten

1. Cozmo auf seine angeschlossene Ladestation stellen.
2. Cozmo-App auf iPhone oder iPad öffnen und das Gerät mit Cozmos WLAN verbinden.
3. Das Gerät per USB mit dem Mac verbinden und die App im SDK-Modus geöffnet lassen: Einstellungen öffnen, zur SDK-Seite wischen und „Enable SDK“ auswählen.
4. Im Terminal im Projektordner starten:

```bash
./start.sh
```

Sag nach „Bereit“ zum Beispiel „Hallo Cozmo, wie geht es dir?“. Alternativ sag zunächst nur „Hallo Cozmo“ und stelle deine Frage, wenn er „Ja?“ sagt und das Terminal „Ich höre jetzt zu“ zeigt. Sein Gesicht zeigt, wenn er zuhört; auf dem Boden hebt er dabei leicht den Kopf. Auf der Ladestation, beim Hochheben und Fallen bleibt der Kopf unverändert. Nach jeder Antwort wartet Cozmo bis zu zwölf Sekunden auf deine nächste Äußerung; du kannst also direkt weiterreden. Nach einer längeren Pause wartet er wieder auf „Hallo Cozmo“. Während die KI eine Antwort erstellt, zeigt Cozmo einen nachdenklichen Gesichtsausdruck. Bei Bedarf den Mikrofonzugriff für das Terminal in macOS erlauben. Mit Ctrl-C beenden. `./start-sdk.sh` startet denselben Modus.

Das Aktivierungswort wird mit Vosk und einem lokal installierten deutschen Modell erkannt. Dabei lauscht das Mac-Mikrofon kontinuierlich; erst nach einer erkannten Aktivierung werden Audiodaten zur Transkription an OpenAI gesendet. Die Aufnahme enthält bis zu drei Sekunden unmittelbar vor der Erkennung, damit eine direkt angeschlossene Frage nicht abgeschnitten wird. Im anschließenden zwölfsekündigen Gesprächsfenster wird erkannte Sprache ebenfalls an OpenAI gesendet; dabei können auch andere Stimmen oder Geräusche eine Aufnahme auslösen. Eine falsche Aktivierung ist möglich. Während der KI-Verarbeitung ist das Mikrofon geschlossen.

Während Cozmo spricht oder einen Fahrbefehl ausführt, kannst du „Stopp“ sagen. Danach wartet er wieder auf „Hallo Cozmo“ oder „Hey Cozmo“. Das Mac-Mikrofon lauscht dafür während der Ausgabe und Bewegung; die Erkennung erfolgt lokal. Cozmos eigene Stimme oder Umgebungsgeräusche können sie versehentlich auslösen oder überdecken. Der Bewegungsstopp ist noch nicht mit echter Hardware bestätigt und ersetzt keine Aufsicht.

## Bewegung

„Dreh dich im Kreis“ startet eine volle Drehung. Bei „Tanz und beatboxe“ versucht Cozmo Beatbox, Gabelbewegung und Vierteldrehungen gleichzeitig. Wenn das SDK eine Bewegungsspur sperrt, holt er den Schritt einzeln nach. Tanz und Beatbox wurden mit Cozmo erfolgreich getestet.

„Sing ein Kinderlied“ oder „Spiel alle meine Entchen“ spielt die Melodie von „Alle meine Entchen“ mit Cozmos Singstimme ab. Er versucht dabei, Gabel und Kopf auf und ab zu bewegen; falls das SDK eine Bewegungsspur sperrt, folgt die Bewegung nach dem jeweiligen Melodieabschnitt. Das SDK singt dabei keinen Liedtext. Diese Funktion muss noch mit echter Hardware getestet werden.

Setze Cozmo für Fahrbefehle selbst auf einen freien, ebenen Boden mit ausreichend Abstand zu Hindernissen und Kanten. Beispiele: „Hey Cozmo, fahr vor“, „fahr zurück“, „dreh dich nach links“ oder „dreh dich nach rechts“. Er fährt jeweils 5 cm oder dreht sich um 90 Grad; „dreh dich“ bedeutet links. Auf der Ladestation, beim Hochheben und bei erkannter Kante lehnt er diese Bewegung ab. Die Prüfung ersetzt keine Aufsicht und erkennt nicht alle Hindernisse. Bewegungen sind nur im SDK-Modus verfügbar.

„Hey Cozmo, fahr zur Station“ startet einen Andockversuch. Weitere Befehle sind „fahr zum Dock“, „fahr zur Ladestation“, „geh nach Hause“, „geh schlafen“, „verzieh dich“, „verpiss dich“, „hau ab“ und „lass mich in Ruhe“. Cozmo dreht sich bei der Suche schrittweise höchstens einmal im Kreis und hält an, sobald er die angeschlossene Ladestation erkennt. Sie muss höchstens 50 cm entfernt sein. Halte den Weg frei und bleib dabei. Er richtet sich aus und versucht einmal, rückwärts auf die Kontakte zu fahren. Das kann fehlschlagen; dann bittet er um Hilfe. Ob er sich auf der Station befindet, prüft er über den SDK-Status. Bei Verbindung mit dem SDK fährt er nicht selbstständig von der Ladestation.

Für eine Aufnahme erst nach Enter stattdessen `.venv/bin/python -m cosmobot --ki openai --roboter sdk --eingabe sprache` starten; dieser Modus wird mit `/ende` beendet. Die Denk-Anzeige funktioniert auch dort.

## Kamera, Gesichter und Persönlichkeit

- „Was siehst du?“ nimmt ein einzelnes Kamerabild auf und sendet es zur Beschreibung an OpenAI; die Anwendung speichert das Bild nicht als Datei oder im Gesprächsverlauf. Standardmodell ist `gpt-4o-mini`, änderbar mit `COSMOBOT_VISION_MODEL`.
- „Lerne mein Gesicht als Alex“ lernt ein einzelnes sichtbares Gesicht unter diesem Namen ein. Alternativ fragt Cozmo bei „Lern mein Gesicht kennen“ nach dem Vornamen. Schau gut beleuchtet und ungefähr auf Kamerahöhe allein vor Cozmo; außerhalb der Ladestation hebt er für die Suche den Kopf. Der Name darf nur ASCII-Buchstaben enthalten. Das SDK speichert die Gesichtsinformation auf dem Roboter. Mit „Wer bin ich?“ fragt man die lokale Erkennung ab; sie kann sich irren. „Vergiss mein Gesicht“ veranlasst das Löschen des aktuell erkannten Gesichts.
- Vor einer normalen Antwort versucht Cozmo, sich zu einem einzelnen sichtbaren Gesicht zu drehen. Dabei kann der erkannte Name als Kontext an OpenAI gesendet werden. Auf der Ladestation oder bei erkannter Kante dreht er sich nicht. Die Blickausrichtung erfolgt einmal vor der Antwort; sie ist keine fortlaufende Verfolgung.
- „Freu dich“ und „Sei neugierig“ starten kurze Animationen ohne Fahrbewegung. Bei passenden Gesprächswörtern kann Cozmo auch selbst eine Freude-Animation zeigen.
- Auf „Erzähl mir einen Witz“ erzählt Cozmo einen KI-generierten Witz und sagt anschließend mit seiner Stimme „Ha, ha, ha!“. Mit „Noch einen“ kann ein weiterer folgen. Wird die Antwort unterbrochen, entfällt das Lachen.
- Mit „Bring deine Würfel zum Leuchten“ und „Mach deine Würfel aus“ werden verbundene Cubes gesteuert. Sie benötigen funktionierende Batterien; ohne verbundene Cubes meldet Cozmo das.

## Akku und lokale Notizen

„Wie viel Akku hast du?“ nennt die vom SDK gemeldete Spannung, keine geschätzte Prozentzahl. Während des Wartens prüft der Bot den Akku etwa einmal pro Minute und warnt einmal bei weniger als 3,5 Volt; auf der Ladestation wird keine Niedrigwarnung ausgegeben.

„Merk dir, ich mag Kaffee“ speichert ausdrücklich angesagte Notizen in `.cosmobot-memory.json` im Projektordner; die Datei ist Git-ignoriert und nur für den Benutzer lesbar. Maximal 20 Notizen bleiben erhalten. Sie werden bei normalen KI-Anfragen als Gesprächskontext an OpenAI gesendet. „Was hast du dir gemerkt?“ liest sie vor; „Vergiss alles was du dir gemerkt hast“ löscht sie.

## Direkter WLAN-Modus

`./start-direct.sh` verbindet den Mac über [PyCozmo](https://github.com/zayfod/pycozmo) direkt mit Cozmos WLAN und verwendet die macOS-Stimme. Dafür braucht der Mac zusätzlich eine Internetverbindung, etwa Ethernet oder den [iPhone-USB-Hotspot](https://support.apple.com/guide/iphone/share-your-internet-connection-iph45447ca6/27/ios/27). Der Hotspot nutzt mobile Daten; abhängig von der macOS-Dienstreihenfolge können diese auch bei vorhandenem Heim-WLAN verwendet werden.

Der direkte Modus verwendet `ffmpeg` für den Stimmeffekt. Ohne Effekt und ohne `ffmpeg`: `COSMOBOT_PITCH=1.0 COSMOBOT_ROBOTIC=0 ./start-direct.sh`. Andere Tonhöhen von `1.0` bis `1.5` lassen sich über `COSMOBOT_PITCH` setzen. `COSMOBOT_DEBUG_AUDIO=1 ./start-direct.sh` spielt dieselbe Antwort zuerst am Mac und dann auf Cozmo ab. Die direkte Audioübertragung kann noch Aussetzer haben.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Die automatisierten Tests benötigen weder Roboter noch API-Schlüssel. Der SDK-Modus wurde zusätzlich mit echter Hardware und einem API-Konto getestet.

## Lizenz und Projektstatus

Der Projektcode steht unter der [MIT-Lizenz](LICENSE). Abhängigkeiten, Sprachmodelle, die Cozmo-App und das SDK haben eigene Lizenzbedingungen. CosmoBot ist ein unabhängiges Community-Projekt und steht nicht in Verbindung mit Anki oder OpenAI. Die Verwendung von Namen dient der Beschreibung der unterstützten Produkte.

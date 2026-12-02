# Recherche: Philips Hue und Wetter für CosmoBot

Stand: 2. Dezember 2026. **Dies ist ein Umsetzungsvorschlag, noch keine vorhandene Funktion.** Daniel hat eine Hue Bridge; Modell, Räume und Wetterstandort sind noch nicht bekannt. Es wurden weder eine Bridge verbunden noch Lampen geschaltet.

## Ziel und mögliche Sprachbefehle

- „Hey Cozmo, schalte das Licht im Wohnzimmer ein.“
- „Hey Cozmo, dimme das Licht im Wohnzimmer auf 30 Prozent.“
- „Hey Cozmo, mach das Licht im Wohnzimmer blau.“
- „Hey Cozmo, wie ist das Wetter gerade?“ oder „Regnet es morgen in Berlin?“

Cozmo spricht die Ergebnisse; die Netzwerkverbindungen und die Logik laufen in der Mac-Anwendung. Das bestehende Cozmo-SDK braucht dafür keine Smart-Home-Funktion. Bei fehlender Verbindung oder unklaren Wünschen benennt Cozmo den Fehler beziehungsweise fragt nach, statt eine Aktion oder Wetterwerte zu erfinden.

## Philips Hue

Die Hue Bridge stellt eine lokale REST-Schnittstelle bereit. Mac und Bridge müssen sich im selben erreichbaren Netzwerk befinden; die Lampen werden von der Bridge angesprochen. Ein Hue-Cloud-Konto ist für diese lokale Steuerung nicht der Datenweg. [Hue: Support und lokale API](https://developers.meethue.com/explore/support/)

**Empfehlung:** Für eine aktuelle Bridge die Hue API v2 untersuchen und eine etablierte Python-Bibliothek wie [`aiohue`](https://github.com/home-assistant-libs/aiohue) evaluieren. `aiohue` unterstützt laut Projektbeschreibung API v1 und v2 und benötigt Python 3.10 oder neuer. CosmoBots Hauptprozess und SDK-Worker nutzen getrennte Python-Umgebungen; die Hue-Anbindung gehört in den Hauptprozess, nicht in den SDK-Worker mit Python 3.9. Ob Bibliotheksversion, Lizenz und Python-Version vor Ort zusammenpassen, ist bei der Implementierung zu prüfen. Die runde Bridge v1 hat andere Einschränkungen als die neueren Modelle; das vorhandene Modell muss noch festgestellt werden. [Home Assistant: Hue-Modelle und Einschränkungen](https://www.home-assistant.io/integrations/hue)

### Einrichtung und Sicherheit

1. Bridge-Modell und IP-Adresse im eigenen Netz feststellen; automatische Suche nur als Option anbieten. Philips nennt auch einen [Discovery-Endpunkt](https://developers.meethue.com/news/), der jedoch ein externer Dienst ist. Eine manuelle IP-Eingabe soll ebenfalls möglich sein.
2. CosmoBot einmal ausdrücklich mit der Bridge koppeln; dafür muss normalerweise die Taste an der Bridge gedrückt werden. Das genaue Vorgehen und die TLS-Prüfung bei der gewählten Bibliothek und Bridge-Version vor der Implementierung anhand der [Hue-Entwicklerdokumentation](https://developers.meethue.com/new-hue-api/) prüfen.
3. Die erzeugten Zugangsdaten ausschließlich lokal und mit eingeschränkten Dateirechten speichern, niemals im Repository, in der Sprachausgabe oder im Log. Die bestehende `.env` ist von Git ausgeschlossen; ihre bisherige Leselogik in `cosmobot/conversation.py` lädt derzeit nur `OPENAI_API_KEY` und muss für weitere Einstellungen bewusst erweitert werden.
4. Vorhandene Räume und Lampen über die Bridge abfragen und eindeutige Namen verwenden. Bei mehreren Treffern nachfragen; ohne explizites Ziel nicht versehentlich alle Lampen schalten. Räume mit identischen oder ähnlich klingenden Namen und nicht verfügbare Lampen berücksichtigen.
5. Zunächst Ein/Aus, Helligkeit und unterstützte Farben implementieren; danach optional Hue-Szenen. Bridge-Rückmeldungen und Fehler auswerten. Eine angenommene Anfrage ist keine Garantie, dass jede Lampe physisch geschaltet hat; bei Bedarf Status und Erreichbarkeit prüfen und entsprechend formulieren.

Beispiele für vorgeschlagene Module: `cosmobot/hue.py` für Verbindung und Geräte, eine separate Zuordnung von Sprachwünschen zu begrenzten Befehlen und Tests mit einer simulierten Bridge. Geräteaktionen nur bei eindeutiger Absicht ausführen; normale KI-Antworten dürfen keine API-Aufrufe erfinden oder still auslösen. Keine Zugangsdaten an das Dialogmodell senden.

## Wetter

Für eine private Nutzung bietet sich [Open-Meteo](https://open-meteo.com/) an: Die Forecast-API liefert aktuelle Werte und Vorhersagen; der [Geocoding-Dienst](https://open-meteo.com/en/docs/geocoding-api) kann Ortsnamen in Koordinaten umwandeln. Für die nicht kommerzielle Nutzung ist laut Anbieter kein API-Schlüssel nötig. Laut [Nutzungsbedingungen](https://open-meteo.com/en/terms) gelten Limits und CC-BY-4.0-Namensnennung; bei einer späteren kommerziellen Nutzung die Bedingungen erneut prüfen. Standortnamen beziehungsweise Koordinaten werden bei einer Anfrage an Open-Meteo übertragen.

### Vorschlag

- Einen Standardort lokal konfigurierbar machen; ohne Standardort nachfragen. Für explizit genannte Orte die Geocoding-API nutzen; bei mehreren passenden Orten Land oder Region erfragen.
- Für „jetzt“ aktuelle Temperatur und Wettercode abfragen. Für „heute“ und „morgen“ Tageswerte wie Minimum, Maximum und Niederschlagswahrscheinlichkeit nutzen. `timezone=auto` sorgt für ortsbezogene Tagesgrenzen. Die Tageshöchstwahrscheinlichkeit nicht als Wahrscheinlichkeit darstellen, dass es irgendwann am ganzen Tag regnet. [Open-Meteo: Forecast-API](https://open-meteo.com/en/docs)
- Wettercodes in kurze deutsche Sätze übersetzen; Unsicherheit und Datenzeitpunkt angemessen wiedergeben. Niederschlag und Vorhersage nicht als sichere Tatsache ausgeben. Humor darf die gelieferten Daten ergänzen, aber nicht verändern.
- Kurze, begrenzte Timeouts und gegebenenfalls einen kurzen Cache vorsehen. Bei fehlenden Daten oder fehlendem Internet erklärt Cozmo das und erfindet keine Werte.

## Integration in den bestehenden Ablauf

1. Eindeutige Wetter- und Hue-Anfragen vor dem allgemeinen KI-Dialog erkennen; die bestehenden lokalen Befehle in `cosmobot/commands.py` und ihre Verarbeitung in `cosmobot/__main__.py` sind dafür die relevanten Einstiegspunkte.
2. Feste Aktionen und Eingabewerte validieren. Bei freierer Sprache zunächst einen strukturierten Vorschlag erzeugen und lokal überprüfen; unklare, verneinte oder mehrdeutige Aktionen nicht ausführen.
3. Netzwerk- und Geräteantworten getrennt von der Persönlichkeit behandeln. Cozmo darf nur bestätigte Zustände beziehungsweise die tatsächlichen Wetterdaten wiedergeben; die optionale humorvolle Formulierung folgt danach.
4. Unit- und Integrationstests ohne echte Geräte: erfolgreiche und fehlerhafte API-Antworten, fehlende Zugangsdaten, Zeitüberschreitungen, mehrdeutige Namen, ungültige Werte und keine Ausführung bei Verneinung. Anschließend separat mit Bridge, Lampen und Cozmo testen.
5. Nach der Implementierung Einrichtung, Datenschutz, Befehle, Grenzen und Attribution in beiden READMEs dokumentieren.

## Noch offen

- Welches Bridge-Modell und welche Räume beziehungsweise Lampennamen sind vorhanden?
- Welcher Ort soll als Standard für Wetteranfragen dienen?
- Sollen zunächst nur einzelne Räume oder auch Szenen unterstützt werden?
- Hue-API-v2-Details, Zertifikatsprüfung und Kopplung sind vor der Implementierung anhand der für das Bridge-Modell gültigen Entwicklerdokumentation und echter Hardware zu überprüfen. Der vollständige Hue-API-Referenzinhalt war bei dieser Recherche nicht öffentlich abrufbar.

# Hue und Wetter: technische Grundlagen

Stand: 2. Dezember 2026. Die Implementierung liegt im Hauptprozess; das Cozmo-SDK und die iOS-App bleiben für den Roboter nötig. Die Einrichtung und Befehle stehen in der [deutschen README](../README.de.md#hue-wetter-und-uhrzeit).

## Hue Bridge

Die Bridge-API läuft im lokalen Netzwerk. Für aktuelle Bridges verwendet CosmoBot CLIP v2 über HTTPS. Hue kündigt an, dass aktuelle Firmware unverschlüsseltes HTTP nicht mehr unterstützt. Quellen: [Hue Developer Program](https://developers.meethue.com/), [Hue Support: lokale API](https://developers.meethue.com/explore/support/).

Beim ausdrücklichen Koppeln erstellt die Bridge nach einem Tastendruck einen Anwendungsschlüssel. CosmoBot speichert ihn mit lokaler IP-Adresse und SHA-256-Fingerabdruck des Bridge-Zertifikats in `.cosmobot-hue.json` mit Dateimodus 0600. Bei der Ersteinrichtung wird das unter der angegebenen IP präsentierte Zertifikat durch die Bestätigung des Nutzers übernommen; diese erste Verbindung authentifiziert die Bridge nicht unabhängig. Bei späteren Anfragen vergleicht CosmoBot das Zertifikat **vor** der Übertragung des Schlüssels mit dem gespeicherten Fingerabdruck. Bei einem Wechsel wird die Verbindung abgelehnt und die Einrichtung muss erneut erfolgen. Der Schlüssel wird weder ausgegeben noch an OpenAI übergeben. Er gehört nicht ins Repository.

Die API unterscheidet Lampen von Räumen/Zonen und deren `grouped_light`-Dienst. CosmoBot liest die Ressourcenliste und steuert nur ein eindeutig genanntes Ziel; unklare oder verneinte Anforderungen führen keinen Schaltbefehl aus. Ein bestätigter API-Auftrag beweist nicht, dass alle Lampen tatsächlich reagiert haben. Bei Farben sind unterstützte Farbräume und Lampentypen unterschiedlich. [aiohue: Gruppensteuerung](https://github.com/home-assistant-libs/aiohue/blob/main/aiohue/v2/controllers/groups.py) · [Hue API v2](https://developers.meethue.com/develop/hue-api-v2/)

Alte runde Bridges ohne CLIP v2 werden nicht unterstützt. Kopplung, Ressourcenabfrage und das kurzzeitige Schalten einer einzelnen Lampe wurden zusätzlich zu simulierten Antworten mit einer echten Bridge getestet. Weitere Geräte und Firmware-Versionen können sich anders verhalten.

## Wetter

[Open-Meteo](https://open-meteo.com/) liefert aktuelle Bedingungen und Vorhersagen; der [Geocoding-Dienst](https://open-meteo.com/en/docs/geocoding-api) löst den ausdrücklich genannten oder lokal konfigurierten Ort auf. Bei einer Anfrage werden Ortsname und Koordinaten an Open-Meteo übertragen. Für die freie private Nutzung ist kein Schlüssel erforderlich. Bei mehreren passenden Orten wird um eine erneute Frage mit Region oder Land gebeten.

Die Antwort rundet Temperaturen und übersetzt Wettercodes ins Deutsche. Die höchste stündliche Niederschlagswahrscheinlichkeit ist keine Wahrscheinlichkeit, dass es irgendwann am ganzen Tag regnet. Quelle: [Open-Meteo Forecast API](https://open-meteo.com/en/docs). Wetterdaten: [Open-Meteo.com](https://open-meteo.com/), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); die Werte werden gerundet und Codes übersetzt. Die [Nutzungsbedingungen](https://open-meteo.com/en/terms) unterscheiden zwischen privater und kommerzieller Nutzung.

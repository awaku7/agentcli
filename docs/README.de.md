<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Ihre KI-Modelle. Ihre Werkzeuge. Ihre Umgebung.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#schnellstart">Schnellstart</a> ·
  <a href="#oberflächen">Oberflächen</a> ·
  <a href="#sicherheit-und-ihre-daten">Sicherheit</a> ·
  <a href="#was-uag-kann">Funktionen</a> ·
  <a href="#dokumentation">Dokumentation</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Weitere Sprachen</a>
</p>

---

**UAG ist ein quelloffener KI-Agent, der auf Ihrem eigenen Rechner läuft.** Sie wählen das Sprachmodell; UAG gibt ihm Werkzeuge für Ihre Dateien, Ihren Code, den Browser, verbundene Dienste und Geräte. Sie können das Modell wechseln, ohne Ihre Werkzeuge oder Ihre Arbeitsweise zu ändern.

- **Freie Modellwahl.** Über 30 Anbieter, von OpenAI, Claude und Gemini bis zu lokalen Modellen mit Ollama, llama.cpp oder LM Studio.
- **Echte Werkzeuge.** Über 200 sind eingebaut, dazu kommen MCP-Server, Agent Skills und Plugins.
- **Ein Agent, mehrere Oberflächen.** Terminal, Desktop-App, Browser oder ein anderer Agent.

UAG liefert kein Modell mit. Sie brauchen einen API-Schlüssel für einen Cloud-Anbieter oder ein lokal laufendes Modell.

## Schnellstart
<!-- README-SYNC:quick-start -->

Sie brauchen **Python 3.11 oder neuer**. Installieren Sie UAG von [PyPI](https://pypi.org/project/uag/) und starten Sie es in dem Ordner, in dem Sie arbeiten möchten:

```bash
python -m pip install --upgrade uag
uag
```

Ist noch kein Anbieter eingerichtet, startet `uag` einen Einrichtungsassistenten. So starten Sie die Einrichtung selbst:

| Befehl | Öffnet |
| :--- | :--- |
| `uag setup` | Ein Einrichtungsfenster. Es speichert Ihre Einstellungen standardmäßig in der verschlüsselten Datei `.env.sec`. |
| `uag setup --cli` | Der Terminal-Assistent, den `uag` beim ersten Start öffnet. Ohne Verschlüsselung speichert er API-Schlüssel als Klartext in `.env`. |

Stellen Sie dann eine Aufgabe:

```text
> Was hat sich in diesem Git-Repository geändert? Fasse die Risiken zusammen.
> Suche die Migrationsanleitung für diese Bibliothek und nenne die Schritte, die uns betreffen.
> Lies die Dateien in diesem Ordner und schreibe einen einseitigen Bericht.
```

`:help` zeigt die Befehle, `:exit` beendet das Programm. Mit **F12** stoppen Sie eine Antwort.

**Pakete werden bei der ersten Nutzung installiert.** Das Basispaket ist klein. Braucht eine Funktion ein optionales Paket, installiert UAG es mit `pip`. Mit `UAGENT_AUTO_INSTALL=prompt` werden Sie vorher gefragt, mit `off` unterbinden Sie es. So installieren Sie die wichtigsten Gruppen vorab:

```bash
python -m pip install "uag[core,providers,tools]"
```

Für Windows erklärt die [Installationsanleitung](QUICKSTART.md) jeden Schritt, auch die virtuelle Umgebung.

## Oberflächen
<!-- README-SYNC:interfaces -->

Alle nutzen denselben Agenten und dieselben Werkzeuge.

| Oberfläche | Start | Hinweise |
| :--- | :--- | :--- |
| **CLI** | `uag` | Arbeit im Terminal, Skripte und Automatisierung |
| **Desktop** | `uagg` | Eigenes Fenster |
| **Web** | `uagw` | Chat und Räume im Browser, standardmäßig nur auf diesem Rechner |
| **A2A-Server** | `uaga` | Andere Agenten können UAG aufrufen; erfordert `UAGENT_A2A_TOKEN` |
| **VS Code** | [Anleitung zur Erweiterung](VSCODE.md) (Japanisch) | Wird aus diesem Repository gebaut |

Richten Sie einen Anbieter ein, bevor Sie etwas anderes als die CLI starten. Desktop und Web brauchen zusätzliche Pakete:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Siehe [Startoptionen](USAGE.de.md) und [Tastenkürzel](KEYBOARD.md).

## Sicherheit und Ihre Daten
<!-- README-SYNC:safety -->

UAG kann Dateien ändern, Befehle ausführen und externe Dienste aufrufen. Diese Voreinstellungen sollten Sie vorher kennen:

- **Werkzeuge laufen mit Ihren Rechten.** CLI, Desktop-App, die Weboberfläche auf diesem Rechner und der A2A-Server laufen **standardmäßig ohne Sandbox**.
- **Ihre Daten gehen an das gewählte Modell.** Eingaben sowie Dateiinhalte und Werkzeugergebnisse, die der Agent liest, werden an diesen Anbieter gesendet. Bei einem lokalen Modell bleiben sie auf Ihrem Rechner, sofern kein Werkzeug einen externen Dienst aufruft.
- **Heikle Vorgänge können vorher nachfragen.** Werkzeuge bitten mit `human_ask` um Bestätigung. Der Auto-Pilot überspringt diese Fragen, außer Sie stellen ein Werkzeug auf [immer bestätigen](auto-pilot-absconfirm.md) (Japanisch).
- **Zugangsdaten lassen sich verschlüsseln**, in `.env.sec` oder in der Anmeldeinformationsverwaltung Ihres Betriebssystems.
- **OpenTelemetry ist aus**, bis Sie es einschalten.

Wenn Sie die Weboberfläche im Netzwerk freigeben, wird die MXC-Sandbox aktiviert; ist sie nicht verfügbar, laufen keine Werkzeuge. Der A2A-Server lauscht standardmäßig auf allen Netzwerkschnittstellen und nutzt eine Sandbox nur, wenn Sie eine auswählen. Lesen Sie vor der Freigabe:

- [Sandbox-Voreinstellungen für Remote-Web und A2A](REMOTE_MXC_DEFAULT.md)
- [Sandbox-Unterstützung je Plattform](SANDBOX_MXC.md)
- [Web-Anmeldung und Räume](WEB_IDENTITY_MEMORY.md)
- [Richtlinien für Organisationen](ENTERPRISE_POLICY.md)

## Was UAG kann
<!-- README-SYNC:capabilities -->

| Bereich | Beispiele |
| :--- | :--- |
| **Code** | Repository durchsuchen, Git-Verlauf prüfen, Dateien bearbeiten, Linter und Tests ausführen |
| **Dokumente und Medien** | Office-Dateien und PDFs lesen und schreiben, Bilder analysieren und erzeugen, Audio transkribieren |
| **Web** | Suchen, Seiten abrufen und einen Browser steuern |
| **Dienste** | Cloud-Plattformen, Nachrichtendienste und beliebige MCP-Server |
| **Geräte** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Sprache** | Gespräche in Echtzeit (optional) |

### Modelle und Anbieter
<!-- README-SYNC:providers -->

Mit `UAGENT_PROVIDER` wechseln Sie den Anbieter; Ihre Werkzeuge bleiben gleich.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, und weitere
- **Lokal:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Siehe [alle Anbietereinstellungen](ENVIRONMENT.md).

### Werkzeuge, Skills und Plugins
<!-- README-SYNC:extensions -->

Der Agent sucht Werkzeuge mit `tool_catalog` und lädt sie mit `tool_load`. So füllt auch ein großer Katalog nicht den Kontext des Modells. Sie können weitere hinzufügen, ohne UAG selbst zu ändern:

| Hinzufügen | Einstieg |
| :--- | :--- |
| Agent Skills von SkillsMP oder ClawHub | `:skills mp_search <Suchwörter>` |
| Mit Claude Code kompatible Plugins | `:plugin install <Quelle>` |
| MCP-Server | [Anleitung zu MCP und OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Eigene Werkzeuge in Python oder Rust | [Anleitung zum Erstellen von Werkzeugen](TOOL_CREATOR_GUIDE.de.md) |

Plugins und eigene Werkzeuge sind Code, der auf Ihrem Rechner läuft. Installieren Sie nur, was Sie für vertrauenswürdig halten.

### Lange Aufgaben und Automatisierung
<!-- README-SYNC:automation -->

- **[Auto-Pilot](README_AUTO.md):** `:auto <Ziel>` arbeitet über mehrere Runden, bis das Ziel erreicht ist. **F12** stoppt ihn.
- **[Unteragenten](MULTI_AGENT_RUNTIME.md):** teilen Arbeit zwischen Agenten auf, wo möglich parallel.
- **[Geplante Aufgaben](SET_TIMER.md):** führen eine Anweisung später aus, auch wenn UAG nicht läuft.

### Sitzungen und Gedächtnis
<!-- README-SYNC:context-memory -->

- **Sitzungen** werden in SQLite gespeichert, sodass Sie frühere Arbeit suchen und fortsetzen können.
- **[Gedächtnis](MEMORY.md)** bewahrt Informationen, die UAG sich über Sitzungen hinweg merken soll.
- **[Lange Ergebnisse](CONTEXT_COMPRESSION.de.md)** werden als Dateien gespeichert. Der Agent liest mit `artifact_read` nur den nötigen Teil.

### Sprachen
<!-- README-SYNC:languages -->

UAG gibt es in 38 Sprachen. Übersetzt ist nicht nur die Oberfläche, sondern auch, was das Modell liest: Systemprompt, Werkzeugbeschreibungen und Suchbegriffe für Werkzeuge.

## Dokumentation
<!-- README-SYNC:documentation -->

| Einrichten und nutzen | Erweitern und entwickeln |
| :--- | :--- |
| [Schnellstart für Windows](QUICKSTART.md) | [Anleitung zum Erstellen von Werkzeugen](TOOL_CREATOR_GUIDE.de.md) |
| [Startoptionen und Befehle](USAGE.de.md) | [Plugin-Entwicklung](../src/uagent/docs/DEVELOP_PLUGIN.md) (Japanisch) |
| [Einstellungen und Anbieter](ENVIRONMENT.md) | [Architektur](ARCHITECTURE.md) |
| [Nachrichtenwerkzeuge](COMMUNICATION.md) | [Entwicklerhandbuch](../src/uagent/docs/DEVELOP.md) |
| [IoT-Geräte](IOT_USECASE.md) | [Observability](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

Der [Dokumentationsindex](INDEX.md) führt alles auf. Diese README gibt es auch in [weiteren Sprachen](README.translations.md).

## Mitwirken
<!-- README-SYNC:contributing -->

Issues, Korrekturen an der Dokumentation, Übersetzungen, Werkzeuge und gezielte Pull Requests sind willkommen. So richten Sie eine Entwicklungskopie ein:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Führen Sie vor einem Pull Request mit Änderungen am Python-Code die Prüfungen und die zugehörigen Tests aus:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Einzelheiten stehen in [AGENTS.md](../AGENTS.md) und im [Entwicklerhandbuch](../src/uagent/docs/DEVELOP.md).

## Lizenz
<!-- README-SYNC:license -->

UAG steht unter der [Apache License 2.0](../LICENSE). Die Lizenzen von Abhängigkeiten und mitgelieferten Daten stehen in [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

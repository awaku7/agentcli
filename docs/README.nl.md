<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Uw AI-modellen. Uw hulpmiddelen. Uw omgeving.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#snel-aan-de-slag">Snel aan de slag</a> ·
  <a href="#interfaces">Interfaces</a> ·
  <a href="#veiligheid-en-uw-gegevens">Veiligheid</a> ·
  <a href="#wat-uag-kan">Mogelijkheden</a> ·
  <a href="#documentatie">Documentatie</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Andere talen</a>
</p>

---

**UAG is een open-source AI-agent die op uw eigen computer draait.** U kiest het taalmodel; UAG geeft het tools om te werken met uw bestanden, code, browser, gekoppelde diensten en apparaten. U kunt van model wisselen zonder uw tools of werkwijze te veranderen.

- **Elk model.** Meer dan 30 providers, van OpenAI, Claude en Gemini tot lokale modellen via Ollama, llama.cpp of LM Studio.
- **Echte tools.** Meer dan 200 ingebouwd, plus MCP-servers, Agent Skills en plugins.
- **Eén agent, meerdere interfaces.** Terminal, desktop-app, browser of een andere agent.

UAG levert geen model mee. U hebt een API-sleutel van een cloudprovider nodig, of een model dat lokaal draait.

## Snel aan de slag
<!-- README-SYNC:quick-start -->

U hebt **Python 3.11 of nieuwer** nodig. Installeer UAG via [PyPI](https://pypi.org/project/uag/) en start het in de map waarin u wilt werken:

```bash
python -m pip install --upgrade uag
uag
```

Als er nog geen provider is ingesteld, start `uag` een installatiewizard. Zo opent u de instellingen zelf:

| Opdracht | Opent |
| :--- | :--- |
| `uag setup` | Een instellingenvenster. Uw instellingen worden standaard opgeslagen in het versleutelde bestand `.env.sec`. |
| `uag setup --cli` | De wizard in de terminal, die `uag` bij de eerste start opent. Als u geen versleuteling kiest, worden API-sleutels als leesbare tekst opgeslagen in `.env`. |

Geef daarna een opdracht:

```text
> Wat is er veranderd in deze Git-repository? Vat de risico's samen.
> Zoek de migratiehandleiding voor deze bibliotheek en noem de stappen die ons raken.
> Lees de bestanden in deze map en schrijf een rapport van één pagina.
```

Typ `:help` voor de opdrachten en `:exit` om af te sluiten. Druk op **F12** om een antwoord te stoppen.

**Pakketten worden bij het eerste gebruik geïnstalleerd.** Het basispakket is klein, dus UAG voert `pip` uit om een optioneel pakket toe te voegen zodra een functie het nodig heeft. Stel `UAGENT_AUTO_INSTALL=prompt` in om eerst een vraag te krijgen, of `off` om het te voorkomen. Zo installeert u de belangrijkste groepen vooraf:

```bash
python -m pip install "uag[core,providers,tools]"
```

Voor Windows beschrijft de [installatiehandleiding](QUICKSTART.md) elke stap, inclusief de virtuele omgeving.

## Interfaces
<!-- README-SYNC:interfaces -->

Ze gebruiken allemaal dezelfde agent en dezelfde tools.

| Interface | Starten met | Opmerkingen |
| :--- | :--- | :--- |
| **CLI** | `uag` | Werken in de terminal, scripts en automatisering |
| **Desktop** | `uagg` | Eigen venster |
| **Web** | `uagw` | Chatten en ruimtes in de browser, standaard alleen op deze computer |
| **A2A-server** | `uaga` | Laat andere agents UAG aanroepen; vereist `UAGENT_A2A_TOKEN` |
| **VS Code** | [Handleiding voor de extensie](VSCODE.md) (Japans) | Te bouwen vanuit deze repository |

Stel een provider in voordat u iets anders dan de CLI start. De desktop- en webinterface hebben extra pakketten nodig:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Zie [opstartopties](USAGE.nl.md) en [sneltoetsen](KEYBOARD.md).

## Veiligheid en uw gegevens
<!-- README-SYNC:safety -->

UAG kan bestanden wijzigen, opdrachten uitvoeren en externe diensten aanroepen. Ken deze standaardinstellingen voordat u het werk geeft:

- **Tools draaien met uw rechten.** De CLI, de desktop-app, de webinterface op deze computer en de A2A-server draaien **standaard niet in een sandbox**.
- **Uw gegevens gaan naar het model dat u kiest.** Prompts en de bestandsinhoud en toolresultaten die de agent leest, worden naar die provider gestuurd. Met een lokaal model blijven ze op uw computer, tenzij een tool een externe dienst aanroept.
- **Gevoelige handelingen kunnen eerst om toestemming vragen.** Tools vragen met `human_ask` om bevestiging. Auto-pilot slaat deze vragen over, tenzij u een tool instelt op [altijd bevestigen](auto-pilot-absconfirm.md) (Japans).
- **Inloggegevens kunnen worden versleuteld**, in `.env.sec` of in het wachtwoordbeheer van uw besturingssysteem.
- **OpenTelemetry staat uit** totdat u het inschakelt.

Als u de webinterface openstelt voor een netwerk, wordt de MXC-sandbox ingeschakeld; is die niet beschikbaar, dan worden tools niet uitgevoerd. De A2A-server luistert standaard op alle netwerkinterfaces en gebruikt alleen een sandbox als u er een kiest. Lees dit voordat u een van beide openstelt:

- [Standaardinstellingen van de sandbox voor extern web en A2A](REMOTE_MXC_DEFAULT.md)
- [Sandboxondersteuning per platform](SANDBOX_MXC.md)
- [Aanmelden op het web en ruimtes](WEB_IDENTITY_MEMORY.md)
- [Beleid voor organisaties](ENTERPRISE_POLICY.md)

## Wat UAG kan
<!-- README-SYNC:capabilities -->

| Gebied | Voorbeelden |
| :--- | :--- |
| **Code** | Een repository doorzoeken, Git-geschiedenis bekijken, bestanden bewerken, linters en tests uitvoeren |
| **Documenten en media** | Office-bestanden en pdf's lezen en schrijven, afbeeldingen analyseren en maken, audio transcriberen |
| **Web** | Zoeken, pagina's ophalen en een browser automatiseren |
| **Diensten** | Cloudplatforms, berichtendiensten en elke MCP-server |
| **Apparaten** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Spraak** | Realtime gesprekken (optioneel) |

### Modellen en providers
<!-- README-SYNC:providers -->

Stel `UAGENT_PROVIDER` in om van provider te wisselen; uw tools blijven hetzelfde.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, en meer
- **Lokaal:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Zie [alle providerinstellingen](ENVIRONMENT.md).

### Tools, skills en plugins
<!-- README-SYNC:extensions -->

De agent zoekt tools met `tool_catalog` en laadt ze met `tool_load`, zodat een grote catalogus de context van het model niet vult. U kunt meer toevoegen zonder UAG zelf te wijzigen:

| Toevoegen | Begin met |
| :--- | :--- |
| Agent Skills van SkillsMP of ClawHub | `:skills mp_search <woorden>` |
| Plugins die werken met Claude Code | `:plugin install <bron>` |
| MCP-servers | [Handleiding voor MCP en OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Uw eigen tools in Python of Rust | [Handleiding voor het maken van tools](TOOL_CREATOR_GUIDE.nl.md) |

Plugins en eigen tools zijn code die op uw computer draait. Installeer alleen wat u vertrouwt.

### Lange taken en automatisering
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <doel>` werkt meerdere rondes door tot het doel is bereikt. **F12** stopt het.
- **[Subagents](MULTI_AGENT_RUNTIME.md):** verdelen werk over agents, waar mogelijk parallel.
- **[Geplande taken](SET_TIMER.md):** voeren een opdracht later uit, ook als UAG niet draait.

### Sessies en geheugen
<!-- README-SYNC:context-memory -->

- **Sessies** worden opgeslagen in SQLite, zodat u eerder werk kunt opzoeken en hervatten.
- **[Geheugen](MEMORY.md)** bewaart wat UAG tussen sessies moet onthouden.
- **[Lange resultaten](CONTEXT_COMPRESSION.nl.md)** worden als bestand opgeslagen. De agent leest met `artifact_read` alleen het deel dat nodig is.

### Talen
<!-- README-SYNC:languages -->

UAG is beschikbaar in 38 talen. De vertaling omvat de interface en ook wat het model leest: de systeemprompt, toolbeschrijvingen en zoektermen voor tools.

## Documentatie
<!-- README-SYNC:documentation -->

| Instellen en gebruiken | Uitbreiden en ontwikkelen |
| :--- | :--- |
| [Snel aan de slag op Windows](QUICKSTART.md) | [Handleiding voor het maken van tools](TOOL_CREATOR_GUIDE.nl.md) |
| [Opstartopties en opdrachten](USAGE.nl.md) | [Pluginontwikkeling](../src/uagent/docs/DEVELOP_PLUGIN.md) (Japans) |
| [Instellingen en providers](ENVIRONMENT.md) | [Architectuur](ARCHITECTURE.md) |
| [Berichtentools](COMMUNICATION.md) | [Ontwikkelaarshandleiding](../src/uagent/docs/DEVELOP.md) |
| [IoT-apparaten](IOT_USECASE.md) | [Observability](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

De [documentatie-index](INDEX.md) bevat alles. Deze README is ook beschikbaar in [andere talen](README.translations.md).

## Bijdragen
<!-- README-SYNC:contributing -->

Issues, verbeteringen aan de documentatie, vertalingen, tools en gerichte pull requests zijn welkom. Zo zet u een ontwikkelkopie op:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Voer vóór een pull request die Python-code wijzigt de controles en de bijbehorende tests uit:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) en de [ontwikkelaarshandleiding](../src/uagent/docs/DEVELOP.md) bevatten de details.

## Licentie
<!-- README-SYNC:license -->

UAG wordt uitgebracht onder de [Apache License 2.0](../LICENSE). Licenties van afhankelijkheden en meegeleverde gegevens staan in [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

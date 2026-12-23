<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Dine AI-modeller. Dine værktøjer. Dit miljø.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#kom-hurtigt-i-gang">Kom hurtigt i gang</a> ·
  <a href="#grænseflader">Grænseflader</a> ·
  <a href="#sikkerhed-og-dine-data">Sikkerhed</a> ·
  <a href="#hvad-uag-kan">Funktioner</a> ·
  <a href="#dokumentation">Dokumentation</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Andre sprog</a>
</p>

---

**UAG er en AI-agent med åben kildekode, der kører på din egen computer.** Du vælger sprogmodellen; UAG giver den værktøjer til at arbejde med dine filer, din kode, browseren, tilsluttede tjenester og enheder. Du kan skifte model uden at ændre værktøjer eller arbejdsgang.

- **Den model, du vil have.** Over 30 udbydere, fra OpenAI, Claude og Gemini til lokale modeller via Ollama, llama.cpp eller LM Studio.
- **Rigtige værktøjer.** Over 200 er indbygget, og dertil kommer MCP-servere, Agent Skills og plugins.
- **Én agent, flere grænseflader.** Terminal, skrivebordsapp, browser eller en anden agent.

UAG indeholder ikke en model. Du skal bruge en API-nøgle til en cloududbyder eller en model, der kører lokalt.

## Kom hurtigt i gang
<!-- README-SYNC:quick-start -->

Du skal bruge **Python 3.11 eller nyere**. Installer UAG fra [PyPI](https://pypi.org/project/uag/), og start det i den mappe, du vil arbejde i:

```bash
python -m pip install --upgrade uag
uag
```

Hvis der endnu ikke er konfigureret en udbyder, starter `uag` en opsætningsguide. Sådan åbner du selv opsætningen:

| Kommando | Åbner |
| :--- | :--- |
| `uag setup` | Et opsætningsvindue. Som standard gemmes indstillingerne i den krypterede fil `.env.sec`. |
| `uag setup --cli` | Guiden i terminalen, som `uag` åbner ved første start. Hvis du ikke vælger kryptering, gemmes API-nøgler som klartekst i `.env`. |

Bed derefter om noget:

```text
> Hvad er ændret i dette Git-repository? Opsummer risiciene.
> Find migreringsguiden til dette bibliotek, og list de trin, der påvirker os.
> Læs filerne i denne mappe, og skriv en rapport på én side.
```

Skriv `:help` for at se kommandoer og `:exit` for at afslutte. Tryk på **F12** for at stoppe et svar.

**Pakker installeres ved første brug.** Basispakken er lille, så UAG kører `pip` for at tilføje en valgfri pakke, når en funktion har brug for den. Angiv `UAGENT_AUTO_INSTALL=prompt` for at blive spurgt først, eller `off` for at forhindre det. Sådan installerer du hovedgrupperne på forhånd:

```bash
python -m pip install "uag[core,providers,tools]"
```

Til Windows gennemgår [installationsguiden](QUICKSTART.md) hvert trin, også det virtuelle miljø.

## Grænseflader
<!-- README-SYNC:interfaces -->

De bruger alle den samme agent og de samme værktøjer.

| Grænseflade | Start med | Bemærkninger |
| :--- | :--- | :--- |
| **CLI** | `uag` | Arbejde i terminalen, scripts og automatisering |
| **Skrivebord** | `uagg` | Eget vindue |
| **Web** | `uagw` | Chat og rum i browseren, som standard kun på denne computer |
| **A2A-server** | `uaga` | Lader andre agenter kalde UAG; kræver `UAGENT_A2A_TOKEN` |
| **VS Code** | [Guide til udvidelsen](VSCODE.md) (japansk) | Bygges fra dette repository |

Konfigurer en udbyder, før du starter andet end CLI. Skrivebords- og webgrænsefladerne kræver ekstra pakker:

```bash
# Skrivebord
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Se [startindstillinger](USAGE.da.md) og [tastaturgenveje](KEYBOARD.md).

## Sikkerhed og dine data
<!-- README-SYNC:safety -->

UAG kan ændre filer, køre kommandoer og kalde eksterne tjenester. Kend disse standardindstillinger, før du giver det arbejde:

- **Værktøjer kører med dine rettigheder.** CLI, skrivebordsappen, webgrænsefladen på denne computer og A2A-serveren kører **som standard ikke i en sandkasse**.
- **Dine data sendes til den model, du vælger.** Det, du skriver, samt det filindhold og de værktøjsresultater, agenten læser, sendes til udbyderen. Med en lokal model bliver de på din computer, medmindre et værktøj kalder en ekstern tjeneste.
- **Følsomme handlinger kan spørge først.** Værktøjer bruger `human_ask` til at bede om bekræftelse. Auto-pilot springer spørgsmålene over, medmindre du indstiller et værktøj til [bekræft altid](auto-pilot-absconfirm.md) (japansk).
- **Loginoplysninger kan krypteres**, i `.env.sec` eller i operativsystemets administration af loginoplysninger.
- **OpenTelemetry er slået fra**, indtil du slår det til.

Når du åbner webgrænsefladen mod et netværk, aktiveres MXC-sandkassen; er den ikke tilgængelig, kører værktøjerne ikke. A2A-serveren lytter som standard på alle netværksgrænseflader og bruger kun en sandkasse, hvis du vælger en. Læs dette, før du gør en af dem tilgængelig:

- [Standardindstillinger for sandkassen til fjernweb og A2A](REMOTE_MXC_DEFAULT.md)
- [Understøttelse af sandkassen pr. platform](SANDBOX_MXC.md)
- [Weblogin og rum](WEB_IDENTITY_MEMORY.md)
- [Politikker for organisationer](ENTERPRISE_POLICY.md)

## Hvad UAG kan
<!-- README-SYNC:capabilities -->

| Område | Eksempler |
| :--- | :--- |
| **Kode** | Søge i et repository, gennemgå Git-historik, redigere filer, køre linters og test |
| **Dokumenter og medier** | Læse og skrive Office-filer og PDF'er, analysere og generere billeder, transskribere lyd |
| **Web** | Søge, hente sider og automatisere en browser |
| **Tjenester** | Cloudplatforme, beskedtjenester og enhver MCP-server |
| **Enheder** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Stemme** | Samtale i realtid (valgfrit) |

### Modeller og udbydere
<!-- README-SYNC:providers -->

Angiv `UAGENT_PROVIDER` for at skifte udbyder; dine værktøjer er de samme.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, med flere
- **Lokalt:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Se [alle udbyderindstillinger](ENVIRONMENT.md).

### Værktøjer, skills og plugins
<!-- README-SYNC:extensions -->

Agenten finder værktøjer med `tool_catalog` og indlæser dem med `tool_load`, så et stort katalog ikke fylder modellens kontekst. Du kan tilføje flere uden at ændre selve UAG:

| Tilføj | Begynd med |
| :--- | :--- |
| Agent Skills fra SkillsMP eller ClawHub | `:skills mp_search <søgeord>` |
| Plugins, der er kompatible med Claude Code | `:plugin install <kilde>` |
| MCP-servere | [Guide til MCP og OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Dine egne værktøjer i Python eller Rust | [Guide til at lave værktøjer](TOOL_CREATOR_GUIDE.da.md) |

Plugins og egne værktøjer er kode, der kører på din computer. Installer kun dem, du stoler på.

### Lange opgaver og automatisering
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <mål>` arbejder videre i flere runder, til målet er nået. **F12** stopper den.
- **[Underagenter](MULTI_AGENT_RUNTIME.md):** deler arbejdet mellem agenter, parallelt hvor det er muligt.
- **[Planlagte opgaver](SET_TIMER.md):** kører en instruktion senere, også når UAG ikke kører.

### Sessioner og hukommelse
<!-- README-SYNC:context-memory -->

- **Sessioner** gemmes i SQLite, så du kan søge i og genoptage tidligere arbejde.
- **[Hukommelsen](MEMORY.md)** bevarer det, du vil have UAG til at huske mellem sessioner.
- **[Lange resultater](CONTEXT_COMPRESSION.da.md)** gemmes som filer. Agenten læser kun den nødvendige del med `artifact_read`.

### Sprog
<!-- README-SYNC:languages -->

UAG findes på 38 sprog. Oversættelsen dækker både grænsefladen og det, modellen læser: systemprompten, værktøjsbeskrivelser og søgeord for værktøjer.

## Dokumentation
<!-- README-SYNC:documentation -->

| Opsætning og brug | Udvidelse og udvikling |
| :--- | :--- |
| [Hurtig start på Windows](QUICKSTART.md) | [Guide til at lave værktøjer](TOOL_CREATOR_GUIDE.da.md) |
| [Startindstillinger og kommandoer](USAGE.da.md) | [Udvikling af plugins](../src/uagent/docs/DEVELOP_PLUGIN.md) (japansk) |
| [Indstillinger og udbydere](ENVIRONMENT.md) | [Arkitektur](ARCHITECTURE.md) |
| [Beskedværktøjer](COMMUNICATION.md) | [Udviklerguide](../src/uagent/docs/DEVELOP.md) |
| [IoT-enheder](IOT_USECASE.md) | [Observerbarhed](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Dokumentationsindekset](INDEX.md) viser det hele. Denne README findes også på [andre sprog](README.translations.md).

## Bidrag
<!-- README-SYNC:contributing -->

Issues, rettelser til dokumentationen, oversættelser, værktøjer og afgrænsede pull requests er velkomne. Sådan laver du en udviklingskopi:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Kør kontrollerne og de test, der vedrører din ændring, før du sender en pull request, der ændrer Python-kode:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) og [udviklerguiden](../src/uagent/docs/DEVELOP.md) indeholder detaljerne.

## Licens
<!-- README-SYNC:license -->

UAG udgives under [Apache License 2.0](../LICENSE). Licenser for afhængigheder og medfølgende data står i [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

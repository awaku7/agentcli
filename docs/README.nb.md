<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Dine KI-modeller. Dine verktøy. Ditt miljø.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#kom-raskt-i-gang">Kom raskt i gang</a> ·
  <a href="#grensesnitt">Grensesnitt</a> ·
  <a href="#sikkerhet-og-dine-data">Sikkerhet</a> ·
  <a href="#hva-uag-kan-gjøre">Funksjoner</a> ·
  <a href="#dokumentasjon">Dokumentasjon</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Andre språk</a>
</p>

---

**UAG er en KI-agent med åpen kildekode som kjører på din egen maskin.** Du velger språkmodellen; UAG gir den verktøy for å arbeide med filene dine, kode, nettleser, tilkoblede tjenester og enheter. Du kan bytte modell uten å endre verktøy eller arbeidsmåte.

- **Modellen du vil ha.** Over 30 leverandører, fra OpenAI, Claude og Gemini til lokale modeller via Ollama, llama.cpp eller LM Studio.
- **Ekte verktøy.** Over 200 er innebygd, i tillegg til MCP-servere, Agent Skills og programtillegg.
- **Én agent, flere grensesnitt.** Terminal, skrivebordsapp, nettleser eller en annen agent.

UAG leverer ikke med en modell. Du trenger en API-nøkkel til en skyleverandør eller en modell som kjører lokalt.

## Kom raskt i gang
<!-- README-SYNC:quick-start -->

Du trenger **Python 3.11 eller nyere**. Installer UAG fra [PyPI](https://pypi.org/project/uag/), og start det i mappen du vil arbeide i:

```bash
python -m pip install --upgrade uag
uag
```

Hvis ingen leverandør er konfigurert ennå, starter `uag` en oppsettsveiviser. Slik åpner du oppsettet selv:

| Kommando | Åpner |
| :--- | :--- |
| `uag setup` | Et oppsettsvindu. Som standard lagres innstillingene i den krypterte filen `.env.sec`. |
| `uag setup --cli` | Veiviseren i terminalen, som `uag` åpner ved første oppstart. Hvis du ikke velger kryptering, lagres API-nøkler som klartekst i `.env`. |

Be deretter om noe:

```text
> Hva er endret i dette Git-repositoriet? Oppsummer risikoene.
> Finn migreringsveiledningen for dette biblioteket, og list opp trinnene som gjelder oss.
> Les filene i denne mappen, og skriv en rapport på én side.
```

Skriv `:help` for å se kommandoer og `:exit` for å avslutte. Trykk på **F12** for å stoppe et svar.

**Pakker installeres ved første gangs bruk.** Grunnpakken er liten, så UAG kjører `pip` for å legge til en valgfri pakke når en funksjon trenger den. Sett `UAGENT_AUTO_INSTALL=prompt` for å bli spurt først, eller `off` for å hindre det. Slik installerer du hovedgruppene på forhånd:

```bash
python -m pip install "uag[core,providers,tools]"
```

For Windows går [installasjonsveiledningen](QUICKSTART.md) gjennom hvert trinn, også det virtuelle miljøet.

## Grensesnitt
<!-- README-SYNC:interfaces -->

Alle bruker den samme agenten og de samme verktøyene.

| Grensesnitt | Start med | Merknader |
| :--- | :--- | :--- |
| **CLI** | `uag` | Arbeid i terminalen, skript og automatisering |
| **Skrivebord** | `uagg` | Eget vindu |
| **Web** | `uagw` | Chat og rom i nettleseren, som standard bare på denne maskinen |
| **A2A-server** | `uaga` | Lar andre agenter kalle UAG; krever `UAGENT_A2A_TOKEN` |
| **VS Code** | [Veiledning for utvidelsen](VSCODE.md) (japansk) | Bygges fra dette repositoriet |

Konfigurer en leverandør før du starter noe annet enn CLI. Skrivebords- og nettgrensesnittet trenger ekstra pakker:

```bash
# Skrivebord
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Se [oppstartsvalg](USAGE.nb.md) og [hurtigtaster](KEYBOARD.md).

## Sikkerhet og dine data
<!-- README-SYNC:safety -->

UAG kan endre filer, kjøre kommandoer og kalle eksterne tjenester. Kjenn til disse standardinnstillingene før du gir det arbeid:

- **Verktøy kjører med dine tillatelser.** CLI, skrivebordsappen, nettgrensesnittet på denne maskinen og A2A-serveren kjører **som standard ikke i en sandkasse**.
- **Dataene dine sendes til modellen du velger.** Det du skriver, og filinnholdet og verktøyresultatene agenten leser, sendes til leverandøren. Med en lokal modell blir de på maskinen din, med mindre et verktøy kaller en ekstern tjeneste.
- **Følsomme handlinger kan spørre først.** Verktøy bruker `human_ask` for å be om bekreftelse. Auto-pilot hopper over spørsmålene, med mindre du setter et verktøy til [bekreft alltid](auto-pilot-absconfirm.md) (japansk).
- **Påloggingsinformasjon kan krypteres**, i `.env.sec` eller i operativsystemets legitimasjonsbehandling.
- **OpenTelemetry er av** til du slår det på.

Når du åpner nettgrensesnittet mot et nettverk, slås MXC-sandkassen på; er den ikke tilgjengelig, kjører ikke verktøyene. A2A-serveren lytter som standard på alle nettverksgrensesnitt og bruker bare en sandkasse hvis du velger en. Les dette før du gjør noen av dem tilgjengelig:

- [Standardinnstillinger for sandkassen for eksternt nett og A2A](REMOTE_MXC_DEFAULT.md)
- [Støtte for sandkassen per plattform](SANDBOX_MXC.md)
- [Nettpålogging og rom](WEB_IDENTITY_MEMORY.md)
- [Retningslinjer for organisasjoner](ENTERPRISE_POLICY.md)

## Hva UAG kan gjøre
<!-- README-SYNC:capabilities -->

| Område | Eksempler |
| :--- | :--- |
| **Kode** | Søke i et repositorium, se på Git-historikk, redigere filer, kjøre lintere og tester |
| **Dokumenter og medier** | Lese og skrive Office-filer og PDF-er, analysere og lage bilder, transkribere lyd |
| **Nett** | Søke, hente sider og automatisere en nettleser |
| **Tjenester** | Skyplattformer, meldingstjenester og enhver MCP-server |
| **Enheter** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Tale** | Samtale i sanntid (valgfritt) |

### Modeller og leverandører
<!-- README-SYNC:providers -->

Sett `UAGENT_PROVIDER` for å bytte leverandør; verktøyene dine er de samme.

- **Sky:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, med flere
- **Lokalt:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Se [alle leverandørinnstillinger](ENVIRONMENT.md).

### Verktøy, skills og programtillegg
<!-- README-SYNC:extensions -->

Agenten finner verktøy med `tool_catalog` og laster dem med `tool_load`, slik at en stor katalog ikke fyller modellens kontekst. Du kan legge til flere uten å endre selve UAG:

| Legg til | Begynn med |
| :--- | :--- |
| Agent Skills fra SkillsMP eller ClawHub | `:skills mp_search <søkeord>` |
| Programtillegg som er kompatible med Claude Code | `:plugin install <kilde>` |
| MCP-servere | [Veiledning for MCP og OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Egne verktøy i Python eller Rust | [Veiledning for å lage verktøy](TOOL_CREATOR_GUIDE.nb.md) |

Programtillegg og egne verktøy er kode som kjører på maskinen din. Installer bare dem du stoler på.

### Lange oppgaver og automatisering
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <mål>` arbeider videre i flere runder til målet er nådd. **F12** stopper den.
- **[Underagenter](MULTI_AGENT_RUNTIME.md):** deler arbeidet mellom agenter, parallelt der det er mulig.
- **[Planlagte oppgaver](SET_TIMER.md):** kjører en instruksjon senere, også når UAG ikke kjører.

### Økter og minne
<!-- README-SYNC:context-memory -->

- **Økter** lagres i SQLite, slik at du kan søke i og gjenoppta tidligere arbeid.
- **[Minnet](MEMORY.md)** tar vare på det du vil at UAG skal huske mellom økter.
- **[Lange resultater](CONTEXT_COMPRESSION.nb.md)** lagres som filer. Agenten leser bare den delen den trenger med `artifact_read`.

### Språk
<!-- README-SYNC:languages -->

UAG finnes på 38 språk. Oversettelsen dekker både grensesnittet og det modellen leser: systemprompten, verktøybeskrivelser og søkeord for verktøy.

## Dokumentasjon
<!-- README-SYNC:documentation -->

| Oppsett og bruk | Utvidelse og utvikling |
| :--- | :--- |
| [Hurtigstart for Windows](QUICKSTART.md) | [Veiledning for å lage verktøy](TOOL_CREATOR_GUIDE.nb.md) |
| [Oppstartsvalg og kommandoer](USAGE.nb.md) | [Utvikling av programtillegg](../src/uagent/docs/DEVELOP_PLUGIN.md) (japansk) |
| [Innstillinger og leverandører](ENVIRONMENT.md) | [Arkitektur](ARCHITECTURE.md) |
| [Meldingsverktøy](COMMUNICATION.md) | [Utviklerveiledning](../src/uagent/docs/DEVELOP.md) |
| [IoT-enheter](IOT_USECASE.md) | [Observerbarhet](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Dokumentasjonsindeksen](INDEX.md) viser alt. Denne README-filen finnes også på [andre språk](README.translations.md).

## Bidra
<!-- README-SYNC:contributing -->

Saker, rettelser i dokumentasjonen, oversettelser, verktøy og avgrensede pull requests er velkomne. Slik setter du opp en utviklingskopi:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Kjør kontrollene og testene som gjelder endringen din, før du sender en pull request som endrer Python-kode:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) og [utviklerveiledningen](../src/uagent/docs/DEVELOP.md) har detaljene.

## Lisens
<!-- README-SYNC:license -->

UAG er utgitt under [Apache License 2.0](../LICENSE). Lisenser for avhengigheter og medfølgende data står i [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

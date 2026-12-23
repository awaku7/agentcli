<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Dine KI-modellar. Dine verktøy. Ditt miljø.</p>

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
  <a href="#tryggleik-og-dine-data">Tryggleik</a> ·
  <a href="#kva-uag-kan-gjere">Funksjonar</a> ·
  <a href="#dokumentasjon">Dokumentasjon</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Andre språk</a>
</p>

---

**UAG er ein KI-agent med open kjeldekode som køyrer på di eiga maskin.** Du vel språkmodellen; UAG gir han verktøy for å arbeide med filene dine, kode, nettlesar, tilkopla tenester og einingar. Du kan byte modell utan å endre verktøy eller arbeidsmåte.

- **Modellen du vil ha.** Over 30 leverandørar, frå OpenAI, Claude og Gemini til lokale modellar via Ollama, llama.cpp eller LM Studio.
- **Ekte verktøy.** Over 200 er innebygde, i tillegg til MCP-tenarar, Agent Skills og programtillegg.
- **Éin agent, fleire grensesnitt.** Terminal, skrivebordsapp, nettlesar eller ein annan agent.

UAG leverer ikkje med ein modell. Du treng ein API-nøkkel til ein skyleverandør eller ein modell som køyrer lokalt.

## Kom raskt i gang
<!-- README-SYNC:quick-start -->

Du treng **Python 3.11 eller nyare**. Installer UAG frå [PyPI](https://pypi.org/project/uag/), og start det i mappa du vil arbeide i:

```bash
python -m pip install --upgrade uag
uag
```

Dersom ingen leverandør er konfigurert enno, startar `uag` ein oppsettsvegvisar. Slik opnar du oppsettet sjølv:

| Kommando | Opnar |
| :--- | :--- |
| `uag setup` | Eit oppsettsvindauge. Som standard blir innstillingane lagra i den krypterte fila `.env.sec`. |
| `uag setup --cli` | Vegvisaren i terminalen, som `uag` opnar ved første oppstart. Dersom du ikkje vel kryptering, blir API-nøklar lagra som klartekst i `.env`. |

Be deretter om noko:

```text
> Kva er endra i dette Git-repositoriet? Oppsummer risikoane.
> Finn migreringsrettleiinga for dette biblioteket, og list opp stega som gjeld oss.
> Les filene i denne mappa, og skriv ein rapport på éi side.
```

Skriv `:help` for å sjå kommandoar og `:exit` for å avslutte. Trykk på **F12** for å stoppe eit svar.

**Pakkar blir installerte ved første gongs bruk.** Grunnpakken er liten, så UAG køyrer `pip` for å leggje til ein valfri pakke når ein funksjon treng han. Set `UAGENT_AUTO_INSTALL=prompt` for å bli spurd først, eller `off` for å hindre det. Slik installerer du hovudgruppene på førehand:

```bash
python -m pip install "uag[core,providers,tools]"
```

For Windows går [installasjonsrettleiinga](QUICKSTART.md) gjennom kvart steg, også det virtuelle miljøet.

## Grensesnitt
<!-- README-SYNC:interfaces -->

Alle bruker den same agenten og dei same verktøya.

| Grensesnitt | Start med | Merknader |
| :--- | :--- | :--- |
| **CLI** | `uag` | Arbeid i terminalen, skript og automatisering |
| **Skrivebord** | `uagg` | Eige vindauge |
| **Web** | `uagw` | Chat og rom i nettlesaren, som standard berre på denne maskina |
| **A2A-tenar** | `uaga` | Lèt andre agentar kalle UAG; krev `UAGENT_A2A_TOKEN` |
| **VS Code** | [Rettleiing for utvidinga](VSCODE.md) (japansk) | Blir bygd frå dette repositoriet |

Konfigurer ein leverandør før du startar noko anna enn CLI. Skrivebords- og nettgrensesnittet treng ekstra pakkar:

```bash
# Skrivebord
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Sjå [oppstartsval](USAGE.nn.md) og [hurtigtastar](KEYBOARD.md).

## Tryggleik og dine data
<!-- README-SYNC:safety -->

UAG kan endre filer, køyre kommandoar og kalle eksterne tenester. Kjenn til desse standardinnstillingane før du gir det arbeid:

- **Verktøy køyrer med dine løyve.** CLI, skrivebordsappen, nettgrensesnittet på denne maskina og A2A-tenaren køyrer **som standard ikkje i ein sandkasse**.
- **Dataa dine blir sende til modellen du vel.** Det du skriv, og filinnhaldet og verktøyresultata agenten les, blir sende til leverandøren. Med ein lokal modell blir dei verande på maskina di, med mindre eit verktøy kallar ei ekstern teneste.
- **Følsame handlingar kan spørje først.** Verktøy bruker `human_ask` for å be om stadfesting. Auto-pilot hoppar over spørsmåla, med mindre du set eit verktøy til [stadfest alltid](auto-pilot-absconfirm.md) (japansk).
- **Påloggingsinformasjon kan krypterast**, i `.env.sec` eller i operativsystemet si handtering av påloggingsinformasjon.
- **OpenTelemetry er av** til du slår det på.

Når du opnar nettgrensesnittet mot eit nettverk, blir MXC-sandkassen slått på; er han ikkje tilgjengeleg, køyrer ikkje verktøya. A2A-tenaren lyttar som standard på alle nettverksgrensesnitt og bruker berre ein sandkasse dersom du vel ein. Les dette før du gjer nokon av dei tilgjengelege:

- [Standardinnstillingar for sandkassen for eksternt nett og A2A](REMOTE_MXC_DEFAULT.md)
- [Støtte for sandkassen per plattform](SANDBOX_MXC.md)
- [Nettpålogging og rom](WEB_IDENTITY_MEMORY.md)
- [Retningslinjer for organisasjonar](ENTERPRISE_POLICY.md)

## Kva UAG kan gjere
<!-- README-SYNC:capabilities -->

| Område | Døme |
| :--- | :--- |
| **Kode** | Søkje i eit repositorium, sjå på Git-historikk, redigere filer, køyre linterar og testar |
| **Dokument og medium** | Lese og skrive Office-filer og PDF-ar, analysere og lage bilete, transkribere lyd |
| **Nett** | Søkje, hente sider og automatisere ein nettlesar |
| **Tenester** | Skyplattformer, meldingstenester og alle MCP-tenarar |
| **Einingar** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Tale** | Samtale i sanntid (valfritt) |

### Modellar og leverandørar
<!-- README-SYNC:providers -->

Set `UAGENT_PROVIDER` for å byte leverandør; verktøya dine er dei same.

- **Sky:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, med fleire
- **Lokalt:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Sjå [alle leverandørinnstillingar](ENVIRONMENT.md).

### Verktøy, skills og programtillegg
<!-- README-SYNC:extensions -->

Agenten finn verktøy med `tool_catalog` og lastar dei med `tool_load`, slik at ein stor katalog ikkje fyller konteksten til modellen. Du kan leggje til fleire utan å endre sjølve UAG:

| Legg til | Byrj med |
| :--- | :--- |
| Agent Skills frå SkillsMP eller ClawHub | `:skills mp_search <søkjeord>` |
| Programtillegg som er kompatible med Claude Code | `:plugin install <kjelde>` |
| MCP-tenarar | [Rettleiing for MCP og OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Eigne verktøy i Python eller Rust | [Rettleiing for å lage verktøy](TOOL_CREATOR_GUIDE.nn.md) |

Programtillegg og eigne verktøy er kode som køyrer på maskina di. Installer berre dei du stoler på.

### Lange oppgåver og automatisering
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <mål>` arbeider vidare i fleire rundar til målet er nådd. **F12** stoppar han.
- **[Underagentar](MULTI_AGENT_RUNTIME.md):** deler arbeidet mellom agentar, parallelt der det er mogleg.
- **[Planlagde oppgåver](SET_TIMER.md):** køyrer ein instruksjon seinare, også når UAG ikkje køyrer.

### Økter og minne
<!-- README-SYNC:context-memory -->

- **Økter** blir lagra i SQLite, slik at du kan søkje i og ta opp att tidlegare arbeid.
- **[Minnet](MEMORY.md)** tek vare på det du vil at UAG skal hugse mellom økter.
- **[Lange resultat](CONTEXT_COMPRESSION.nn.md)** blir lagra som filer. Agenten les berre den delen han treng med `artifact_read`.

### Språk
<!-- README-SYNC:languages -->

UAG finst på 38 språk. Omsetjinga dekkjer både grensesnittet og det modellen les: systemprompten, verktøyskildringar og søkjeord for verktøy.

## Dokumentasjon
<!-- README-SYNC:documentation -->

| Oppsett og bruk | Utviding og utvikling |
| :--- | :--- |
| [Hurtigstart for Windows](QUICKSTART.md) | [Rettleiing for å lage verktøy](TOOL_CREATOR_GUIDE.nn.md) |
| [Oppstartsval og kommandoar](USAGE.nn.md) | [Utvikling av programtillegg](../src/uagent/docs/DEVELOP_PLUGIN.md) (japansk) |
| [Innstillingar og leverandørar](ENVIRONMENT.md) | [Arkitektur](ARCHITECTURE.md) |
| [Meldingsverktøy](COMMUNICATION.md) | [Utviklarrettleiing](../src/uagent/docs/DEVELOP.md) |
| [IoT-einingar](IOT_USECASE.md) | [Observerbarheit](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Dokumentasjonsindeksen](INDEX.md) viser alt. Denne README-fila finst også på [andre språk](README.translations.md).

## Bidra
<!-- README-SYNC:contributing -->

Saker, rettingar i dokumentasjonen, omsetjingar, verktøy og avgrensa pull requests er velkomne. Slik set du opp ein utviklingskopi:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Køyr kontrollane og testane som gjeld endringa di, før du sender ein pull request som endrar Python-kode:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) og [utviklarrettleiinga](../src/uagent/docs/DEVELOP.md) har detaljane.

## Lisens
<!-- README-SYNC:license -->

UAG er utgjeve under [Apache License 2.0](../LICENSE). Lisensar for avhengnader og medfølgjande data står i [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

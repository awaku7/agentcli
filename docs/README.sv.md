<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Dina AI-modeller. Dina verktyg. Din miljö.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#snabbstart">Snabbstart</a> ·
  <a href="#gränssnitt">Gränssnitt</a> ·
  <a href="#säkerhet-och-dina-data">Säkerhet</a> ·
  <a href="#vad-uag-kan-göra">Funktioner</a> ·
  <a href="#dokumentation">Dokumentation</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Andra språk</a>
</p>

---

**UAG är en AI-agent med öppen källkod som körs på din egen dator.** Du väljer språkmodell; UAG ger den verktyg för att arbeta med dina filer, din kod, webbläsaren, anslutna tjänster och enheter. Du kan byta modell utan att ändra verktyg eller arbetssätt.

- **Valfri modell.** Över 30 leverantörer, från OpenAI, Claude och Gemini till lokala modeller via Ollama, llama.cpp eller LM Studio.
- **Riktiga verktyg.** Över 200 är inbyggda, och därtill kommer MCP-servrar, Agent Skills och insticksprogram.
- **En agent, flera gränssnitt.** Terminal, skrivbordsapp, webbläsare eller en annan agent.

UAG innehåller ingen modell. Du behöver en API-nyckel till en molnleverantör eller en modell som körs lokalt.

## Snabbstart
<!-- README-SYNC:quick-start -->

Du behöver **Python 3.11 eller senare**. Installera UAG från [PyPI](https://pypi.org/project/uag/) och starta det i mappen du vill arbeta i:

```bash
python -m pip install --upgrade uag
uag
```

Om ingen leverantör är konfigurerad startar `uag` en installationsguide. Så här öppnar du inställningarna själv:

| Kommando | Öppnar |
| :--- | :--- |
| `uag setup` | Ett inställningsfönster. Som standard sparas inställningarna i den krypterade filen `.env.sec`. |
| `uag setup --cli` | Guiden i terminalen, som `uag` öppnar vid första starten. Om du inte väljer kryptering sparas API-nycklar i klartext i `.env`. |

Be sedan om något:

```text
> Vad har ändrats i det här Git-arkivet? Sammanfatta riskerna.
> Hitta migreringsguiden för det här biblioteket och lista stegen som påverkar oss.
> Läs filerna i den här mappen och skriv en rapport på en sida.
```

Skriv `:help` för kommandon och `:exit` för att avsluta. Tryck på **F12** för att stoppa ett svar.

**Paket installeras vid första användningen.** Baspaketet är litet, så UAG kör `pip` för att lägga till ett valfritt paket när en funktion behöver det. Ange `UAGENT_AUTO_INSTALL=prompt` för att få en fråga först, eller `off` för att förhindra det. Så här installerar du huvudgrupperna i förväg:

```bash
python -m pip install "uag[core,providers,tools]"
```

För Windows går [installationsguiden](QUICKSTART.md) igenom varje steg, även den virtuella miljön.

## Gränssnitt
<!-- README-SYNC:interfaces -->

Alla använder samma agent och samma verktyg.

| Gränssnitt | Starta med | Anmärkningar |
| :--- | :--- | :--- |
| **CLI** | `uag` | Arbete i terminalen, skript och automatisering |
| **Skrivbord** | `uagg` | Eget fönster |
| **Web** | `uagw` | Chatt och rum i webbläsaren, som standard bara på den här datorn |
| **A2A-server** | `uaga` | Låter andra agenter anropa UAG; kräver `UAGENT_A2A_TOKEN` |
| **VS Code** | [Guide till tillägget](VSCODE.md) (japanska) | Byggs från det här arkivet |

Konfigurera en leverantör innan du startar något annat än CLI. Skrivbords- och webbgränssnitten behöver extra paket:

```bash
# Skrivbord
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Se [startalternativ](USAGE.sv.md) och [kortkommandon](KEYBOARD.md).

## Säkerhet och dina data
<!-- README-SYNC:safety -->

UAG kan ändra filer, köra kommandon och anropa externa tjänster. Känn till de här standardinställningarna innan du ger det arbete:

- **Verktyg körs med dina behörigheter.** CLI, skrivbordsappen, webbgränssnittet på den här datorn och A2A-servern körs **inte i en sandlåda som standard**.
- **Dina data skickas till modellen du väljer.** Det du skriver samt filinnehåll och verktygsresultat som agenten läser skickas till leverantören. Med en lokal modell stannar de på din dator, om inte ett verktyg anropar en extern tjänst.
- **Känsliga åtgärder kan fråga först.** Verktyg använder `human_ask` för att begära bekräftelse. Auto-pilot hoppar över frågorna om du inte ställer in ett verktyg på [bekräfta alltid](auto-pilot-absconfirm.md) (japanska).
- **Inloggningsuppgifter kan krypteras**, i `.env.sec` eller i operativsystemets hanterare för autentiseringsuppgifter.
- **OpenTelemetry är avstängt** tills du slår på det.

När du öppnar webbgränssnittet mot ett nätverk aktiveras MXC-sandlådan; är den inte tillgänglig körs inga verktyg. A2A-servern lyssnar som standard på alla nätverksgränssnitt och använder en sandlåda bara om du väljer en. Läs detta innan du exponerar någon av dem:

- [Standardinställningar för sandlådan för fjärrwebb och A2A](REMOTE_MXC_DEFAULT.md)
- [Stöd för sandlådan per plattform](SANDBOX_MXC.md)
- [Webbinloggning och rum](WEB_IDENTITY_MEMORY.md)
- [Policyer för organisationer](ENTERPRISE_POLICY.md)

## Vad UAG kan göra
<!-- README-SYNC:capabilities -->

| Område | Exempel |
| :--- | :--- |
| **Kod** | Söka i ett arkiv, granska Git-historik, redigera filer, köra linter och tester |
| **Dokument och media** | Läsa och skriva Office-filer och PDF:er, analysera och skapa bilder, transkribera ljud |
| **Webb** | Söka, hämta sidor och automatisera en webbläsare |
| **Tjänster** | Molnplattformar, meddelandetjänster och valfri MCP-server |
| **Enheter** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Röst** | Samtal i realtid (valfritt) |

### Modeller och leverantörer
<!-- README-SYNC:providers -->

Ange `UAGENT_PROVIDER` för att byta leverantör; verktygen förblir desamma.

- **Moln:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, med flera
- **Lokalt:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Se [alla leverantörsinställningar](ENVIRONMENT.md).

### Verktyg, skills och insticksprogram
<!-- README-SYNC:extensions -->

Agenten hittar verktyg med `tool_catalog` och laddar dem med `tool_load`, så att en stor katalog inte fyller modellens kontext. Du kan lägga till fler utan att ändra själva UAG:

| Lägg till | Börja med |
| :--- | :--- |
| Agent Skills från SkillsMP eller ClawHub | `:skills mp_search <sökord>` |
| Insticksprogram som är kompatibla med Claude Code | `:plugin install <källa>` |
| MCP-servrar | [Guide till MCP och OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Egna verktyg i Python eller Rust | [Guide för att skapa verktyg](TOOL_CREATOR_GUIDE.sv.md) |

Insticksprogram och egna verktyg är kod som körs på din dator. Installera bara sådana du litar på.

### Långa uppgifter och automatisering
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <mål>` fortsätter arbeta i flera omgångar tills målet är nått. **F12** stoppar den.
- **[Underagenter](MULTI_AGENT_RUNTIME.md):** delar upp arbetet mellan agenter, parallellt när det går.
- **[Schemalagda uppgifter](SET_TIMER.md):** kör en instruktion senare, även när UAG inte är igång.

### Sessioner och minne
<!-- README-SYNC:context-memory -->

- **Sessioner** sparas i SQLite, så att du kan söka i och återuppta tidigare arbete.
- **[Minnet](MEMORY.md)** bevarar det du vill att UAG ska komma ihåg mellan sessioner.
- **[Långa resultat](CONTEXT_COMPRESSION.sv.md)** sparas som filer. Agenten läser bara den del den behöver med `artifact_read`.

### Språk
<!-- README-SYNC:languages -->

UAG finns på 38 språk. Översättningen omfattar både gränssnittet och det modellen läser: systemprompten, verktygsbeskrivningar och söktermer för verktyg.

## Dokumentation
<!-- README-SYNC:documentation -->

| Konfigurera och använda | Utöka och utveckla |
| :--- | :--- |
| [Snabbstart för Windows](QUICKSTART.md) | [Guide för att skapa verktyg](TOOL_CREATOR_GUIDE.sv.md) |
| [Startalternativ och kommandon](USAGE.sv.md) | [Utveckling av insticksprogram](../src/uagent/docs/DEVELOP_PLUGIN.md) (japanska) |
| [Inställningar och leverantörer](ENVIRONMENT.md) | [Arkitektur](ARCHITECTURE.md) |
| [Meddelandeverktyg](COMMUNICATION.md) | [Utvecklarguide](../src/uagent/docs/DEVELOP.md) |
| [IoT-enheter](IOT_USECASE.md) | [Observerbarhet](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Dokumentationsindexet](INDEX.md) listar allt. Denna README finns även på [andra språk](README.translations.md).

## Bidra
<!-- README-SYNC:contributing -->

Ärenden, rättningar i dokumentationen, översättningar, verktyg och avgränsade pull requests är välkomna. Så här skapar du en utvecklingskopia:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Kör kontrollerna och testerna som rör din ändring innan du skickar en pull request som ändrar Python-kod:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) och [utvecklarguiden](../src/uagent/docs/DEVELOP.md) innehåller detaljerna.

## Licens
<!-- README-SYNC:license -->

UAG publiceras under [Apache License 2.0](../LICENSE). Licenser för beroenden och medföljande data finns i [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

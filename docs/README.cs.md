<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Vaše modely AI. Vaše nástroje. Vaše prostředí.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#rychlý-start">Rychlý start</a> ·
  <a href="#rozhraní">Rozhraní</a> ·
  <a href="#bezpečnost-a-vaše-data">Bezpečnost</a> ·
  <a href="#co-uag-umí">Možnosti</a> ·
  <a href="#dokumentace">Dokumentace</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Další jazyky</a>
</p>

---

**UAG je agent AI s otevřeným zdrojovým kódem, který běží na vašem vlastním počítači.** Vy zvolíte jazykový model a UAG mu dá nástroje pro práci s vašimi soubory, kódem, prohlížečem, připojenými službami a zařízeními. Model můžete vyměnit, aniž byste měnili nástroje nebo způsob práce.

- **Libovolný model.** Více než 30 poskytovatelů, od OpenAI, Claude a Gemini až po místní modely přes Ollama, llama.cpp nebo LM Studio.
- **Skutečné nástroje.** Více než 200 vestavěných a k tomu servery MCP, Agent Skills a pluginy.
- **Jeden agent, více rozhraní.** Terminál, desktopová aplikace, prohlížeč nebo jiný agent.

UAG neobsahuje model. Potřebujete klíč API cloudového poskytovatele nebo model běžící místně.

## Rychlý start
<!-- README-SYNC:quick-start -->

Potřebujete **Python 3.11 nebo novější**. Nainstalujte UAG z [PyPI](https://pypi.org/project/uag/) a spusťte jej ve složce, ve které chcete pracovat:

```bash
python -m pip install --upgrade uag
uag
```

Pokud ještě není nastaven žádný poskytovatel, `uag` spustí průvodce nastavením. Nastavení můžete otevřít i sami:

| Příkaz | Otevře |
| :--- | :--- |
| `uag setup` | Okno nastavení. Nastavení se ve výchozím stavu ukládá do šifrovaného souboru `.env.sec`. |
| `uag setup --cli` | Průvodce v terminálu, kterého `uag` otevře při prvním spuštění. Pokud nezvolíte šifrování, uloží klíče API jako prostý text do `.env`. |

Pak o něco požádejte:

```text
> Co se v tomto repozitáři Git změnilo? Shrň rizika.
> Najdi průvodce migrací pro tuto knihovnu a vypiš kroky, které se nás týkají.
> Přečti soubory v této složce a napiš jednostránkovou zprávu.
```

Zadáním `:help` zobrazíte příkazy, zadáním `:exit` program ukončíte. Klávesou **F12** zastavíte odpověď.

**Balíčky se instalují při prvním použití.** Základní balíček je malý, takže UAG spustí `pip` a přidá volitelný balíček, když ho některá funkce potřebuje. Nastavte `UAGENT_AUTO_INSTALL=prompt`, aby se nejdřív zeptal, nebo `off`, abyste tomu zabránili. Hlavní skupiny lze nainstalovat předem:

```bash
python -m pip install "uag[core,providers,tools]"
```

Pro Windows popisuje [průvodce instalací](QUICKSTART.md) každý krok včetně virtuálního prostředí.

## Rozhraní
<!-- README-SYNC:interfaces -->

Všechna používají stejného agenta a stejné nástroje.

| Rozhraní | Spuštění | Poznámky |
| :--- | :--- | :--- |
| **CLI** | `uag` | Práce v terminálu, skripty a automatizace |
| **Desktop** | `uagg` | Vlastní okno |
| **Web** | `uagw` | Chat a místnosti v prohlížeči, ve výchozím stavu jen na tomto počítači |
| **Server A2A** | `uaga` | Umožňuje jiným agentům volat UAG; vyžaduje `UAGENT_A2A_TOKEN` |
| **VS Code** | [Průvodce rozšířením](VSCODE.md) (japonsky) | Sestavuje se z tohoto repozitáře |

Než spustíte cokoli jiného než CLI, nastavte poskytovatele. Desktopové a webové rozhraní potřebují další balíčky:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Viz [možnosti spuštění](USAGE.cs.md) a [klávesové zkratky](KEYBOARD.md).

## Bezpečnost a vaše data
<!-- README-SYNC:safety -->

UAG může měnit soubory, spouštět příkazy a volat externí služby. Než mu zadáte práci, seznamte se s těmito výchozími nastaveními:

- **Nástroje běží s vašimi oprávněními.** CLI, desktopová aplikace, webové rozhraní na tomto počítači a server A2A **ve výchozím stavu neběží v sandboxu**.
- **Vaše data putují k modelu, který zvolíte.** Zadání a také obsah souborů a výsledky nástrojů, které agent čte, se odesílají tomuto poskytovateli. U místního modelu zůstávají na vašem počítači, pokud některý nástroj nezavolá externí službu.
- **Citlivé operace se mohou nejdřív zeptat.** Nástroje žádají o potvrzení pomocí `human_ask`. Auto-pilot tyto dotazy přeskakuje, pokud nástroj nenastavíte na [vždy potvrdit](auto-pilot-absconfirm.md) (japonsky).
- **Přihlašovací údaje lze šifrovat**, v `.env.sec` nebo ve správci přihlašovacích údajů operačního systému.
- **OpenTelemetry je vypnuté**, dokud ho nezapnete.

Otevřením webového rozhraní do sítě se zapne sandbox MXC; pokud není dostupný, nástroje se nespustí. Server A2A ve výchozím stavu naslouchá na všech síťových rozhraních a sandbox používá, jen když nějaký zvolíte. Než některý z nich zpřístupníte, přečtěte si:

- [Výchozí nastavení sandboxu pro vzdálený web a A2A](REMOTE_MXC_DEFAULT.md)
- [Podpora sandboxu podle platformy](SANDBOX_MXC.md)
- [Přihlášení na webu a místnosti](WEB_IDENTITY_MEMORY.md)
- [Zásady pro organizace](ENTERPRISE_POLICY.md)

## Co UAG umí
<!-- README-SYNC:capabilities -->

| Oblast | Příklady |
| :--- | :--- |
| **Kód** | Prohledávání repozitáře, zkoumání historie Git, úpravy souborů, spouštění linterů a testů |
| **Dokumenty a média** | Čtení a zápis souborů Office a PDF, analýza a tvorba obrázků, přepis zvuku |
| **Web** | Vyhledávání, načítání stránek a automatizace prohlížeče |
| **Služby** | Cloudové platformy, zprávy a libovolný server MCP |
| **Zařízení** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Hlas** | Konverzace v reálném čase (volitelně) |

### Modely a poskytovatelé
<!-- README-SYNC:providers -->

Poskytovatele změníte nastavením `UAGENT_PROVIDER`; nástroje zůstávají stejné.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, a další
- **Místní:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Viz [všechna nastavení poskytovatelů](ENVIRONMENT.md).

### Nástroje, skills a pluginy
<!-- README-SYNC:extensions -->

Agent hledá nástroje pomocí `tool_catalog` a načítá je pomocí `tool_load`, takže ani velký katalog nezaplní kontext modelu. Další můžete přidat beze změny samotného UAG:

| Co přidat | Čím začít |
| :--- | :--- |
| Agent Skills ze SkillsMP nebo ClawHub | `:skills mp_search <slova>` |
| Pluginy kompatibilní s Claude Code | `:plugin install <zdroj>` |
| Servery MCP | [Průvodce MCP a OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Vlastní nástroje v jazyce Python nebo Rust | [Průvodce tvorbou nástrojů](TOOL_CREATOR_GUIDE.cs.md) |

Pluginy a vlastní nástroje jsou kód, který běží na vašem počítači. Instalujte jen ty, kterým důvěřujete.

### Dlouhé úlohy a automatizace
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <cíl>` pracuje v několika kolech, dokud není cíl splněn. **F12** ho zastaví.
- **[Podagenti](MULTI_AGENT_RUNTIME.md):** rozdělí práci mezi agenty, pokud možno souběžně.
- **[Naplánované úlohy](SET_TIMER.md):** provedou zadání později, i když UAG neběží.

### Relace a paměť
<!-- README-SYNC:context-memory -->

- **Relace** se ukládají do SQLite, takže v dřívější práci můžete hledat a pokračovat v ní.
- **[Paměť](MEMORY.md)** uchovává to, co si má UAG pamatovat mezi relacemi.
- **[Dlouhé výsledky](CONTEXT_COMPRESSION.cs.md)** se ukládají jako soubory. Agent čte pomocí `artifact_read` jen tu část, kterou potřebuje.

### Jazyky
<!-- README-SYNC:languages -->

UAG je k dispozici v 38 jazycích. Překlad zahrnuje rozhraní i to, co čte model: systémový prompt, popisy nástrojů a výrazy pro jejich vyhledávání.

## Dokumentace
<!-- README-SYNC:documentation -->

| Nastavení a používání | Rozšiřování a vývoj |
| :--- | :--- |
| [Rychlý start pro Windows](QUICKSTART.md) | [Průvodce tvorbou nástrojů](TOOL_CREATOR_GUIDE.cs.md) |
| [Možnosti spuštění a příkazy](USAGE.cs.md) | [Vývoj pluginů](../src/uagent/docs/DEVELOP_PLUGIN.md) (japonsky) |
| [Nastavení a poskytovatelé](ENVIRONMENT.md) | [Architektura](ARCHITECTURE.md) |
| [Nástroje pro zprávy](COMMUNICATION.md) | [Příručka pro vývojáře](../src/uagent/docs/DEVELOP.md) |
| [Zařízení IoT](IOT_USECASE.md) | [Pozorovatelnost](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Rejstřík dokumentace](INDEX.md) obsahuje vše. Tento soubor README je k dispozici i v [dalších jazycích](README.translations.md).

## Jak přispět
<!-- README-SYNC:contributing -->

Hlášení chyb, opravy dokumentace, překlady, nástroje a úzce zaměřené pull requesty jsou vítány. Vývojovou kopii připravíte takto:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Před pull requestem, který mění kód v jazyce Python, spusťte kontroly a testy související se změnou:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Podrobnosti najdete v [AGENTS.md](../AGENTS.md) a v [příručce pro vývojáře](../src/uagent/docs/DEVELOP.md).

## Licence
<!-- README-SYNC:license -->

UAG je vydáván pod licencí [Apache License 2.0](../LICENSE). Licence závislostí a přiložených dat jsou uvedeny v [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

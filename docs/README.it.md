<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>I tuoi modelli di IA. I tuoi strumenti. Il tuo ambiente.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#avvio-rapido">Avvio rapido</a> ·
  <a href="#interfacce">Interfacce</a> ·
  <a href="#sicurezza-e-dati">Sicurezza</a> ·
  <a href="#cosa-può-fare-uag">Funzionalità</a> ·
  <a href="#documentazione">Documentazione</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Altre lingue</a>
</p>

---

**UAG è un agente IA open source che funziona sul tuo computer.** Tu scegli il modello linguistico; UAG gli fornisce gli strumenti per lavorare con file, codice, browser, servizi collegati e dispositivi. Puoi cambiare modello senza cambiare strumenti né modo di lavorare.

- **Il modello che preferisci.** Oltre 30 provider, da OpenAI, Claude e Gemini ai modelli locali con Ollama, llama.cpp o LM Studio.
- **Strumenti reali.** Oltre 200 integrati, più server MCP, Agent Skills e plugin.
- **Un agente, più interfacce.** Terminale, app desktop, browser o un altro agente.

UAG non fornisce un modello. Ti serve una chiave API di un provider cloud oppure un modello in esecuzione locale.

## Avvio rapido
<!-- README-SYNC:quick-start -->

Ti serve **Python 3.11 o successivo**. Installa UAG da [PyPI](https://pypi.org/project/uag/) e avvialo nella cartella in cui vuoi lavorare:

```bash
python -m pip install --upgrade uag
uag
```

Se nessun provider è ancora configurato, `uag` avvia una procedura guidata. Per aprire tu stesso la configurazione:

| Comando | Apre |
| :--- | :--- |
| `uag setup` | Una finestra di configurazione. Per impostazione predefinita salva le impostazioni nel file cifrato `.env.sec`. |
| `uag setup --cli` | La procedura guidata nel terminale, che `uag` apre al primo avvio. Se non scegli la cifratura, salva le chiavi API in chiaro in `.env`. |

Poi chiedi qualcosa:

```text
> Cosa è cambiato in questo repository Git? Riassumi i rischi.
> Trova la guida alla migrazione di questa libreria ed elenca i passaggi che ci riguardano.
> Leggi i file in questa cartella e scrivi un rapporto di una pagina.
```

Digita `:help` per i comandi e `:exit` per uscire. Premi **F12** per fermare una risposta.

**I pacchetti si installano al primo utilizzo.** Il pacchetto di base è piccolo, quindi UAG esegue `pip` per aggiungere un pacchetto facoltativo quando una funzione ne ha bisogno. Imposta `UAGENT_AUTO_INSTALL=prompt` per ricevere prima una richiesta, oppure `off` per impedirlo. Per installare in anticipo i gruppi principali:

```bash
python -m pip install "uag[core,providers,tools]"
```

Per Windows, la [guida all'installazione](QUICKSTART.md) spiega ogni passaggio, compreso l'ambiente virtuale.

## Interfacce
<!-- README-SYNC:interfaces -->

Usano tutte lo stesso agente e gli stessi strumenti.

| Interfaccia | Avvio | Note |
| :--- | :--- | :--- |
| **CLI** | `uag` | Lavoro nel terminale, script e automazione |
| **Desktop** | `uagg` | Finestra nativa |
| **Web** | `uagw` | Chat e stanze nel browser, per impostazione predefinita solo su questo computer |
| **Server A2A** | `uaga` | Consente ad altri agenti di chiamare UAG; richiede `UAGENT_A2A_TOKEN` |
| **VS Code** | [Guida all'estensione](VSCODE.md) (in giapponese) | Si compila da questo repository |

Configura un provider prima di avviare qualcosa di diverso dalla CLI. Le interfacce desktop e Web richiedono pacchetti aggiuntivi:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Vedi le [opzioni di avvio](USAGE.it.md) e le [scorciatoie da tastiera](KEYBOARD.md).

## Sicurezza e dati
<!-- README-SYNC:safety -->

UAG può modificare file, eseguire comandi e chiamare servizi esterni. Prima di affidargli del lavoro, tieni presenti queste impostazioni predefinite:

- **Gli strumenti usano i tuoi permessi.** La CLI, l'app desktop, l'interfaccia Web su questo computer e il server A2A **non sono isolati in una sandbox per impostazione predefinita**.
- **I tuoi dati vanno al modello che scegli.** Le richieste, il contenuto dei file e i risultati degli strumenti letti dall'agente vengono inviati a quel provider. Con un modello locale restano sul tuo computer, a meno che uno strumento non chiami un servizio esterno.
- **Le operazioni delicate possono chiedere prima.** Gli strumenti usano `human_ask` per chiedere conferma. Auto-pilot salta queste domande, a meno che tu non imposti uno strumento su [conferma sempre](auto-pilot-absconfirm.md) (in giapponese).
- **Le credenziali possono essere cifrate**, in `.env.sec` o nel gestore delle credenziali del sistema operativo.
- **OpenTelemetry è disattivato** finché non lo attivi.

Aprire l'interfaccia Web a una rete attiva la sandbox MXC; se non è disponibile, gli strumenti non vengono eseguiti. Il server A2A è in ascolto su tutte le interfacce di rete per impostazione predefinita e usa una sandbox solo se la selezioni. Prima di esporre uno dei due, leggi:

- [Impostazioni predefinite della sandbox per Web remoto e A2A](REMOTE_MXC_DEFAULT.md)
- [Supporto della sandbox per piattaforma](SANDBOX_MXC.md)
- [Accesso Web e stanze](WEB_IDENTITY_MEMORY.md)
- [Criteri per le organizzazioni](ENTERPRISE_POLICY.md)

## Cosa può fare UAG
<!-- README-SYNC:capabilities -->

| Area | Esempi |
| :--- | :--- |
| **Codice** | Cercare in un repository, esaminare la cronologia Git, modificare file, eseguire linter e test |
| **Documenti e contenuti multimediali** | Leggere e scrivere file Office e PDF, analizzare e generare immagini, trascrivere audio |
| **Web** | Cercare, recuperare pagine e automatizzare un browser |
| **Servizi** | Piattaforme cloud, messaggistica e qualsiasi server MCP |
| **Dispositivi** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Voce** | Conversazione in tempo reale (facoltativa) |

### Modelli e provider
<!-- README-SYNC:providers -->

Imposta `UAGENT_PROVIDER` per cambiare provider; i tuoi strumenti restano gli stessi.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, e altri
- **Locali:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Vedi [tutte le impostazioni dei provider](ENVIRONMENT.md).

### Strumenti, skill e plugin
<!-- README-SYNC:extensions -->

L'agente trova gli strumenti con `tool_catalog` e li carica con `tool_load`, così un catalogo ampio non riempie il contesto del modello. Puoi aggiungerne altri senza modificare UAG:

| Da aggiungere | Per iniziare |
| :--- | :--- |
| Agent Skills da SkillsMP o ClawHub | `:skills mp_search <parole>` |
| Plugin compatibili con Claude Code | `:plugin install <origine>` |
| Server MCP | [Guida a MCP e OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| I tuoi strumenti in Python o Rust | [Guida alla creazione di strumenti](TOOL_CREATOR_GUIDE.it.md) |

I plugin e gli strumenti personalizzati sono codice eseguito sul tuo computer. Installa solo quelli di cui ti fidi.

### Attività lunghe e automazione
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <obiettivo>` continua a lavorare per più cicli finché l'obiettivo non è raggiunto. **F12** lo ferma.
- **[Sotto-agenti](MULTI_AGENT_RUNTIME.md):** dividono il lavoro tra più agenti, in parallelo quando possibile.
- **[Attività pianificate](SET_TIMER.md):** eseguono una richiesta più tardi, anche quando UAG non è in esecuzione.

### Sessioni e memoria
<!-- README-SYNC:context-memory -->

- **Le sessioni** vengono salvate in SQLite, così puoi cercare e riprendere il lavoro passato.
- **[La memoria](MEMORY.md)** conserva ciò che vuoi che UAG ricordi tra una sessione e l'altra.
- **[I risultati lunghi](CONTEXT_COMPRESSION.it.md)** vengono salvati come file. L'agente legge solo la parte necessaria con `artifact_read`.

### Lingue
<!-- README-SYNC:languages -->

UAG è disponibile in 38 lingue. La traduzione copre l'interfaccia e anche ciò che legge il modello: il prompt di sistema, le descrizioni degli strumenti e i termini di ricerca.

## Documentazione
<!-- README-SYNC:documentation -->

| Configurare e usare | Estendere e sviluppare |
| :--- | :--- |
| [Avvio rapido su Windows](QUICKSTART.md) | [Guida alla creazione di strumenti](TOOL_CREATOR_GUIDE.it.md) |
| [Opzioni di avvio e comandi](USAGE.it.md) | [Sviluppo di plugin](../src/uagent/docs/DEVELOP_PLUGIN.md) (in giapponese) |
| [Impostazioni e provider](ENVIRONMENT.md) | [Architettura](ARCHITECTURE.md) |
| [Strumenti di messaggistica](COMMUNICATION.md) | [Guida per sviluppatori](../src/uagent/docs/DEVELOP.md) |
| [Dispositivi IoT](IOT_USECASE.md) | [Osservabilità](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

L'[indice della documentazione](INDEX.md) elenca tutto. Questo README è disponibile anche in [altre lingue](README.translations.md).

## Contribuire
<!-- README-SYNC:contributing -->

Segnalazioni, correzioni alla documentazione, traduzioni, strumenti e pull request mirate sono benvenute. Per preparare una copia di sviluppo:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Prima di una pull request che modifica codice Python, esegui i controlli e i test relativi alla modifica:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

I dettagli sono in [AGENTS.md](../AGENTS.md) e nella [guida per sviluppatori](../src/uagent/docs/DEVELOP.md).

## Licenza
<!-- README-SYNC:license -->

UAG è distribuito con [Apache License 2.0](../LICENSE). Le licenze delle dipendenze e dei dati inclusi sono elencate in [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

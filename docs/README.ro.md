<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Modelele dvs. AI. Instrumentele dvs. Mediul dvs.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#pornire-rapidă">Pornire rapidă</a> ·
  <a href="#interfețe">Interfețe</a> ·
  <a href="#siguranța-și-datele-dumneavoastră">Siguranță</a> ·
  <a href="#ce-poate-face-uag">Funcții</a> ·
  <a href="#documentație">Documentație</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Alte limbi</a>
</p>

---

**UAG este un agent AI open source care rulează pe propriul calculator.** Dumneavoastră alegeți modelul de limbaj; UAG îi oferă instrumente pentru a lucra cu fișierele, codul, browserul, serviciile conectate și dispozitivele. Puteți schimba modelul fără să schimbați instrumentele sau modul de lucru.

- **Orice model.** Peste 30 de furnizori, de la OpenAI, Claude și Gemini până la modele locale prin Ollama, llama.cpp sau LM Studio.
- **Instrumente reale.** Peste 200 integrate, plus servere MCP, Agent Skills și pluginuri.
- **Un agent, mai multe interfețe.** Terminal, aplicație desktop, browser sau alt agent.

UAG nu oferă un model. Aveți nevoie de o cheie API de la un furnizor cloud sau de un model care rulează local.

## Pornire rapidă
<!-- README-SYNC:quick-start -->

Aveți nevoie de **Python 3.11 sau mai nou**. Instalați UAG din [PyPI](https://pypi.org/project/uag/) și porniți-l în folderul în care doriți să lucrați:

```bash
python -m pip install --upgrade uag
uag
```

Dacă nu este configurat încă niciun furnizor, `uag` pornește un asistent de configurare. Pentru a deschide configurarea manual:

| Comandă | Deschide |
| :--- | :--- |
| `uag setup` | O fereastră de configurare. În mod implicit, setările se salvează în fișierul criptat `.env.sec`. |
| `uag setup --cli` | Asistentul din terminal, pe care `uag` îl deschide la prima pornire. Dacă nu alegeți criptarea, salvează cheile API ca text simplu în `.env`. |

Apoi cereți ceva:

```text
> Ce s-a schimbat în acest depozit Git? Rezumă riscurile.
> Găsește ghidul de migrare pentru această bibliotecă și enumeră pașii care ne afectează.
> Citește fișierele din acest folder și scrie un raport de o pagină.
```

Tastați `:help` pentru comenzi și `:exit` pentru a ieși. Apăsați **F12** pentru a opri un răspuns.

**Pachetele se instalează la prima utilizare.** Pachetul de bază este mic, așa că UAG rulează `pip` pentru a adăuga un pachet opțional atunci când o funcție are nevoie de el. Setați `UAGENT_AUTO_INSTALL=prompt` pentru a fi întrebat înainte sau `off` pentru a împiedica instalarea. Pentru a instala din timp grupurile principale:

```bash
python -m pip install "uag[core,providers,tools]"
```

Pentru Windows, [ghidul de instalare](QUICKSTART.md) prezintă fiecare pas, inclusiv mediul virtual.

## Interfețe
<!-- README-SYNC:interfaces -->

Toate folosesc același agent și aceleași instrumente.

| Interfață | Pornire | Note |
| :--- | :--- | :--- |
| **CLI** | `uag` | Lucru în terminal, scripturi și automatizare |
| **Desktop** | `uagg` | Fereastră proprie |
| **Web** | `uagw` | Chat și camere în browser, implicit doar pe acest calculator |
| **Server A2A** | `uaga` | Permite altor agenți să apeleze UAG; necesită `UAGENT_A2A_TOKEN` |
| **VS Code** | [Ghidul extensiei](VSCODE.md) (în japoneză) | Se compilează din acest depozit |

Configurați un furnizor înainte de a porni altceva decât CLI. Interfețele desktop și Web au nevoie de pachete suplimentare:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Consultați [opțiunile de pornire](USAGE.ro.md) și [scurtăturile de tastatură](KEYBOARD.md).

## Siguranța și datele dumneavoastră
<!-- README-SYNC:safety -->

UAG poate modifica fișiere, executa comenzi și apela servicii externe. Înainte de a-i da de lucru, rețineți aceste setări implicite:

- **Instrumentele rulează cu permisiunile dumneavoastră.** CLI, aplicația desktop, interfața Web de pe acest calculator și serverul A2A **nu rulează implicit într-un sandbox**.
- **Datele ajung la modelul ales.** Cererile, precum și conținutul fișierelor și rezultatele instrumentelor citite de agent, sunt trimise acelui furnizor. Cu un model local, ele rămân pe calculator, dacă niciun instrument nu apelează un serviciu extern.
- **Operațiile sensibile pot întreba mai întâi.** Instrumentele folosesc `human_ask` pentru a cere confirmarea. Auto-pilot omite aceste întrebări, cu excepția cazului în care setați un instrument la [confirmă întotdeauna](auto-pilot-absconfirm.md) (în japoneză).
- **Datele de autentificare pot fi criptate**, în `.env.sec` sau în managerul de credențiale al sistemului de operare.
- **OpenTelemetry este dezactivat** până când îl activați.

Deschiderea interfeței Web către o rețea activează sandboxul MXC; dacă acesta nu este disponibil, instrumentele nu rulează. Serverul A2A ascultă implicit pe toate interfețele de rețea și folosește un sandbox doar dacă alegeți unul. Înainte de a expune oricare dintre ele, citiți:

- [Setările implicite ale sandboxului pentru Web la distanță și A2A](REMOTE_MXC_DEFAULT.md)
- [Suportul sandboxului pe platforme](SANDBOX_MXC.md)
- [Autentificarea Web și camerele](WEB_IDENTITY_MEMORY.md)
- [Politici pentru organizații](ENTERPRISE_POLICY.md)

## Ce poate face UAG
<!-- README-SYNC:capabilities -->

| Domeniu | Exemple |
| :--- | :--- |
| **Cod** | Căutare într-un depozit, examinarea istoricului Git, editarea fișierelor, rularea linterelor și a testelor |
| **Documente și media** | Citirea și scrierea fișierelor Office și PDF, analiza și generarea imaginilor, transcrierea audio |
| **Web** | Căutare, preluarea paginilor și automatizarea unui browser |
| **Servicii** | Platforme cloud, mesagerie și orice server MCP |
| **Dispozitive** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Voce** | Conversație în timp real (opțional) |

### Modele și furnizori
<!-- README-SYNC:providers -->

Setați `UAGENT_PROVIDER` pentru a schimba furnizorul; instrumentele rămân aceleași.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, și altele
- **Local:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Consultați [toate setările furnizorilor](ENVIRONMENT.md).

### Instrumente, skilluri și pluginuri
<!-- README-SYNC:extensions -->

Agentul găsește instrumente cu `tool_catalog` și le încarcă cu `tool_load`, astfel încât un catalog mare nu umple contextul modelului. Puteți adăuga altele fără să modificați UAG:

| De adăugat | Începeți cu |
| :--- | :--- |
| Agent Skills din SkillsMP sau ClawHub | `:skills mp_search <cuvinte>` |
| Pluginuri compatibile cu Claude Code | `:plugin install <sursă>` |
| Servere MCP | [Ghid MCP și OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Propriile instrumente în Python sau Rust | [Ghid de creare a instrumentelor](TOOL_CREATOR_GUIDE.ro.md) |

Pluginurile și instrumentele proprii sunt cod care rulează pe calculatorul dumneavoastră. Instalați-le doar pe cele în care aveți încredere.

### Sarcini lungi și automatizare
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <obiectiv>` continuă lucrul în mai multe runde până la atingerea obiectivului. **F12** îl oprește.
- **[Subagenți](MULTI_AGENT_RUNTIME.md):** împart munca între agenți, în paralel când este posibil.
- **[Sarcini programate](SET_TIMER.md):** execută o cerere mai târziu, chiar dacă UAG nu rulează.

### Sesiuni și memorie
<!-- README-SYNC:context-memory -->

- **Sesiunile** sunt salvate în SQLite, astfel încât să puteți căuta și relua lucrul anterior.
- **[Memoria](MEMORY.md)** păstrează ceea ce doriți ca UAG să țină minte între sesiuni.
- **[Rezultatele lungi](CONTEXT_COMPRESSION.ro.md)** sunt salvate ca fișiere. Agentul citește doar partea necesară cu `artifact_read`.

### Limbi
<!-- README-SYNC:languages -->

UAG este disponibil în 38 de limbi. Traducerea acoperă interfața și ceea ce citește modelul: promptul de sistem, descrierile instrumentelor și termenii de căutare.

## Documentație
<!-- README-SYNC:documentation -->

| Configurare și utilizare | Extindere și dezvoltare |
| :--- | :--- |
| [Pornire rapidă pe Windows](QUICKSTART.md) | [Ghid de creare a instrumentelor](TOOL_CREATOR_GUIDE.ro.md) |
| [Opțiuni de pornire și comenzi](USAGE.ro.md) | [Dezvoltarea pluginurilor](../src/uagent/docs/DEVELOP_PLUGIN.md) (în japoneză) |
| [Setări și furnizori](ENVIRONMENT.md) | [Arhitectură](ARCHITECTURE.md) |
| [Instrumente de mesagerie](COMMUNICATION.md) | [Ghidul dezvoltatorului](../src/uagent/docs/DEVELOP.md) |
| [Dispozitive IoT](IOT_USECASE.md) | [Observabilitate](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Indexul documentației](INDEX.md) cuprinde totul. Acest README este disponibil și în [alte limbi](README.translations.md).

## Contribuții
<!-- README-SYNC:contributing -->

Sunt binevenite semnalările de probleme, corecturile documentației, traducerile, instrumentele și pull requesturile bine delimitate. Pentru a pregăti o copie de dezvoltare:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Înainte de un pull request care modifică cod Python, rulați verificările și testele legate de modificare:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) și [ghidul dezvoltatorului](../src/uagent/docs/DEVELOP.md) conțin detaliile.

## Licență
<!-- README-SYNC:license -->

UAG este publicat sub [Apache License 2.0](../LICENSE). Licențele dependențelor și ale datelor incluse sunt enumerate în [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Az Ön MI-modelljei. Az Ön eszközei. Az Ön környezete.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#gyors-kezdés">Gyors kezdés</a> ·
  <a href="#felületek">Felületek</a> ·
  <a href="#biztonság-és-az-ön-adatai">Biztonság</a> ·
  <a href="#mire-képes-az-uag">Képességek</a> ·
  <a href="#dokumentáció">Dokumentáció</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Más nyelvek</a>
</p>

---

**Az UAG nyílt forráskódú MI-ügynök, amely az Ön saját gépén fut.** Ön választja ki a nyelvi modellt, az UAG pedig eszközöket ad hozzá a fájlok, a kód, a böngésző, a csatlakoztatott szolgáltatások és az eszközök kezeléséhez. A modell az eszközök és a munkamódszer módosítása nélkül lecserélhető.

- **Bármilyen modell.** Több mint 30 szolgáltató az OpenAI, Claude és Gemini modelljeitől az Ollama, llama.cpp vagy LM Studio által futtatott helyi modellekig.
- **Valódi eszközök.** Több mint 200 beépített eszköz, emellett MCP-kiszolgálók, Agent Skills és bővítmények.
- **Egy ügynök, több felület.** Terminál, asztali alkalmazás, böngésző vagy másik ügynök.

Az UAG nem tartalmaz modellt. Szüksége van egy felhőszolgáltató API-kulcsára vagy egy helyben futó modellre.

## Gyors kezdés
<!-- README-SYNC:quick-start -->

**Python 3.11 vagy újabb** szükséges. Telepítse az UAG-ot a [PyPI](https://pypi.org/project/uag/) oldaláról, és indítsa el abban a mappában, amelyben dolgozni szeretne:

```bash
python -m pip install --upgrade uag
uag
```

Ha még nincs beállítva szolgáltató, az `uag` elindítja a beállítóvarázslót. A beállítás önállóan is megnyitható:

| Parancs | Megnyitja |
| :--- | :--- |
| `uag setup` | A beállítóablakot. A beállításokat alapértelmezés szerint a titkosított `.env.sec` fájlba menti. |
| `uag setup --cli` | A terminálos varázsló, amelyet az `uag` az első indításkor megnyit. Ha nem választ titkosítást, az API-kulcsokat egyszerű szövegként menti az `.env` fájlba. |

Ezután kérjen valamit:

```text
> Mi változott ebben a Git-tárolóban? Foglald össze a kockázatokat.
> Keresd meg a könyvtár migrációs útmutatóját, és sorold fel a minket érintő lépéseket.
> Olvasd el a mappa fájljait, és írj egyoldalas jelentést.
```

A parancsok listája: `:help`, kilépés: `:exit`. A válasz leállításához nyomja meg az **F12** billentyűt.

**A csomagok az első használatkor települnek.** Az alapcsomag kicsi, ezért az UAG a `pip` futtatásával adja hozzá az opcionális csomagot, amikor egy funkciónak szüksége van rá. Az `UAGENT_AUTO_INSTALL=prompt` beállítással előbb engedélyt kér, az `off` értékkel letiltható. A fő csoportok előre is telepíthetők:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows rendszerhez a [telepítési útmutató](QUICKSTART.md) minden lépést bemutat, a virtuális környezetet is.

## Felületek
<!-- README-SYNC:interfaces -->

Mindegyik ugyanazt az ügynököt és ugyanazokat az eszközöket használja.

| Felület | Indítás | Megjegyzések |
| :--- | :--- | :--- |
| **CLI** | `uag` | Munka a terminálban, szkriptek és automatizálás |
| **Asztali** | `uagg` | Saját ablak |
| **Web** | `uagw` | Csevegés és szobák a böngészőben, alapértelmezés szerint csak ezen a gépen |
| **A2A-kiszolgáló** | `uaga` | Más ügynökök is hívhatják az UAG-ot; ehhez `UAGENT_A2A_TOKEN` szükséges |
| **VS Code** | [Bővítményútmutató](VSCODE.md) (japánul) | Ebből a tárolóból fordítható le |

A CLI kivételével bármelyik felület indítása előtt állítson be egy szolgáltatót. Az asztali és a webes felülethez további csomagok kellenek:

```bash
# Asztali
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Lásd: [indítási beállítások](USAGE.hu.md) és [billentyűparancsok](KEYBOARD.md).

## Biztonság és az Ön adatai
<!-- README-SYNC:safety -->

Az UAG módosíthat fájlokat, futtathat parancsokat, és hívhat külső szolgáltatásokat. Mielőtt munkát ad neki, ismerje meg ezeket az alapértelmezéseket:

- **Az eszközök az Ön jogosultságaival futnak.** A CLI, az asztali alkalmazás, a webes felület ezen a gépen és az A2A-kiszolgáló **alapértelmezés szerint nem homokozóban fut**.
- **Az adatai a kiválasztott modellhez kerülnek.** A kérések, valamint az ügynök által olvasott fájltartalmak és eszközeredmények eljutnak a szolgáltatóhoz. Helyi modell esetén a gépén maradnak, kivéve, ha egy eszköz külső szolgáltatást hív.
- **Az érzékeny műveletek előbb rákérdezhetnek.** Az eszközök a `human_ask` segítségével kérnek megerősítést. Az Auto-pilot kihagyja ezeket a kérdéseket, kivéve, ha egy eszközt [mindig megerősítendő](auto-pilot-absconfirm.md) (japánul) értékre állít.
- **A hitelesítő adatok titkosíthatók** az `.env.sec` fájlban vagy az operációs rendszer hitelesítőadat-kezelőjében.
- **Az OpenTelemetry ki van kapcsolva**, amíg be nem kapcsolja.

Ha a webes felületet megnyitja a hálózat felé, bekapcsol az MXC homokozó; ha ez nem érhető el, az eszközök nem futnak. Az A2A-kiszolgáló alapértelmezés szerint minden hálózati csatolón figyel, és csak akkor használ homokozót, ha Ön kiválaszt egyet. Mielőtt bármelyiket elérhetővé teszi, olvassa el:

- [A homokozó alapértelmezései távoli webhez és az A2A-hoz](REMOTE_MXC_DEFAULT.md)
- [A homokozó támogatása platformonként](SANDBOX_MXC.md)
- [Webes bejelentkezés és szobák](WEB_IDENTITY_MEMORY.md)
- [Szervezeti szabályzatok](ENTERPRISE_POLICY.md)

## Mire képes az UAG
<!-- README-SYNC:capabilities -->

| Terület | Példák |
| :--- | :--- |
| **Kód** | Keresés a tárolóban, a Git-előzmények vizsgálata, fájlok szerkesztése, linterek és tesztek futtatása |
| **Dokumentumok és média** | Office- és PDF-fájlok olvasása és írása, képek elemzése és készítése, hang átírása |
| **Web** | Keresés, oldalak lekérése és böngésző automatizálása |
| **Szolgáltatások** | Felhőplatformok, üzenetküldés és bármely MCP-kiszolgáló |
| **Eszközök** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Hang** | Valós idejű beszélgetés (opcionális) |

### Modellek és szolgáltatók
<!-- README-SYNC:providers -->

A szolgáltató az `UAGENT_PROVIDER` beállításával váltható; az eszközök ugyanazok maradnak.

- **Felhő:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, és mások
- **Helyi:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Lásd: [az összes szolgáltatói beállítás](ENVIRONMENT.md).

### Eszközök, skillek és bővítmények
<!-- README-SYNC:extensions -->

Az ügynök a `tool_catalog` segítségével keres, és a `tool_load` segítségével tölt be eszközöket, így egy nagy katalógus sem tölti meg a modell kontextusát. Az UAG módosítása nélkül is hozzáadhat továbbiakat:

| Hozzáadás | Kezdés |
| :--- | :--- |
| Agent Skills a SkillsMP vagy a ClawHub kínálatából | `:skills mp_search <keresőszavak>` |
| Claude Code-kompatibilis bővítmények | `:plugin install <forrás>` |
| MCP-kiszolgálók | [MCP- és OAuth-útmutató](MCP_OAUTH_PROXY_GUIDE.md) |
| Saját eszközök Python vagy Rust nyelven | [Eszközkészítési útmutató](TOOL_CREATOR_GUIDE.hu.md) |

A bővítmények és a saját eszközök az Ön gépén futó kódok. Csak megbízhatókat telepítsen.

### Hosszú feladatok és automatizálás
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <cél>` több körön át dolgozik, amíg el nem éri a célt. Az **F12** leállítja.
- **[Alügynökök](MULTI_AGENT_RUNTIME.md):** felosztják a munkát az ügynökök között, ahol lehet, párhuzamosan.
- **[Ütemezett feladatok](SET_TIMER.md):** később hajtanak végre egy kérést, akkor is, ha az UAG nem fut.

### Munkamenetek és memória
<!-- README-SYNC:context-memory -->

- **A munkamenetek** SQLite-adatbázisba kerülnek, így a korábbi munka kereshető és folytatható.
- **[A memória](MEMORY.md)** megőrzi, amire az UAG-nak a munkamenetek között emlékeznie kell.
- **[A hosszú eredmények](CONTEXT_COMPRESSION.hu.md)** fájlba kerülnek. Az ügynök az `artifact_read` segítségével csak a szükséges részt olvassa el.

### Nyelvek
<!-- README-SYNC:languages -->

Az UAG 38 nyelven érhető el. A fordítás a felület mellett arra is kiterjed, amit a modell olvas: a rendszerpromptra, az eszközleírásokra és a keresőkifejezésekre.

## Dokumentáció
<!-- README-SYNC:documentation -->

| Beállítás és használat | Bővítés és fejlesztés |
| :--- | :--- |
| [Gyors kezdés Windowson](QUICKSTART.md) | [Eszközkészítési útmutató](TOOL_CREATOR_GUIDE.hu.md) |
| [Indítási beállítások és parancsok](USAGE.hu.md) | [Bővítményfejlesztés](../src/uagent/docs/DEVELOP_PLUGIN.md) (japánul) |
| [Beállítások és szolgáltatók](ENVIRONMENT.md) | [Architektúra](ARCHITECTURE.md) |
| [Üzenetküldő eszközök](COMMUNICATION.md) | [Fejlesztői útmutató](../src/uagent/docs/DEVELOP.md) |
| [IoT-eszközök](IOT_USECASE.md) | [Megfigyelhetőség](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

A [dokumentáció tárgymutatója](INDEX.md) mindent felsorol. Ez a README [más nyelveken](README.translations.md) is elérhető.

## Közreműködés
<!-- README-SYNC:contributing -->

Szívesen fogadjuk a hibajegyeket, a dokumentáció javításait, a fordításokat, az eszközöket és a jól körülhatárolt pull requesteket. Fejlesztői példány előkészítése:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Python-kódot módosító pull request előtt futtassa az ellenőrzéseket és a változtatáshoz kapcsolódó teszteket:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

A részletek az [AGENTS.md](../AGENTS.md) fájlban és a [fejlesztői útmutatóban](../src/uagent/docs/DEVELOP.md) találhatók.

## Licenc
<!-- README-SYNC:license -->

Az UAG az [Apache License 2.0](../LICENSE) licenc alatt érhető el. A függőségek és a mellékelt adatok licenceit a [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md) sorolja fel.

<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Miundo yako ya AI. Zana zako. Mazingira yako.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#anza-haraka">Anza haraka</a> ·
  <a href="#violesura">Violesura</a> ·
  <a href="#usalama-na-data-yako">Usalama</a> ·
  <a href="#uag-inaweza-kufanya-nini">Uwezo</a> ·
  <a href="#nyaraka">Nyaraka</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Lugha nyingine</a>
</p>

---

**UAG ni wakala wa AI wa chanzo huria anayeendesha kazi kwenye kompyuta yako mwenyewe.** Wewe unachagua modeli ya lugha; UAG inaipa zana za kufanya kazi na faili, msimbo, kivinjari, huduma zilizounganishwa na vifaa vyako. Unaweza kubadilisha modeli bila kubadilisha zana au namna unavyofanya kazi.

- **Modeli yoyote.** Watoa huduma zaidi ya 30, kuanzia OpenAI, Claude na Gemini hadi modeli za ndani kupitia Ollama, llama.cpp au LM Studio.
- **Zana halisi.** Zaidi ya 200 zimejengewa ndani, pamoja na seva za MCP, Agent Skills na programu-jalizi.
- **Wakala mmoja, violesura kadhaa.** Terminal, programu ya kompyuta, kivinjari au wakala mwingine.

UAG haiji na modeli. Unahitaji ufunguo wa API wa mtoa huduma wa wingu, au modeli inayoendeshwa kwenye kompyuta yako.

## Anza haraka
<!-- README-SYNC:quick-start -->

Unahitaji **Python 3.11 au toleo jipya zaidi**. Sakinisha UAG kutoka [PyPI](https://pypi.org/project/uag/) na uianzishe kwenye folda unayotaka kufanyia kazi:

```bash
python -m pip install --upgrade uag
uag
```

Ikiwa hakuna mtoa huduma aliyesanidiwa bado, `uag` hufungua msaidizi wa usanidi. Ili kufungua usanidi mwenyewe:

| Amri | Hufungua |
| :--- | :--- |
| `uag setup` | Dirisha la usanidi. Kwa chaguo-msingi, huhifadhi mipangilio kwenye faili iliyosimbwa `.env.sec`. |
| `uag setup --cli` | Msaidizi wa terminal ambaye `uag` humfungua mara ya kwanza. Usipochagua usimbaji fiche, funguo za API huhifadhiwa kama maandishi wazi kwenye `.env`. |

Kisha omba jambo:

```text
> Nini kimebadilika kwenye hazina hii ya Git? Fupisha hatari zilizopo.
> Tafuta mwongozo wa kuhamia toleo jipya la maktaba hii na uorodheshe hatua zinazotuhusu.
> Soma faili kwenye folda hii na uandike ripoti ya ukurasa mmoja.
```

Andika `:help` kuona amri na `:exit` kutoka. Bonyeza **F12** kusimamisha jibu.

**Vifurushi husakinishwa vinapotumiwa mara ya kwanza.** Kifurushi cha msingi ni kidogo, kwa hiyo UAG huendesha `pip` kuongeza kifurushi cha hiari kipengele kinapokihitaji. Weka `UAGENT_AUTO_INSTALL=prompt` ili uulizwe kwanza, au `off` ili kuzuia. Ili kusakinisha makundi makuu mapema:

```bash
python -m pip install "uag[core,providers,tools]"
```

Kwa Windows, [mwongozo wa usakinishaji](QUICKSTART.md) unaeleza kila hatua, pamoja na mazingira pepe.

## Violesura
<!-- README-SYNC:interfaces -->

Vyote hutumia wakala uleule na zana zilezile.

| Kiolesura | Kuanzisha | Maelezo |
| :--- | :--- | :--- |
| **CLI** | `uag` | Kazi za terminal, hati na uendeshaji otomatiki |
| **Kompyuta** | `uagg` | Dirisha lake lenyewe |
| **Web** | `uagw` | Mazungumzo na vyumba kwenye kivinjari, kwa chaguo-msingi kwenye kompyuta hii pekee |
| **Seva ya A2A** | `uaga` | Huruhusu mawakala wengine kuita UAG; inahitaji `UAGENT_A2A_TOKEN` |
| **VS Code** | [Mwongozo wa kiendelezi](VSCODE.md) (Kijapani) | Hujengwa kutoka hazina hii |

Sanidi mtoa huduma kabla ya kuanzisha kiolesura chochote isipokuwa CLI. Violesura vya kompyuta na Web vinahitaji vifurushi vya ziada:

```bash
# Kompyuta
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Tazama [chaguo za kuanzisha](USAGE.sw.md) na [njia za mkato za kibodi](KEYBOARD.md).

## Usalama na data yako
<!-- README-SYNC:safety -->

UAG inaweza kubadilisha faili, kuendesha amri na kuita huduma za nje. Fahamu mipangilio hii ya chaguo-msingi kabla ya kuipa kazi:

- **Zana huendeshwa kwa ruhusa zako.** CLI, programu ya kompyuta, kiolesura cha Web kwenye kompyuta hii na seva ya A2A **haviendeshwi ndani ya sandbox kwa chaguo-msingi**.
- **Data yako hutumwa kwa modeli unayochagua.** Maombi yako, pamoja na maudhui ya faili na matokeo ya zana anayosoma wakala, hutumwa kwa mtoa huduma huyo. Ukitumia modeli ya ndani, hubaki kwenye kompyuta yako, isipokuwa zana iite huduma ya nje.
- **Shughuli nyeti zinaweza kuuliza kwanza.** Zana hutumia `human_ask` kuomba uthibitisho. Auto-pilot huruka maswali haya, isipokuwa uweke zana kwenye [thibitisha kila mara](auto-pilot-absconfirm.md) (Kijapani).
- **Vitambulisho vinaweza kusimbwa**, kwenye `.env.sec` au kidhibiti cha vitambulisho cha mfumo wako wa uendeshaji.
- **OpenTelemetry imezimwa** hadi utakapoiwasha.

Kufungua kiolesura cha Web kwa mtandao huwasha sandbox ya MXC; ikiwa haipatikani, zana haziendeshwi. Seva ya A2A husikiliza kwenye violesura vyote vya mtandao kwa chaguo-msingi na hutumia sandbox ukiichagua tu. Kabla ya kufungua mojawapo, soma:

- [Mipangilio ya msingi ya sandbox kwa Web ya mbali na A2A](REMOTE_MXC_DEFAULT.md)
- [Usaidizi wa sandbox kwa kila jukwaa](SANDBOX_MXC.md)
- [Kuingia kwenye Web na vyumba](WEB_IDENTITY_MEMORY.md)
- [Sera kwa mashirika](ENTERPRISE_POLICY.md)

## UAG inaweza kufanya nini
<!-- README-SYNC:capabilities -->

| Eneo | Mifano |
| :--- | :--- |
| **Msimbo** | Kutafuta kwenye hazina, kukagua historia ya Git, kuhariri faili, kuendesha linter na majaribio |
| **Nyaraka na media** | Kusoma na kuandika faili za Office na PDF, kuchambua na kutengeneza picha, kunukuu sauti |
| **Web** | Kutafuta, kupata kurasa na kuendesha kivinjari kiotomatiki |
| **Huduma** | Majukwaa ya wingu, ujumbe na seva yoyote ya MCP |
| **Vifaa** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Sauti** | Mazungumzo ya wakati halisi (hiari) |

### Modeli na watoa huduma
<!-- README-SYNC:providers -->

Weka `UAGENT_PROVIDER` kubadilisha mtoa huduma; zana zako hubaki zilezile.

- **Wingu:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, na wengine
- **Ndani:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Tazama [mipangilio yote ya watoa huduma](ENVIRONMENT.md).

### Zana, skill na programu-jalizi
<!-- README-SYNC:extensions -->

Wakala hutafuta zana kwa `tool_catalog` na kuzipakia kwa `tool_load`, kwa hiyo orodha kubwa haijazi muktadha wa modeli. Unaweza kuongeza nyingine bila kubadilisha UAG yenyewe:

| Cha kuongeza | Anza na |
| :--- | :--- |
| Agent Skills kutoka SkillsMP au ClawHub | `:skills mp_search <maneno>` |
| Programu-jalizi zinazooana na Claude Code | `:plugin install <chanzo>` |
| Seva za MCP | [Mwongozo wa MCP na OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Zana zako mwenyewe kwa Python au Rust | [Mwongozo wa kutengeneza zana](TOOL_CREATOR_GUIDE.sw.md) |

Programu-jalizi na zana zako ni msimbo unaoendeshwa kwenye kompyuta yako. Sakinisha zile unazoziamini tu.

### Kazi ndefu na uendeshaji otomatiki
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <lengo>` huendelea kufanya kazi kwa raundi kadhaa hadi lengo litimie. **F12** huisimamisha.
- **[Mawakala wasaidizi](MULTI_AGENT_RUNTIME.md):** hugawana kazi, kwa sambamba inapowezekana.
- **[Kazi zilizoratibiwa](SET_TIMER.md):** hutekeleza ombi baadaye, hata UAG ikiwa haiendeshwi.

### Vipindi na kumbukumbu
<!-- README-SYNC:context-memory -->

- **Vipindi** huhifadhiwa kwenye SQLite, hivyo unaweza kutafuta na kuendelea na kazi ya awali.
- **[Kumbukumbu](MEMORY.md)** huhifadhi mambo unayotaka UAG ikumbuke kati ya vipindi.
- **[Matokeo marefu](CONTEXT_COMPRESSION.sw.md)** huhifadhiwa kama faili. Wakala husoma sehemu anayohitaji tu kwa `artifact_read`.

### Lugha
<!-- README-SYNC:languages -->

UAG inapatikana kwa lugha 38. Tafsiri inajumuisha kiolesura na pia kile modeli inachosoma: maagizo ya mfumo, maelezo ya zana na maneno ya kutafutia zana.

## Nyaraka
<!-- README-SYNC:documentation -->

| Kusanidi na kutumia | Kupanua na kuendeleza |
| :--- | :--- |
| [Anza haraka kwenye Windows](QUICKSTART.md) | [Mwongozo wa kutengeneza zana](TOOL_CREATOR_GUIDE.sw.md) |
| [Chaguo za kuanzisha na amri](USAGE.sw.md) | [Uundaji wa programu-jalizi](../src/uagent/docs/DEVELOP_PLUGIN.md) (Kijapani) |
| [Mipangilio na watoa huduma](ENVIRONMENT.md) | [Usanifu](ARCHITECTURE.md) |
| [Zana za ujumbe](COMMUNICATION.md) | [Mwongozo wa msanidi](../src/uagent/docs/DEVELOP.md) |
| [Vifaa vya IoT](IOT_USECASE.md) | [Ufuatiliaji wa mfumo](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Faharasa ya nyaraka](INDEX.md) inaorodhesha kila kitu. README hii inapatikana pia kwa [lugha nyingine](README.translations.md).

## Kuchangia
<!-- README-SYNC:contributing -->

Taarifa za matatizo, marekebisho ya nyaraka, tafsiri, zana na pull request zenye lengo mahususi zinakaribishwa. Ili kuandaa nakala ya uendelezaji:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Kabla ya pull request inayobadilisha msimbo wa Python, endesha ukaguzi na majaribio yanayohusiana na mabadiliko yako:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Maelezo yako kwenye [AGENTS.md](../AGENTS.md) na [mwongozo wa msanidi](../src/uagent/docs/DEVELOP.md).

## Leseni
<!-- README-SYNC:license -->

UAG inatolewa chini ya [Apache License 2.0](../LICENSE). Leseni za vitegemezi na data iliyojumuishwa zimeorodheshwa kwenye [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

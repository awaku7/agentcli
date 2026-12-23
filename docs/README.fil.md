<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Mga AI model mo. Mga tool mo. Sarili mong environment.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#mabilis-na-pagsisimula">Mabilis na pagsisimula</a> ·
  <a href="#mga-interface">Mga interface</a> ·
  <a href="#kaligtasan-at-ang-iyong-data">Kaligtasan</a> ·
  <a href="#ano-ang-kaya-ng-uag">Mga kakayahan</a> ·
  <a href="#dokumentasyon">Dokumentasyon</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Iba pang wika</a>
</p>

---

**Ang UAG ay isang open-source na AI agent na tumatakbo sa sarili mong computer.** Ikaw ang pipili ng language model; binibigyan ito ng UAG ng mga tool para gumana sa iyong mga file, code, browser, nakakonektang serbisyo, at device. Makapagpapalit ka ng model nang hindi binabago ang mga tool o paraan ng pagtatrabaho.

- **Anumang model.** Mahigit 30 provider, mula OpenAI, Claude, at Gemini hanggang sa mga lokal na model gamit ang Ollama, llama.cpp, o LM Studio.
- **Mga tunay na tool.** Mahigit 200 ang kasama na, bukod pa sa mga MCP server, Agent Skills, at plugin.
- **Isang agent, maraming interface.** Terminal, desktop app, browser, o ibang agent.

Walang kasamang model ang UAG. Kailangan mo ng API key mula sa cloud provider, o ng model na tumatakbo sa sarili mong computer.

## Mabilis na pagsisimula
<!-- README-SYNC:quick-start -->

Kailangan mo ng **Python 3.11 o mas bago**. I-install ang UAG mula sa [PyPI](https://pypi.org/project/uag/) at simulan ito sa folder na gusto mong pagtrabahuhan:

```bash
python -m pip install --upgrade uag
uag
```

Kung wala pang naka-configure na provider, magbubukas ang `uag` ng setup wizard. Para buksan mo mismo ang setup:

| Command | Binubuksan |
| :--- | :--- |
| `uag setup` | Isang setup window. Bilang default, sine-save nito ang mga setting sa naka-encrypt na file na `.env.sec`. |
| `uag setup --cli` | Ang wizard sa terminal na binubuksan ng `uag` sa unang pagsisimula. Kung hindi mo pipiliin ang pag-encrypt, sine-save ang mga API key bilang plain text sa `.env`. |

Pagkatapos, humiling ng gagawin:

```text
> Ano ang nagbago sa Git repository na ito? Ibuod ang mga panganib.
> Hanapin ang migration guide ng library na ito at ilista ang mga hakbang na makakaapekto sa atin.
> Basahin ang mga file sa folder na ito at sumulat ng isang pahinang ulat.
```

I-type ang `:help` para sa mga command at `:exit` para lumabas. Pindutin ang **F12** para ihinto ang sagot.

**Ini-install ang mga package sa unang paggamit.** Maliit ang pangunahing package, kaya pinapatakbo ng UAG ang `pip` para magdagdag ng opsyonal na package kapag kailangan ito ng isang feature. Itakda ang `UAGENT_AUTO_INSTALL=prompt` para tanungin ka muna, o `off` para pigilan ito. Para i-install agad ang mga pangunahing grupo:

```bash
python -m pip install "uag[core,providers,tools]"
```

Para sa Windows, ipinapaliwanag ng [gabay sa pag-install](QUICKSTART.md) ang bawat hakbang, kasama ang virtual environment.

## Mga interface
<!-- README-SYNC:interfaces -->

Iisang agent at iisang hanay ng mga tool ang gamit ng lahat.

| Interface | Paano simulan | Mga tala |
| :--- | :--- | :--- |
| **CLI** | `uag` | Trabaho sa terminal, mga script, at automation |
| **Desktop** | `uagg` | Sariling window |
| **Web** | `uagw` | Chat at mga room sa browser; bilang default, sa computer na ito lang |
| **A2A server** | `uaga` | Hinahayaan ang ibang agent na tawagin ang UAG; kailangan ang `UAGENT_A2A_TOKEN` |
| **VS Code** | [Gabay sa extension](VSCODE.md) (sa Hapon) | Bini-build mula sa repository na ito |

Mag-configure muna ng provider bago simulan ang anumang interface maliban sa CLI. Kailangan ng desktop at Web interface ng mga karagdagang package:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Tingnan ang [mga opsyon sa pagsisimula](USAGE.fil.md) at [mga keyboard shortcut](KEYBOARD.md).

## Kaligtasan at ang iyong data
<!-- README-SYNC:safety -->

Kayang baguhin ng UAG ang mga file, magpatakbo ng mga command, at tumawag ng mga panlabas na serbisyo. Alamin ang mga default na ito bago mo ito bigyan ng trabaho:

- **Tumatakbo ang mga tool gamit ang iyong mga pahintulot.** Ang CLI, desktop app, Web interface sa computer na ito, at A2A server ay **hindi naka-sandbox bilang default**.
- **Ipinapadala ang data mo sa model na pinili mo.** Ang mga hiling mo, pati ang nilalaman ng mga file at resulta ng mga tool na binabasa ng agent, ay ipinapadala sa provider na iyon. Kapag lokal ang model, nananatili ang mga ito sa computer mo, maliban kung may tool na tatawag ng panlabas na serbisyo.
- **Maaaring magtanong muna bago ang mga sensitibong operasyon.** Ginagamit ng mga tool ang `human_ask` para humingi ng kumpirmasyon. Nilalaktawan ng Auto-pilot ang mga tanong na ito, maliban kung itatakda mo ang isang tool sa [laging kumpirmahin](auto-pilot-absconfirm.md) (sa Hapon).
- **Maaaring i-encrypt ang mga kredensyal**, sa `.env.sec` o sa credential manager ng iyong operating system.
- **Naka-off ang OpenTelemetry** hanggang sa i-on mo ito.

Kapag binuksan ang Web interface sa network, mag-o-on ang MXC sandbox; kung hindi ito available, hindi tatakbo ang mga tool. Bilang default, nakikinig ang A2A server sa lahat ng network interface at gumagamit lang ng sandbox kung pipili ka nito. Bago ilantad ang alinman, basahin ang:

- [Mga default ng sandbox para sa remote Web at A2A](REMOTE_MXC_DEFAULT.md)
- [Suporta sa sandbox ayon sa platform](SANDBOX_MXC.md)
- [Pag-sign in sa Web at mga room](WEB_IDENTITY_MEMORY.md)
- [Mga patakaran para sa mga organisasyon](ENTERPRISE_POLICY.md)

## Ano ang kaya ng UAG
<!-- README-SYNC:capabilities -->

| Larangan | Mga halimbawa |
| :--- | :--- |
| **Code** | Maghanap sa repository, suriin ang Git history, mag-edit ng mga file, magpatakbo ng linter at test |
| **Mga dokumento at media** | Magbasa at magsulat ng mga Office file at PDF, magsuri at gumawa ng mga larawan, mag-transcribe ng audio |
| **Web** | Maghanap, kumuha ng mga pahina, at mag-automate ng browser |
| **Mga serbisyo** | Mga cloud platform, messaging, at anumang MCP server |
| **Mga device** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Boses** | Real-time na usapan (opsyonal) |

### Mga model at provider
<!-- README-SYNC:providers -->

Itakda ang `UAGENT_PROVIDER` para magpalit ng provider; pareho pa rin ang mga tool mo.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, at iba pa
- **Lokal:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Tingnan ang [lahat ng setting ng provider](ENVIRONMENT.md).

### Mga tool, skill, at plugin
<!-- README-SYNC:extensions -->

Hinahanap ng agent ang mga tool gamit ang `tool_catalog` at nilo-load ang mga ito gamit ang `tool_load`, kaya hindi napupuno ng malaking katalogo ang context ng model. Makapagdaragdag ka pa nang hindi binabago ang UAG mismo:

| Idaragdag | Magsimula sa |
| :--- | :--- |
| Agent Skills mula sa SkillsMP o ClawHub | `:skills mp_search <mga salita>` |
| Mga plugin na tugma sa Claude Code | `:plugin install <pinagmulan>` |
| Mga MCP server | [Gabay sa MCP at OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Sarili mong mga tool sa Python o Rust | [Gabay sa paggawa ng tool](TOOL_CREATOR_GUIDE.fil.md) |

Ang mga plugin at sariling tool ay code na tumatakbo sa computer mo. I-install lang ang mga pinagkakatiwalaan mo.

### Mahahabang gawain at automation
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <layunin>` patuloy na nagtatrabaho sa ilang round hanggang maabot ang layunin. Hinihinto ito ng **F12**.
- **[Mga sub-agent](MULTI_AGENT_RUNTIME.md):** hinahati ang trabaho sa mga agent, nang sabay-sabay kung maaari.
- **[Mga nakaiskedyul na gawain](SET_TIMER.md):** nagpapatakbo ng hiling sa ibang oras, kahit hindi tumatakbo ang UAG.

### Mga session at memorya
<!-- README-SYNC:context-memory -->

- **Ang mga session** ay sine-save sa SQLite, kaya mahahanap at maipagpapatuloy mo ang dating trabaho.
- **[Ang memorya](MEMORY.md)** ang nagtatago ng mga bagay na gusto mong tandaan ng UAG sa pagitan ng mga session.
- **[Ang mahahabang resulta](CONTEXT_COMPRESSION.fil.md)** ay sine-save bilang file. Binabasa lang ng agent ang bahaging kailangan nito gamit ang `artifact_read`.

### Mga wika
<!-- README-SYNC:languages -->

Magagamit ang UAG sa 38 wika. Saklaw ng salin ang interface at ang binabasa ng model: ang system prompt, mga paglalarawan ng tool, at mga salitang panghanap ng tool.

## Dokumentasyon
<!-- README-SYNC:documentation -->

| Pag-set up at paggamit | Pagpapalawak at pag-develop |
| :--- | :--- |
| [Mabilis na pagsisimula sa Windows](QUICKSTART.md) | [Gabay sa paggawa ng tool](TOOL_CREATOR_GUIDE.fil.md) |
| [Mga opsyon sa pagsisimula at command](USAGE.fil.md) | [Pag-develop ng plugin](../src/uagent/docs/DEVELOP_PLUGIN.md) (sa Hapon) |
| [Mga setting at provider](ENVIRONMENT.md) | [Arkitektura](ARCHITECTURE.md) |
| [Mga tool sa messaging](COMMUNICATION.md) | [Gabay ng developer](../src/uagent/docs/DEVELOP.md) |
| [Mga IoT device](IOT_USECASE.md) | [Observability](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

Nakalista ang lahat sa [index ng dokumentasyon](INDEX.md). Mababasa rin ang README na ito sa [iba pang wika](README.translations.md).

## Pag-ambag
<!-- README-SYNC:contributing -->

Malugod na tinatanggap ang mga issue, pagwawasto sa dokumentasyon, salin, tool, at nakatuong pull request. Para maghanda ng development copy:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Bago magpadala ng pull request na nagbabago ng Python code, patakbuhin ang mga pagsusuri at ang mga test na kaugnay ng iyong pagbabago:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Nasa [AGENTS.md](../AGENTS.md) at sa [gabay ng developer](../src/uagent/docs/DEVELOP.md) ang mga detalye.

## Lisensya
<!-- README-SYNC:license -->

Inilalabas ang UAG sa ilalim ng [Apache License 2.0](../LICENSE). Nakalista sa [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md) ang mga lisensya ng mga dependency at kasamang data.

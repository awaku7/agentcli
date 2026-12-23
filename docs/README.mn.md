<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Таны AI загварууд. Таны хэрэгслүүд. Таны орчин.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#түргэн-эхлэл">Түргэн эхлэл</a> ·
  <a href="#интерфэйсүүд">Интерфэйсүүд</a> ·
  <a href="#аюулгүй-байдал-ба-таны-өгөгдөл">Аюулгүй байдал</a> ·
  <a href="#uag-юу-хийж-чадах-вэ">Боломжууд</a> ·
  <a href="#баримт-бичиг">Баримт бичиг</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Бусад хэл</a>
</p>

---

**UAG бол таны өөрийн компьютер дээр ажилладаг нээлттэй эхийн AI агент юм.** Хэлний загварыг та сонгоно; UAG түүнд таны файл, код, хөтөч, холбогдсон үйлчилгээ, төхөөрөмжтэй ажиллах хэрэгслүүдийг өгнө. Хэрэгсэл болон ажиллах арга барилаа өөрчлөхгүйгээр загвараа сольж болно.

- **Дурын загвар.** OpenAI, Claude, Gemini-ээс эхлээд Ollama, llama.cpp эсвэл LM Studio-гоор ажиллах дотоод загвар хүртэл 30 гаруй үйлчилгээ үзүүлэгч.
- **Бодит хэрэгслүүд.** 200 гаруй хэрэгсэл суулгагдсан бөгөөд MCP сервер, Agent Skills, залгаасуудыг нэмж болно.
- **Нэг агент, олон интерфэйс.** Терминал, компьютерын програм, хөтөч эсвэл өөр агент.

UAG загвар агуулаагүй. Танд үүлэн үйлчилгээ үзүүлэгчийн API түлхүүр эсвэл компьютер дээр тань ажиллах загвар хэрэгтэй.

## Түргэн эхлэл
<!-- README-SYNC:quick-start -->

Танд **Python 3.11 буюу түүнээс шинэ хувилбар** хэрэгтэй. UAG-г [PyPI](https://pypi.org/project/uag/)-аас суулгаад ажиллах хавтсандаа эхлүүлнэ үү:

```bash
python -m pip install --upgrade uag
uag
```

Үйлчилгээ үзүүлэгч тохируулаагүй бол `uag` тохиргооны туслахыг нээнэ. Тохиргоог өөрөө нээхийн тулд:

| Команд | Нээх зүйл |
| :--- | :--- |
| `uag setup` | Тохиргооны цонх. Тохиргоог анхдагчаар шифрлэгдсэн `.env.sec` файлд хадгална. |
| `uag setup --cli` | `uag` анх эхлэхдээ нээдэг терминал дахь туслах. Шифрлэлт сонгохгүй бол API түлхүүрийг `.env` файлд энгийн бичвэрээр хадгална. |

Дараа нь хүсэлтээ бичнэ үү:

```text
> Энэ Git репозиторид юу өөрчлөгдсөн бэ? Эрсдэлийг товчил.
> Энэ сангийн шилжилтийн зааврыг олж, бидэнд хамаатай алхмуудыг жагсаа.
> Энэ хавтасны файлуудыг уншаад нэг хуудас тайлан бич.
```

Командуудыг харах бол `:help`, гарах бол `:exit` гэж бичнэ. Хариултыг зогсоохдоо **F12** дарна.

**Багцууд анх ашиглах үед суулгагдана.** Үндсэн багц жижиг тул аль нэг боломжид нэмэлт багц хэрэгтэй болоход UAG `pip` ажиллуулж нэмнэ. Эхлээд асуулгах бол `UAGENT_AUTO_INSTALL=prompt`, хориглох бол `off` гэж тохируулна. Үндсэн бүлгүүдийг урьдчилан суулгах:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows-д зориулсан [суулгах заавар](QUICKSTART.md) виртуал орчныг оролцуулаад алхам бүрийг тайлбарлана.

## Интерфэйсүүд
<!-- README-SYNC:interfaces -->

Бүгд нэг агент, ижил хэрэгслүүдийг ашиглана.

| Интерфэйс | Эхлүүлэх | Тайлбар |
| :--- | :--- | :--- |
| **CLI** | `uag` | Терминалын ажил, скрипт, автоматжуулалт |
| **Компьютерын програм** | `uagg` | Тусдаа цонх |
| **Web** | `uagw` | Хөтөч дэх чат ба өрөө, анхдагчаар зөвхөн энэ компьютер дээр |
| **A2A сервер** | `uaga` | Бусад агент UAG-г дуудах боломжтой; `UAGENT_A2A_TOKEN` шаардлагатай |
| **VS Code** | [Өргөтгөлийн заавар](VSCODE.md) (япон хэлээр) | Энэ репозиториос бүтээнэ |

CLI-ээс бусад интерфэйсийг эхлүүлэхээс өмнө үйлчилгээ үзүүлэгчээ тохируулна уу. Компьютерын болон Web интерфэйсэд нэмэлт багц хэрэгтэй:

```bash
# Компьютерын програм
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[Эхлүүлэх сонголтууд](USAGE.mn.md) болон [гарын товчлолууд](KEYBOARD.md)-ыг үзнэ үү.

## Аюулгүй байдал ба таны өгөгдөл
<!-- README-SYNC:safety -->

UAG файл өөрчлөх, команд ажиллуулах, гадны үйлчилгээ дуудах боломжтой. Ажил даалгахаасаа өмнө дараах анхдагч тохиргоог мэдэж аваарай:

- **Хэрэгслүүд таны эрхээр ажиллана.** CLI, компьютерын програм, энэ компьютер дээрх Web интерфэйс, A2A сервер **анхдагчаар тусгаарласан орчинд (sandbox) ажилладаггүй**.
- **Таны өгөгдөл сонгосон загвар руу илгээгдэнэ.** Таны хүсэлт, агентын уншсан файлын агуулга, хэрэгслийн үр дүн тухайн үйлчилгээ үзүүлэгч рүү очно. Дотоод загвар ашиглавал хэрэгсэл гадны үйлчилгээ дуудахгүй л бол өгөгдөл компьютерт тань үлдэнэ.
- **Чухал үйлдлийн өмнө асууж болно.** Хэрэгслүүд `human_ask` ашиглан баталгаажуулалт хүсдэг. Хэрэгслийг [үргэлж баталгаажуулах](auto-pilot-absconfirm.md) (япон хэлээр) гэж тохируулаагүй бол Auto-pilot эдгээр асуултыг алгасна.
- **Нэвтрэх мэдээллийг шифрлэж болно**: `.env.sec` эсвэл үйлдлийн системийн нэвтрэх мэдээллийн менежерт хадгална.
- **OpenTelemetry унтраалттай** бөгөөд та өөрөө асаана.

Web интерфэйсийг сүлжээнд нээхэд MXC sandbox асна; sandbox ашиглах боломжгүй бол хэрэгслүүд ажиллахгүй. A2A сервер анхдагчаар бүх сүлжээний интерфэйсээс холболт хүлээн авдаг бөгөөд таныг сонгосон үед л sandbox ашиглана. Аль нэгийг нээхээс өмнө уншина уу:

- [Алсын Web ба A2A-д зориулсан sandbox-ийн анхдагч тохиргоо](REMOTE_MXC_DEFAULT.md)
- [Платформ тус бүрийн sandbox дэмжлэг](SANDBOX_MXC.md)
- [Web нэвтрэлт ба өрөөнүүд](WEB_IDENTITY_MEMORY.md)
- [Байгууллагад зориулсан бодлого](ENTERPRISE_POLICY.md)

## UAG юу хийж чадах вэ
<!-- README-SYNC:capabilities -->

| Чиглэл | Жишээ |
| :--- | :--- |
| **Код** | Репозиторид хайх, Git түүх шалгах, файл засах, linter болон тест ажиллуулах |
| **Баримт ба медиа** | Office болон PDF файл унших, бичих, зураг шинжлэх, үүсгэх, дуу хоолойг бичвэр болгох |
| **Веб** | Хайх, хуудас татах, хөтчийг автоматжуулах |
| **Үйлчилгээ** | Үүлэн платформ, мессеж, дурын MCP сервер |
| **Төхөөрөмж** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Дуу хоолой** | Бодит цагийн яриа (сонголттой) |

### Загвар ба үйлчилгээ үзүүлэгч
<!-- README-SYNC:providers -->

Үйлчилгээ үзүүлэгчийг солихдоо `UAGENT_PROVIDER` тохируулна; хэрэгслүүд тань хэвээр үлдэнэ.

- **Үүлэн:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, болон бусад
- **Дотоод:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

[Үйлчилгээ үзүүлэгчийн бүх тохиргоо](ENVIRONMENT.md)-г үзнэ үү.

### Хэрэгсэл, skill, залгаас
<!-- README-SYNC:extensions -->

Агент хэрэгслийг `tool_catalog`-оор хайж, `tool_load`-оор ачаалдаг тул том каталог загварын контекстыг дүүргэхгүй. UAG-г өөрчлөхгүйгээр шинээр нэмж болно:

| Нэмэх зүйл | Эхлэх арга |
| :--- | :--- |
| SkillsMP эсвэл ClawHub-ийн Agent Skills | `:skills mp_search <түлхүүр үг>` |
| Claude Code-той нийцтэй залгаас | `:plugin install <эх сурвалж>` |
| MCP сервер | [MCP ба OAuth заавар](MCP_OAUTH_PROXY_GUIDE.md) |
| Python эсвэл Rust дээр бичсэн өөрийн хэрэгсэл | [Хэрэгсэл үүсгэх заавар](TOOL_CREATOR_GUIDE.mn.md) |

Залгаас болон өөрийн хэрэгслүүд нь таны компьютер дээр ажиллах код юм. Зөвхөн итгэдэг зүйлээ суулгаарай.

### Урт ажил ба автоматжуулалт
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <зорилго>` зорилгод хүртэл хэд хэдэн үе шаттайгаар үргэлжлүүлэн ажиллана. **F12** зогсооно.
- **[Дэд агентууд](MULTI_AGENT_RUNTIME.md):** ажлыг агентуудын хооронд хувааж, боломжтой бол зэрэг гүйцэтгэнэ.
- **[Товлосон ажил](SET_TIMER.md):** UAG ажиллаагүй байсан ч хүсэлтийг дараа гүйцэтгэнэ.

### Сесс ба санах ой
<!-- README-SYNC:context-memory -->

- **Сессүүд** SQLite-д хадгалагддаг тул өмнөх ажлаа хайж, үргэлжлүүлж болно.
- **[Санах ой](MEMORY.md)** нь сесс хооронд UAG-ийн санах ёстой зүйлийг хадгална.
- **[Урт үр дүн](CONTEXT_COMPRESSION.mn.md)** файл болж хадгалагдана. Агент `artifact_read` ашиглан зөвхөн хэрэгтэй хэсгээ уншина.

### Хэл
<!-- README-SYNC:languages -->

UAG-г 38 хэлээр ашиглаж болно. Орчуулга нь интерфэйсээс гадна загварын уншдаг зүйлийг хамарна: системийн заавар, хэрэгслийн тайлбар, хайлтын үгс.

## Баримт бичиг
<!-- README-SYNC:documentation -->

| Тохируулах ба ашиглах | Өргөтгөх ба хөгжүүлэх |
| :--- | :--- |
| [Windows дээр түргэн эхлэх](QUICKSTART.md) | [Хэрэгсэл үүсгэх заавар](TOOL_CREATOR_GUIDE.mn.md) |
| [Эхлүүлэх сонголт ба команд](USAGE.mn.md) | [Залгаас хөгжүүлэх](../src/uagent/docs/DEVELOP_PLUGIN.md) (япон хэлээр) |
| [Тохиргоо ба үйлчилгээ үзүүлэгч](ENVIRONMENT.md) | [Архитектур](ARCHITECTURE.md) |
| [Мессежийн хэрэгсэл](COMMUNICATION.md) | [Хөгжүүлэгчийн гарын авлага](../src/uagent/docs/DEVELOP.md) |
| [IoT төхөөрөмж](IOT_USECASE.md) | [Ажиглалт](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Баримт бичгийн жагсаалт](INDEX.md) бүгдийг агуулна. Энэ README-г [бусад хэлээр](README.translations.md) ч унших боломжтой.

## Хувь нэмэр оруулах
<!-- README-SYNC:contributing -->

Асуудал мэдээлэх, баримт бичгийн засвар, орчуулга, хэрэгсэл, тодорхой зорилготой pull request-ийг талархан хүлээн авна. Хөгжүүлэлтийн хуулбар бэлтгэх:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Python код өөрчилсөн pull request илгээхээс өмнө шалгалтууд болон өөрчлөлттэй холбоотой тестүүдийг ажиллуулна уу:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Дэлгэрэнгүйг [AGENTS.md](../AGENTS.md) болон [хөгжүүлэгчийн гарын авлага](../src/uagent/docs/DEVELOP.md)-аас үзнэ үү.

## Лиценз
<!-- README-SYNC:license -->

UAG нь [Apache License 2.0](../LICENSE)-оор түгээгддэг. Хамаарлууд болон дагалдах өгөгдлийн лицензийг [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md)-д жагсаасан.

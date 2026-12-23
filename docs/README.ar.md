<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>نماذج الذكاء الاصطناعي الخاصة بك. أدواتك. بيئتك.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#البدء-السريع">البدء السريع</a> ·
  <a href="#الواجهات">الواجهات</a> ·
  <a href="#الأمان-وبياناتك">الأمان</a> ·
  <a href="#ما-الذي-يمكن-لـ-uag-فعله">الإمكانات</a> ·
  <a href="#التوثيق">التوثيق</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">لغات أخرى</a>
</p>

---

**UAG وكيل ذكاء اصطناعي مفتوح المصدر يعمل على جهازك.** أنت تختار النموذج اللغوي، ويمنحه UAG أدوات للتعامل مع ملفاتك وشفرتك البرمجية ومتصفحك والخدمات المتصلة والأجهزة. يمكنك تغيير النموذج دون تغيير أدواتك أو طريقة عملك.

- **أي نموذج.** أكثر من 30 مزوّدًا، من OpenAI وClaude وGemini إلى النماذج المحلية عبر Ollama أو llama.cpp أو LM Studio.
- **أدوات فعلية.** أكثر من 200 أداة مدمجة، إضافةً إلى خوادم MCP وAgent Skills والإضافات.
- **وكيل واحد وواجهات متعددة.** الطرفية أو تطبيق سطح المكتب أو المتصفح أو وكيل آخر.

لا يوفّر UAG نموذجًا. تحتاج إلى مفتاح API من مزوّد سحابي، أو إلى نموذج يعمل محليًا.

## البدء السريع
<!-- README-SYNC:quick-start -->

تحتاج إلى **Python 3.11 أو أحدث**. ثبّت UAG من [PyPI](https://pypi.org/project/uag/) وشغّله في المجلد الذي تريد العمل فيه:

```bash
python -m pip install --upgrade uag
uag
```

إذا لم يُضبط أي مزوّد بعد، فسيفتح `uag` معالج الإعداد. لفتح الإعداد بنفسك:

| الأمر | ما يفتحه |
| :--- | :--- |
| `uag setup` | نافذة إعداد. تُحفظ إعداداتك افتراضيًا في الملف المشفّر `.env.sec`. |
| `uag setup --cli` | معالج الطرفية الذي يفتحه `uag` عند التشغيل الأول. إذا لم تختر التشفير، فستُحفظ مفاتيح API نصًا صريحًا في `.env`. |

ثم اطلب شيئًا:

```text
> ما الذي تغيّر في مستودع Git هذا؟ لخّص المخاطر.
> ابحث عن دليل الترحيل لهذه المكتبة واذكر الخطوات التي تؤثر فينا.
> اقرأ الملفات في هذا المجلد واكتب تقريرًا من صفحة واحدة.
```

اكتب `:help` لعرض الأوامر و`:exit` للخروج. اضغط **F12** لإيقاف الرد.

**تُثبَّت الحزم عند أول استخدام.** الحزمة الأساسية صغيرة، لذلك يشغّل UAG الأمر `pip` لإضافة حزمة اختيارية عندما تحتاج إليها ميزة ما. اضبط `UAGENT_AUTO_INSTALL=prompt` ليُطلب إذنك أولًا، أو `off` لمنع ذلك. لتثبيت المجموعات الرئيسية مسبقًا:

```bash
python -m pip install "uag[core,providers,tools]"
```

لنظام Windows، يشرح [دليل التثبيت](QUICKSTART.md) كل خطوة، بما فيها البيئة الافتراضية.

## الواجهات
<!-- README-SYNC:interfaces -->

تستخدم جميعها الوكيل نفسه والأدوات نفسها.

| الواجهة | طريقة التشغيل | ملاحظات |
| :--- | :--- | :--- |
| **CLI** | `uag` | العمل في الطرفية والبرامج النصية والأتمتة |
| **سطح المكتب** | `uagg` | نافذة مستقلة |
| **Web** | `uagw` | محادثات وغرف في المتصفح، على هذا الجهاز فقط افتراضيًا |
| **خادم A2A** | `uaga` | يتيح لوكلاء آخرين استدعاء UAG؛ يتطلب `UAGENT_A2A_TOKEN` |
| **VS Code** | [دليل الامتداد](VSCODE.md) (باليابانية) | يُبنى من هذا المستودع |

اضبط مزوّدًا قبل تشغيل أي واجهة غير CLI. تحتاج واجهتا سطح المكتب وWeb إلى حزم إضافية:

```bash
# سطح المكتب
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

راجع [خيارات التشغيل](USAGE.ar.md) و[اختصارات لوحة المفاتيح](KEYBOARD.md).

## الأمان وبياناتك
<!-- README-SYNC:safety -->

يستطيع UAG تغيير الملفات وتشغيل الأوامر واستدعاء خدمات خارجية. تعرّف على هذه الإعدادات الافتراضية قبل أن تسند إليه عملًا:

- **تعمل الأدوات بصلاحياتك.** واجهة CLI وتطبيق سطح المكتب وواجهة Web على هذا الجهاز وخادم A2A **لا تعمل داخل بيئة معزولة افتراضيًا**.
- **تُرسَل بياناتك إلى النموذج الذي تختاره.** تُرسَل طلباتك ومحتويات الملفات ونتائج الأدوات التي يقرؤها الوكيل إلى ذلك المزوّد. ومع النموذج المحلي تبقى على جهازك، ما لم تستدعِ أداةٌ خدمةً خارجية.
- **يمكن للعمليات الحساسة أن تسأل أولًا.** تستخدم الأدوات `human_ask` لطلب التأكيد. يتخطى Auto-pilot هذه الأسئلة ما لم تضبط الأداة على [التأكيد دائمًا](auto-pilot-absconfirm.md) (باليابانية).
- **يمكن تشفير بيانات الاعتماد** في `.env.sec` أو في مدير بيانات الاعتماد في نظام التشغيل.
- **OpenTelemetry متوقف** إلى أن تفعّله.

يؤدي فتح واجهة Web على الشبكة إلى تفعيل بيئة MXC المعزولة، ولا تعمل الأدوات إذا لم تكن متاحة. يستمع خادم A2A افتراضيًا على جميع واجهات الشبكة ولا يستخدم بيئة معزولة إلا إذا اخترتها. قبل إتاحة أي منهما، اقرأ:

- [الإعدادات الافتراضية للعزل في Web البعيد وA2A](REMOTE_MXC_DEFAULT.md)
- [دعم العزل حسب المنصة](SANDBOX_MXC.md)
- [تسجيل الدخول إلى Web والغرف](WEB_IDENTITY_MEMORY.md)
- [سياسات للمؤسسات](ENTERPRISE_POLICY.md)

## ما الذي يمكن لـ UAG فعله
<!-- README-SYNC:capabilities -->

| المجال | أمثلة |
| :--- | :--- |
| **الشفرة البرمجية** | البحث في المستودع وفحص سجل Git وتحرير الملفات وتشغيل أدوات الفحص والاختبارات |
| **المستندات والوسائط** | قراءة ملفات Office وPDF وكتابتها، وتحليل الصور وإنشاؤها، وتفريغ الصوت نصيًا |
| **الويب** | البحث وجلب الصفحات وأتمتة المتصفح |
| **الخدمات** | المنصات السحابية والمراسلة وأي خادم MCP |
| **الأجهزة** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **الصوت** | محادثة فورية (اختياري) |

### النماذج والمزوّدون
<!-- README-SYNC:providers -->

اضبط `UAGENT_PROVIDER` لتغيير المزوّد؛ وتبقى أدواتك كما هي.

- **سحابي:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, وغيرها
- **محلي:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

راجع [جميع إعدادات المزوّدين](ENVIRONMENT.md).

### الأدوات والمهارات والإضافات
<!-- README-SYNC:extensions -->

يبحث الوكيل عن الأدوات باستخدام `tool_catalog` ويحمّلها باستخدام `tool_load`، فلا يملأ الفهرس الكبير سياق النموذج. يمكنك إضافة المزيد دون تعديل UAG نفسه:

| ما تريد إضافته | ابدأ بـ |
| :--- | :--- |
| Agent Skills من SkillsMP أو ClawHub | `:skills mp_search <كلمات>` |
| إضافات متوافقة مع Claude Code | `:plugin install <المصدر>` |
| خوادم MCP | [دليل MCP وOAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| أدواتك الخاصة بلغة Python أو Rust | [دليل إنشاء الأدوات](TOOL_CREATOR_GUIDE.ar.md) |

الإضافات والأدوات المخصصة شفرة تعمل على جهازك. لا تثبّت إلا ما تثق به.

### المهام الطويلة والأتمتة
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <الهدف>` يواصل العمل لعدة جولات حتى يتحقق الهدف. يوقفه **F12**.
- **[الوكلاء الفرعيون](MULTI_AGENT_RUNTIME.md):** يتقاسمون العمل، بالتوازي حيثما أمكن.
- **[المهام المجدولة](SET_TIMER.md):** تنفّذ طلبًا لاحقًا، حتى عندما لا يكون UAG قيد التشغيل.

### الجلسات والذاكرة
<!-- README-SYNC:context-memory -->

- **الجلسات** محفوظة في SQLite، فيمكنك البحث في عملك السابق واستئنافه.
- **[الذاكرة](MEMORY.md)** تحفظ ما تريد أن يتذكره UAG بين الجلسات.
- **[النتائج الطويلة](CONTEXT_COMPRESSION.ar.md)** تُحفظ في ملفات. يقرأ الوكيل الجزء الذي يحتاج إليه فقط باستخدام `artifact_read`.

### اللغات
<!-- README-SYNC:languages -->

يتوفر UAG بـ 38 لغة. تشمل الترجمة الواجهة وما يقرؤه النموذج أيضًا: تعليمات النظام وأوصاف الأدوات ومصطلحات البحث عنها.

## التوثيق
<!-- README-SYNC:documentation -->

| الإعداد والاستخدام | التوسيع والتطوير |
| :--- | :--- |
| [البدء السريع على Windows](QUICKSTART.md) | [دليل إنشاء الأدوات](TOOL_CREATOR_GUIDE.ar.md) |
| [خيارات التشغيل والأوامر](USAGE.ar.md) | [تطوير الإضافات](../src/uagent/docs/DEVELOP_PLUGIN.md) (باليابانية) |
| [الإعدادات والمزوّدون](ENVIRONMENT.md) | [البنية](ARCHITECTURE.md) |
| [أدوات المراسلة](COMMUNICATION.md) | [دليل المطوّر](../src/uagent/docs/DEVELOP.md) |
| [أجهزة إنترنت الأشياء](IOT_USECASE.md) | [قابلية الملاحظة](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

يضم [فهرس التوثيق](INDEX.md) كل شيء. يتوفر ملف README هذا أيضًا [بلغات أخرى](README.translations.md).

## المساهمة
<!-- README-SYNC:contributing -->

نرحب بالإبلاغ عن المشكلات وتصحيحات التوثيق والترجمات والأدوات وطلبات pull request المحددة. لإعداد نسخة للتطوير:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

قبل تقديم pull request يغيّر شفرة Python، شغّل الفحوص والاختبارات المرتبطة بتغييرك:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

التفاصيل في [AGENTS.md](../AGENTS.md) و[دليل المطوّر](../src/uagent/docs/DEVELOP.md).

## الترخيص
<!-- README-SYNC:license -->

يُنشر UAG بموجب [Apache License 2.0](../LICENSE). تراخيص الاعتماديات والبيانات المضمّنة مدرجة في [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>مدل‌های هوش مصنوعی شما. ابزارهای شما. محیط شما.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#شروع-سریع">شروع سریع</a> ·
  <a href="#رابط‌ها">رابط‌ها</a> ·
  <a href="#ایمنی-و-داده‌های-شما">ایمنی</a> ·
  <a href="#توانایی‌های-uag">توانایی‌ها</a> ·
  <a href="#مستندات">مستندات</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">زبان‌های دیگر</a>
</p>

---

**UAG یک عامل هوش مصنوعی متن‌باز است که روی رایانهٔ خودتان اجرا می‌شود.** مدل زبانی را شما انتخاب می‌کنید؛ UAG به آن ابزارهایی می‌دهد تا با فایل‌ها، کد، مرورگر، سرویس‌های متصل و دستگاه‌های شما کار کند. می‌توانید مدل را بدون تغییر ابزارها یا شیوهٔ کارتان عوض کنید.

- **هر مدلی که بخواهید.** بیش از 30 ارائه‌دهنده، از OpenAI، Claude و Gemini تا مدل‌های محلی با Ollama، llama.cpp یا LM Studio.
- **ابزارهای واقعی.** بیش از 200 ابزار داخلی، به‌علاوهٔ سرورهای MCP، Agent Skills و افزونه‌ها.
- **یک عامل، چند رابط.** ترمینال، برنامهٔ دسکتاپ، مرورگر یا عاملی دیگر.

UAG مدلی همراه خود ندارد. به کلید API یک ارائه‌دهندهٔ ابری یا مدلی که به‌صورت محلی اجرا می‌شود نیاز دارید.

## شروع سریع
<!-- README-SYNC:quick-start -->

به **Python 3.11 یا جدیدتر** نیاز دارید. UAG را از [PyPI](https://pypi.org/project/uag/) نصب کنید و در پوشه‌ای که می‌خواهید در آن کار کنید اجرا کنید:

```bash
python -m pip install --upgrade uag
uag
```

اگر هنوز ارائه‌دهنده‌ای تنظیم نشده باشد، `uag` راهنمای راه‌اندازی را باز می‌کند. برای باز کردن آن به‌دست خودتان:

| فرمان | چه چیزی باز می‌شود |
| :--- | :--- |
| `uag setup` | پنجرهٔ راه‌اندازی. تنظیمات به‌طور پیش‌فرض در فایل رمزگذاری‌شدهٔ `.env.sec` ذخیره می‌شود. |
| `uag setup --cli` | راهنمای ترمینال که `uag` در نخستین اجرا باز می‌کند. اگر رمزگذاری را انتخاب نکنید، کلیدهای API به‌صورت متن ساده در `.env` ذخیره می‌شود. |

سپس چیزی بخواهید:

```text
> در این مخزن Git چه چیزی تغییر کرده است؟ خطرها را خلاصه کن.
> راهنمای مهاجرت این کتابخانه را پیدا کن و مرحله‌هایی را که به ما مربوط است فهرست کن.
> فایل‌های این پوشه را بخوان و گزارشی یک‌صفحه‌ای بنویس.
```

برای دیدن فرمان‌ها `:help` و برای خروج `:exit` را بنویسید. برای توقف پاسخ، **F12** را فشار دهید.

**بسته‌ها در نخستین استفاده نصب می‌شوند.** بستهٔ پایه کوچک است؛ بنابراین وقتی قابلیتی به بسته‌ای اختیاری نیاز داشته باشد، UAG با اجرای `pip` آن را اضافه می‌کند. برای آنکه پیش از نصب از شما پرسیده شود `UAGENT_AUTO_INSTALL=prompt` و برای جلوگیری از نصب `off` را تنظیم کنید. برای نصب گروه‌های اصلی از پیش:

```bash
python -m pip install "uag[core,providers,tools]"
```

برای Windows، [راهنمای نصب](QUICKSTART.md) همهٔ مرحله‌ها از جمله محیط مجازی را توضیح می‌دهد.

## رابط‌ها
<!-- README-SYNC:interfaces -->

همهٔ آن‌ها از یک عامل و یک مجموعه ابزار استفاده می‌کنند.

| رابط | روش اجرا | توضیح |
| :--- | :--- | :--- |
| **CLI** | `uag` | کار در ترمینال، اسکریپت و خودکارسازی |
| **دسکتاپ** | `uagg` | پنجرهٔ مستقل |
| **Web** | `uagw` | گفت‌وگو و اتاق در مرورگر، به‌طور پیش‌فرض فقط روی همین رایانه |
| **سرور A2A** | `uaga` | به عامل‌های دیگر امکان فراخوانی UAG را می‌دهد؛ به `UAGENT_A2A_TOKEN` نیاز دارد |
| **VS Code** | [راهنمای افزونهٔ ویرایشگر](VSCODE.md) (ژاپنی) | از همین مخزن ساخته می‌شود |

پیش از اجرای هر رابطی جز CLI، یک ارائه‌دهنده تنظیم کنید. رابط‌های دسکتاپ و Web به بسته‌های بیشتری نیاز دارند:

```bash
# دسکتاپ
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[گزینه‌های اجرا](USAGE.fa.md) و [میان‌برهای صفحه‌کلید](KEYBOARD.md) را ببینید.

## ایمنی و داده‌های شما
<!-- README-SYNC:safety -->

UAG می‌تواند فایل‌ها را تغییر دهد، فرمان اجرا کند و سرویس‌های بیرونی را فراخوانی کند. پیش از سپردن کار به آن، این پیش‌فرض‌ها را بدانید:

- **ابزارها با مجوزهای شما اجرا می‌شوند.** CLI، برنامهٔ دسکتاپ، رابط Web روی همین رایانه و سرور A2A **به‌طور پیش‌فرض در محیط ایزوله (sandbox) اجرا نمی‌شوند**.
- **داده‌های شما به مدلی که انتخاب می‌کنید فرستاده می‌شود.** درخواست‌ها و نیز محتوای فایل‌ها و نتیجهٔ ابزارهایی که عامل می‌خواند به آن ارائه‌دهنده می‌رسد. با مدل محلی، این داده‌ها روی رایانهٔ شما می‌ماند، مگر آنکه ابزاری سرویسی بیرونی را فراخوانی کند.
- **کارهای حساس می‌توانند نخست بپرسند.** ابزارها با `human_ask` تأیید می‌خواهند. Auto-pilot از این پرسش‌ها می‌گذرد، مگر آنکه ابزاری را روی [تأیید همیشگی](auto-pilot-absconfirm.md) (ژاپنی) تنظیم کنید.
- **اطلاعات ورود را می‌توان رمزگذاری کرد**؛ در `.env.sec` یا در مدیریت اطلاعات ورود سیستم‌عامل.
- **OpenTelemetry خاموش است** تا زمانی که آن را روشن کنید.

باز کردن رابط Web روی شبکه، sandbox مربوط به MXC را فعال می‌کند و اگر در دسترس نباشد، ابزارها اجرا نمی‌شوند. سرور A2A به‌طور پیش‌فرض روی همهٔ رابط‌های شبکه گوش می‌دهد و فقط اگر انتخاب کنید از sandbox استفاده می‌کند. پیش از در دسترس قرار دادن هر کدام، بخوانید:

- [پیش‌فرض‌های sandbox برای Web راه دور و A2A](REMOTE_MXC_DEFAULT.md)
- [پشتیبانی sandbox در هر سکو](SANDBOX_MXC.md)
- [ورود به Web و اتاق‌ها](WEB_IDENTITY_MEMORY.md)
- [سیاست‌های سازمانی](ENTERPRISE_POLICY.md)

## توانایی‌های UAG
<!-- README-SYNC:capabilities -->

| حوزه | نمونه‌ها |
| :--- | :--- |
| **کد** | جست‌وجو در مخزن، بررسی تاریخچهٔ Git، ویرایش فایل‌ها، اجرای linter و آزمون‌ها |
| **سند و رسانه** | خواندن و نوشتن فایل‌های Office و PDF، تحلیل و ساخت تصویر، تبدیل صدا به متن |
| **وب** | جست‌وجو، دریافت صفحه‌ها و خودکارسازی مرورگر |
| **سرویس‌ها** | سکوهای ابری، پیام‌رسانی و هر سرور MCP |
| **دستگاه‌ها** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **صدا** | گفت‌وگوی بی‌درنگ (اختیاری) |

### مدل‌ها و ارائه‌دهندگان
<!-- README-SYNC:providers -->

برای تغییر ارائه‌دهنده `UAGENT_PROVIDER` را تنظیم کنید؛ ابزارهای شما همان می‌مانند.

- **ابری:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, و بیشتر
- **محلی:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

[همهٔ تنظیمات ارائه‌دهندگان](ENVIRONMENT.md) را ببینید.

### ابزارها، مهارت‌ها و افزونه‌ها
<!-- README-SYNC:extensions -->

عامل، ابزارها را با `tool_catalog` پیدا و با `tool_load` بارگذاری می‌کند؛ بنابراین فهرست بزرگ ابزارها زمینهٔ مدل را پر نمی‌کند. می‌توانید بدون تغییر خود UAG ابزارهای بیشتری اضافه کنید:

| چه چیزی اضافه می‌کنید | شروع با |
| :--- | :--- |
| Agent Skills از SkillsMP یا ClawHub | `:skills mp_search <واژه‌ها>` |
| افزونه‌های سازگار با Claude Code | `:plugin install <منبع>` |
| سرورهای MCP | [راهنمای MCP و OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| ابزارهای خودتان با Python یا Rust | [راهنمای ساخت ابزار](TOOL_CREATOR_GUIDE.fa.md) |

افزونه‌ها و ابزارهای سفارشی، کدی هستند که روی رایانهٔ شما اجرا می‌شود. فقط موارد مورد اعتمادتان را نصب کنید.

### کارهای طولانی و خودکارسازی
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <هدف>` تا رسیدن به هدف، چند دور به کار ادامه می‌دهد. **F12** آن را متوقف می‌کند.
- **[عامل‌های فرعی](MULTI_AGENT_RUNTIME.md):** کار را میان عامل‌ها تقسیم می‌کنند و در صورت امکان موازی پیش می‌برند.
- **[کارهای زمان‌بندی‌شده](SET_TIMER.md):** درخواستی را بعداً اجرا می‌کنند، حتی وقتی UAG در حال اجرا نیست.

### نشست‌ها و حافظه
<!-- README-SYNC:context-memory -->

- **نشست‌ها** در SQLite ذخیره می‌شوند؛ بنابراین می‌توانید کارهای پیشین را جست‌وجو کنید و ادامه دهید.
- **[حافظه](MEMORY.md)** آنچه را می‌خواهید UAG میان نشست‌ها به یاد داشته باشد نگه می‌دارد.
- **[نتیجه‌های طولانی](CONTEXT_COMPRESSION.fa.md)** به‌صورت فایل ذخیره می‌شوند. عامل با `artifact_read` فقط بخش لازم را می‌خواند.

### زبان‌ها
<!-- README-SYNC:languages -->

UAG به 38 زبان در دسترس است. ترجمه علاوه بر رابط، آنچه را مدل می‌خواند نیز در بر می‌گیرد: دستور سیستم، توضیح ابزارها و واژه‌های جست‌وجوی آن‌ها.

## مستندات
<!-- README-SYNC:documentation -->

| راه‌اندازی و استفاده | گسترش و توسعه |
| :--- | :--- |
| [شروع سریع در Windows](QUICKSTART.md) | [راهنمای ساخت ابزار](TOOL_CREATOR_GUIDE.fa.md) |
| [گزینه‌های اجرا و فرمان‌ها](USAGE.fa.md) | [توسعهٔ افزونه](../src/uagent/docs/DEVELOP_PLUGIN.md) (ژاپنی) |
| [تنظیمات و ارائه‌دهندگان](ENVIRONMENT.md) | [معماری](ARCHITECTURE.md) |
| [ابزارهای پیام‌رسانی](COMMUNICATION.md) | [راهنمای توسعه‌دهنده](../src/uagent/docs/DEVELOP.md) |
| [دستگاه‌های اینترنت اشیا](IOT_USECASE.md) | [مشاهده‌پذیری](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[فهرست مستندات](INDEX.md) همه چیز را در بر دارد. این README به [زبان‌های دیگر](README.translations.md) هم موجود است.

## مشارکت
<!-- README-SYNC:contributing -->

از گزارش مشکل، اصلاح مستندات، ترجمه، ابزار و pull requestهای متمرکز استقبال می‌کنیم. برای آماده کردن نسخهٔ توسعه:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

پیش از pull request ای که کد Python را تغییر می‌دهد، بررسی‌ها و آزمون‌های مرتبط با تغییرتان را اجرا کنید:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

جزئیات در [AGENTS.md](../AGENTS.md) و [راهنمای توسعه‌دهنده](../src/uagent/docs/DEVELOP.md) آمده است.

## مجوز
<!-- README-SYNC:license -->

UAG با مجوز [Apache License 2.0](../LICENSE) منتشر می‌شود. مجوز وابستگی‌ها و داده‌های همراه در [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md) فهرست شده است.

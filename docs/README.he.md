<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>מודלי הבינה המלאכותית שלך. הכלים שלך. הסביבה שלך.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#התחלה-מהירה">התחלה מהירה</a> ·
  <a href="#ממשקים">ממשקים</a> ·
  <a href="#בטיחות-והנתונים-שלכם">בטיחות</a> ·
  <a href="#מה-uag-יודעת-לעשות">יכולות</a> ·
  <a href="#תיעוד">תיעוד</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">שפות נוספות</a>
</p>

---

**UAG היא סוכן AI בקוד פתוח שפועל על המחשב שלכם.** אתם בוחרים את מודל השפה, ו-UAG נותנת לו כלים לעבודה עם הקבצים, הקוד, הדפדפן, השירותים המחוברים והמכשירים שלכם. אפשר להחליף מודל בלי לשנות את הכלים או את דרך העבודה.

- **כל מודל.** יותר מ-30 ספקים, מ-OpenAI, Claude ו-Gemini ועד מודלים מקומיים דרך Ollama, llama.cpp או LM Studio.
- **כלים אמיתיים.** יותר מ-200 כלים מובנים, ובנוסף שרתי MCP, Agent Skills ותוספים.
- **סוכן אחד, כמה ממשקים.** מסוף, יישום שולחני, דפדפן או סוכן אחר.

UAG אינה מספקת מודל. דרוש מפתח API של ספק ענן, או מודל שפועל מקומית.

## התחלה מהירה
<!-- README-SYNC:quick-start -->

דרוש **Python 3.11 ומעלה**. התקינו את UAG מ-[PyPI](https://pypi.org/project/uag/) והפעילו אותה בתיקייה שבה תרצו לעבוד:

```bash
python -m pip install --upgrade uag
uag
```

אם עדיין לא הוגדר ספק, `uag` פותחת אשף הגדרה. כדי לפתוח את ההגדרה בעצמכם:

| פקודה | מה נפתח |
| :--- | :--- |
| `uag setup` | חלון הגדרה. ההגדרות נשמרות כברירת מחדל בקובץ המוצפן `.env.sec`. |
| `uag setup --cli` | האשף במסוף, ש-`uag` פותחת בהפעלה הראשונה. אם לא תבחרו בהצפנה, מפתחות API יישמרו כטקסט גלוי ב-`.env`. |

אחר כך בקשו משהו:

```text
> מה השתנה במאגר Git הזה? סכם את הסיכונים.
> מצא את מדריך ההגירה של הספרייה הזו ופרט את הצעדים שנוגעים לנו.
> קרא את הקבצים בתיקייה הזו וכתוב דוח בן עמוד אחד.
```

הקלידו `:help` לרשימת הפקודות ו-`:exit` ליציאה. הקישו **F12** כדי לעצור תשובה.

**חבילות מותקנות בשימוש הראשון.** חבילת הבסיס קטנה, ולכן UAG מריצה `pip` כדי להוסיף חבילה אופציונלית כשתכונה זקוקה לה. הגדירו `UAGENT_AUTO_INSTALL=prompt` כדי להישאל קודם, או `off` כדי למנוע זאת. כדי להתקין מראש את הקבוצות העיקריות:

```bash
python -m pip install "uag[core,providers,tools]"
```

ב-Windows, [מדריך ההתקנה](QUICKSTART.md) מסביר כל שלב, כולל הסביבה הווירטואלית.

## ממשקים
<!-- README-SYNC:interfaces -->

כולם משתמשים באותו סוכן ובאותם כלים.

| ממשק | הפעלה | הערות |
| :--- | :--- | :--- |
| **CLI** | `uag` | עבודה במסוף, סקריפטים ואוטומציה |
| **שולחן עבודה** | `uagg` | חלון עצמאי |
| **Web** | `uagw` | צ'אט וחדרים בדפדפן, כברירת מחדל רק במחשב הזה |
| **שרת A2A** | `uaga` | מאפשר לסוכנים אחרים לקרוא ל-UAG; דורש `UAGENT_A2A_TOKEN` |
| **VS Code** | [מדריך ההרחבה](VSCODE.md) (ביפנית) | נבנית מהמאגר הזה |

הגדירו ספק לפני הפעלת ממשק שאינו CLI. ממשקי שולחן העבודה וה-Web דורשים חבילות נוספות:

```bash
# שולחן עבודה
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

ראו [אפשרויות הפעלה](USAGE.he.md) ו[קיצורי מקלדת](KEYBOARD.md).

## בטיחות והנתונים שלכם
<!-- README-SYNC:safety -->

UAG יכולה לשנות קבצים, להריץ פקודות ולקרוא לשירותים חיצוניים. לפני שמטילים עליה עבודה, כדאי להכיר את ברירות המחדל:

- **הכלים פועלים בהרשאות שלכם.** ה-CLI, היישום השולחני, ממשק ה-Web במחשב הזה ושרת A2A **אינם פועלים בארגז חול כברירת מחדל**.
- **הנתונים נשלחים למודל שבחרתם.** הבקשות שלכם, תוכן הקבצים ותוצאות הכלים שהסוכן קורא נשלחים לאותו ספק. במודל מקומי הם נשארים במחשב שלכם, אלא אם כלי קורא לשירות חיצוני.
- **פעולות רגישות יכולות לשאול קודם.** הכלים מבקשים אישור באמצעות `human_ask`. ‏Auto-pilot מדלג על השאלות האלה, אלא אם הגדרתם כלי ל[אישור תמידי](auto-pilot-absconfirm.md) (ביפנית).
- **אפשר להצפין פרטי גישה**, בקובץ `.env.sec` או במנהל פרטי הגישה של מערכת ההפעלה.
- **OpenTelemetry כבוי** עד שתפעילו אותו.

פתיחת ממשק ה-Web לרשת מפעילה את ארגז החול MXC; אם הוא אינו זמין, הכלים לא פועלים. שרת A2A מאזין כברירת מחדל בכל ממשקי הרשת ומשתמש בארגז חול רק אם בחרתם בו. לפני שחושפים אחד מהם, קראו:

- [ברירות המחדל של ארגז החול ל-Web מרוחק ול-A2A](REMOTE_MXC_DEFAULT.md)
- [תמיכה בארגז החול לפי פלטפורמה](SANDBOX_MXC.md)
- [כניסה ל-Web וחדרים](WEB_IDENTITY_MEMORY.md)
- [מדיניות לארגונים](ENTERPRISE_POLICY.md)

## מה UAG יודעת לעשות
<!-- README-SYNC:capabilities -->

| תחום | דוגמאות |
| :--- | :--- |
| **קוד** | חיפוש במאגר, בדיקת היסטוריית Git, עריכת קבצים, הרצת linter ובדיקות |
| **מסמכים ומדיה** | קריאה וכתיבה של קובצי Office ו-PDF, ניתוח ויצירה של תמונות, תמלול שמע |
| **אינטרנט** | חיפוש, אחזור דפים ואוטומציה של דפדפן |
| **שירותים** | פלטפורמות ענן, הודעות וכל שרת MCP |
| **מכשירים** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **קול** | שיחה בזמן אמת (אופציונלי) |

### מודלים וספקים
<!-- README-SYNC:providers -->

הגדירו `UAGENT_PROVIDER` כדי להחליף ספק; הכלים שלכם נשארים אותם כלים.

- **ענן:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, ועוד
- **מקומי:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

ראו [כל הגדרות הספקים](ENVIRONMENT.md).

### כלים, מיומנויות ותוספים
<!-- README-SYNC:extensions -->

הסוכן מוצא כלים באמצעות `tool_catalog` וטוען אותם באמצעות `tool_load`, כך שגם קטלוג גדול אינו ממלא את ההקשר של המודל. אפשר להוסיף כלים בלי לשנות את UAG עצמה:

| מה להוסיף | איך מתחילים |
| :--- | :--- |
| Agent Skills מ-SkillsMP או מ-ClawHub | `:skills mp_search <מילים>` |
| תוספים תואמי Claude Code | `:plugin install <מקור>` |
| שרתי MCP | [מדריך MCP ו-OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| כלים משלכם ב-Python או ב-Rust | [מדריך ליצירת כלים](TOOL_CREATOR_GUIDE.he.md) |

תוספים וכלים מותאמים הם קוד שפועל על המחשב שלכם. התקינו רק כאלה שאתם סומכים עליהם.

### משימות ארוכות ואוטומציה
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <מטרה>` ממשיך לעבוד כמה סבבים עד להשגת המטרה. **F12** עוצר אותו.
- **[סוכני משנה](MULTI_AGENT_RUNTIME.md):** מחלקים את העבודה ביניהם, במקביל כשאפשר.
- **[משימות מתוזמנות](SET_TIMER.md):** מבצעות בקשה מאוחר יותר, גם כש-UAG אינה פועלת.

### הפעלות וזיכרון
<!-- README-SYNC:context-memory -->

- **הפעלות** נשמרות ב-SQLite, כך שאפשר לחפש עבודה קודמת ולהמשיך אותה.
- **[הזיכרון](MEMORY.md)** שומר את מה ש-UAG צריכה לזכור בין הפעלות.
- **[תוצאות ארוכות](CONTEXT_COMPRESSION.he.md)** נשמרות כקבצים. הסוכן קורא רק את החלק הדרוש באמצעות `artifact_read`.

### שפות
<!-- README-SYNC:languages -->

UAG זמינה ב-38 שפות. התרגום כולל את הממשק וגם את מה שהמודל קורא: הנחיית המערכת, תיאורי הכלים ומונחי החיפוש שלהם.

## תיעוד
<!-- README-SYNC:documentation -->

| הגדרה ושימוש | הרחבה ופיתוח |
| :--- | :--- |
| [התחלה מהירה ב-Windows](QUICKSTART.md) | [מדריך ליצירת כלים](TOOL_CREATOR_GUIDE.he.md) |
| [אפשרויות הפעלה ופקודות](USAGE.he.md) | [פיתוח תוספים](../src/uagent/docs/DEVELOP_PLUGIN.md) (ביפנית) |
| [הגדרות וספקים](ENVIRONMENT.md) | [ארכיטקטורה](ARCHITECTURE.md) |
| [כלי הודעות](COMMUNICATION.md) | [מדריך למפתחים](../src/uagent/docs/DEVELOP.md) |
| [מכשירי IoT](IOT_USECASE.md) | [ניטור ותצפיתיות](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[אינדקס התיעוד](INDEX.md) מרכז את הכול. קובץ README זה זמין גם ב[שפות נוספות](README.translations.md).

## תרומה לפרויקט
<!-- README-SYNC:contributing -->

נשמח לדיווחים על בעיות, תיקוני תיעוד, תרגומים, כלים ו-pull request ממוקדים. להכנת עותק פיתוח:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

לפני pull request שמשנה קוד Python, הריצו את הבדיקות האוטומטיות ואת המבחנים הקשורים לשינוי:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

הפרטים נמצאים ב-[AGENTS.md](../AGENTS.md) וב[מדריך למפתחים](../src/uagent/docs/DEVELOP.md).

## רישיון
<!-- README-SYNC:license -->

UAG מופצת תחת [Apache License 2.0](../LICENSE). הרישיונות של התלויות ושל הנתונים הכלולים מפורטים ב-[LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

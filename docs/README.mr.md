<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>तुमची AI मॉडेल्स. तुमची साधने. तुमचे वातावरण.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#झटपट-सुरुवात">झटपट सुरुवात</a> ·
  <a href="#इंटरफेस">इंटरफेस</a> ·
  <a href="#सुरक्षितता-आणि-तुमचा-डेटा">सुरक्षितता</a> ·
  <a href="#uag-काय-करू-शकते">क्षमता</a> ·
  <a href="#दस्तऐवज">दस्तऐवज</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">इतर भाषा</a>
</p>

---

**UAG हा तुमच्या स्वतःच्या संगणकावर चालणारा मुक्त-स्रोत AI एजंट आहे.** भाषा मॉडेल तुम्ही निवडता; UAG त्याला तुमच्या फायली, कोड, ब्राउझर, जोडलेल्या सेवा आणि उपकरणांसोबत काम करण्यासाठी साधने देते. साधने किंवा कामाची पद्धत न बदलता तुम्ही मॉडेल बदलू शकता.

- **कोणतेही मॉडेल.** OpenAI, Claude आणि Gemini पासून Ollama, llama.cpp किंवा LM Studio द्वारे चालणाऱ्या स्थानिक मॉडेलपर्यंत 30 हून अधिक प्रदाते.
- **खरी साधने.** 200 हून अधिक साधने अंतर्भूत आहेत; शिवाय MCP सर्व्हर, Agent Skills आणि प्लगइन.
- **एक एजंट, अनेक इंटरफेस.** टर्मिनल, डेस्कटॉप ॲप, ब्राउझर किंवा दुसरा एजंट.

UAG सोबत मॉडेल मिळत नाही. तुम्हाला क्लाउड प्रदात्याची API की किंवा स्थानिक पातळीवर चालणारे मॉडेल लागेल.

## झटपट सुरुवात
<!-- README-SYNC:quick-start -->

तुम्हाला **Python 3.11 किंवा नवीन आवृत्ती** लागेल. UAG [PyPI](https://pypi.org/project/uag/) वरून इन्स्टॉल करा आणि ज्या फोल्डरमध्ये काम करायचे आहे तेथे सुरू करा:

```bash
python -m pip install --upgrade uag
uag
```

अद्याप प्रदाता सेट केलेला नसेल तर `uag` सेटअप विझार्ड उघडते. सेटअप स्वतः उघडण्यासाठी:

| कमांड | काय उघडते |
| :--- | :--- |
| `uag setup` | सेटअप विंडो. सेटिंग्ज डीफॉल्टनुसार एन्क्रिप्ट केलेल्या `.env.sec` फाइलमध्ये जतन होतात. |
| `uag setup --cli` | टर्मिनलमधील विझार्ड, जो `uag` पहिल्यांदा सुरू होताना उघडते. तुम्ही एन्क्रिप्शन न निवडल्यास API की `.env` मध्ये साध्या मजकुरात जतन होतात. |

मग काहीतरी करण्यास सांगा:

```text
> या Git रिपॉझिटरीमध्ये काय बदलले? धोक्यांचा सारांश दे.
> या लायब्ररीचे स्थलांतर मार्गदर्शक शोध आणि आपल्यावर परिणाम करणाऱ्या पायऱ्या सांग.
> या फोल्डरमधील फायली वाच आणि एका पानाचा अहवाल लिही.
```

कमांड पाहण्यासाठी `:help` आणि बाहेर पडण्यासाठी `:exit` टाइप करा. उत्तर थांबवण्यासाठी **F12** दाबा.

**पॅकेज पहिल्या वापरावेळी इन्स्टॉल होतात.** मूळ पॅकेज लहान आहे, त्यामुळे एखाद्या वैशिष्ट्याला पर्यायी पॅकेज लागल्यास UAG ते जोडण्यासाठी `pip` चालवते. आधी विचारले जावे यासाठी `UAGENT_AUTO_INSTALL=prompt` आणि हे रोखण्यासाठी `off` सेट करा. मुख्य गट आधीच इन्स्टॉल करण्यासाठी:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows साठी [इन्स्टॉलेशन मार्गदर्शक](QUICKSTART.md) आभासी वातावरणासह प्रत्येक पायरी समजावते.

## इंटरफेस
<!-- README-SYNC:interfaces -->

सर्व इंटरफेस तोच एजंट आणि तीच साधने वापरतात.

| इंटरफेस | कसे सुरू करावे | टिपा |
| :--- | :--- | :--- |
| **CLI** | `uag` | टर्मिनलमधील काम, स्क्रिप्ट आणि ऑटोमेशन |
| **डेस्कटॉप** | `uagg` | स्वतंत्र विंडो |
| **Web** | `uagw` | ब्राउझरमधील चॅट आणि रूम, डीफॉल्टनुसार फक्त याच संगणकावर |
| **A2A सर्व्हर** | `uaga` | इतर एजंटना UAG ला कॉल करू देतो; `UAGENT_A2A_TOKEN` आवश्यक |
| **VS Code** | [एक्स्टेंशन मार्गदर्शक](VSCODE.md) (जपानीमध्ये) | याच रिपॉझिटरीमधून तयार करावे लागते |

CLI व्यतिरिक्त कोणताही इंटरफेस सुरू करण्यापूर्वी प्रदाता सेट करा. डेस्कटॉप आणि Web इंटरफेसला अतिरिक्त पॅकेज लागतात:

```bash
# डेस्कटॉप
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[स्टार्टअप पर्याय](USAGE.mr.md) आणि [कीबोर्ड शॉर्टकट](KEYBOARD.md) पाहा.

## सुरक्षितता आणि तुमचा डेटा
<!-- README-SYNC:safety -->

UAG फायली बदलू शकते, कमांड चालवू शकते आणि बाह्य सेवांना कॉल करू शकते. काम सोपवण्यापूर्वी हे डीफॉल्ट जाणून घ्या:

- **साधने तुमच्या परवानग्यांसह चालतात.** CLI, डेस्कटॉप ॲप, या संगणकावरील Web इंटरफेस आणि A2A सर्व्हर **डीफॉल्टनुसार सँडबॉक्समध्ये चालत नाहीत**.
- **तुमचा डेटा तुम्ही निवडलेल्या मॉडेलकडे जातो.** तुमच्या विनंत्या, तसेच एजंट वाचतो त्या फायलींचा मजकूर आणि साधनांचे निकाल त्या प्रदात्याकडे पाठवले जातात. स्थानिक मॉडेल वापरल्यास, एखाद्या साधनाने बाह्य सेवेला कॉल केला नाही तर ते तुमच्या संगणकावरच राहतात.
- **संवेदनशील कृतींपूर्वी विचारले जाऊ शकते.** साधने पुष्टीसाठी `human_ask` वापरतात. तुम्ही एखादे साधन [नेहमी पुष्टी करा](auto-pilot-absconfirm.md) (जपानीमध्ये) वर सेट केले नसेल तर Auto-pilot हे प्रश्न वगळते.
- **क्रेडेन्शियल एन्क्रिप्ट करता येतात**, `.env.sec` मध्ये किंवा तुमच्या ऑपरेटिंग सिस्टमच्या क्रेडेन्शियल मॅनेजरमध्ये.
- **OpenTelemetry बंद असते**, तुम्ही ते सुरू करेपर्यंत.

Web इंटरफेस नेटवर्कसाठी खुला केल्यास MXC सँडबॉक्स सुरू होतो; तो उपलब्ध नसल्यास साधने चालत नाहीत. A2A सर्व्हर डीफॉल्टनुसार सर्व नेटवर्क इंटरफेसवर ऐकतो आणि तुम्ही निवडल्यासच सँडबॉक्स वापरतो. यांपैकी कोणताही खुला करण्यापूर्वी वाचा:

- [दूरस्थ Web आणि A2A साठी सँडबॉक्स डीफॉल्ट](REMOTE_MXC_DEFAULT.md)
- [प्लॅटफॉर्मनुसार सँडबॉक्स समर्थन](SANDBOX_MXC.md)
- [Web साइन-इन आणि रूम](WEB_IDENTITY_MEMORY.md)
- [संस्थांसाठी धोरणे](ENTERPRISE_POLICY.md)

## UAG काय करू शकते
<!-- README-SYNC:capabilities -->

| क्षेत्र | उदाहरणे |
| :--- | :--- |
| **कोड** | रिपॉझिटरीमध्ये शोध, Git इतिहास तपासणे, फायली संपादित करणे, लिंटर आणि चाचण्या चालवणे |
| **दस्तऐवज आणि मीडिया** | Office फायली आणि PDF वाचणे व लिहिणे, प्रतिमांचे विश्लेषण आणि निर्मिती, ऑडिओचे मजकुरात रूपांतर |
| **वेब** | शोध, पाने मिळवणे आणि ब्राउझर ऑटोमेशन |
| **सेवा** | क्लाउड प्लॅटफॉर्म, मेसेजिंग आणि कोणताही MCP सर्व्हर |
| **उपकरणे** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **आवाज** | रिअल-टाइम संभाषण (पर्यायी) |

### मॉडेल आणि प्रदाते
<!-- README-SYNC:providers -->

प्रदाता बदलण्यासाठी `UAGENT_PROVIDER` सेट करा; तुमची साधने तीच राहतात.

- **क्लाउड:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, आणि इतर
- **स्थानिक:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

[सर्व प्रदाता सेटिंग्ज](ENVIRONMENT.md) पाहा.

### साधने, स्किल आणि प्लगइन
<!-- README-SYNC:extensions -->

एजंट `tool_catalog` ने साधने शोधतो आणि `tool_load` ने ती लोड करतो, त्यामुळे मोठ्या कॅटलॉगने मॉडेलचा संदर्भ भरत नाही. UAG न बदलता तुम्ही आणखी साधने जोडू शकता:

| काय जोडायचे | कशाने सुरू करावे |
| :--- | :--- |
| SkillsMP किंवा ClawHub मधील Agent Skills | `:skills mp_search <शोधशब्द>` |
| Claude Code शी सुसंगत प्लगइन | `:plugin install <स्रोत>` |
| MCP सर्व्हर | [MCP आणि OAuth मार्गदर्शक](MCP_OAUTH_PROXY_GUIDE.md) |
| Python किंवा Rust मधील तुमची स्वतःची साधने | [साधन निर्मिती मार्गदर्शक](TOOL_CREATOR_GUIDE.mr.md) |

प्लगइन आणि सानुकूल साधने म्हणजे तुमच्या संगणकावर चालणारा कोड. ज्यांवर विश्वास आहे तीच इन्स्टॉल करा.

### दीर्घ कामे आणि ऑटोमेशन
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <ध्येय>` ध्येय पूर्ण होईपर्यंत अनेक फेऱ्यांमध्ये काम सुरू ठेवते. **F12** ते थांबवते.
- **[उप-एजंट](MULTI_AGENT_RUNTIME.md):** काम एजंटमध्ये विभागतात आणि शक्य असेल तेथे समांतर करतात.
- **[नियोजित कार्ये](SET_TIMER.md):** UAG चालू नसतानाही विनंती नंतर चालवतात.

### सत्रे आणि मेमरी
<!-- README-SYNC:context-memory -->

- **सत्रे** SQLite मध्ये जतन होतात, त्यामुळे तुम्ही पूर्वीचे काम शोधून पुढे सुरू ठेवू शकता.
- **[मेमरी](MEMORY.md)** UAG ने सत्रांदरम्यान लक्षात ठेवाव्यात अशा गोष्टी जतन करते.
- **[मोठे निकाल](CONTEXT_COMPRESSION.mr.md)** फायली म्हणून जतन होतात. एजंट `artifact_read` ने फक्त आवश्यक भाग वाचतो.

### भाषा
<!-- README-SYNC:languages -->

UAG 38 भाषांमध्ये उपलब्ध आहे. भाषांतरात इंटरफेससोबत मॉडेल जे वाचते तेही येते: सिस्टम प्रॉम्प्ट, साधनांची वर्णने आणि साधने शोधण्याचे शब्द.

## दस्तऐवज
<!-- README-SYNC:documentation -->

| सेटअप आणि वापर | विस्तार आणि विकास |
| :--- | :--- |
| [Windows वर झटपट सुरुवात](QUICKSTART.md) | [साधन निर्मिती मार्गदर्शक](TOOL_CREATOR_GUIDE.mr.md) |
| [स्टार्टअप पर्याय आणि कमांड](USAGE.mr.md) | [प्लगइन विकास](../src/uagent/docs/DEVELOP_PLUGIN.md) (जपानीमध्ये) |
| [सेटिंग्ज आणि प्रदाते](ENVIRONMENT.md) | [आर्किटेक्चर](ARCHITECTURE.md) |
| [मेसेजिंग साधने](COMMUNICATION.md) | [विकसक मार्गदर्शक](../src/uagent/docs/DEVELOP.md) |
| [IoT उपकरणे](IOT_USECASE.md) | [निरीक्षणक्षमता](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[दस्तऐवज सूची](INDEX.md) मध्ये सर्व काही आहे. हे README [इतर भाषांमध्ये](README.translations.md) देखील उपलब्ध आहे.

## योगदान
<!-- README-SYNC:contributing -->

समस्यांची नोंद, दस्तऐवज दुरुस्त्या, भाषांतरे, साधने आणि नेमके pull request यांचे स्वागत आहे. विकासासाठी प्रत तयार करण्यासाठी:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Python कोड बदलणारा pull request पाठवण्यापूर्वी तपासण्या आणि तुमच्या बदलाशी संबंधित चाचण्या चालवा:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

तपशील [AGENTS.md](../AGENTS.md) आणि [विकसक मार्गदर्शक](../src/uagent/docs/DEVELOP.md) मध्ये आहेत.

## परवाना
<!-- README-SYNC:license -->

UAG [Apache License 2.0](../LICENSE) अंतर्गत प्रकाशित केले आहे. अवलंबित पॅकेज आणि समाविष्ट डेटाचे परवाने [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md) मध्ये दिले आहेत.

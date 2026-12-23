<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>आपके AI मॉडल। आपके टूल। आपका परिवेश।</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#त्वरित-शुरुआत">त्वरित शुरुआत</a> ·
  <a href="#इंटरफ़ेस">इंटरफ़ेस</a> ·
  <a href="#सुरक्षा-और-आपका-डेटा">सुरक्षा</a> ·
  <a href="#uag-क्या-कर-सकता-है">क्षमताएँ</a> ·
  <a href="#दस्तावेज़">दस्तावेज़</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">अन्य भाषाएँ</a>
</p>

---

**UAG एक ओपन-सोर्स AI एजेंट है जो आपके अपने कंप्यूटर पर चलता है।** भाषा मॉडल आप चुनते हैं; UAG उसे आपकी फ़ाइलों, कोड, ब्राउज़र, जुड़ी सेवाओं और उपकरणों के साथ काम करने के टूल देता है। आप अपने टूल या काम करने का तरीका बदले बिना मॉडल बदल सकते हैं।

- **कोई भी मॉडल।** OpenAI, Claude और Gemini से लेकर Ollama, llama.cpp या LM Studio से चलने वाले स्थानीय मॉडल तक, 30 से अधिक प्रदाता।
- **असली टूल।** 200 से अधिक टूल पहले से शामिल हैं; साथ में MCP सर्वर, Agent Skills और प्लगइन।
- **एक एजेंट, कई इंटरफ़ेस।** टर्मिनल, डेस्कटॉप ऐप, ब्राउज़र या कोई दूसरा एजेंट।

UAG में मॉडल शामिल नहीं है। आपको किसी क्लाउड प्रदाता की API कुंजी या स्थानीय रूप से चलने वाला मॉडल चाहिए।

## त्वरित शुरुआत
<!-- README-SYNC:quick-start -->

आपको **Python 3.11 या नया संस्करण** चाहिए। UAG को [PyPI](https://pypi.org/project/uag/) से इंस्टॉल करें और जिस फ़ोल्डर में काम करना है, वहाँ शुरू करें:

```bash
python -m pip install --upgrade uag
uag
```

यदि अभी कोई प्रदाता सेट नहीं है, तो `uag` सेटअप विज़ार्ड खोलता है। सेटअप खुद खोलने के लिए:

| कमांड | क्या खुलता है |
| :--- | :--- |
| `uag setup` | सेटअप विंडो। यह डिफ़ॉल्ट रूप से आपकी सेटिंग एन्क्रिप्टेड फ़ाइल `.env.sec` में सहेजती है। |
| `uag setup --cli` | टर्मिनल का विज़ार्ड, जिसे `uag` पहली बार चलने पर खोलता है। यदि आप एन्क्रिप्शन नहीं चुनते, तो API कुंजियाँ `.env` में सादे टेक्स्ट के रूप में सहेजी जाती हैं। |

फिर कुछ करने को कहें:

```text
> इस Git रिपॉज़िटरी में क्या बदला है? जोखिमों का सार बताओ।
> इस लाइब्रेरी की माइग्रेशन गाइड ढूँढो और हम पर असर डालने वाले चरण बताओ।
> इस फ़ोल्डर की फ़ाइलें पढ़ो और एक पृष्ठ की रिपोर्ट लिखो।
```

कमांड देखने के लिए `:help` और बाहर निकलने के लिए `:exit` लिखें। उत्तर रोकने के लिए **F12** दबाएँ।

**पैकेज पहली बार उपयोग करने पर इंस्टॉल होते हैं।** मूल पैकेज छोटा है, इसलिए जब किसी सुविधा को वैकल्पिक पैकेज चाहिए, तो UAG उसे जोड़ने के लिए `pip` चलाता है। पहले पूछे जाने के लिए `UAGENT_AUTO_INSTALL=prompt` और इसे रोकने के लिए `off` सेट करें। मुख्य समूह पहले से इंस्टॉल करने के लिए:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows के लिए [इंस्टॉलेशन गाइड](QUICKSTART.md) वर्चुअल एनवायरनमेंट सहित हर चरण समझाती है।

## इंटरफ़ेस
<!-- README-SYNC:interfaces -->

सभी एक ही एजेंट और एक जैसे टूल का उपयोग करते हैं।

| इंटरफ़ेस | कैसे शुरू करें | टिप्पणी |
| :--- | :--- | :--- |
| **CLI** | `uag` | टर्मिनल का काम, स्क्रिप्ट और ऑटोमेशन |
| **डेस्कटॉप** | `uagg` | अलग विंडो |
| **Web** | `uagw` | ब्राउज़र में चैट और रूम, डिफ़ॉल्ट रूप से केवल इसी कंप्यूटर पर |
| **A2A सर्वर** | `uaga` | दूसरे एजेंट UAG को कॉल कर सकते हैं; `UAGENT_A2A_TOKEN` आवश्यक है |
| **VS Code** | [एक्सटेंशन गाइड](VSCODE.md) (जापानी में) | इसी रिपॉज़िटरी से बनाया जाता है |

CLI के अलावा कोई भी इंटरफ़ेस शुरू करने से पहले प्रदाता सेट करें। डेस्कटॉप और Web इंटरफ़ेस को अतिरिक्त पैकेज चाहिए:

```bash
# डेस्कटॉप
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[स्टार्टअप विकल्प](USAGE.hi.md) और [कीबोर्ड शॉर्टकट](KEYBOARD.md) देखें।

## सुरक्षा और आपका डेटा
<!-- README-SYNC:safety -->

UAG फ़ाइलें बदल सकता है, कमांड चला सकता है और बाहरी सेवाओं को कॉल कर सकता है। काम सौंपने से पहले ये डिफ़ॉल्ट जान लें:

- **टूल आपकी अनुमतियों से चलते हैं।** CLI, डेस्कटॉप ऐप, इस कंप्यूटर का Web इंटरफ़ेस और A2A सर्वर **डिफ़ॉल्ट रूप से सैंडबॉक्स में नहीं चलते**।
- **आपका डेटा आपके चुने मॉडल को जाता है।** आपके अनुरोध, और एजेंट द्वारा पढ़ी गई फ़ाइलों की सामग्री व टूल के परिणाम, उस प्रदाता को भेजे जाते हैं। स्थानीय मॉडल के साथ ये आपके कंप्यूटर पर ही रहते हैं, जब तक कोई टूल बाहरी सेवा को कॉल न करे।
- **संवेदनशील काम पहले पूछ सकते हैं।** टूल पुष्टि माँगने के लिए `human_ask` का उपयोग करते हैं। Auto-pilot ये प्रश्न छोड़ देता है, जब तक आप किसी टूल को [हमेशा पुष्टि करें](auto-pilot-absconfirm.md) (जापानी में) पर सेट न करें।
- **क्रेडेंशियल एन्क्रिप्ट किए जा सकते हैं**, `.env.sec` में या आपके ऑपरेटिंग सिस्टम के क्रेडेंशियल मैनेजर में।
- **OpenTelemetry बंद रहता है**, जब तक आप उसे चालू न करें।

Web इंटरफ़ेस को नेटवर्क पर खोलने से MXC सैंडबॉक्स चालू हो जाता है; यदि वह उपलब्ध न हो, तो टूल नहीं चलते। A2A सर्वर डिफ़ॉल्ट रूप से सभी नेटवर्क इंटरफ़ेस पर सुनता है और सैंडबॉक्स तभी उपयोग करता है जब आप उसे चुनें। इनमें से किसी को खोलने से पहले पढ़ें:

- [रिमोट Web और A2A के लिए सैंडबॉक्स डिफ़ॉल्ट](REMOTE_MXC_DEFAULT.md)
- [प्लेटफ़ॉर्म के अनुसार सैंडबॉक्स समर्थन](SANDBOX_MXC.md)
- [Web साइन-इन और रूम](WEB_IDENTITY_MEMORY.md)
- [संगठनों के लिए नीतियाँ](ENTERPRISE_POLICY.md)

## UAG क्या कर सकता है
<!-- README-SYNC:capabilities -->

| क्षेत्र | उदाहरण |
| :--- | :--- |
| **कोड** | रिपॉज़िटरी में खोज, Git इतिहास की जाँच, फ़ाइल संपादन, लिंटर और टेस्ट चलाना |
| **दस्तावेज़ और मीडिया** | Office फ़ाइलें और PDF पढ़ना व लिखना, चित्रों का विश्लेषण और निर्माण, ऑडियो को पाठ में बदलना |
| **वेब** | खोज, पेज लाना और ब्राउज़र ऑटोमेशन |
| **सेवाएँ** | क्लाउड प्लेटफ़ॉर्म, मैसेजिंग और कोई भी MCP सर्वर |
| **उपकरण** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **आवाज़** | रीयल-टाइम बातचीत (वैकल्पिक) |

### मॉडल और प्रदाता
<!-- README-SYNC:providers -->

प्रदाता बदलने के लिए `UAGENT_PROVIDER` सेट करें; आपके टूल वही रहते हैं।

- **क्लाउड:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, और अन्य
- **स्थानीय:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

[प्रदाताओं की सभी सेटिंग](ENVIRONMENT.md) देखें।

### टूल, स्किल और प्लगइन
<!-- README-SYNC:extensions -->

एजेंट `tool_catalog` से टूल ढूँढता है और `tool_load` से उन्हें लोड करता है, इसलिए बड़ा कैटलॉग मॉडल का संदर्भ नहीं भरता। UAG को बदले बिना आप और टूल जोड़ सकते हैं:

| क्या जोड़ना है | कहाँ से शुरू करें |
| :--- | :--- |
| SkillsMP या ClawHub से Agent Skills | `:skills mp_search <खोजशब्द>` |
| Claude Code के साथ संगत प्लगइन | `:plugin install <स्रोत>` |
| MCP सर्वर | [MCP और OAuth गाइड](MCP_OAUTH_PROXY_GUIDE.md) |
| Python या Rust में आपके अपने टूल | [टूल बनाने की गाइड](TOOL_CREATOR_GUIDE.hi.md) |

प्लगइन और कस्टम टूल आपके कंप्यूटर पर चलने वाला कोड हैं। केवल वही इंस्टॉल करें जिन पर आपको भरोसा हो।

### लंबे काम और ऑटोमेशन
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <लक्ष्य>` लक्ष्य पूरा होने तक कई दौर में काम जारी रखता है। **F12** इसे रोकता है।
- **[उप-एजेंट](MULTI_AGENT_RUNTIME.md):** काम को एजेंटों में बाँटते हैं और जहाँ संभव हो साथ-साथ करते हैं।
- **[निर्धारित कार्य](SET_TIMER.md):** UAG न चल रहा हो तब भी अनुरोध को बाद में चलाते हैं।

### सत्र और मेमोरी
<!-- README-SYNC:context-memory -->

- **सत्र** SQLite में सहेजे जाते हैं, ताकि आप पुराना काम खोज सकें और जारी रख सकें।
- **[मेमोरी](MEMORY.md)** वे बातें रखती है जो आप चाहते हैं कि UAG सत्रों के बीच याद रखे।
- **[लंबे परिणाम](CONTEXT_COMPRESSION.hi.md)** फ़ाइलों के रूप में सहेजे जाते हैं। एजेंट `artifact_read` से केवल ज़रूरी हिस्सा पढ़ता है।

### भाषाएँ
<!-- README-SYNC:languages -->

UAG 38 भाषाओं में उपलब्ध है। अनुवाद में इंटरफ़ेस के साथ वह भी शामिल है जो मॉडल पढ़ता है: सिस्टम प्रॉम्प्ट, टूल के विवरण और टूल खोजने के शब्द।

## दस्तावेज़
<!-- README-SYNC:documentation -->

| सेटअप और उपयोग | विस्तार और विकास |
| :--- | :--- |
| [Windows पर त्वरित शुरुआत](QUICKSTART.md) | [टूल बनाने की गाइड](TOOL_CREATOR_GUIDE.hi.md) |
| [स्टार्टअप विकल्प और कमांड](USAGE.hi.md) | [प्लगइन विकास](../src/uagent/docs/DEVELOP_PLUGIN.md) (जापानी में) |
| [सेटिंग और प्रदाता](ENVIRONMENT.md) | [आर्किटेक्चर](ARCHITECTURE.md) |
| [मैसेजिंग टूल](COMMUNICATION.md) | [डेवलपर गाइड](../src/uagent/docs/DEVELOP.md) |
| [IoT उपकरण](IOT_USECASE.md) | [ऑब्ज़र्वेबिलिटी](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[दस्तावेज़ सूची](INDEX.md) में सब कुछ है। यह README [अन्य भाषाओं](README.translations.md) में भी उपलब्ध है।

## योगदान
<!-- README-SYNC:contributing -->

समस्याओं की सूचना, दस्तावेज़ सुधार, अनुवाद, टूल और सीमित दायरे वाले pull request का स्वागत है। डेवलपमेंट कॉपी तैयार करने के लिए:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Python कोड बदलने वाले pull request से पहले जाँचें और अपने बदलाव से जुड़े टेस्ट चलाएँ:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

विवरण [AGENTS.md](../AGENTS.md) और [डेवलपर गाइड](../src/uagent/docs/DEVELOP.md) में हैं।

## लाइसेंस
<!-- README-SYNC:license -->

UAG [Apache License 2.0](../LICENSE) के अंतर्गत जारी किया गया है। निर्भरताओं और शामिल डेटा के लाइसेंस [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md) में दिए गए हैं।

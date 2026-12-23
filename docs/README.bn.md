<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>আপনার AI মডেল। আপনার টুল। আপনার পরিবেশ।</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#দ্রুত-শুরু">দ্রুত শুরু</a> ·
  <a href="#ইন্টারফেস">ইন্টারফেস</a> ·
  <a href="#নিরাপত্তা-ও-আপনার-ডেটা">নিরাপত্তা</a> ·
  <a href="#uag-কী-করতে-পারে">সক্ষমতা</a> ·
  <a href="#নথিপত্র">নথিপত্র</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">অন্যান্য ভাষা</a>
</p>

---

**UAG একটি ওপেন সোর্স AI এজেন্ট, যা আপনার নিজের কম্পিউটারে চলে।** ভাষা মডেল আপনি বেছে নেন; UAG তাকে আপনার ফাইল, কোড, ব্রাউজার, সংযুক্ত পরিষেবা ও ডিভাইস নিয়ে কাজ করার টুল দেয়। টুল বা কাজের ধরন না বদলেই মডেল বদলানো যায়।

- **যেকোনো মডেল।** OpenAI, Claude ও Gemini থেকে শুরু করে Ollama, llama.cpp বা LM Studio দিয়ে চালানো স্থানীয় মডেল পর্যন্ত 30টির বেশি প্রদানকারী।
- **বাস্তব টুল।** 200টির বেশি টুল আগে থেকেই আছে; সঙ্গে MCP সার্ভার, Agent Skills ও প্লাগইন।
- **একটি এজেন্ট, একাধিক ইন্টারফেস।** টার্মিনাল, ডেস্কটপ অ্যাপ, ব্রাউজার বা অন্য কোনো এজেন্ট।

UAG-এর সঙ্গে কোনো মডেল থাকে না। আপনার একটি ক্লাউড প্রদানকারীর API কী অথবা স্থানীয়ভাবে চলা মডেল লাগবে।

## দ্রুত শুরু
<!-- README-SYNC:quick-start -->

আপনার **Python 3.11 বা তার পরের সংস্করণ** লাগবে। [PyPI](https://pypi.org/project/uag/) থেকে UAG ইনস্টল করুন এবং যে ফোল্ডারে কাজ করতে চান সেখানে চালু করুন:

```bash
python -m pip install --upgrade uag
uag
```

এখনও কোনো প্রদানকারী সেট করা না থাকলে `uag` একটি সেটআপ উইজার্ড খোলে। নিজে সেটআপ খুলতে:

| কমান্ড | যা খোলে |
| :--- | :--- |
| `uag setup` | একটি সেটআপ উইন্ডো। ডিফল্টভাবে এটি সেটিংস এনক্রিপ্ট করা `.env.sec` ফাইলে সংরক্ষণ করে। |
| `uag setup --cli` | টার্মিনালের উইজার্ড, যা `uag` প্রথমবার চালু হলে খোলে। এনক্রিপশন বেছে না নিলে API কী `.env` ফাইলে সাধারণ লেখা হিসেবে সংরক্ষিত হয়। |

এরপর কিছু করতে বলুন:

```text
> এই Git রিপোজিটরিতে কী বদলেছে? ঝুঁকিগুলোর সারাংশ দাও।
> এই লাইব্রেরির মাইগ্রেশন গাইড খুঁজে আমাদের ওপর প্রভাব ফেলে এমন ধাপগুলো বলো।
> এই ফোল্ডারের ফাইলগুলো পড়ে এক পৃষ্ঠার প্রতিবেদন লেখো।
```

কমান্ড দেখতে `:help` এবং বের হতে `:exit` লিখুন। উত্তর থামাতে **F12** চাপুন।

**প্যাকেজ প্রথম ব্যবহারের সময় ইনস্টল হয়।** মূল প্যাকেজটি ছোট, তাই কোনো ফিচারের ঐচ্ছিক প্যাকেজ লাগলে UAG তা যোগ করতে `pip` চালায়। আগে জিজ্ঞাসা করাতে `UAGENT_AUTO_INSTALL=prompt` এবং এটি বন্ধ করতে `off` সেট করুন। প্রধান গ্রুপগুলো আগে থেকেই ইনস্টল করতে:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows-এর জন্য [ইনস্টলেশন গাইড](QUICKSTART.md) ভার্চুয়াল এনভায়রনমেন্টসহ প্রতিটি ধাপ বুঝিয়ে দেয়।

## ইন্টারফেস
<!-- README-SYNC:interfaces -->

সবগুলো একই এজেন্ট ও একই টুল ব্যবহার করে।

| ইন্টারফেস | যেভাবে চালু করবেন | মন্তব্য |
| :--- | :--- | :--- |
| **CLI** | `uag` | টার্মিনালের কাজ, স্ক্রিপ্ট ও অটোমেশন |
| **ডেস্কটপ** | `uagg` | আলাদা উইন্ডো |
| **Web** | `uagw` | ব্রাউজারে চ্যাট ও রুম, ডিফল্টভাবে শুধু এই কম্পিউটারে |
| **A2A সার্ভার** | `uaga` | অন্য এজেন্ট UAG-কে কল করতে পারে; `UAGENT_A2A_TOKEN` প্রয়োজন |
| **VS Code** | [এক্সটেনশন গাইড](VSCODE.md) (জাপানি ভাষায়) | এই রিপোজিটরি থেকে বিল্ড করা হয় |

CLI ছাড়া অন্য কিছু চালু করার আগে একটি প্রদানকারী সেট করুন। ডেস্কটপ ও Web ইন্টারফেসে অতিরিক্ত প্যাকেজ লাগে:

```bash
# ডেস্কটপ
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[স্টার্টআপ বিকল্প](USAGE.bn.md) ও [কীবোর্ড শর্টকাট](KEYBOARD.md) দেখুন।

## নিরাপত্তা ও আপনার ডেটা
<!-- README-SYNC:safety -->

UAG ফাইল বদলাতে, কমান্ড চালাতে এবং বাইরের পরিষেবা কল করতে পারে। কাজ দেওয়ার আগে এই ডিফল্টগুলো জেনে নিন:

- **টুল আপনার অনুমতি নিয়ে চলে।** CLI, ডেস্কটপ অ্যাপ, এই কম্পিউটারের Web ইন্টারফেস ও A2A সার্ভার **ডিফল্টভাবে স্যান্ডবক্সে চলে না**।
- **আপনার ডেটা আপনার বেছে নেওয়া মডেলে যায়।** আপনার অনুরোধ এবং এজেন্ট যেসব ফাইলের বিষয়বস্তু ও টুলের ফলাফল পড়ে, সেগুলো ওই প্রদানকারীর কাছে পাঠানো হয়। স্থানীয় মডেলে এগুলো আপনার কম্পিউটারেই থাকে, যদি না কোনো টুল বাইরের পরিষেবা কল করে।
- **সংবেদনশীল কাজ আগে জিজ্ঞাসা করতে পারে।** টুল নিশ্চিতকরণ চাইতে `human_ask` ব্যবহার করে। কোনো টুলকে [সবসময় নিশ্চিত করুন](auto-pilot-absconfirm.md) (জাপানি ভাষায়) হিসেবে সেট না করলে Auto-pilot এসব প্রশ্ন এড়িয়ে যায়।
- **ক্রেডেনশিয়াল এনক্রিপ্ট করা যায়**, `.env.sec` ফাইলে বা আপনার অপারেটিং সিস্টেমের ক্রেডেনশিয়াল ম্যানেজারে।
- **OpenTelemetry বন্ধ থাকে**, যতক্ষণ না আপনি চালু করেন।

Web ইন্টারফেস নেটওয়ার্কে খুললে MXC স্যান্ডবক্স চালু হয়; সেটি না পাওয়া গেলে টুল চলে না। A2A সার্ভার ডিফল্টভাবে সব নেটওয়ার্ক ইন্টারফেসে সংযোগ গ্রহণ করে এবং আপনি বেছে নিলেই কেবল স্যান্ডবক্স ব্যবহার করে। এর কোনোটি উন্মুক্ত করার আগে পড়ুন:

- [দূরবর্তী Web ও A2A-এর স্যান্ডবক্স ডিফল্ট](REMOTE_MXC_DEFAULT.md)
- [প্ল্যাটফর্ম অনুযায়ী স্যান্ডবক্স সমর্থন](SANDBOX_MXC.md)
- [Web সাইন-ইন ও রুম](WEB_IDENTITY_MEMORY.md)
- [প্রতিষ্ঠানের জন্য নীতিমালা](ENTERPRISE_POLICY.md)

## UAG কী করতে পারে
<!-- README-SYNC:capabilities -->

| ক্ষেত্র | উদাহরণ |
| :--- | :--- |
| **কোড** | রিপোজিটরিতে খোঁজা, Git ইতিহাস দেখা, ফাইল সম্পাদনা, লিন্টার ও টেস্ট চালানো |
| **নথি ও মিডিয়া** | Office ফাইল ও PDF পড়া ও লেখা, ছবি বিশ্লেষণ ও তৈরি, অডিওকে লেখায় রূপান্তর |
| **ওয়েব** | খোঁজা, পৃষ্ঠা আনা ও ব্রাউজার অটোমেশন |
| **পরিষেবা** | ক্লাউড প্ল্যাটফর্ম, মেসেজিং ও যেকোনো MCP সার্ভার |
| **ডিভাইস** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **কণ্ঠ** | রিয়েল-টাইম কথোপকথন (ঐচ্ছিক) |

### মডেল ও প্রদানকারী
<!-- README-SYNC:providers -->

প্রদানকারী বদলাতে `UAGENT_PROVIDER` সেট করুন; আপনার টুল একই থাকে।

- **ক্লাউড:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, এবং আরও অনেক
- **স্থানীয়:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

[প্রদানকারীর সব সেটিংস](ENVIRONMENT.md) দেখুন।

### টুল, স্কিল ও প্লাগইন
<!-- README-SYNC:extensions -->

এজেন্ট `tool_catalog` দিয়ে টুল খোঁজে এবং `tool_load` দিয়ে লোড করে, তাই বড় ক্যাটালগও মডেলের প্রসঙ্গ ভরে ফেলে না। UAG না বদলেই আরও টুল যোগ করা যায়:

| যা যোগ করবেন | যেভাবে শুরু করবেন |
| :--- | :--- |
| SkillsMP বা ClawHub থেকে Agent Skills | `:skills mp_search <অনুসন্ধান-শব্দ>` |
| Claude Code-এর সঙ্গে সামঞ্জস্যপূর্ণ প্লাগইন | `:plugin install <উৎস>` |
| MCP সার্ভার | [MCP ও OAuth গাইড](MCP_OAUTH_PROXY_GUIDE.md) |
| Python বা Rust-এ আপনার নিজের টুল | [টুল তৈরির গাইড](TOOL_CREATOR_GUIDE.bn.md) |

প্লাগইন ও নিজস্ব টুল হলো আপনার কম্পিউটারে চলা কোড। শুধু যেগুলো বিশ্বাস করেন সেগুলোই ইনস্টল করুন।

### দীর্ঘ কাজ ও অটোমেশন
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <লক্ষ্য>` লক্ষ্য পূরণ না হওয়া পর্যন্ত কয়েক দফায় কাজ চালিয়ে যায়। **F12** এটি থামায়।
- **[উপ-এজেন্ট](MULTI_AGENT_RUNTIME.md):** এজেন্টদের মধ্যে কাজ ভাগ করে এবং সম্ভব হলে সমান্তরালে করে।
- **[নির্ধারিত কাজ](SET_TIMER.md):** UAG চালু না থাকলেও পরে কোনো অনুরোধ চালায়।

### সেশন ও মেমরি
<!-- README-SYNC:context-memory -->

- **সেশন** SQLite-এ সংরক্ষিত হয়, তাই আগের কাজ খুঁজে আবার শুরু করা যায়।
- **[মেমরি](MEMORY.md)** সেশনের মাঝে UAG-কে যা মনে রাখতে হবে তা সংরক্ষণ করে।
- **[দীর্ঘ ফলাফল](CONTEXT_COMPRESSION.bn.md)** ফাইল হিসেবে সংরক্ষিত হয়। এজেন্ট `artifact_read` দিয়ে শুধু প্রয়োজনীয় অংশ পড়ে।

### ভাষা
<!-- README-SYNC:languages -->

UAG 38টি ভাষায় পাওয়া যায়। অনুবাদে ইন্টারফেসের পাশাপাশি মডেল যা পড়ে তাও আছে: সিস্টেম প্রম্পট, টুলের বিবরণ ও টুল খোঁজার শব্দ।

## নথিপত্র
<!-- README-SYNC:documentation -->

| সেটআপ ও ব্যবহার | সম্প্রসারণ ও উন্নয়ন |
| :--- | :--- |
| [Windows-এ দ্রুত শুরু](QUICKSTART.md) | [টুল তৈরির গাইড](TOOL_CREATOR_GUIDE.bn.md) |
| [স্টার্টআপ বিকল্প ও কমান্ড](USAGE.bn.md) | [প্লাগইন উন্নয়ন](../src/uagent/docs/DEVELOP_PLUGIN.md) (জাপানি ভাষায়) |
| [সেটিংস ও প্রদানকারী](ENVIRONMENT.md) | [আর্কিটেকচার](ARCHITECTURE.md) |
| [মেসেজিং টুল](COMMUNICATION.md) | [ডেভেলপার গাইড](../src/uagent/docs/DEVELOP.md) |
| [IoT ডিভাইস](IOT_USECASE.md) | [পর্যবেক্ষণযোগ্যতা](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[নথির সূচিতে](INDEX.md) সবকিছু আছে। এই README [অন্যান্য ভাষাতেও](README.translations.md) পাওয়া যায়।

## অবদান রাখা
<!-- README-SYNC:contributing -->

সমস্যার প্রতিবেদন, নথির সংশোধন, অনুবাদ, টুল ও নির্দিষ্ট পরিসরের pull request স্বাগত। উন্নয়নের কপি তৈরি করতে:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Python কোড বদলায় এমন pull request পাঠানোর আগে পরীক্ষাগুলো এবং আপনার পরিবর্তনের সঙ্গে সম্পর্কিত টেস্ট চালান:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

বিস্তারিত আছে [AGENTS.md](../AGENTS.md) ও [ডেভেলপার গাইডে](../src/uagent/docs/DEVELOP.md)।

## লাইসেন্স
<!-- README-SYNC:license -->

UAG [Apache License 2.0](../LICENSE)-এর অধীনে প্রকাশিত। নির্ভরতা ও অন্তর্ভুক্ত ডেটার লাইসেন্স [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md)-এ তালিকাভুক্ত।

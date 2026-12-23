<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>โมเดล AI ของคุณ เครื่องมือของคุณ สภาพแวดล้อมของคุณ</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#เริ่มต้นอย่างรวดเร็ว">เริ่มต้นอย่างรวดเร็ว</a> ·
  <a href="#ช่องทางใช้งาน">ช่องทางใช้งาน</a> ·
  <a href="#ความปลอดภัยและข้อมูลของคุณ">ความปลอดภัย</a> ·
  <a href="#uag-ทำอะไรได้บ้าง">ความสามารถ</a> ·
  <a href="#เอกสาร">เอกสาร</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">ภาษาอื่น</a>
</p>

---

**UAG เป็นเอเจนต์ AI โอเพนซอร์สที่ทำงานบนเครื่องของคุณเอง** คุณเลือกโมเดลภาษา ส่วน UAG จะให้เครื่องมือแก่โมเดลเพื่อทำงานกับไฟล์ โค้ด เบราว์เซอร์ บริการที่เชื่อมต่อ และอุปกรณ์ เปลี่ยนโมเดลได้โดยไม่ต้องเปลี่ยนเครื่องมือหรือวิธีทำงาน

- **เลือกโมเดลได้** ผู้ให้บริการกว่า 30 ราย ตั้งแต่ OpenAI, Claude และ Gemini ไปจนถึงโมเดลในเครื่องผ่าน Ollama, llama.cpp หรือ LM Studio
- **เครื่องมือที่ใช้งานได้จริง** มีในตัวกว่า 200 รายการ พร้อมเซิร์ฟเวอร์ MCP, Agent Skills และปลั๊กอิน
- **เอเจนต์เดียว หลายช่องทาง** เทอร์มินัล แอปเดสก์ท็อป เบราว์เซอร์ หรือเอเจนต์อื่น

UAG ไม่มีโมเดลมาให้ คุณต้องมีคีย์ API ของผู้ให้บริการคลาวด์ หรือโมเดลที่ทำงานในเครื่อง

## เริ่มต้นอย่างรวดเร็ว
<!-- README-SYNC:quick-start -->

ต้องใช้ **Python 3.11 หรือใหม่กว่า** ติดตั้ง UAG จาก [PyPI](https://pypi.org/project/uag/) แล้วเริ่มในโฟลเดอร์ที่ต้องการทำงาน:

```bash
python -m pip install --upgrade uag
uag
```

หากยังไม่ได้ตั้งค่าผู้ให้บริการ `uag` จะเปิดตัวช่วยตั้งค่า หากต้องการเปิดการตั้งค่าเอง:

| คำสั่ง | สิ่งที่เปิด |
| :--- | :--- |
| `uag setup` | หน้าต่างตั้งค่า โดยค่าเริ่มต้นจะบันทึกการตั้งค่าในไฟล์เข้ารหัส `.env.sec` |
| `uag setup --cli` | ตัวช่วยในเทอร์มินัลที่ `uag` เปิดเมื่อเริ่มใช้ครั้งแรก หากไม่เลือกเข้ารหัส คีย์ API จะถูกบันทึกเป็นข้อความธรรมดาใน `.env` |

จากนั้นลองสั่งงาน:

```text
> มีอะไรเปลี่ยนแปลงในที่เก็บ Git นี้บ้าง สรุปความเสี่ยงให้หน่อย
> หาคู่มือการย้ายเวอร์ชันของไลบรารีนี้ และบอกขั้นตอนที่กระทบเรา
> อ่านไฟล์ในโฟลเดอร์นี้แล้วเขียนรายงานหนึ่งหน้า
```

พิมพ์ `:help` เพื่อดูคำสั่ง และ `:exit` เพื่อออก กด **F12** เพื่อหยุดคำตอบ

**แพ็กเกจจะติดตั้งเมื่อใช้ครั้งแรก** แพ็กเกจพื้นฐานมีขนาดเล็ก UAG จึงเรียก `pip` เพื่อเพิ่มแพ็กเกจเสริมเมื่อฟีเจอร์ต้องใช้ ตั้งค่า `UAGENT_AUTO_INSTALL=prompt` เพื่อให้ถามก่อน หรือ `off` เพื่อไม่ให้ติดตั้ง หากต้องการติดตั้งกลุ่มหลักไว้ล่วงหน้า:

```bash
python -m pip install "uag[core,providers,tools]"
```

สำหรับ Windows [คู่มือการติดตั้ง](QUICKSTART.md) อธิบายทุกขั้นตอน รวมถึงสภาพแวดล้อมเสมือน

## ช่องทางใช้งาน
<!-- README-SYNC:interfaces -->

ทุกช่องทางใช้เอเจนต์และเครื่องมือชุดเดียวกัน

| ช่องทาง | วิธีเริ่ม | หมายเหตุ |
| :--- | :--- | :--- |
| **CLI** | `uag` | งานในเทอร์มินัล สคริปต์ และงานอัตโนมัติ |
| **เดสก์ท็อป** | `uagg` | หน้าต่างเฉพาะ |
| **Web** | `uagw` | แชตและห้องในเบราว์เซอร์ โดยค่าเริ่มต้นใช้ได้เฉพาะเครื่องนี้ |
| **เซิร์ฟเวอร์ A2A** | `uaga` | ให้เอเจนต์อื่นเรียกใช้ UAG ได้ ต้องมี `UAGENT_A2A_TOKEN` |
| **VS Code** | [คู่มือส่วนขยาย](VSCODE.md) (ภาษาญี่ปุ่น) | บิลด์จากที่เก็บนี้ |

ตั้งค่าผู้ให้บริการก่อนเริ่มช่องทางอื่นนอกจาก CLI เดสก์ท็อปและ Web ต้องใช้แพ็กเกจเพิ่มเติม:

```bash
# เดสก์ท็อป
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

ดู [ตัวเลือกการเริ่มต้น](USAGE.th.md) และ [ปุ่มลัด](KEYBOARD.md)

## ความปลอดภัยและข้อมูลของคุณ
<!-- README-SYNC:safety -->

UAG แก้ไขไฟล์ รันคำสั่ง และเรียกบริการภายนอกได้ ก่อนมอบหมายงาน ควรทราบค่าเริ่มต้นต่อไปนี้:

- **เครื่องมือทำงานด้วยสิทธิ์ของคุณ** CLI แอปเดสก์ท็อป Web บนเครื่องนี้ และเซิร์ฟเวอร์ A2A **ไม่ได้ทำงานในแซนด์บ็อกซ์โดยค่าเริ่มต้น**
- **ข้อมูลของคุณจะถูกส่งไปยังโมเดลที่เลือก** คำสั่ง เนื้อหาไฟล์ และผลลัพธ์ของเครื่องมือที่เอเจนต์อ่าน จะถูกส่งไปยังผู้ให้บริการนั้น หากใช้โมเดลในเครื่อง ข้อมูลจะอยู่ในเครื่องของคุณ เว้นแต่เครื่องมือจะเรียกบริการภายนอก
- **งานที่อ่อนไหวสามารถถามก่อนได้** เครื่องมือใช้ `human_ask` เพื่อขอการยืนยัน Auto-pilot จะข้ามคำถามเหล่านี้ เว้นแต่คุณตั้งเครื่องมือเป็น [ยืนยันเสมอ](auto-pilot-absconfirm.md) (ภาษาญี่ปุ่น)
- **ข้อมูลรับรองเข้ารหัสได้** ใน `.env.sec` หรือตัวจัดการข้อมูลรับรองของระบบปฏิบัติการ
- **OpenTelemetry ปิดอยู่** จนกว่าคุณจะเปิดใช้

เมื่อเปิด Web ให้เครือข่ายเข้าถึง แซนด์บ็อกซ์ MXC จะเปิดทำงาน และหากใช้แซนด์บ็อกซ์ไม่ได้ เครื่องมือจะไม่ทำงาน เซิร์ฟเวอร์ A2A รับการเชื่อมต่อจากทุกอินเทอร์เฟซเครือข่ายโดยค่าเริ่มต้น และใช้แซนด์บ็อกซ์เฉพาะเมื่อคุณเลือก ก่อนเปิดให้เข้าถึง โปรดอ่าน:

- [ค่าเริ่มต้นของแซนด์บ็อกซ์สำหรับ Web ระยะไกลและ A2A](REMOTE_MXC_DEFAULT.md)
- [การรองรับแซนด์บ็อกซ์ในแต่ละแพลตฟอร์ม](SANDBOX_MXC.md)
- [การลงชื่อเข้าใช้ Web และห้อง](WEB_IDENTITY_MEMORY.md)
- [นโยบายสำหรับองค์กร](ENTERPRISE_POLICY.md)

## UAG ทำอะไรได้บ้าง
<!-- README-SYNC:capabilities -->

| ด้าน | ตัวอย่าง |
| :--- | :--- |
| **โค้ด** | ค้นหาในที่เก็บ ตรวจประวัติ Git แก้ไขไฟล์ รัน linter และการทดสอบ |
| **เอกสารและสื่อ** | อ่านและเขียนไฟล์ Office และ PDF วิเคราะห์และสร้างภาพ ถอดเสียงเป็นข้อความ |
| **เว็บ** | ค้นหา ดึงหน้าเว็บ และควบคุมเบราว์เซอร์อัตโนมัติ |
| **บริการ** | แพลตฟอร์มคลาวด์ การส่งข้อความ และเซิร์ฟเวอร์ MCP ใดก็ได้ |
| **อุปกรณ์** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **เสียง** | สนทนาแบบเรียลไทม์ (ตัวเลือกเสริม) |

### โมเดลและผู้ให้บริการ
<!-- README-SYNC:providers -->

ตั้งค่า `UAGENT_PROVIDER` เพื่อเปลี่ยนผู้ให้บริการ โดยใช้เครื่องมือเดิมได้

- **คลาวด์:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, และอื่น ๆ
- **ในเครื่อง:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

ดู [การตั้งค่าผู้ให้บริการทั้งหมด](ENVIRONMENT.md)

### เครื่องมือ สกิล และปลั๊กอิน
<!-- README-SYNC:extensions -->

เอเจนต์ค้นหาเครื่องมือด้วย `tool_catalog` และโหลดด้วย `tool_load` รายการเครื่องมือจำนวนมากจึงไม่กินบริบทของโมเดล คุณเพิ่มเครื่องมือได้โดยไม่ต้องแก้ไข UAG:

| สิ่งที่จะเพิ่ม | เริ่มจาก |
| :--- | :--- |
| Agent Skills จาก SkillsMP หรือ ClawHub | `:skills mp_search <คำค้น>` |
| ปลั๊กอินที่เข้ากันได้กับ Claude Code | `:plugin install <แหล่งที่มา>` |
| เซิร์ฟเวอร์ MCP | [คู่มือ MCP และ OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| เครื่องมือของคุณเองด้วย Python หรือ Rust | [คู่มือการสร้างเครื่องมือ](TOOL_CREATOR_GUIDE.th.md) |

ปลั๊กอินและเครื่องมือที่สร้างเองคือโค้ดที่ทำงานบนเครื่องของคุณ ติดตั้งเฉพาะสิ่งที่เชื่อถือได้

### งานระยะยาวและงานอัตโนมัติ
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <เป้าหมาย>` ทำงานต่อเนื่องหลายรอบจนบรรลุเป้าหมาย กด **F12** เพื่อหยุด
- **[เอเจนต์ย่อย](MULTI_AGENT_RUNTIME.md):** แบ่งงานระหว่างเอเจนต์ และทำพร้อมกันเมื่อทำได้
- **[งานตามกำหนดเวลา](SET_TIMER.md):** สั่งงานให้ทำภายหลัง แม้ UAG ไม่ได้เปิดอยู่

### เซสชันและหน่วยความจำ
<!-- README-SYNC:context-memory -->

- **เซสชัน** บันทึกใน SQLite คุณจึงค้นหาและทำงานเดิมต่อได้
- **[หน่วยความจำ](MEMORY.md)** เก็บสิ่งที่คุณต้องการให้ UAG จำข้ามเซสชัน
- **[ผลลัพธ์ขนาดยาว](CONTEXT_COMPRESSION.th.md)** บันทึกเป็นไฟล์ เอเจนต์อ่านเฉพาะส่วนที่ต้องใช้ด้วย `artifact_read`

### ภาษา
<!-- README-SYNC:languages -->

UAG ใช้ได้ 38 ภาษา คำแปลครอบคลุมทั้งหน้าจอและสิ่งที่โมเดลอ่าน ได้แก่ พรอมต์ระบบ คำอธิบายเครื่องมือ และคำค้นหาเครื่องมือ

## เอกสาร
<!-- README-SYNC:documentation -->

| ตั้งค่าและใช้งาน | ขยายและพัฒนา |
| :--- | :--- |
| [เริ่มต้นบน Windows](QUICKSTART.md) | [คู่มือการสร้างเครื่องมือ](TOOL_CREATOR_GUIDE.th.md) |
| [ตัวเลือกการเริ่มต้นและคำสั่ง](USAGE.th.md) | [การพัฒนาปลั๊กอิน](../src/uagent/docs/DEVELOP_PLUGIN.md) (ภาษาญี่ปุ่น) |
| [การตั้งค่าและผู้ให้บริการ](ENVIRONMENT.md) | [สถาปัตยกรรม](ARCHITECTURE.md) |
| [เครื่องมือส่งข้อความ](COMMUNICATION.md) | [คู่มือนักพัฒนา](../src/uagent/docs/DEVELOP.md) |
| [อุปกรณ์ IoT](IOT_USECASE.md) | [การสังเกตการณ์ระบบ](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[ดัชนีเอกสาร](INDEX.md) รวมเอกสารทั้งหมด README นี้มีใน [ภาษาอื่น](README.translations.md) ด้วย

## การมีส่วนร่วม
<!-- README-SYNC:contributing -->

ยินดีรับการแจ้งปัญหา การแก้ไขเอกสาร คำแปล เครื่องมือ และ pull request ที่มีขอบเขตชัดเจน วิธีเตรียมสำเนาสำหรับพัฒนา:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

ก่อนส่ง pull request ที่เปลี่ยนโค้ด Python ให้รันการตรวจสอบและการทดสอบที่เกี่ยวข้อง:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

ดูรายละเอียดใน [AGENTS.md](../AGENTS.md) และ [คู่มือนักพัฒนา](../src/uagent/docs/DEVELOP.md)

## สัญญาอนุญาต
<!-- README-SYNC:license -->

UAG เผยแพร่ภายใต้ [Apache License 2.0](../LICENSE) สัญญาอนุญาตของแพ็กเกจที่ใช้และข้อมูลที่รวมมาอยู่ใน [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md)

<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Yapay zekâ modelleriniz. Araçlarınız. Ortamınız.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#hızlı-başlangıç">Hızlı başlangıç</a> ·
  <a href="#arayüzler">Arayüzler</a> ·
  <a href="#güvenlik-ve-verileriniz">Güvenlik</a> ·
  <a href="#uag-neler-yapabilir">Özellikler</a> ·
  <a href="#belgeler">Belgeler</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Diğer diller</a>
</p>

---

**UAG, kendi bilgisayarınızda çalışan açık kaynaklı bir yapay zekâ ajanıdır.** Dil modelini siz seçersiniz; UAG ona dosyalarınız, kodunuz, tarayıcınız, bağlı hizmetleriniz ve cihazlarınızla çalışması için araçlar verir. Araçlarınızı veya çalışma biçiminizi değiştirmeden modeli değiştirebilirsiniz.

- **İstediğiniz model.** OpenAI, Claude ve Gemini'den Ollama, llama.cpp veya LM Studio ile çalışan yerel modellere kadar 30'dan fazla sağlayıcı.
- **Gerçek araçlar.** 200'den fazla yerleşik araç; ayrıca MCP sunucuları, Agent Skills ve eklentiler.
- **Tek ajan, birden çok arayüz.** Terminal, masaüstü uygulaması, tarayıcı veya başka bir ajan.

UAG bir model sunmaz. Bir bulut sağlayıcısının API anahtarına veya yerel olarak çalışan bir modele ihtiyacınız vardır.

## Hızlı başlangıç
<!-- README-SYNC:quick-start -->

**Python 3.11 veya üzeri** gerekir. UAG'yi [PyPI](https://pypi.org/project/uag/) üzerinden kurun ve çalışmak istediğiniz klasörde başlatın:

```bash
python -m pip install --upgrade uag
uag
```

Henüz bir sağlayıcı yapılandırılmadıysa `uag` bir kurulum sihirbazı açar. Kurulumu kendiniz açmak için:

| Komut | Açtığı ekran |
| :--- | :--- |
| `uag setup` | Bir kurulum penceresi. Ayarlarınızı varsayılan olarak şifreli `.env.sec` dosyasına kaydeder. |
| `uag setup --cli` | `uag` ilk çalıştığında açılan terminal sihirbazı. Şifrelemeyi seçmezseniz API anahtarlarını `.env` içinde düz metin olarak saklar. |

Ardından bir istekte bulunun:

```text
> Bu Git deposunda ne değişti? Riskleri özetle.
> Bu kütüphanenin geçiş kılavuzunu bul ve bizi etkileyen adımları listele.
> Bu klasördeki dosyaları oku ve bir sayfalık bir rapor yaz.
```

Komutlar için `:help`, çıkmak için `:exit` yazın. Bir yanıtı durdurmak için **F12** tuşuna basın.

**Paketler ilk kullanımda kurulur.** Temel paket küçüktür; bir özellik isteğe bağlı bir pakete ihtiyaç duyduğunda UAG bunu `pip` ile ekler. Önce size sorulması için `UAGENT_AUTO_INSTALL=prompt`, bunu engellemek için `off` ayarlayın. Ana grupları önceden kurmak için:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows için [kurulum kılavuzu](QUICKSTART.md), sanal ortam dahil her adımı anlatır.

## Arayüzler
<!-- README-SYNC:interfaces -->

Hepsi aynı ajanı ve aynı araçları kullanır.

| Arayüz | Başlatma | Notlar |
| :--- | :--- | :--- |
| **CLI** | `uag` | Terminal işleri, betikler ve otomasyon |
| **Masaüstü** | `uagg` | Kendi penceresi |
| **Web** | `uagw` | Tarayıcıda sohbet ve odalar; varsayılan olarak yalnızca bu bilgisayarda |
| **A2A sunucusu** | `uaga` | Diğer ajanların UAG'yi çağırmasını sağlar; `UAGENT_A2A_TOKEN` gerektirir |
| **VS Code** | [Uzantı kılavuzu](VSCODE.md) (Japonca) | Bu depodan derlenir |

CLI dışındaki arayüzleri başlatmadan önce bir sağlayıcı yapılandırın. Masaüstü ve Web arayüzleri ek paketler gerektirir:

```bash
# Masaüstü
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[Başlatma seçenekleri](USAGE.tr.md) ve [klavye kısayolları](KEYBOARD.md) sayfalarına bakın.

## Güvenlik ve verileriniz
<!-- README-SYNC:safety -->

UAG dosyaları değiştirebilir, komut çalıştırabilir ve dış hizmetleri çağırabilir. İş vermeden önce şu varsayılanları bilin:

- **Araçlar sizin izinlerinizle çalışır.** CLI, masaüstü uygulaması, bu bilgisayardaki Web arayüzü ve A2A sunucusu **varsayılan olarak korumalı alanda çalışmaz**.
- **Verileriniz seçtiğiniz modele gider.** İstekleriniz ile ajanın okuduğu dosya içerikleri ve araç sonuçları o sağlayıcıya gönderilir. Yerel bir modelde, bir araç dış hizmet çağırmadıkça bilgisayarınızda kalır.
- **Hassas işlemler önce sorabilir.** Araçlar onay istemek için `human_ask` kullanır. Auto-pilot, bir aracı [her zaman onayla](auto-pilot-absconfirm.md) (Japonca) olarak ayarlamadığınız sürece bu soruları atlar.
- **Kimlik bilgileri şifrelenebilir**; `.env.sec` içinde veya işletim sisteminizin kimlik bilgisi yöneticisinde saklanır.
- **OpenTelemetry**, siz etkinleştirene kadar kapalıdır.

Web arayüzünü bir ağa açmak MXC korumalı alanını etkinleştirir; bu alan kullanılamıyorsa araçlar çalışmaz. A2A sunucusu varsayılan olarak tüm ağ arayüzlerini dinler ve yalnızca siz seçerseniz korumalı alan kullanır. İkisinden birini erişime açmadan önce şunları okuyun:

- [Uzak Web ve A2A için korumalı alan varsayılanları](REMOTE_MXC_DEFAULT.md)
- [Platformlara göre korumalı alan desteği](SANDBOX_MXC.md)
- [Web oturumu açma ve odalar](WEB_IDENTITY_MEMORY.md)
- [Kuruluşlar için ilkeler](ENTERPRISE_POLICY.md)

## UAG neler yapabilir
<!-- README-SYNC:capabilities -->

| Alan | Örnekler |
| :--- | :--- |
| **Kod** | Depoda arama, Git geçmişini inceleme, dosya düzenleme, linter ve test çalıştırma |
| **Belgeler ve medya** | Office ve PDF dosyalarını okuma ve yazma, görselleri çözümleme ve oluşturma, sesi yazıya dökme |
| **Web** | Arama, sayfa getirme ve tarayıcı otomasyonu |
| **Hizmetler** | Bulut platformları, mesajlaşma ve herhangi bir MCP sunucusu |
| **Cihazlar** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Ses** | Gerçek zamanlı konuşma (isteğe bağlı) |

### Modeller ve sağlayıcılar
<!-- README-SYNC:providers -->

Sağlayıcı değiştirmek için `UAGENT_PROVIDER` ayarlayın; araçlarınız aynı kalır.

- **Bulut:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, ve diğerleri
- **Yerel:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

[Tüm sağlayıcı ayarları](ENVIRONMENT.md) sayfasına bakın.

### Araçlar, skill'ler ve eklentiler
<!-- README-SYNC:extensions -->

Ajan, araçları `tool_catalog` ile bulur ve `tool_load` ile yükler; böylece büyük bir katalog modelin bağlamını doldurmaz. UAG'yi değiştirmeden yenilerini ekleyebilirsiniz:

| Eklenecek | Başlangıç |
| :--- | :--- |
| SkillsMP veya ClawHub'dan Agent Skills | `:skills mp_search <sözcükler>` |
| Claude Code uyumlu eklentiler | `:plugin install <kaynak>` |
| MCP sunucuları | [MCP ve OAuth kılavuzu](MCP_OAUTH_PROXY_GUIDE.md) |
| Python veya Rust ile kendi araçlarınız | [Araç oluşturma kılavuzu](TOOL_CREATOR_GUIDE.tr.md) |

Eklentiler ve özel araçlar, bilgisayarınızda çalışan kodlardır. Yalnızca güvendiklerinizi kurun.

### Uzun görevler ve otomasyon
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <hedef>` hedefe ulaşılana kadar birkaç tur boyunca çalışmayı sürdürür. **F12** durdurur.
- **[Alt ajanlar](MULTI_AGENT_RUNTIME.md):** işi ajanlar arasında böler, mümkünse paralel yürütür.
- **[Zamanlanmış görevler](SET_TIMER.md):** UAG çalışmıyorken bile bir isteği daha sonra yürütür.

### Oturumlar ve bellek
<!-- README-SYNC:context-memory -->

- **Oturumlar** SQLite'ta saklanır; böylece geçmiş işleri arayıp sürdürebilirsiniz.
- **[Bellek](MEMORY.md)**, UAG'nin oturumlar arasında hatırlamasını istediğiniz bilgileri saklar.
- **[Uzun sonuçlar](CONTEXT_COMPRESSION.tr.md)** dosya olarak kaydedilir. Ajan, `artifact_read` ile yalnızca gereken bölümü okur.

### Diller
<!-- README-SYNC:languages -->

UAG 38 dilde kullanılabilir. Çeviri, arayüzün yanı sıra modelin okuduklarını da kapsar: sistem istemi, araç açıklamaları ve araç arama terimleri.

## Belgeler
<!-- README-SYNC:documentation -->

| Kurulum ve kullanım | Genişletme ve geliştirme |
| :--- | :--- |
| [Windows'ta hızlı başlangıç](QUICKSTART.md) | [Araç oluşturma kılavuzu](TOOL_CREATOR_GUIDE.tr.md) |
| [Başlatma seçenekleri ve komutlar](USAGE.tr.md) | [Eklenti geliştirme](../src/uagent/docs/DEVELOP_PLUGIN.md) (Japonca) |
| [Ayarlar ve sağlayıcılar](ENVIRONMENT.md) | [Mimari](ARCHITECTURE.md) |
| [Mesajlaşma araçları](COMMUNICATION.md) | [Geliştirici kılavuzu](../src/uagent/docs/DEVELOP.md) |
| [IoT cihazları](IOT_USECASE.md) | [Gözlemlenebilirlik](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Belge dizini](INDEX.md) her şeyi listeler. Bu README [diğer dillerde](README.translations.md) de okunabilir.

## Katkıda bulunma
<!-- README-SYNC:contributing -->

Sorun bildirimleri, belge düzeltmeleri, çeviriler, araçlar ve kapsamı belli pull request'ler memnuniyetle karşılanır. Geliştirme kopyası hazırlamak için:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Python kodunu değiştiren bir pull request'ten önce denetimleri ve değişikliğinizle ilgili testleri çalıştırın:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Ayrıntılar [AGENTS.md](../AGENTS.md) ve [geliştirici kılavuzu](../src/uagent/docs/DEVELOP.md) içindedir.

## Lisans
<!-- README-SYNC:license -->

UAG, [Apache License 2.0](../LICENSE) ile yayımlanır. Bağımlılıkların ve birlikte gelen verilerin lisansları [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md) dosyasında listelenir.

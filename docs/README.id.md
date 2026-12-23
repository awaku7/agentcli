<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Model AI Anda. Peralatan Anda. Lingkungan Anda.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#mulai-cepat">Mulai cepat</a> ·
  <a href="#antarmuka">Antarmuka</a> ·
  <a href="#keamanan-dan-data-anda">Keamanan</a> ·
  <a href="#yang-dapat-dilakukan-uag">Kemampuan</a> ·
  <a href="#dokumentasi">Dokumentasi</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Bahasa lain</a>
</p>

---

**UAG adalah agen AI sumber terbuka yang berjalan di komputer Anda sendiri.** Anda memilih model bahasanya; UAG memberinya alat untuk bekerja dengan berkas, kode, peramban, layanan yang terhubung, dan perangkat Anda. Anda dapat mengganti model tanpa mengubah alat atau cara kerja.

- **Model apa pun.** Lebih dari 30 penyedia, dari OpenAI, Claude, dan Gemini hingga model lokal melalui Ollama, llama.cpp, atau LM Studio.
- **Alat nyata.** Lebih dari 200 alat bawaan, ditambah server MCP, Agent Skills, dan plugin.
- **Satu agen, beberapa antarmuka.** Terminal, aplikasi desktop, peramban, atau agen lain.

UAG tidak menyediakan model. Anda memerlukan kunci API dari penyedia cloud, atau model yang berjalan secara lokal.

## Mulai cepat
<!-- README-SYNC:quick-start -->

Anda memerlukan **Python 3.11 atau yang lebih baru**. Pasang UAG dari [PyPI](https://pypi.org/project/uag/) dan jalankan di folder tempat Anda ingin bekerja:

```bash
python -m pip install --upgrade uag
uag
```

Jika belum ada penyedia yang dikonfigurasi, `uag` akan membuka panduan penyiapan. Untuk membuka penyiapan sendiri:

| Perintah | Membuka |
| :--- | :--- |
| `uag setup` | Jendela penyiapan. Secara bawaan, pengaturan disimpan di berkas terenkripsi `.env.sec`. |
| `uag setup --cli` | Panduan di terminal yang dibuka `uag` saat pertama dijalankan. Jika Anda tidak memilih enkripsi, kunci API disimpan sebagai teks biasa di `.env`. |

Lalu mintalah sesuatu:

```text
> Apa yang berubah di repositori Git ini? Ringkas risikonya.
> Cari panduan migrasi pustaka ini dan sebutkan langkah yang berdampak pada kita.
> Baca berkas di folder ini dan tulis laporan satu halaman.
```

Ketik `:help` untuk melihat perintah dan `:exit` untuk keluar. Tekan **F12** untuk menghentikan jawaban.

**Paket dipasang saat pertama kali digunakan.** Paket dasarnya kecil, jadi UAG menjalankan `pip` untuk menambahkan paket opsional ketika suatu fitur memerlukannya. Atur `UAGENT_AUTO_INSTALL=prompt` agar ditanya dahulu, atau `off` untuk mencegahnya. Untuk memasang kelompok utama di awal:

```bash
python -m pip install "uag[core,providers,tools]"
```

Untuk Windows, [panduan pemasangan](QUICKSTART.md) menjelaskan setiap langkah, termasuk lingkungan virtual.

## Antarmuka
<!-- README-SYNC:interfaces -->

Semuanya memakai agen dan alat yang sama.

| Antarmuka | Cara memulai | Catatan |
| :--- | :--- | :--- |
| **CLI** | `uag` | Pekerjaan terminal, skrip, dan otomatisasi |
| **Desktop** | `uagg` | Jendela tersendiri |
| **Web** | `uagw` | Obrolan dan ruang di peramban, secara bawaan hanya di komputer ini |
| **Server A2A** | `uaga` | Memungkinkan agen lain memanggil UAG; memerlukan `UAGENT_A2A_TOKEN` |
| **VS Code** | [Panduan ekstensi](VSCODE.md) (bahasa Jepang) | Dibangun dari repositori ini |

Konfigurasikan penyedia sebelum menjalankan antarmuka selain CLI. Antarmuka desktop dan Web memerlukan paket tambahan:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Lihat [opsi awal](USAGE.id.md) dan [pintasan papan ketik](KEYBOARD.md).

## Keamanan dan data Anda
<!-- README-SYNC:safety -->

UAG dapat mengubah berkas, menjalankan perintah, dan memanggil layanan luar. Ketahui pengaturan bawaan ini sebelum memberinya pekerjaan:

- **Alat berjalan dengan izin Anda.** CLI, aplikasi desktop, antarmuka Web di komputer ini, dan server A2A **secara bawaan tidak berjalan di sandbox**.
- **Data Anda dikirim ke model yang Anda pilih.** Permintaan, serta isi berkas dan hasil alat yang dibaca agen, dikirim ke penyedia tersebut. Dengan model lokal, data tetap di komputer Anda, kecuali ada alat yang memanggil layanan luar.
- **Operasi sensitif dapat bertanya dahulu.** Alat memakai `human_ask` untuk meminta konfirmasi. Auto-pilot melewati pertanyaan ini, kecuali Anda mengatur alat ke [selalu konfirmasi](auto-pilot-absconfirm.md) (bahasa Jepang).
- **Kredensial dapat dienkripsi**, di `.env.sec` atau pengelola kredensial sistem operasi Anda.
- **OpenTelemetry nonaktif** sampai Anda mengaktifkannya.

Membuka antarmuka Web ke jaringan akan mengaktifkan sandbox MXC; jika sandbox tidak tersedia, alat tidak berjalan. Server A2A secara bawaan mendengarkan di semua antarmuka jaringan dan hanya memakai sandbox jika Anda memilihnya. Sebelum membuka salah satunya, baca:

- [Pengaturan bawaan sandbox untuk Web jarak jauh dan A2A](REMOTE_MXC_DEFAULT.md)
- [Dukungan sandbox per platform](SANDBOX_MXC.md)
- [Proses masuk Web dan ruang](WEB_IDENTITY_MEMORY.md)
- [Kebijakan untuk organisasi](ENTERPRISE_POLICY.md)

## Yang dapat dilakukan UAG
<!-- README-SYNC:capabilities -->

| Bidang | Contoh |
| :--- | :--- |
| **Kode** | Mencari di repositori, memeriksa riwayat Git, menyunting berkas, menjalankan linter dan pengujian |
| **Dokumen dan media** | Membaca dan menulis berkas Office dan PDF, menganalisis dan membuat gambar, mentranskripsi audio |
| **Web** | Mencari, mengambil halaman, dan mengotomatiskan peramban |
| **Layanan** | Platform cloud, perpesanan, dan server MCP apa pun |
| **Perangkat** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Suara** | Percakapan waktu nyata (opsional) |

### Model dan penyedia
<!-- README-SYNC:providers -->

Atur `UAGENT_PROVIDER` untuk mengganti penyedia; alat Anda tetap sama.

- **Cloud:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, dan lainnya
- **Lokal:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Lihat [semua pengaturan penyedia](ENVIRONMENT.md).

### Alat, skill, dan plugin
<!-- README-SYNC:extensions -->

Agen mencari alat dengan `tool_catalog` dan memuatnya dengan `tool_load`, sehingga katalog besar tidak memenuhi konteks model. Anda dapat menambah alat tanpa mengubah UAG:

| Yang ditambahkan | Mulai dengan |
| :--- | :--- |
| Agent Skills dari SkillsMP atau ClawHub | `:skills mp_search <kata kunci>` |
| Plugin yang kompatibel dengan Claude Code | `:plugin install <sumber>` |
| Server MCP | [Panduan MCP dan OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Alat buatan sendiri dengan Python atau Rust | [Panduan membuat alat](TOOL_CREATOR_GUIDE.id.md) |

Plugin dan alat buatan sendiri adalah kode yang berjalan di komputer Anda. Pasang hanya yang Anda percayai.

### Tugas panjang dan otomatisasi
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <tujuan>` terus bekerja selama beberapa putaran hingga tujuan tercapai. **F12** menghentikannya.
- **[Subagen](MULTI_AGENT_RUNTIME.md):** membagi pekerjaan antaragen, secara paralel jika memungkinkan.
- **[Tugas terjadwal](SET_TIMER.md):** menjalankan permintaan nanti, bahkan saat UAG tidak berjalan.

### Sesi dan memori
<!-- README-SYNC:context-memory -->

- **Sesi** disimpan di SQLite, sehingga Anda dapat mencari dan melanjutkan pekerjaan sebelumnya.
- **[Memori](MEMORY.md)** menyimpan hal yang perlu diingat UAG antarsesi.
- **[Hasil panjang](CONTEXT_COMPRESSION.id.md)** disimpan sebagai berkas. Agen hanya membaca bagian yang diperlukan dengan `artifact_read`.

### Bahasa
<!-- README-SYNC:languages -->

UAG tersedia dalam 38 bahasa. Terjemahannya mencakup antarmuka serta yang dibaca model: prompt sistem, deskripsi alat, dan istilah pencarian alat.

## Dokumentasi
<!-- README-SYNC:documentation -->

| Menyiapkan dan menggunakan | Memperluas dan mengembangkan |
| :--- | :--- |
| [Mulai cepat di Windows](QUICKSTART.md) | [Panduan membuat alat](TOOL_CREATOR_GUIDE.id.md) |
| [Opsi awal dan perintah](USAGE.id.md) | [Pengembangan plugin](../src/uagent/docs/DEVELOP_PLUGIN.md) (bahasa Jepang) |
| [Pengaturan dan penyedia](ENVIRONMENT.md) | [Arsitektur](ARCHITECTURE.md) |
| [Alat perpesanan](COMMUNICATION.md) | [Panduan pengembang](../src/uagent/docs/DEVELOP.md) |
| [Perangkat IoT](IOT_USECASE.md) | [Observabilitas](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Indeks dokumentasi](INDEX.md) memuat semuanya. README ini juga tersedia dalam [bahasa lain](README.translations.md).

## Berkontribusi
<!-- README-SYNC:contributing -->

Laporan masalah, perbaikan dokumentasi, terjemahan, alat, dan pull request yang terfokus sangat diterima. Untuk menyiapkan salinan pengembangan:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Sebelum pull request yang mengubah kode Python, jalankan pemeriksaan dan pengujian yang terkait dengan perubahan Anda:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Rinciannya ada di [AGENTS.md](../AGENTS.md) dan [panduan pengembang](../src/uagent/docs/DEVELOP.md).

## Lisensi
<!-- README-SYNC:license -->

UAG dirilis dengan [Apache License 2.0](../LICENSE). Lisensi dependensi dan data yang disertakan tercantum di [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

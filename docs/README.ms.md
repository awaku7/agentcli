<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Model AI anda. Alat anda. Persekitaran anda.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#mula-pantas">Mula pantas</a> ·
  <a href="#antara-muka">Antara muka</a> ·
  <a href="#keselamatan-dan-data-anda">Keselamatan</a> ·
  <a href="#apa-yang-uag-boleh-lakukan">Keupayaan</a> ·
  <a href="#dokumentasi">Dokumentasi</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Bahasa lain</a>
</p>

---

**UAG ialah ejen AI sumber terbuka yang berjalan pada komputer anda sendiri.** Anda memilih model bahasa; UAG memberinya alat untuk bekerja dengan fail, kod, pelayar, perkhidmatan yang disambungkan dan peranti anda. Anda boleh menukar model tanpa menukar alat atau cara bekerja.

- **Mana-mana model.** Lebih 30 penyedia, daripada OpenAI, Claude dan Gemini hingga model setempat melalui Ollama, llama.cpp atau LM Studio.
- **Alat sebenar.** Lebih 200 alat terbina dalam, serta pelayan MCP, Agent Skills dan pemalam.
- **Satu ejen, beberapa antara muka.** Terminal, aplikasi desktop, pelayar atau ejen lain.

UAG tidak menyediakan model. Anda memerlukan kunci API penyedia awan, atau model yang berjalan secara setempat.

## Mula pantas
<!-- README-SYNC:quick-start -->

Anda memerlukan **Python 3.11 atau lebih baharu**. Pasang UAG daripada [PyPI](https://pypi.org/project/uag/) dan mulakannya dalam folder tempat anda mahu bekerja:

```bash
python -m pip install --upgrade uag
uag
```

Jika belum ada penyedia dikonfigurasikan, `uag` membuka wizard persediaan. Untuk membuka persediaan sendiri:

| Perintah | Membuka |
| :--- | :--- |
| `uag setup` | Tetingkap persediaan. Secara lalai, tetapan disimpan dalam fail yang disulitkan `.env.sec`. |
| `uag setup --cli` | Wizard dalam terminal yang dibuka oleh `uag` pada kali pertama. Jika anda tidak memilih penyulitan, kunci API disimpan sebagai teks biasa dalam `.env`. |

Kemudian minta sesuatu:

```text
> Apakah yang berubah dalam repositori Git ini? Ringkaskan risikonya.
> Cari panduan migrasi untuk pustaka ini dan senaraikan langkah yang melibatkan kita.
> Baca fail dalam folder ini dan tulis laporan satu halaman.
```

Taip `:help` untuk melihat perintah dan `:exit` untuk keluar. Tekan **F12** untuk menghentikan jawapan.

**Pakej dipasang pada penggunaan pertama.** Pakej asasnya kecil, jadi UAG menjalankan `pip` untuk menambah pakej pilihan apabila sesuatu ciri memerlukannya. Tetapkan `UAGENT_AUTO_INSTALL=prompt` supaya anda ditanya dahulu, atau `off` untuk menghalangnya. Untuk memasang kumpulan utama lebih awal:

```bash
python -m pip install "uag[core,providers,tools]"
```

Bagi Windows, [panduan pemasangan](QUICKSTART.md) menerangkan setiap langkah, termasuk persekitaran maya.

## Antara muka
<!-- README-SYNC:interfaces -->

Semuanya menggunakan ejen dan alat yang sama.

| Antara muka | Cara bermula | Nota |
| :--- | :--- | :--- |
| **CLI** | `uag` | Kerja terminal, skrip dan automasi |
| **Desktop** | `uagg` | Tetingkap tersendiri |
| **Web** | `uagw` | Sembang dan bilik dalam pelayar, secara lalai hanya pada komputer ini |
| **Pelayan A2A** | `uaga` | Membolehkan ejen lain memanggil UAG; memerlukan `UAGENT_A2A_TOKEN` |
| **VS Code** | [Panduan sambungan](VSCODE.md) (bahasa Jepun) | Dibina daripada repositori ini |

Konfigurasikan penyedia sebelum memulakan antara muka selain CLI. Antara muka desktop dan Web memerlukan pakej tambahan:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Lihat [pilihan permulaan](USAGE.ms.md) dan [pintasan papan kekunci](KEYBOARD.md).

## Keselamatan dan data anda
<!-- README-SYNC:safety -->

UAG boleh mengubah fail, menjalankan perintah dan memanggil perkhidmatan luar. Ketahui tetapan lalai ini sebelum memberinya kerja:

- **Alat berjalan dengan kebenaran anda.** CLI, aplikasi desktop, antara muka Web pada komputer ini dan pelayan A2A **secara lalai tidak berjalan dalam kotak pasir**.
- **Data anda dihantar kepada model yang anda pilih.** Permintaan, serta kandungan fail dan hasil alat yang dibaca ejen, dihantar kepada penyedia itu. Dengan model setempat, data kekal pada komputer anda, melainkan sesuatu alat memanggil perkhidmatan luar.
- **Operasi sensitif boleh bertanya dahulu.** Alat menggunakan `human_ask` untuk meminta pengesahan. Auto-pilot melangkau soalan ini, melainkan anda menetapkan sesuatu alat kepada [sentiasa sahkan](auto-pilot-absconfirm.md) (bahasa Jepun).
- **Bukti kelayakan boleh disulitkan**, dalam `.env.sec` atau pengurus bukti kelayakan sistem pengendalian anda.
- **OpenTelemetry dimatikan** sehingga anda menghidupkannya.

Membuka antara muka Web kepada rangkaian akan menghidupkan kotak pasir MXC; jika ia tidak tersedia, alat tidak berjalan. Pelayan A2A secara lalai mendengar pada semua antara muka rangkaian dan hanya menggunakan kotak pasir jika anda memilihnya. Sebelum membuka mana-mana satu, baca:

- [Tetapan lalai kotak pasir untuk Web jauh dan A2A](REMOTE_MXC_DEFAULT.md)
- [Sokongan kotak pasir mengikut platform](SANDBOX_MXC.md)
- [Log masuk Web dan bilik](WEB_IDENTITY_MEMORY.md)
- [Dasar untuk organisasi](ENTERPRISE_POLICY.md)

## Apa yang UAG boleh lakukan
<!-- README-SYNC:capabilities -->

| Bidang | Contoh |
| :--- | :--- |
| **Kod** | Mencari dalam repositori, meneliti sejarah Git, menyunting fail, menjalankan linter dan ujian |
| **Dokumen dan media** | Membaca dan menulis fail Office dan PDF, menganalisis dan menjana imej, mentranskripsi audio |
| **Web** | Mencari, mendapatkan halaman dan mengautomasikan pelayar |
| **Perkhidmatan** | Platform awan, pemesejan dan mana-mana pelayan MCP |
| **Peranti** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Suara** | Perbualan masa nyata (pilihan) |

### Model dan penyedia
<!-- README-SYNC:providers -->

Tetapkan `UAGENT_PROVIDER` untuk menukar penyedia; alat anda kekal sama.

- **Awan:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, dan lain-lain
- **Setempat:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Lihat [semua tetapan penyedia](ENVIRONMENT.md).

### Alat, skill dan pemalam
<!-- README-SYNC:extensions -->

Ejen mencari alat dengan `tool_catalog` dan memuatkannya dengan `tool_load`, jadi katalog yang besar tidak memenuhi konteks model. Anda boleh menambah alat tanpa mengubah UAG:

| Untuk ditambah | Mulakan dengan |
| :--- | :--- |
| Agent Skills daripada SkillsMP atau ClawHub | `:skills mp_search <kata kunci>` |
| Pemalam yang serasi dengan Claude Code | `:plugin install <sumber>` |
| Pelayan MCP | [Panduan MCP dan OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Alat anda sendiri dalam Python atau Rust | [Panduan mencipta alat](TOOL_CREATOR_GUIDE.ms.md) |

Pemalam dan alat tersuai ialah kod yang berjalan pada komputer anda. Pasang hanya yang anda percayai.

### Tugas panjang dan automasi
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <matlamat>` terus bekerja selama beberapa pusingan hingga matlamat tercapai. **F12** menghentikannya.
- **[Subejen](MULTI_AGENT_RUNTIME.md):** membahagikan kerja antara ejen, secara selari jika boleh.
- **[Tugas berjadual](SET_TIMER.md):** menjalankan permintaan kemudian, walaupun UAG tidak berjalan.

### Sesi dan memori
<!-- README-SYNC:context-memory -->

- **Sesi** disimpan dalam SQLite, jadi anda boleh mencari dan menyambung kerja lepas.
- **[Memori](MEMORY.md)** menyimpan perkara yang anda mahu UAG ingat antara sesi.
- **[Hasil yang panjang](CONTEXT_COMPRESSION.ms.md)** disimpan sebagai fail. Ejen hanya membaca bahagian yang diperlukan dengan `artifact_read`.

### Bahasa
<!-- README-SYNC:languages -->

UAG tersedia dalam 38 bahasa. Terjemahan merangkumi antara muka dan juga perkara yang dibaca model: prom sistem, penerangan alat dan istilah carian alat.

## Dokumentasi
<!-- README-SYNC:documentation -->

| Sediakan dan gunakan | Perluas dan bangunkan |
| :--- | :--- |
| [Mula pantas di Windows](QUICKSTART.md) | [Panduan mencipta alat](TOOL_CREATOR_GUIDE.ms.md) |
| [Pilihan permulaan dan perintah](USAGE.ms.md) | [Pembangunan pemalam](../src/uagent/docs/DEVELOP_PLUGIN.md) (bahasa Jepun) |
| [Tetapan dan penyedia](ENVIRONMENT.md) | [Seni bina](ARCHITECTURE.md) |
| [Alat pemesejan](COMMUNICATION.md) | [Panduan pembangun](../src/uagent/docs/DEVELOP.md) |
| [Peranti IoT](IOT_USECASE.md) | [Kebolehcerapan](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Indeks dokumentasi](INDEX.md) menyenaraikan semuanya. README ini juga tersedia dalam [bahasa lain](README.translations.md).

## Menyumbang
<!-- README-SYNC:contributing -->

Laporan isu, pembetulan dokumentasi, terjemahan, alat dan pull request yang berfokus dialu-alukan. Untuk menyediakan salinan pembangunan:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Sebelum pull request yang mengubah kod Python, jalankan semakan dan ujian yang berkaitan dengan perubahan anda:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Butirannya ada dalam [AGENTS.md](../AGENTS.md) dan [panduan pembangun](../src/uagent/docs/DEVELOP.md).

## Lesen
<!-- README-SYNC:license -->

UAG dikeluarkan di bawah [Apache License 2.0](../LICENSE). Lesen kebergantungan dan data yang disertakan disenaraikan dalam [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

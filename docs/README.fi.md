<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Omat tekoälymallisi. Omat työkalusi. Oma ympäristösi.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#pika-aloitus">Pika-aloitus</a> ·
  <a href="#käyttöliittymät">Käyttöliittymät</a> ·
  <a href="#turvallisuus-ja-omat-tiedot">Turvallisuus</a> ·
  <a href="#mitä-uag-osaa">Ominaisuudet</a> ·
  <a href="#dokumentaatio">Dokumentaatio</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Muut kielet</a>
</p>

---

**UAG on avoimen lähdekoodin tekoälyagentti, joka toimii omalla koneellasi.** Sinä valitset kielimallin, ja UAG antaa sille työkalut tiedostojen, koodin, selaimen, yhdistettyjen palvelujen ja laitteiden käsittelyyn. Voit vaihtaa mallia muuttamatta työkalujasi tai työtapaasi.

- **Mikä tahansa malli.** Yli 30 palveluntarjoajaa: OpenAI, Claude ja Gemini sekä paikalliset mallit (Ollama, llama.cpp tai LM Studio).
- **Oikeita työkaluja.** Yli 200 sisäänrakennettua sekä MCP-palvelimet, Agent Skills -taidot ja lisäosat.
- **Yksi agentti, monta käyttöliittymää.** Pääte, työpöytäsovellus, selain tai toinen agentti.

UAG ei sisällä mallia. Tarvitset pilvipalvelun API-avaimen tai paikallisesti toimivan mallin.

## Pika-aloitus
<!-- README-SYNC:quick-start -->

Tarvitset **Python 3.11:n tai uudemman**. Asenna UAG [PyPI](https://pypi.org/project/uag/)-palvelusta ja käynnistä se kansiossa, jossa haluat työskennellä:

```bash
python -m pip install --upgrade uag
uag
```

Jos palveluntarjoajaa ei ole vielä määritetty, `uag` avaa ohjatun asennuksen. Näin avaat asetukset itse:

| Komento | Avaa |
| :--- | :--- |
| `uag setup` | Asetusikkunan. Asetukset tallennetaan oletuksena salattuun tiedostoon `.env.sec`. |
| `uag setup --cli` | Päätteen ohjattu asennus, jonka `uag` avaa ensimmäisellä kerralla. Jos et valitse salausta, API-avaimet tallennetaan selkotekstinä tiedostoon `.env`. |

Pyydä sitten jotakin:

```text
> Mitä tässä Git-repositoriossa on muuttunut? Tiivistä riskit.
> Etsi tämän kirjaston siirtymäopas ja luettele vaiheet, jotka koskevat meitä.
> Lue tämän kansion tiedostot ja kirjoita yhden sivun raportti.
```

Näytä komennot kirjoittamalla `:help` ja lopeta kirjoittamalla `:exit`. Pysäytä vastaus painamalla **F12**.

**Paketit asennetaan ensimmäisellä käyttökerralla.** Peruspaketti on pieni, joten UAG lisää valinnaisen paketin `pip`-ohjelmalla, kun jokin toiminto tarvitsee sitä. Aseta `UAGENT_AUTO_INSTALL=prompt`, jos haluat, että lupa kysytään ensin, tai `off`, jos haluat estää asennuksen. Näin asennat tärkeimmät ryhmät etukäteen:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windowsia varten [asennusopas](QUICKSTART.md) käy läpi jokaisen vaiheen, myös virtuaaliympäristön.

## Käyttöliittymät
<!-- README-SYNC:interfaces -->

Kaikki käyttävät samaa agenttia ja samoja työkaluja.

| Käyttöliittymä | Käynnistys | Huomautukset |
| :--- | :--- | :--- |
| **CLI** | `uag` | Työskentely päätteessä, skriptit ja automaatio |
| **Työpöytä** | `uagg` | Oma ikkuna |
| **Web** | `uagw` | Keskustelut ja huoneet selaimessa, oletuksena vain tällä koneella |
| **A2A-palvelin** | `uaga` | Muut agentit voivat kutsua UAG:tä; vaatii muuttujan `UAGENT_A2A_TOKEN` |
| **VS Code** | [Laajennuksen opas](VSCODE.md) (japaniksi) | Käännetään tästä repositoriosta |

Määritä palveluntarjoaja ennen kuin käynnistät muuta kuin komentorivin. Työpöytä- ja verkkokäyttöliittymä tarvitsevat lisäpaketteja:

```bash
# Työpöytä
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Katso [käynnistysvalinnat](USAGE.fi.md) ja [pikanäppäimet](KEYBOARD.md).

## Turvallisuus ja omat tiedot
<!-- README-SYNC:safety -->

UAG voi muuttaa tiedostoja, suorittaa komentoja ja kutsua ulkoisia palveluja. Tutustu näihin oletuksiin ennen kuin annat sille työtä:

- **Työkalut toimivat sinun oikeuksillasi.** Komentorivi, työpöytäsovellus, tämän koneen verkkokäyttöliittymä ja A2A-palvelin **eivät oletuksena toimi hiekkalaatikossa**.
- **Tietosi lähetetään valitsemallesi mallille.** Pyynnöt sekä agentin lukemat tiedostojen sisällöt ja työkalujen tulokset lähetetään palveluntarjoajalle. Paikallista mallia käytettäessä ne pysyvät koneellasi, ellei jokin työkalu kutsu ulkoista palvelua.
- **Arkaluonteiset toiminnot voivat kysyä ensin.** Työkalut pyytävät vahvistusta toiminnolla `human_ask`. Auto-pilot ohittaa kysymykset, ellet aseta työkalulle asetusta [vahvista aina](auto-pilot-absconfirm.md) (japaniksi).
- **Tunnistetiedot voidaan salata** tiedostoon `.env.sec` tai käyttöjärjestelmän tunnistetietojen hallintaan.
- **OpenTelemetry on pois päältä**, kunnes otat sen käyttöön.

Kun avaat verkkokäyttöliittymän verkkoon, MXC-hiekkalaatikko otetaan käyttöön; jos se ei ole käytettävissä, työkaluja ei suoriteta. A2A-palvelin kuuntelee oletuksena kaikkia verkkoliitäntöjä ja käyttää hiekkalaatikkoa vain, jos valitset sellaisen. Lue nämä ennen kuin avaat kumpaakaan:

- [Hiekkalaatikon oletukset etäverkkokäytössä ja A2A:ssa](REMOTE_MXC_DEFAULT.md)
- [Hiekkalaatikon tuki eri alustoilla](SANDBOX_MXC.md)
- [Verkkokirjautuminen ja huoneet](WEB_IDENTITY_MEMORY.md)
- [Organisaatioiden käytännöt](ENTERPRISE_POLICY.md)

## Mitä UAG osaa
<!-- README-SYNC:capabilities -->

| Alue | Esimerkkejä |
| :--- | :--- |
| **Koodi** | Hae repositoriosta, tutki Git-historiaa, muokkaa tiedostoja, suorita lintereitä ja testejä |
| **Asiakirjat ja media** | Lue ja kirjoita Office- ja PDF-tiedostoja, analysoi ja luo kuvia, litteroi ääntä |
| **Verkko** | Hae tietoa, nouda sivuja ja automatisoi selainta |
| **Palvelut** | Pilvialustat, viestipalvelut ja mikä tahansa MCP-palvelin |
| **Laitteet** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Puhe** | Reaaliaikainen keskustelu (valinnainen) |

### Mallit ja palveluntarjoajat
<!-- README-SYNC:providers -->

Vaihda palveluntarjoajaa muuttujalla `UAGENT_PROVIDER`; työkalusi pysyvät samoina.

- **Pilvi:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, ja muita
- **Paikallinen:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Katso [kaikki palveluntarjoajien asetukset](ENVIRONMENT.md).

### Työkalut, taidot ja lisäosat
<!-- README-SYNC:extensions -->

Agentti etsii työkaluja toiminnolla `tool_catalog` ja lataa ne toiminnolla `tool_load`, joten suuri luettelo ei täytä mallin kontekstia. Voit lisätä työkaluja muuttamatta itse UAG:tä:

| Lisättävä | Aloitus |
| :--- | :--- |
| Agent Skills -taidot SkillsMP:stä tai ClawHubista | `:skills mp_search <hakusanat>` |
| Claude Code -yhteensopivat lisäosat | `:plugin install <lähde>` |
| MCP-palvelimet | [MCP- ja OAuth-opas](MCP_OAUTH_PROXY_GUIDE.md) |
| Omat työkalut Pythonilla tai Rustilla | [Työkalujen luontiopas](TOOL_CREATOR_GUIDE.fi.md) |

Lisäosat ja omat työkalut ovat koodia, joka suoritetaan koneellasi. Asenna vain sellaisia, joihin luotat.

### Pitkät tehtävät ja automaatio
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <tavoite>` jatkaa työtä useita kierroksia, kunnes tavoite on saavutettu. **F12** pysäyttää sen.
- **[Aliagentit](MULTI_AGENT_RUNTIME.md):** jakavat työn agenttien kesken, rinnakkain kun se on mahdollista.
- **[Ajastetut tehtävät](SET_TIMER.md):** suorittavat pyynnön myöhemmin, vaikka UAG ei olisi käynnissä.

### Istunnot ja muisti
<!-- README-SYNC:context-memory -->

- **Istunnot** tallennetaan SQLite-tietokantaan, joten voit hakea aiempaa työtä ja jatkaa sitä.
- **[Muisti](MEMORY.md)** säilyttää asiat, jotka haluat UAG:n muistavan istuntojen välillä.
- **[Pitkät tulokset](CONTEXT_COMPRESSION.fi.md)** tallennetaan tiedostoina. Agentti lukee vain tarvitsemansa osan toiminnolla `artifact_read`.

### Kielet
<!-- README-SYNC:languages -->

UAG on saatavilla 38 kielellä. Käännös kattaa käyttöliittymän lisäksi sen, mitä malli lukee: järjestelmäkehotteen, työkalujen kuvaukset ja hakusanat.

## Dokumentaatio
<!-- README-SYNC:documentation -->

| Käyttöönotto ja käyttö | Laajentaminen ja kehitys |
| :--- | :--- |
| [Pika-aloitus Windowsissa](QUICKSTART.md) | [Työkalujen luontiopas](TOOL_CREATOR_GUIDE.fi.md) |
| [Käynnistysvalinnat ja komennot](USAGE.fi.md) | [Lisäosien kehitys](../src/uagent/docs/DEVELOP_PLUGIN.md) (japaniksi) |
| [Asetukset ja palveluntarjoajat](ENVIRONMENT.md) | [Arkkitehtuuri](ARCHITECTURE.md) |
| [Viestityökalut](COMMUNICATION.md) | [Kehittäjän opas](../src/uagent/docs/DEVELOP.md) |
| [IoT-laitteet](IOT_USECASE.md) | [Havainnoitavuus](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Dokumentaation hakemisto](INDEX.md) luettelee kaiken. Tämä README on saatavilla myös [muilla kielillä](README.translations.md).

## Osallistuminen
<!-- README-SYNC:contributing -->

Virheilmoitukset, dokumentaation korjaukset, käännökset, työkalut ja rajatut pull requestit ovat tervetulleita. Näin luot kehityskopion:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Ennen Python-koodia muuttavaa pull requestia suorita tarkistukset ja muutokseesi liittyvät testit:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Lisätietoja on tiedostossa [AGENTS.md](../AGENTS.md) ja [kehittäjän oppaassa](../src/uagent/docs/DEVELOP.md).

## Lisenssi
<!-- README-SYNC:license -->

UAG julkaistaan lisenssillä [Apache License 2.0](../LICENSE). Riippuvuuksien ja mukana tulevien tietojen lisenssit luetellaan tiedostossa [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Twoje modele AI. Twoje narzędzia. Twoje środowisko.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#szybki-start">Szybki start</a> ·
  <a href="#interfejsy">Interfejsy</a> ·
  <a href="#bezpieczeństwo-i-twoje-dane">Bezpieczeństwo</a> ·
  <a href="#co-potrafi-uag">Możliwości</a> ·
  <a href="#dokumentacja">Dokumentacja</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Inne języki</a>
</p>

---

**UAG to agent AI o otwartym kodzie, który działa na Twoim komputerze.** Ty wybierasz model językowy, a UAG daje mu narzędzia do pracy z plikami, kodem, przeglądarką, połączonymi usługami i urządzeniami. Możesz zmienić model bez zmiany narzędzi i sposobu pracy.

- **Dowolny model.** Ponad 30 dostawców, od OpenAI, Claude i Gemini po modele lokalne w Ollama, llama.cpp lub LM Studio.
- **Prawdziwe narzędzia.** Ponad 200 wbudowanych, a do tego serwery MCP, Agent Skills i wtyczki.
- **Jeden agent, wiele interfejsów.** Terminal, aplikacja na komputer, przeglądarka lub inny agent.

UAG nie zawiera modelu. Potrzebujesz klucza API dostawcy chmurowego albo modelu działającego lokalnie.

## Szybki start
<!-- README-SYNC:quick-start -->

Potrzebujesz języka **Python 3.11 lub nowszego**. Zainstaluj UAG z [PyPI](https://pypi.org/project/uag/) i uruchom go w folderze, w którym chcesz pracować:

```bash
python -m pip install --upgrade uag
uag
```

Jeśli żaden dostawca nie jest jeszcze skonfigurowany, `uag` uruchamia kreator konfiguracji. Aby otworzyć konfigurację samodzielnie:

| Polecenie | Otwiera |
| :--- | :--- |
| `uag setup` | Okno konfiguracji. Domyślnie zapisuje ustawienia w zaszyfrowanym pliku `.env.sec`. |
| `uag setup --cli` | Kreator w terminalu, który `uag` otwiera przy pierwszym uruchomieniu. Jeśli nie wybierzesz szyfrowania, klucze API zostaną zapisane jawnym tekstem w `.env`. |

Następnie poproś o coś:

```text
> Co się zmieniło w tym repozytorium Git? Podsumuj ryzyka.
> Znajdź przewodnik po migracji tej biblioteki i wypisz kroki, które nas dotyczą.
> Przeczytaj pliki w tym folderze i napisz jednostronicowy raport.
```

Wpisz `:help`, aby zobaczyć polecenia, lub `:exit`, aby zakończyć. Naciśnij **F12**, aby zatrzymać odpowiedź.

**Pakiety instalują się przy pierwszym użyciu.** Pakiet podstawowy jest mały, więc UAG uruchamia `pip`, aby dodać pakiet opcjonalny, gdy jakaś funkcja go potrzebuje. Ustaw `UAGENT_AUTO_INSTALL=prompt`, aby najpierw pytał o zgodę, lub `off`, aby to zablokować. Aby z góry zainstalować główne grupy:

```bash
python -m pip install "uag[core,providers,tools]"
```

W systemie Windows [przewodnik instalacji](QUICKSTART.md) opisuje każdy krok, w tym środowisko wirtualne.

## Interfejsy
<!-- README-SYNC:interfaces -->

Wszystkie używają tego samego agenta i tych samych narzędzi.

| Interfejs | Uruchomienie | Uwagi |
| :--- | :--- | :--- |
| **CLI** | `uag` | Praca w terminalu, skrypty i automatyzacja |
| **Aplikacja na komputer** | `uagg` | Własne okno |
| **Web** | `uagw` | Czat i pokoje w przeglądarce, domyślnie tylko na tym komputerze |
| **Serwer A2A** | `uaga` | Pozwala innym agentom wywoływać UAG; wymaga `UAGENT_A2A_TOKEN` |
| **VS Code** | [Przewodnik po rozszerzeniu](VSCODE.md) (po japońsku) | Kompilowane z tego repozytorium |

Skonfiguruj dostawcę, zanim uruchomisz coś innego niż CLI. Aplikacja na komputer i interfejs Web wymagają dodatkowych pakietów:

```bash
# Aplikacja na komputer
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Zobacz [opcje uruchamiania](USAGE.pl.md) i [skróty klawiszowe](KEYBOARD.md).

## Bezpieczeństwo i Twoje dane
<!-- README-SYNC:safety -->

UAG może zmieniać pliki, uruchamiać polecenia i wywoływać usługi zewnętrzne. Zanim zlecisz mu pracę, poznaj ustawienia domyślne:

- **Narzędzia działają z Twoimi uprawnieniami.** CLI, aplikacja na komputer, interfejs Web na tym komputerze i serwer A2A **domyślnie nie działają w piaskownicy**.
- **Twoje dane trafiają do wybranego modelu.** Polecenia oraz treść plików i wyniki narzędzi, które czyta agent, są wysyłane do tego dostawcy. Przy modelu lokalnym pozostają na Twoim komputerze, chyba że narzędzie wywoła usługę zewnętrzną.
- **Wrażliwe operacje mogą najpierw pytać.** Narzędzia proszą o potwierdzenie przez `human_ask`. Auto-pilot pomija te pytania, chyba że ustawisz narzędzie na [zawsze potwierdzaj](auto-pilot-absconfirm.md) (po japońsku).
- **Dane logowania można szyfrować** w `.env.sec` lub w menedżerze poświadczeń systemu operacyjnego.
- **OpenTelemetry jest wyłączone**, dopóki go nie włączysz.

Otwarcie interfejsu Web na sieć włącza piaskownicę MXC; jeśli jest niedostępna, narzędzia nie działają. Serwer A2A domyślnie nasłuchuje na wszystkich interfejsach sieciowych i używa piaskownicy tylko wtedy, gdy ją wybierzesz. Zanim udostępnisz którykolwiek z nich, przeczytaj:

- [Domyślne ustawienia piaskownicy dla zdalnego Web i A2A](REMOTE_MXC_DEFAULT.md)
- [Obsługa piaskownicy na platformach](SANDBOX_MXC.md)
- [Logowanie w Web i pokoje](WEB_IDENTITY_MEMORY.md)
- [Zasady dla organizacji](ENTERPRISE_POLICY.md)

## Co potrafi UAG
<!-- README-SYNC:capabilities -->

| Obszar | Przykłady |
| :--- | :--- |
| **Kod** | Przeszukiwanie repozytorium, przegląd historii Git, edycja plików, uruchamianie linterów i testów |
| **Dokumenty i multimedia** | Odczyt i zapis plików Office i PDF, analiza i tworzenie obrazów, transkrypcja dźwięku |
| **Web** | Wyszukiwanie, pobieranie stron i automatyzacja przeglądarki |
| **Usługi** | Platformy chmurowe, komunikatory i dowolny serwer MCP |
| **Urządzenia** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Głos** | Rozmowa w czasie rzeczywistym (opcjonalnie) |

### Modele i dostawcy
<!-- README-SYNC:providers -->

Ustaw `UAGENT_PROVIDER`, aby zmienić dostawcę; narzędzia pozostają te same.

- **W chmurze:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, i inne
- **Lokalnie:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Zobacz [wszystkie ustawienia dostawców](ENVIRONMENT.md).

### Narzędzia, skille i wtyczki
<!-- README-SYNC:extensions -->

Agent wyszukuje narzędzia przez `tool_catalog` i ładuje je przez `tool_load`, dzięki czemu duży katalog nie zapełnia kontekstu modelu. Możesz dodać kolejne bez zmieniania samego UAG:

| Co dodać | Od czego zacząć |
| :--- | :--- |
| Agent Skills z SkillsMP lub ClawHub | `:skills mp_search <słowa>` |
| Wtyczki zgodne z Claude Code | `:plugin install <źródło>` |
| Serwery MCP | [Przewodnik po MCP i OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Własne narzędzia w językach Python lub Rust | [Przewodnik tworzenia narzędzi](TOOL_CREATOR_GUIDE.pl.md) |

Wtyczki i własne narzędzia to kod działający na Twoim komputerze. Instaluj tylko te, którym ufasz.

### Długie zadania i automatyzacja
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <cel>` pracuje przez kolejne rundy, aż osiągnie cel. **F12** go zatrzymuje.
- **[Podagenci](MULTI_AGENT_RUNTIME.md):** dzielą pracę między agentów, w miarę możliwości równolegle.
- **[Zaplanowane zadania](SET_TIMER.md):** wykonują polecenie później, nawet gdy UAG nie jest uruchomiony.

### Sesje i pamięć
<!-- README-SYNC:context-memory -->

- **Sesje** są zapisywane w SQLite, więc możesz wyszukiwać i wznawiać wcześniejszą pracę.
- **[Pamięć](MEMORY.md)** przechowuje to, co UAG ma pamiętać między sesjami.
- **[Długie wyniki](CONTEXT_COMPRESSION.pl.md)** są zapisywane jako pliki. Agent czyta tylko potrzebną część przez `artifact_read`.

### Języki
<!-- README-SYNC:languages -->

UAG jest dostępny w 38 językach. Tłumaczenie obejmuje interfejs oraz to, co czyta model: prompt systemowy, opisy narzędzi i hasła do ich wyszukiwania.

## Dokumentacja
<!-- README-SYNC:documentation -->

| Konfiguracja i użycie | Rozszerzanie i rozwój |
| :--- | :--- |
| [Szybki start w Windows](QUICKSTART.md) | [Przewodnik tworzenia narzędzi](TOOL_CREATOR_GUIDE.pl.md) |
| [Opcje uruchamiania i polecenia](USAGE.pl.md) | [Tworzenie wtyczek](../src/uagent/docs/DEVELOP_PLUGIN.md) (po japońsku) |
| [Ustawienia i dostawcy](ENVIRONMENT.md) | [Architektura](ARCHITECTURE.md) |
| [Narzędzia do wiadomości](COMMUNICATION.md) | [Przewodnik dla programistów](../src/uagent/docs/DEVELOP.md) |
| [Urządzenia IoT](IOT_USECASE.md) | [Obserwowalność](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[Indeks dokumentacji](INDEX.md) zawiera wszystko. Ten plik README jest też dostępny w [innych językach](README.translations.md).

## Współtworzenie
<!-- README-SYNC:contributing -->

Zgłoszenia, poprawki dokumentacji, tłumaczenia, narzędzia i dobrze określone pull requesty są mile widziane. Aby przygotować kopię deweloperską:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Przed pull requestem zmieniającym kod Python uruchom kontrole i testy związane ze zmianą:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

Szczegóły są w [AGENTS.md](../AGENTS.md) i [przewodniku dla programistów](../src/uagent/docs/DEVELOP.md).

## Licencja
<!-- README-SYNC:license -->

UAG jest udostępniany na licencji [Apache License 2.0](../LICENSE). Licencje zależności i dołączonych danych podano w [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

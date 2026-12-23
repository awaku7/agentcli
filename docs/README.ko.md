<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>당신의 AI 모델. 당신의 도구. 당신의 환경.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#빠른-시작">빠른 시작</a> ·
  <a href="#인터페이스">인터페이스</a> ·
  <a href="#안전과-데이터">안전</a> ·
  <a href="#uag로-할-수-있는-일">기능</a> ·
  <a href="#문서">문서</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">다른 언어</a>
</p>

---

**UAG는 내 컴퓨터에서 실행되는 오픈 소스 AI 에이전트입니다.** 언어 모델은 직접 고르고, UAG는 그 모델에 파일, 코드, 브라우저, 연결된 서비스, 기기를 다루는 도구를 제공합니다. 모델을 바꿔도 도구와 작업 방식은 그대로입니다.

- **원하는 모델.** OpenAI, Claude, Gemini부터 Ollama, llama.cpp, LM Studio로 실행하는 로컬 모델까지 30개 이상의 제공업체를 지원합니다.
- **실제로 쓰는 도구.** 200개 이상의 도구를 내장하고 있으며 MCP 서버, Agent Skills, 플러그인을 더할 수 있습니다.
- **하나의 에이전트, 여러 인터페이스.** 터미널, 데스크톱 앱, 브라우저, 다른 에이전트에서 사용할 수 있습니다.

UAG에는 모델이 포함되어 있지 않습니다. 클라우드 제공업체의 API 키나 로컬에서 실행되는 모델이 필요합니다.

## 빠른 시작
<!-- README-SYNC:quick-start -->

**Python 3.11 이상**이 필요합니다. [PyPI](https://pypi.org/project/uag/)에서 UAG를 설치하고 작업할 폴더에서 시작하세요:

```bash
python -m pip install --upgrade uag
uag
```

아직 제공업체를 설정하지 않았다면 `uag`가 설정 마법사를 시작합니다. 직접 설정을 열 수도 있습니다:

| 명령 | 열리는 화면 |
| :--- | :--- |
| `uag setup` | 설정 창. 기본적으로 설정을 암호화된 파일 `.env.sec`에 저장합니다. |
| `uag setup --cli` | `uag`가 처음 시작할 때 여는 터미널 마법사. 암호화를 선택하지 않으면 API 키가 `.env`에 일반 텍스트로 저장됩니다. |

그런 다음 원하는 일을 요청하세요:

```text
> 이 Git 저장소에서 무엇이 바뀌었어? 위험 요소를 요약해 줘.
> 이 라이브러리의 마이그레이션 가이드를 찾아서 우리에게 영향을 주는 단계를 알려 줘.
> 이 폴더의 파일을 읽고 한 쪽짜리 보고서를 써 줘.
```

`:help`를 입력하면 명령을 볼 수 있고 `:exit`를 입력하면 종료합니다. 응답을 멈추려면 **F12**를 누르세요.

**패키지는 처음 사용할 때 설치됩니다.** 기본 패키지가 작기 때문에, 기능에 선택 패키지가 필요하면 UAG가 `pip`를 실행해 추가합니다. 먼저 확인을 받으려면 `UAGENT_AUTO_INSTALL=prompt`로, 설치를 막으려면 `off`로 설정하세요. 주요 그룹을 미리 설치하려면:

```bash
python -m pip install "uag[core,providers,tools]"
```

Windows에서는 [설치 안내서](QUICKSTART.md)가 가상 환경을 포함한 각 단계를 설명합니다.

## 인터페이스
<!-- README-SYNC:interfaces -->

모두 같은 에이전트와 같은 도구를 사용합니다.

| 인터페이스 | 시작 방법 | 참고 |
| :--- | :--- | :--- |
| **CLI** | `uag` | 터미널 작업, 스크립트, 자동화 |
| **데스크톱** | `uagg` | 전용 창 |
| **Web** | `uagw` | 브라우저 채팅과 룸. 기본적으로 이 컴퓨터에서만 사용할 수 있습니다 |
| **A2A 서버** | `uaga` | 다른 에이전트가 UAG를 호출할 수 있습니다. `UAGENT_A2A_TOKEN`이 필요합니다 |
| **VS Code** | [확장 프로그램 안내서](VSCODE.md) (일본어) | 이 저장소에서 빌드합니다 |

CLI 외의 인터페이스는 제공업체를 먼저 설정한 뒤 시작하세요. 데스크톱과 Web 인터페이스에는 추가 패키지가 필요합니다:

```bash
# 데스크톱
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

[시작 옵션](USAGE.ko.md)과 [키보드 단축키](KEYBOARD.md)를 참고하세요.

## 안전과 데이터
<!-- README-SYNC:safety -->

UAG는 파일을 바꾸고, 명령을 실행하고, 외부 서비스를 호출할 수 있습니다. 일을 맡기기 전에 다음 기본 동작을 알아 두세요:

- **도구는 내 권한으로 실행됩니다.** CLI, 데스크톱 앱, 이 컴퓨터에서 쓰는 Web 인터페이스, A2A 서버는 **기본적으로 샌드박스에서 실행되지 않습니다**.
- **데이터는 선택한 모델로 전송됩니다.** 입력한 내용과 에이전트가 읽은 파일 내용, 도구 결과가 해당 제공업체로 전송됩니다. 로컬 모델을 쓰면 도구가 외부 서비스를 호출하지 않는 한 데이터가 컴퓨터를 벗어나지 않습니다.
- **민감한 작업은 먼저 물어볼 수 있습니다.** 도구는 `human_ask`로 확인을 요청합니다. Auto-pilot은 이 질문을 건너뛰지만, [항상 확인](auto-pilot-absconfirm.md) (일본어)으로 설정한 도구는 예외입니다.
- **자격 증명은 암호화할 수 있습니다.** `.env.sec` 또는 운영 체제의 자격 증명 관리자에 저장합니다.
- **OpenTelemetry는 꺼져 있으며** 직접 켜야 작동합니다.

Web 인터페이스를 네트워크에 공개하면 MXC 샌드박스가 켜지고, 샌드박스를 사용할 수 없으면 도구가 실행되지 않습니다. A2A 서버는 기본적으로 모든 네트워크 인터페이스에서 연결을 받으며, 샌드박스는 선택한 경우에만 사용합니다. 어느 쪽이든 공개하기 전에 다음 문서를 읽어 보세요:

- [원격 Web과 A2A의 샌드박스 기본값](REMOTE_MXC_DEFAULT.md)
- [플랫폼별 샌드박스 지원](SANDBOX_MXC.md)
- [Web 로그인과 룸](WEB_IDENTITY_MEMORY.md)
- [조직을 위한 정책](ENTERPRISE_POLICY.md)

## UAG로 할 수 있는 일
<!-- README-SYNC:capabilities -->

| 분야 | 예 |
| :--- | :--- |
| **코드** | 저장소 검색, Git 기록 확인, 파일 편집, 린터와 테스트 실행 |
| **문서와 미디어** | Office 파일과 PDF 읽기 및 쓰기, 이미지 분석과 생성, 음성 받아쓰기 |
| **Web** | 검색, 페이지 가져오기, 브라우저 자동화 |
| **서비스** | 클라우드 플랫폼, 메시징, 모든 MCP 서버 |
| **기기** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **음성** | 실시간 대화(선택 사항) |

### 모델과 제공업체
<!-- README-SYNC:providers -->

`UAGENT_PROVIDER`를 설정하면 제공업체를 바꿀 수 있습니다. 도구는 그대로입니다.

- **클라우드:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, 등
- **로컬:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

[모든 제공업체 설정](ENVIRONMENT.md)을 참고하세요.

### 도구, 스킬, 플러그인
<!-- README-SYNC:extensions -->

에이전트는 `tool_catalog`로 도구를 찾고 `tool_load`로 불러오므로, 도구가 많아도 모델의 컨텍스트를 채우지 않습니다. UAG 자체를 바꾸지 않고도 도구를 추가할 수 있습니다:

| 추가할 항목 | 시작하기 |
| :--- | :--- |
| SkillsMP 또는 ClawHub의 Agent Skills | `:skills mp_search <검색어>` |
| Claude Code 호환 플러그인 | `:plugin install <출처>` |
| MCP 서버 | [MCP와 OAuth 안내서](MCP_OAUTH_PROXY_GUIDE.md) |
| Python이나 Rust로 만드는 나만의 도구 | [도구 제작 안내서](TOOL_CREATOR_GUIDE.ko.md) |

플러그인과 직접 만든 도구는 내 컴퓨터에서 실행되는 코드입니다. 신뢰할 수 있는 것만 설치하세요.

### 긴 작업과 자동화
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <목표>` 목표를 이룰 때까지 여러 라운드에 걸쳐 작업을 계속합니다. **F12**로 멈춥니다.
- **[하위 에이전트](MULTI_AGENT_RUNTIME.md):** 작업을 여러 에이전트에 나누고, 가능하면 병렬로 처리합니다.
- **[예약 작업](SET_TIMER.md):** UAG가 실행 중이 아니어도 나중에 지시를 실행합니다.

### 세션과 메모리
<!-- README-SYNC:context-memory -->

- **세션**은 SQLite에 저장되므로 지난 작업을 검색하고 이어서 할 수 있습니다.
- **[메모리](MEMORY.md)** 는 세션이 바뀌어도 UAG가 기억해야 할 내용을 보관합니다.
- **[긴 결과](CONTEXT_COMPRESSION.ko.md)** 는 파일로 저장됩니다. 에이전트는 `artifact_read`로 필요한 부분만 읽습니다.

### 언어
<!-- README-SYNC:languages -->

UAG는 38개 언어로 사용할 수 있습니다. 화면뿐 아니라 모델이 읽는 시스템 프롬프트, 도구 설명, 도구 검색어도 번역되어 있습니다.

## 문서
<!-- README-SYNC:documentation -->

| 설정과 사용 | 확장과 개발 |
| :--- | :--- |
| [Windows 빠른 시작](QUICKSTART.md) | [도구 제작 안내서](TOOL_CREATOR_GUIDE.ko.md) |
| [시작 옵션과 명령](USAGE.ko.md) | [플러그인 개발](../src/uagent/docs/DEVELOP_PLUGIN.md) (일본어) |
| [설정과 제공업체](ENVIRONMENT.md) | [아키텍처](ARCHITECTURE.md) |
| [메시징 도구](COMMUNICATION.md) | [개발자 안내서](../src/uagent/docs/DEVELOP.md) |
| [IoT 기기](IOT_USECASE.md) | [관측 가능성](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

[문서 색인](INDEX.md)에 모든 문서가 있습니다. 이 README는 [다른 언어](README.translations.md)로도 볼 수 있습니다.

## 기여하기
<!-- README-SYNC:contributing -->

이슈, 문서 수정, 번역, 도구, 범위가 분명한 Pull Request를 환영합니다. 개발용 사본을 준비하려면:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Python 코드를 바꾸는 Pull Request를 보내기 전에 검사와 변경 사항에 관련된 테스트를 실행하세요:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

자세한 내용은 [AGENTS.md](../AGENTS.md)와 [개발자 안내서](../src/uagent/docs/DEVELOP.md)에 있습니다.

## 라이선스
<!-- README-SYNC:license -->

UAG는 [Apache License 2.0](../LICENSE)으로 배포됩니다. 종속 패키지와 포함된 데이터의 라이선스는 [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md)에 있습니다.

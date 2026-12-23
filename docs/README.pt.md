<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Os seus modelos de IA. As suas ferramentas. O seu ambiente.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#início-rápido">Início rápido</a> ·
  <a href="#interfaces">Interfaces</a> ·
  <a href="#segurança-e-os-seus-dados">Segurança</a> ·
  <a href="#o-que-o-uag-faz">Funcionalidades</a> ·
  <a href="#documentação">Documentação</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Outras línguas</a>
</p>

---

**O UAG é um agente de IA de código aberto que é executado no seu próprio computador.** O utilizador escolhe o modelo de linguagem; o UAG dá-lhe ferramentas para trabalhar com ficheiros, código, navegador, serviços ligados e dispositivos. Pode mudar de modelo sem mudar de ferramentas nem de forma de trabalhar.

- **Qualquer modelo.** Mais de 30 fornecedores, de OpenAI, Claude e Gemini a modelos locais com Ollama, llama.cpp ou LM Studio.
- **Ferramentas a sério.** Mais de 200 integradas, além de servidores MCP, Agent Skills e plugins.
- **Um agente, várias interfaces.** Terminal, aplicação de ambiente de trabalho, navegador ou outro agente.

O UAG não fornece um modelo. Precisa de uma chave de API de um fornecedor na nuvem ou de um modelo em execução local.

## Início rápido
<!-- README-SYNC:quick-start -->

Precisa do **Python 3.11 ou posterior**. Instale o UAG a partir do [PyPI](https://pypi.org/project/uag/) e inicie-o na pasta em que pretende trabalhar:

```bash
python -m pip install --upgrade uag
uag
```

Se ainda não houver um fornecedor configurado, o `uag` abre um assistente de configuração. Para abrir a configuração manualmente:

| Comando | Abre |
| :--- | :--- |
| `uag setup` | Uma janela de configuração. Por predefinição, guarda as definições no ficheiro cifrado `.env.sec`. |
| `uag setup --cli` | O assistente no terminal, que o `uag` abre no primeiro arranque. Se não escolher a cifragem, guarda as chaves de API em texto simples no `.env`. |

Depois, peça alguma coisa:

```text
> O que mudou neste repositório Git? Resume os riscos.
> Encontra o guia de migração desta biblioteca e enumera os passos que nos afetam.
> Lê os ficheiros desta pasta e escreve um relatório de uma página.
```

Escreva `:help` para ver os comandos e `:exit` para sair. Prima **F12** para interromper uma resposta.

**Os pacotes são instalados na primeira utilização.** O pacote base é pequeno, por isso o UAG executa o `pip` para adicionar um pacote opcional quando uma funcionalidade precisa dele. Defina `UAGENT_AUTO_INSTALL=prompt` para ser consultado antes, ou `off` para o impedir. Para instalar antecipadamente os grupos principais:

```bash
python -m pip install "uag[core,providers,tools]"
```

No Windows, o [guia de instalação](QUICKSTART.md) explica cada passo, incluindo o ambiente virtual.

## Interfaces
<!-- README-SYNC:interfaces -->

Todas usam o mesmo agente e as mesmas ferramentas.

| Interface | Como iniciar | Notas |
| :--- | :--- | :--- |
| **CLI** | `uag` | Trabalho no terminal, scripts e automatização |
| **Ambiente de trabalho** | `uagg` | Janela nativa |
| **Web** | `uagw` | Conversas e salas no navegador; por predefinição, apenas neste computador |
| **Servidor A2A** | `uaga` | Permite que outros agentes chamem o UAG; requer `UAGENT_A2A_TOKEN` |
| **VS Code** | [Guia da extensão](VSCODE.md) (em japonês) | Compilada a partir deste repositório |

Configure um fornecedor antes de iniciar qualquer interface que não seja a CLI. As interfaces de ambiente de trabalho e Web precisam de pacotes adicionais:

```bash
# Ambiente de trabalho
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Consulte as [opções de arranque](USAGE.pt.md) e os [atalhos de teclado](KEYBOARD.md).

## Segurança e os seus dados
<!-- README-SYNC:safety -->

O UAG pode alterar ficheiros, executar comandos e chamar serviços externos. Conheça estas predefinições antes de lhe confiar trabalho:

- **As ferramentas são executadas com as suas permissões.** A CLI, a aplicação de ambiente de trabalho, a interface Web neste computador e o servidor A2A **não estão isolados numa sandbox por predefinição**.
- **Os seus dados vão para o modelo que escolher.** Os pedidos, o conteúdo dos ficheiros e os resultados das ferramentas que o agente lê são enviados a esse fornecedor. Com um modelo local, ficam no seu computador, a menos que uma ferramenta chame um serviço externo.
- **As operações sensíveis podem perguntar primeiro.** As ferramentas usam `human_ask` para pedir confirmação. O Auto-pilot ignora estas perguntas, a menos que marque uma ferramenta como [confirmar sempre](auto-pilot-absconfirm.md) (em japonês).
- **As credenciais podem ser cifradas**, no `.env.sec` ou no gestor de credenciais do sistema operativo.
- **O OpenTelemetry está desligado** até o ativar.

Abrir a interface Web a uma rede ativa a sandbox MXC; se esta não estiver disponível, as ferramentas não são executadas. O servidor A2A escuta em todas as interfaces de rede por predefinição e só usa uma sandbox se escolher uma. Antes de expor qualquer um deles, leia:

- [Predefinições da sandbox para Web remota e A2A](REMOTE_MXC_DEFAULT.md)
- [Suporte da sandbox por plataforma](SANDBOX_MXC.md)
- [Início de sessão na Web e salas](WEB_IDENTITY_MEMORY.md)
- [Políticas para organizações](ENTERPRISE_POLICY.md)

## O que o UAG faz
<!-- README-SYNC:capabilities -->

| Área | Exemplos |
| :--- | :--- |
| **Código** | Pesquisar um repositório, examinar o histórico do Git, editar ficheiros, executar linters e testes |
| **Documentos e multimédia** | Ler e escrever ficheiros do Office e PDF, analisar e gerar imagens, transcrever áudio |
| **Web** | Pesquisar, obter páginas e automatizar um navegador |
| **Serviços** | Plataformas de nuvem, mensagens e qualquer servidor MCP |
| **Dispositivos** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Voz** | Conversa em tempo real (opcional) |

### Modelos e fornecedores
<!-- README-SYNC:providers -->

Defina `UAGENT_PROVIDER` para mudar de fornecedor; as suas ferramentas mantêm-se.

- **Na nuvem:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, e outros
- **Locais:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Consulte [todas as definições dos fornecedores](ENVIRONMENT.md).

### Ferramentas, skills e plugins
<!-- README-SYNC:extensions -->

O agente encontra ferramentas com `tool_catalog` e carrega-as com `tool_load`, pelo que um catálogo grande não enche o contexto do modelo. Pode acrescentar outras sem alterar o UAG:

| Para acrescentar | Comece por |
| :--- | :--- |
| Agent Skills do SkillsMP ou do ClawHub | `:skills mp_search <palavras>` |
| Plugins compatíveis com o Claude Code | `:plugin install <origem>` |
| Servidores MCP | [Guia de MCP e OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| As suas próprias ferramentas em Python ou Rust | [Guia de criação de ferramentas](TOOL_CREATOR_GUIDE.pt.md) |

Os plugins e as ferramentas próprias são código executado no seu computador. Instale apenas os que forem de confiança.

### Tarefas longas e automatização
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <objetivo>` continua a trabalhar durante várias rondas até atingir o objetivo. **F12** interrompe-o.
- **[Subagentes](MULTI_AGENT_RUNTIME.md):** dividem o trabalho entre agentes, em paralelo quando possível.
- **[Tarefas agendadas](SET_TIMER.md):** executam um pedido mais tarde, mesmo com o UAG fechado.

### Sessões e memória
<!-- README-SYNC:context-memory -->

- **As sessões** são guardadas em SQLite, para poder pesquisar e retomar trabalho anterior.
- **[A memória](MEMORY.md)** guarda o que quer que o UAG recorde entre sessões.
- **[Os resultados longos](CONTEXT_COMPRESSION.pt.md)** são guardados como ficheiros. O agente lê apenas a parte necessária com `artifact_read`.

### Línguas
<!-- README-SYNC:languages -->

O UAG está disponível em 38 línguas. A tradução abrange a interface e também o que o modelo lê: o prompt do sistema, as descrições das ferramentas e os termos de pesquisa.

## Documentação
<!-- README-SYNC:documentation -->

| Configurar e usar | Expandir e desenvolver |
| :--- | :--- |
| [Início rápido no Windows](QUICKSTART.md) | [Guia de criação de ferramentas](TOOL_CREATOR_GUIDE.pt.md) |
| [Opções de arranque e comandos](USAGE.pt.md) | [Desenvolvimento de plugins](../src/uagent/docs/DEVELOP_PLUGIN.md) (em japonês) |
| [Definições e fornecedores](ENVIRONMENT.md) | [Arquitetura](ARCHITECTURE.md) |
| [Ferramentas de mensagens](COMMUNICATION.md) | [Guia do programador](../src/uagent/docs/DEVELOP.md) |
| [Dispositivos IoT](IOT_USECASE.md) | [Observabilidade](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

O [índice da documentação](INDEX.md) enumera tudo. Este README também está disponível em [outras línguas](README.translations.md).

## Contribuir
<!-- README-SYNC:contributing -->

Issues, correções à documentação, traduções, ferramentas e pull requests bem delimitados são bem-vindos. Para preparar uma cópia de desenvolvimento:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Antes de um pull request que altere código Python, execute as verificações e os testes relacionados com a sua alteração:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

O [AGENTS.md](../AGENTS.md) e o [guia do programador](../src/uagent/docs/DEVELOP.md) contêm os pormenores.

## Licença
<!-- README-SYNC:license -->

O UAG é distribuído ao abrigo da [Apache License 2.0](../LICENSE). As licenças das dependências e dos dados incluídos constam de [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

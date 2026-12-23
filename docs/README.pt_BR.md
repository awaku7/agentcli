<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Seus modelos de IA. Suas ferramentas. Seu ambiente.</p>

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
  <a href="#segurança-e-seus-dados">Segurança</a> ·
  <a href="#o-que-o-uag-faz">Recursos</a> ·
  <a href="#documentação">Documentação</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Outros idiomas</a>
</p>

---

**O UAG é um agente de IA de código aberto que roda no seu próprio computador.** Você escolhe o modelo de linguagem; o UAG dá a ele ferramentas para trabalhar com seus arquivos, código, navegador, serviços conectados e dispositivos. Você pode trocar de modelo sem mudar suas ferramentas nem seu jeito de trabalhar.

- **Qualquer modelo.** Mais de 30 provedores, de OpenAI, Claude e Gemini a modelos locais com Ollama, llama.cpp ou LM Studio.
- **Ferramentas de verdade.** Mais de 200 integradas, além de servidores MCP, Agent Skills e plugins.
- **Um agente, várias interfaces.** Terminal, aplicativo de desktop, navegador ou outro agente.

O UAG não fornece um modelo. Você precisa de uma chave de API de um provedor na nuvem ou de um modelo rodando localmente.

## Início rápido
<!-- README-SYNC:quick-start -->

Você precisa do **Python 3.11 ou mais recente**. Instale o UAG pelo [PyPI](https://pypi.org/project/uag/) e inicie-o na pasta em que quer trabalhar:

```bash
python -m pip install --upgrade uag
uag
```

Se nenhum provedor estiver configurado, o `uag` abre um assistente de configuração. Para abrir a configuração por conta própria:

| Comando | Abre |
| :--- | :--- |
| `uag setup` | Uma janela de configuração. Por padrão, ela salva suas configurações no arquivo criptografado `.env.sec`. |
| `uag setup --cli` | O assistente no terminal, que o `uag` abre na primeira execução. Se você não escolher a criptografia, ele salva as chaves de API em texto simples no `.env`. |

Depois, peça alguma coisa:

```text
> O que mudou neste repositório Git? Resuma os riscos.
> Encontre o guia de migração desta biblioteca e liste as etapas que nos afetam.
> Leia os arquivos desta pasta e escreva um relatório de uma página.
```

Digite `:help` para ver os comandos e `:exit` para sair. Pressione **F12** para interromper uma resposta.

**Os pacotes são instalados no primeiro uso.** O pacote básico é pequeno, então o UAG executa o `pip` para adicionar um pacote opcional quando um recurso precisa dele. Defina `UAGENT_AUTO_INSTALL=prompt` para ser consultado antes, ou `off` para impedir isso. Para instalar os grupos principais com antecedência:

```bash
python -m pip install "uag[core,providers,tools]"
```

No Windows, o [guia de instalação](QUICKSTART.md) explica cada etapa, incluindo o ambiente virtual.

## Interfaces
<!-- README-SYNC:interfaces -->

Todas usam o mesmo agente e as mesmas ferramentas.

| Interface | Como iniciar | Observações |
| :--- | :--- | :--- |
| **CLI** | `uag` | Trabalho no terminal, scripts e automação |
| **Desktop** | `uagg` | Janela nativa |
| **Web** | `uagw` | Conversas e salas no navegador; por padrão, só neste computador |
| **Servidor A2A** | `uaga` | Permite que outros agentes chamem o UAG; exige `UAGENT_A2A_TOKEN` |
| **VS Code** | [Guia da extensão](VSCODE.md) (em japonês) | Compilada a partir deste repositório |

Configure um provedor antes de iniciar qualquer interface que não seja a CLI. As interfaces de desktop e Web precisam de pacotes extras:

```bash
# Desktop
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Veja as [opções de inicialização](USAGE.pt_BR.md) e os [atalhos de teclado](KEYBOARD.md).

## Segurança e seus dados
<!-- README-SYNC:safety -->

O UAG pode alterar arquivos, executar comandos e chamar serviços externos. Conheça estes padrões antes de passar trabalho a ele:

- **As ferramentas rodam com as suas permissões.** A CLI, o aplicativo de desktop, a interface Web neste computador e o servidor A2A **não ficam isolados em sandbox por padrão**.
- **Seus dados vão para o modelo que você escolher.** Os pedidos, o conteúdo dos arquivos e os resultados de ferramentas que o agente lê são enviados a esse provedor. Com um modelo local, eles ficam no seu computador, a menos que uma ferramenta chame um serviço externo.
- **Operações sensíveis podem perguntar antes.** As ferramentas usam `human_ask` para pedir confirmação. O Auto-pilot pula essas perguntas, a menos que você marque uma ferramenta como [sempre confirmar](auto-pilot-absconfirm.md) (em japonês).
- **As credenciais podem ser criptografadas**, no `.env.sec` ou no gerenciador de credenciais do sistema operacional.
- **O OpenTelemetry fica desligado** até você ativá-lo.

Abrir a interface Web para uma rede ativa o sandbox MXC; se ele não estiver disponível, as ferramentas não rodam. O servidor A2A escuta em todas as interfaces de rede por padrão e só usa um sandbox se você escolher um. Antes de expor qualquer um deles, leia:

- [Padrões do sandbox para Web remota e A2A](REMOTE_MXC_DEFAULT.md)
- [Suporte ao sandbox por plataforma](SANDBOX_MXC.md)
- [Login na Web e salas](WEB_IDENTITY_MEMORY.md)
- [Políticas para organizações](ENTERPRISE_POLICY.md)

## O que o UAG faz
<!-- README-SYNC:capabilities -->

| Área | Exemplos |
| :--- | :--- |
| **Código** | Pesquisar um repositório, examinar o histórico do Git, editar arquivos, rodar linters e testes |
| **Documentos e mídia** | Ler e gravar arquivos do Office e PDFs, analisar e gerar imagens, transcrever áudio |
| **Web** | Pesquisar, buscar páginas e automatizar um navegador |
| **Serviços** | Plataformas de nuvem, mensagens e qualquer servidor MCP |
| **Dispositivos** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Voz** | Conversa em tempo real (opcional) |

### Modelos e provedores
<!-- README-SYNC:providers -->

Defina `UAGENT_PROVIDER` para trocar de provedor; suas ferramentas continuam as mesmas.

- **Na nuvem:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, e outros
- **Locais:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Veja [todas as configurações de provedores](ENVIRONMENT.md).

### Ferramentas, skills e plugins
<!-- README-SYNC:extensions -->

O agente encontra ferramentas com `tool_catalog` e as carrega com `tool_load`, então um catálogo grande não enche o contexto do modelo. Você pode adicionar outras sem alterar o UAG:

| Para adicionar | Comece com |
| :--- | :--- |
| Agent Skills do SkillsMP ou do ClawHub | `:skills mp_search <palavras>` |
| Plugins compatíveis com o Claude Code | `:plugin install <origem>` |
| Servidores MCP | [Guia de MCP e OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Suas próprias ferramentas em Python ou Rust | [Guia de criação de ferramentas](TOOL_CREATOR_GUIDE.pt_BR.md) |

Plugins e ferramentas próprias são código que roda no seu computador. Instale apenas os que forem de confiança.

### Tarefas longas e automação
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <objetivo>` continua trabalhando por várias rodadas até atingir o objetivo. **F12** o interrompe.
- **[Subagentes](MULTI_AGENT_RUNTIME.md):** dividem o trabalho entre agentes, em paralelo quando possível.
- **[Tarefas agendadas](SET_TIMER.md):** executam um pedido mais tarde, mesmo com o UAG fechado.

### Sessões e memória
<!-- README-SYNC:context-memory -->

- **As sessões** são salvas em SQLite, para você pesquisar e retomar trabalhos anteriores.
- **[A memória](MEMORY.md)** guarda o que você quer que o UAG lembre entre sessões.
- **[Os resultados longos](CONTEXT_COMPRESSION.pt_BR.md)** são salvos como arquivos. O agente lê só a parte necessária com `artifact_read`.

### Idiomas
<!-- README-SYNC:languages -->

O UAG está disponível em 38 idiomas. A tradução cobre a interface e também o que o modelo lê: o prompt do sistema, as descrições das ferramentas e os termos de busca.

## Documentação
<!-- README-SYNC:documentation -->

| Configurar e usar | Estender e desenvolver |
| :--- | :--- |
| [Início rápido no Windows](QUICKSTART.md) | [Guia de criação de ferramentas](TOOL_CREATOR_GUIDE.pt_BR.md) |
| [Opções de inicialização e comandos](USAGE.pt_BR.md) | [Desenvolvimento de plugins](../src/uagent/docs/DEVELOP_PLUGIN.md) (em japonês) |
| [Configurações e provedores](ENVIRONMENT.md) | [Arquitetura](ARCHITECTURE.md) |
| [Ferramentas de mensagens](COMMUNICATION.md) | [Guia do desenvolvedor](../src/uagent/docs/DEVELOP.md) |
| [Dispositivos IoT](IOT_USECASE.md) | [Observabilidade](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

O [índice da documentação](INDEX.md) lista tudo. Este README também está disponível em [outros idiomas](README.translations.md).

## Como contribuir
<!-- README-SYNC:contributing -->

Issues, correções na documentação, traduções, ferramentas e pull requests com foco definido são bem-vindos. Para preparar uma cópia de desenvolvimento:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Antes de um pull request que altere código Python, rode as verificações e os testes relacionados à sua mudança:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

O [AGENTS.md](../AGENTS.md) e o [guia do desenvolvedor](../src/uagent/docs/DEVELOP.md) trazem os detalhes.

## Licença
<!-- README-SYNC:license -->

O UAG é distribuído sob a [Apache License 2.0](../LICENSE). As licenças das dependências e dos dados incluídos estão em [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

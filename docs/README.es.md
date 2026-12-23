<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Tus modelos de IA. Tus herramientas. Tu entorno.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#inicio-rápido">Inicio rápido</a> ·
  <a href="#interfaces">Interfaces</a> ·
  <a href="#seguridad-y-tus-datos">Seguridad</a> ·
  <a href="#qué-puede-hacer-uag">Funciones</a> ·
  <a href="#documentación">Documentación</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Otros idiomas</a>
</p>

---

**UAG es un agente de IA de código abierto que se ejecuta en tu propio equipo.** Tú eliges el modelo de lenguaje; UAG le da herramientas para trabajar con tus archivos, código, navegador, servicios conectados y dispositivos. Puedes cambiar de modelo sin cambiar tus herramientas ni tu forma de trabajar.

- **El modelo que quieras.** Más de 30 proveedores, desde OpenAI, Claude y Gemini hasta modelos locales con Ollama, llama.cpp o LM Studio.
- **Herramientas reales.** Más de 200 integradas, además de servidores MCP, Agent Skills y plugins.
- **Un agente, varias interfaces.** Terminal, aplicación de escritorio, navegador u otro agente.

UAG no incluye ningún modelo. Necesitas una clave de API de un proveedor en la nube o un modelo que se ejecute localmente.

## Inicio rápido
<!-- README-SYNC:quick-start -->

Necesitas **Python 3.11 o posterior**. Instala UAG desde [PyPI](https://pypi.org/project/uag/) e inícialo en la carpeta en la que quieras trabajar:

```bash
python -m pip install --upgrade uag
uag
```

Si aún no hay ningún proveedor configurado, `uag` abre un asistente de configuración. Para abrirlo tú mismo:

| Comando | Abre |
| :--- | :--- |
| `uag setup` | Una ventana de configuración. De forma predeterminada guarda los ajustes en el archivo cifrado `.env.sec`. |
| `uag setup --cli` | El asistente de la terminal, que `uag` abre la primera vez. Si no eliges el cifrado, guarda las claves de API como texto sin cifrar en `.env`. |

Después, pide algo:

```text
> ¿Qué ha cambiado en este repositorio Git? Resume los riesgos.
> Busca la guía de migración de esta biblioteca y enumera los pasos que nos afectan.
> Lee los archivos de esta carpeta y escribe un informe de una página.
```

Escribe `:help` para ver los comandos y `:exit` para salir. Pulsa **F12** para detener una respuesta.

**Los paquetes se instalan la primera vez que se usan.** El paquete base es pequeño, así que UAG ejecuta `pip` para añadir un paquete opcional cuando una función lo necesita. Define `UAGENT_AUTO_INSTALL=prompt` para que pregunte antes, u `off` para impedirlo. Para instalar de antemano los grupos principales:

```bash
python -m pip install "uag[core,providers,tools]"
```

En Windows, la [guía de instalación](QUICKSTART.md) explica cada paso, incluido el entorno virtual.

## Interfaces
<!-- README-SYNC:interfaces -->

Todas usan el mismo agente y las mismas herramientas.

| Interfaz | Cómo iniciarla | Notas |
| :--- | :--- | :--- |
| **CLI** | `uag` | Trabajo en la terminal, scripts y automatización |
| **Escritorio** | `uagg` | Ventana nativa |
| **Web** | `uagw` | Chat y salas en el navegador; de forma predeterminada, solo en este equipo |
| **Servidor A2A** | `uaga` | Permite que otros agentes llamen a UAG; requiere `UAGENT_A2A_TOKEN` |
| **VS Code** | [Guía de la extensión](VSCODE.md) (en japonés) | Se compila desde este repositorio |

Configura un proveedor antes de iniciar cualquier interfaz que no sea la CLI. Las de escritorio y Web necesitan paquetes adicionales:

```bash
# Escritorio
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Consulta las [opciones de inicio](USAGE.es.md) y los [atajos de teclado](KEYBOARD.md).

## Seguridad y tus datos
<!-- README-SYNC:safety -->

UAG puede modificar archivos, ejecutar comandos y llamar a servicios externos. Conoce estos valores predeterminados antes de encargarle trabajo:

- **Las herramientas se ejecutan con tus permisos.** La CLI, la aplicación de escritorio, la interfaz Web en este equipo y el servidor A2A **no están aislados en un sandbox de forma predeterminada**.
- **Tus datos se envían al modelo que elijas.** Las peticiones, el contenido de los archivos y los resultados de herramientas que lee el agente llegan a ese proveedor. Con un modelo local se quedan en tu equipo, salvo que una herramienta llame a un servicio externo.
- **Las operaciones delicadas pueden preguntar antes.** Las herramientas usan `human_ask` para pedir confirmación. Auto-pilot omite estas preguntas, salvo que marques una herramienta como [confirmar siempre](auto-pilot-absconfirm.md) (en japonés).
- **Las credenciales se pueden cifrar**, en `.env.sec` o en el gestor de credenciales de tu sistema operativo.
- **OpenTelemetry está desactivado** hasta que lo actives.

Al abrir la interfaz Web a una red se activa el sandbox MXC; si no está disponible, las herramientas no se ejecutan. El servidor A2A escucha de forma predeterminada en todas las interfaces de red y solo usa un sandbox si lo eliges. Antes de exponer cualquiera de los dos, lee:

- [Valores predeterminados del sandbox para Web remota y A2A](REMOTE_MXC_DEFAULT.md)
- [Compatibilidad del sandbox por plataforma](SANDBOX_MXC.md)
- [Inicio de sesión Web y salas](WEB_IDENTITY_MEMORY.md)
- [Políticas para organizaciones](ENTERPRISE_POLICY.md)

## Qué puede hacer UAG
<!-- README-SYNC:capabilities -->

| Área | Ejemplos |
| :--- | :--- |
| **Código** | Buscar en un repositorio, revisar el historial de Git, editar archivos, ejecutar linters y pruebas |
| **Documentos y multimedia** | Leer y escribir archivos de Office y PDF, analizar y generar imágenes, transcribir audio |
| **Web** | Buscar, obtener páginas y automatizar un navegador |
| **Servicios** | Plataformas en la nube, mensajería y cualquier servidor MCP |
| **Dispositivos** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Voz** | Conversación en tiempo real (opcional) |

### Modelos y proveedores
<!-- README-SYNC:providers -->

Define `UAGENT_PROVIDER` para cambiar de proveedor; tus herramientas siguen siendo las mismas.

- **En la nube:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, y más
- **Locales:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Consulta [todos los ajustes de proveedores](ENVIRONMENT.md).

### Herramientas, skills y plugins
<!-- README-SYNC:extensions -->

El agente busca herramientas con `tool_catalog` y las carga con `tool_load`, así que un catálogo grande no llena el contexto del modelo. Puedes añadir más sin modificar UAG:

| Para añadir | Empieza con |
| :--- | :--- |
| Agent Skills de SkillsMP o ClawHub | `:skills mp_search <palabras>` |
| Plugins compatibles con Claude Code | `:plugin install <origen>` |
| Servidores MCP | [Guía de MCP y OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Tus propias herramientas en Python o Rust | [Guía para crear herramientas](TOOL_CREATOR_GUIDE.es.md) |

Los plugins y las herramientas propias son código que se ejecuta en tu equipo. Instala solo los que te inspiren confianza.

### Tareas largas y automatización
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <objetivo>` sigue trabajando durante varias rondas hasta cumplir el objetivo. **F12** lo detiene.
- **[Subagentes](MULTI_AGENT_RUNTIME.md):** reparten el trabajo entre agentes, en paralelo cuando es posible.
- **[Tareas programadas](SET_TIMER.md):** ejecutan una petición más tarde, aunque UAG no esté abierto.

### Sesiones y memoria
<!-- README-SYNC:context-memory -->

- **Las sesiones** se guardan en SQLite, para que puedas buscar y retomar trabajos anteriores.
- **[La memoria](MEMORY.md)** conserva los datos que quieres que UAG recuerde entre sesiones.
- **[Los resultados largos](CONTEXT_COMPRESSION.es.md)** se guardan como archivos. El agente lee solo la parte que necesita con `artifact_read`.

### Idiomas
<!-- README-SYNC:languages -->

UAG está disponible en 38 idiomas. La traducción abarca la interfaz y también lo que lee el modelo: el prompt del sistema, las descripciones de las herramientas y sus términos de búsqueda.

## Documentación
<!-- README-SYNC:documentation -->

| Configurar y usar | Ampliar y desarrollar |
| :--- | :--- |
| [Inicio rápido en Windows](QUICKSTART.md) | [Guía para crear herramientas](TOOL_CREATOR_GUIDE.es.md) |
| [Opciones de inicio y comandos](USAGE.es.md) | [Desarrollo de plugins](../src/uagent/docs/DEVELOP_PLUGIN.md) (en japonés) |
| [Ajustes y proveedores](ENVIRONMENT.md) | [Arquitectura](ARCHITECTURE.md) |
| [Herramientas de mensajería](COMMUNICATION.md) | [Guía para desarrolladores](../src/uagent/docs/DEVELOP.md) |
| [Dispositivos IoT](IOT_USECASE.md) | [Observabilidad](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

El [índice de documentación](INDEX.md) lo reúne todo. Este README también está disponible en [otros idiomas](README.translations.md).

## Contribuir
<!-- README-SYNC:contributing -->

Se agradecen los informes de problemas, las correcciones de documentación, las traducciones, las herramientas y los pull requests bien delimitados. Para preparar una copia de desarrollo:

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Antes de un pull request que cambie código Python, ejecuta las comprobaciones y las pruebas relacionadas con tu cambio:

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) y la [guía para desarrolladores](../src/uagent/docs/DEVELOP.md) contienen los detalles.

## Licencia
<!-- README-SYNC:license -->

UAG se publica bajo la [Apache License 2.0](../LICENSE). Las licencias de las dependencias y los datos incluidos figuran en [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

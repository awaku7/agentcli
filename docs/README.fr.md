<p align="center">
  <img src="https://raw.githubusercontent.com/awaku7/agentcli/main/assets/uag-logo.svg" alt="UAG — Universal AI Gateway" width="620">
</p>
<h1 align="center">UAG</h1>
<p align="center"><strong>Universal AI Gateway</strong><br>Vos modèles d’IA. Vos outils. Votre environnement.</p>

<p align="center">
  <a href="https://github.com/awaku7/agentcli/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/awaku7/agentcli/ci.yml?style=flat-square&label=CI" alt="CI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/v/uag?style=flat-square" alt="PyPI"></a>
  <a href="https://pypi.org/project/uag/"><img src="https://img.shields.io/pypi/pyversions/uag?style=flat-square" alt="Python versions"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/github/license/awaku7/agentcli?style=flat-square" alt="License"></a>
  <a href="https://pepy.tech/projects/uag"><img src="https://static.pepy.tech/personalized-badge/uag?period=total&units=INTERNATIONAL_SYSTEM&left_color=grey&right_color=green&left_text=downloads" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#démarrage-rapide">Démarrage rapide</a> ·
  <a href="#interfaces">Interfaces</a> ·
  <a href="#sécurité-et-données">Sécurité</a> ·
  <a href="#ce-que-uag-sait-faire">Fonctionnalités</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="../README.md">English</a> ·
  <a href="README.translations.md">Autres langues</a>
</p>

---

**UAG est un agent d'IA open source qui s'exécute sur votre propre machine.** Vous choisissez le modèle de langage ; UAG lui donne des outils pour travailler avec vos fichiers, votre code, votre navigateur, vos services connectés et vos appareils. Vous pouvez changer de modèle sans changer d'outils ni de façon de travailler.

- **Le modèle de votre choix.** Plus de 30 fournisseurs, d'OpenAI, Claude et Gemini aux modèles locaux avec Ollama, llama.cpp ou LM Studio.
- **De vrais outils.** Plus de 200 sont intégrés, auxquels s'ajoutent les serveurs MCP, les Agent Skills et les plugins.
- **Un seul agent, plusieurs interfaces.** Terminal, application de bureau, navigateur ou autre agent.

UAG ne fournit pas de modèle. Il vous faut une clé d'API pour un fournisseur hébergé, ou un modèle exécuté localement.

## Démarrage rapide
<!-- README-SYNC:quick-start -->

Il vous faut **Python 3.11 ou une version ultérieure**. Installez UAG depuis [PyPI](https://pypi.org/project/uag/) et lancez-le dans le dossier où vous voulez travailler :

```bash
python -m pip install --upgrade uag
uag
```

Si aucun fournisseur n'est encore configuré, `uag` lance un assistant de configuration. Pour l'ouvrir vous-même :

| Commande | Ouvre |
| :--- | :--- |
| `uag setup` | Une fenêtre de configuration. Par défaut, vos réglages sont enregistrés dans le fichier chiffré `.env.sec`. |
| `uag setup --cli` | L'assistant du terminal, que `uag` ouvre au premier lancement. Si vous ne choisissez pas le chiffrement, il enregistre les clés d'API en clair dans `.env`. |

Demandez ensuite quelque chose :

```text
> Qu'est-ce qui a changé dans ce dépôt Git ? Résume les risques.
> Trouve le guide de migration de cette bibliothèque et liste les étapes qui nous concernent.
> Lis les fichiers de ce dossier et rédige un rapport d'une page.
```

Tapez `:help` pour voir les commandes et `:exit` pour quitter. Appuyez sur **F12** pour arrêter une réponse.

**Les paquets s'installent à la première utilisation.** Le paquet de base est léger : UAG lance `pip` pour ajouter un paquet facultatif lorsqu'une fonction en a besoin. Définissez `UAGENT_AUTO_INSTALL=prompt` pour être consulté avant, ou `off` pour l'empêcher. Pour installer d'avance les groupes principaux :

```bash
python -m pip install "uag[core,providers,tools]"
```

Sous Windows, le [guide d'installation](QUICKSTART.md) détaille chaque étape, y compris l'environnement virtuel.

## Interfaces
<!-- README-SYNC:interfaces -->

Toutes utilisent le même agent et les mêmes outils.

| Interface | Lancement | Remarques |
| :--- | :--- | :--- |
| **CLI** | `uag` | Travail dans le terminal, scripts et automatisation |
| **Bureau** | `uagg` | Fenêtre native |
| **Web** | `uagw` | Discussions et salons dans le navigateur, sur cet ordinateur uniquement par défaut |
| **Serveur A2A** | `uaga` | Permet à d'autres agents d'appeler UAG ; nécessite `UAGENT_A2A_TOKEN` |
| **VS Code** | [Guide de l'extension](VSCODE.md) (japonais) | À compiler depuis ce dépôt |

Configurez un fournisseur avant de lancer autre chose que la CLI. Les interfaces de bureau et Web nécessitent des paquets supplémentaires :

```bash
# Bureau
python -m pip install "uag[platform]"

# Web
python -m pip install "uag[web]" fastapi uvicorn
```

Voir les [options de démarrage](USAGE.fr.md) et les [raccourcis clavier](KEYBOARD.md).

## Sécurité et données
<!-- README-SYNC:safety -->

UAG peut modifier des fichiers, exécuter des commandes et appeler des services externes. Voici les réglages par défaut à connaître avant de lui confier du travail :

- **Les outils s'exécutent avec vos droits.** La CLI, l'application de bureau, l'interface Web sur cet ordinateur et le serveur A2A ne sont **pas isolés dans un bac à sable par défaut**.
- **Vos données sont envoyées au modèle choisi.** Vos demandes, ainsi que le contenu des fichiers et les résultats d'outils lus par l'agent, sont transmis à ce fournisseur. Avec un modèle local, ils restent sur votre machine, sauf si un outil appelle un service externe.
- **Les opérations sensibles peuvent demander votre accord.** Les outils utilisent `human_ask` pour demander confirmation. L'Auto-pilot ignore ces questions, sauf si vous réglez un outil sur [toujours confirmer](auto-pilot-absconfirm.md) (japonais).
- **Les identifiants peuvent être chiffrés**, dans `.env.sec` ou dans le gestionnaire d'identifiants de votre système.
- **OpenTelemetry est désactivé** tant que vous ne l'activez pas.

Ouvrir l'interface Web au réseau active le bac à sable MXC ; s'il n'est pas disponible, les outils ne s'exécutent pas. Le serveur A2A écoute par défaut sur toutes les interfaces réseau et n'utilise un bac à sable que si vous en choisissez un. Avant d'exposer l'un ou l'autre, lisez :

- [Réglages par défaut du bac à sable pour le Web distant et A2A](REMOTE_MXC_DEFAULT.md)
- [Prise en charge du bac à sable par plateforme](SANDBOX_MXC.md)
- [Connexion Web et salons](WEB_IDENTITY_MEMORY.md)
- [Politiques pour les organisations](ENTERPRISE_POLICY.md)

## Ce que UAG sait faire
<!-- README-SYNC:capabilities -->

| Domaine | Exemples |
| :--- | :--- |
| **Code** | Rechercher dans un dépôt, examiner l'historique Git, modifier des fichiers, lancer des linters et des tests |
| **Documents et médias** | Lire et écrire des fichiers Office et des PDF, analyser et générer des images, transcrire de l'audio |
| **Web** | Rechercher, récupérer des pages et automatiser un navigateur |
| **Services** | Plateformes cloud, messagerie et tout serveur MCP |
| **Appareils** | SwitchBot, Matter, ECHONET Lite, BACnet, Modbus TCP, OPC UA |
| **Voix** | Conversation en temps réel (facultatif) |

### Modèles et fournisseurs
<!-- README-SYNC:providers -->

Définissez `UAGENT_PROVIDER` pour changer de fournisseur ; vos outils restent les mêmes.

- **Hébergés:** OpenAI, Claude, Gemini, Vertex AI, Azure OpenAI, Amazon Bedrock, Grok, DeepSeek, Qwen, OpenRouter, et d'autres
- **Locaux:** Ollama, llama.cpp, LM Studio, Microsoft Foundry Local, vLLM

Voir [tous les réglages des fournisseurs](ENVIRONMENT.md).

### Outils, skills et plugins
<!-- README-SYNC:extensions -->

L'agent cherche les outils avec `tool_catalog` et les charge avec `tool_load` : même un grand catalogue n'encombre pas le contexte du modèle. Vous pouvez en ajouter sans modifier UAG lui-même :

| À ajouter | Pour commencer |
| :--- | :--- |
| Agent Skills de SkillsMP ou ClawHub | `:skills mp_search <mots>` |
| Plugins compatibles avec Claude Code | `:plugin install <source>` |
| Serveurs MCP | [Guide MCP et OAuth](MCP_OAUTH_PROXY_GUIDE.md) |
| Vos propres outils en Python ou en Rust | [Guide de création d'outils](TOOL_CREATOR_GUIDE.fr.md) |

Les plugins et les outils personnalisés sont du code exécuté sur votre machine. N'installez que ceux en qui vous avez confiance.

### Tâches longues et automatisation
<!-- README-SYNC:automation -->

- **[Auto-pilot](README_AUTO.md):** `:auto <objectif>` poursuit le travail sur plusieurs tours jusqu'à ce que l'objectif soit atteint. **F12** l'arrête.
- **[Sous-agents](MULTI_AGENT_RUNTIME.md):** répartissent le travail entre agents, en parallèle si possible.
- **[Tâches planifiées](SET_TIMER.md):** exécutent une demande plus tard, même si UAG n'est pas lancé.

### Sessions et mémoire
<!-- README-SYNC:context-memory -->

- **Les sessions** sont enregistrées dans SQLite : vous pouvez rechercher et reprendre un travail passé.
- **[La mémoire](MEMORY.md)** conserve ce que UAG doit retenir d'une session à l'autre.
- **[Les longs résultats](CONTEXT_COMPRESSION.fr.md)** sont enregistrés dans des fichiers. L'agent ne lit que la partie utile avec `artifact_read`.

### Langues
<!-- README-SYNC:languages -->

UAG est disponible en 38 langues. La traduction couvre l'interface, mais aussi ce que lit le modèle : prompt système, descriptions des outils et termes de recherche.

## Documentation
<!-- README-SYNC:documentation -->

| Installer et utiliser | Étendre et développer |
| :--- | :--- |
| [Démarrage rapide sous Windows](QUICKSTART.md) | [Guide de création d'outils](TOOL_CREATOR_GUIDE.fr.md) |
| [Options de démarrage et commandes](USAGE.fr.md) | [Développement de plugins](../src/uagent/docs/DEVELOP_PLUGIN.md) (japonais) |
| [Réglages et fournisseurs](ENVIRONMENT.md) | [Architecture](ARCHITECTURE.md) |
| [Outils de messagerie](COMMUNICATION.md) | [Guide du développeur](../src/uagent/docs/DEVELOP.md) |
| [Appareils IoT](IOT_USECASE.md) | [Observabilité](../src/uagent/docs/DEVELOP_OBSERVABILITY.md) |

L'[index de la documentation](INDEX.md) répertorie tout. Ce README existe aussi dans [d'autres langues](README.translations.md).

## Contribuer
<!-- README-SYNC:contributing -->

Les tickets, corrections de documentation, traductions, outils et pull requests ciblées sont les bienvenus. Pour préparer une copie de développement :

```bash
git clone https://github.com/awaku7/agentcli.git
cd agentcli
python -m pip install -e ".[core,providers,test,quality]"
```

Avant une pull request qui modifie du code Python, lancez les vérifications et les tests liés à votre changement :

```bash
python -m ruff check src tests
python -m black --check src tests
python -m pytest -q tests/test_example.py
```

[AGENTS.md](../AGENTS.md) et le [guide du développeur](../src/uagent/docs/DEVELOP.md) donnent les détails.

## Licence
<!-- README-SYNC:license -->

UAG est distribué sous [Apache License 2.0](../LICENSE). Les licences des dépendances et des données incluses figurent dans [LICENSE-THIRD-PARTY.md](../LICENSE-THIRD-PARTY.md).

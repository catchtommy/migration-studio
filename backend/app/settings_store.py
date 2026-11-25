"""Runtime settings editable from the UI, persisted in the `settings` table: global ones (AI provider, network) and
each project's own (its monolith, stack, toolchains, conventions)."""

import re
from typing import Any

from sqlalchemy import select

from app import cache, projects
from app.db.models import GLOBAL, Setting
from app.db.session import session_scope
from app.tools.git_ops import valid_branch

GLOBAL_DEFAULTS: dict[str, Any] = {
    "ai_provider": "copilot",  # copilot | claude: who runs agents in AI mode
    "github_host": "https://github.com",  # or a GitHub Enterprise Cloud (data residency) host, https://<name>.ghe.com
    # Corporate network (applied to the Copilot runtime; the proxy also to this backend's own downloads)
    "https_proxy": "",  # e.g. http://proxy.corp.example:8080
    "no_proxy": "",
    "extra_ca_file": "",  # PEM file with the company's root CA(s), if not already trusted by the OS
    "copilot_cli_path": "",  # an IT-installed `copilot` binary instead of the SDK's download
    "copilot_disable_websockets": False,  # for proxies that block WebSockets
}
PROJECT_DEFAULTS: dict[str, Any] = {
    "monolith_repo": "",  # git URL or local path; empty = blank workspace
    "monolith_branch": "",  # the branch (or tag) runs start from; empty = the repository's default branch
    "max_attempts": 3,  # self-verification retries per stage
    # What the project migrates from and to; given to every agent, so AI agents work in the project's language.
    "language": "java",  # see LANGUAGES
    "source_stack": "Java 8, Spring MVC 3 and iBatis on Oracle, with JSP views",
    "target_stack": "Java 25 and Spring Boot microservices",
    # Toolchains run_command puts first on PATH; each agent picks legacy (the monolith's) or target on the Agents page.
    "jdk_legacy_home": "",  # e.g. a JDK 8, .NET Framework SDK or Node 14 install
    "jdk_modern_home": "",  # e.g. a JDK 25, .NET 9 SDK or Node 22 install
    "monolith_docs_dir": "docs",  # the monolith's own documentation, which agents read before the code
    "oracle_test_url": "",  # read-only connection to the monolith's database, for schema metadata and tests
    # Cross-domain integration conventions given to agents (no secrets)
    "event_bus_namespace": "",  # Azure Service Bus namespace, e.g. mycompany-migration.servicebus.windows.net
    "event_topic_pattern": "{domain}-events",  # one topic per publishing domain
    "command_queue_pattern": "{domain}-commands",  # saga commands
    "service_dir_pattern": "services/{domain}-service",  # where each extracted service lives in the workspace
    # Where each domain's modules live in the monolith: one domain module and one orchestrator module per domain, which
    # every feature of the domain extends (app/domain_modules.py)
    "domain_module_dir_pattern": "{domain}-domain",
    "orchestrator_module_dir_pattern": "{domain}-orchestrator",
    # The temporary modules that stand in for domains not migrated yet (app/legacy_modules.py): the monolith's existing
    # module for interfaces (required before a feature reaches another domain), where the published entry-point and
    # handler interfaces go; the integration module (entry points to unmigrated domains, reaching legacy code only
    # through its gateway interfaces); the event-handler module (reactions of unmigrated domains to events).
    "interfaces_module": "",
    "integration_module_dir": "legacy-integration",
    "event_handler_module_dir": "legacy-event-handlers",
    # The company part of every package and the Maven groupId (com.acme): a domain's module and services use
    # com.acme.<domain>.<feature>, its orchestrator module and service com.acme.orchestrator.<domain>.<feature>
    "base_package_prefix": "",
    # The migration workflow a new run uses unless its domain has a default of its own; "" = the Standard migration
    "default_workflow": "",
    # The code graph stages ask for cited code facts (app/codebrain): "none" = no graph, the agents search the code
    "codebrain_provider": "none",
    "codebrain_url": "",  # where a Code Brain service answers (contracts/codebrain/v1), for providers that call one
    # The platform of each git host the URL doesn't tell (app/git_platform): {host: "gitlab" | "azure_devops" | "none"}
    "git_platforms": {},
}
DEFAULTS = {**GLOBAL_DEFAULTS, **PROJECT_DEFAULTS}
NETWORK_KEYS = {"https_proxy", "no_proxy", "extra_ca_file", "copilot_cli_path", "copilot_disable_websockets"}
LANGUAGES = {"java": "Java", "csharp": "C# / .NET", "typescript": "TypeScript / Node.js", "python": "Python",
             "go": "Go", "other": "Other"}


def _stored(s, project: str, keys) -> dict[str, Any]:
    return {row.key: row.value for row in s.scalars(select(Setting).where(Setting.project == project))
            if row.key in keys}


def _load(project: str, defaults: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as s:
        return {**defaults, **_stored(s, project, defaults)}


# Read on most requests and by every step, changed rarely: cached until a setting is written (app/cache.py)
def get_global() -> dict[str, Any]:
    return cache.cached("settings", ("settings",), GLOBAL, lambda: _load(GLOBAL, GLOBAL_DEFAULTS))


def get_project(project: str) -> dict[str, Any]:
    return cache.cached("settings", ("settings",), project, lambda: _load(project, PROJECT_DEFAULTS))


def get_all(project: str | None = None) -> dict[str, Any]:
    """Global settings plus those of the project (the current one unless given)."""
    project = project or projects.current_or_none()
    return {**get_global(), **(get_project(project) if project else PROJECT_DEFAULTS)}


def get(key: str, project: str | None = None) -> Any:
    if key in GLOBAL_DEFAULTS:
        return get_global()[key]
    return get_all(project)[key]


def _relative_folder(value: Any) -> bool:
    return (isinstance(value, str) and bool(value.strip("/\\")) and ".." not in re.split(r"[\\/]", value)
            and not value.startswith(("/", "\\", "-")) and ":" not in value)


def _check(values: dict[str, Any], allowed: dict[str, Any], kind: str) -> None:
    unknown = set(values) - set(allowed)
    if unknown:
        raise KeyError(f"Unknown {kind} settings: {', '.join(sorted(unknown))}")
    if "language" in values and values["language"] not in LANGUAGES:
        raise KeyError(f"language must be one of {', '.join(LANGUAGES)}")
    docs = values.get("monolith_docs_dir")
    if docs is not None and docs != "" and not _relative_folder(docs):
        raise KeyError("The monolith documentation folder must be a relative folder, e.g. docs")
    for key, example in (("domain_module_dir_pattern", "{domain}-domain"),
                         ("orchestrator_module_dir_pattern", "{domain}-orchestrator")):
        value = values.get(key)
        if value is not None and not (_relative_folder(value) and "{domain}" in value
                                      and set(re.findall(r"{(\w+)}", value)) == {"domain"}):
            raise KeyError(f"The module folder must be a relative folder naming the domain, e.g. {example}")
    for key, label in (("interfaces_module", "The interfaces module"),
                       ("integration_module_dir", "The integration module folder"),
                       ("event_handler_module_dir", "The event-handler module folder")):
        value = values.get(key)
        if value is not None and not (value == "" and key == "interfaces_module") \
                and not (_relative_folder(value) and "{" not in value):
            raise KeyError(f"{label} must be a relative folder in the monolith, e.g. "
                           f"{PROJECT_DEFAULTS[key] or 'interfaces'}")
    prefix = values.get("base_package_prefix")
    if prefix is not None and prefix != "" and not re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*", str(prefix)):
        raise KeyError("The base package prefix must be a Java package in lower case, e.g. com.acme")
    provider = values.get("codebrain_provider")
    if provider is not None:
        from app.codebrain import PROVIDERS
        if provider not in PROVIDERS:
            raise KeyError(f"codebrain_provider must be one of {', '.join(PROVIDERS)}")
    url = values.get("codebrain_url")
    if url is not None and url != "" and not re.fullmatch(r"https?://[^\s/]+(/\S*)?", str(url)):
        raise KeyError("The Code Brain URL must be an http(s) address, e.g. http://codebrain:8080")
    platforms = values.get("git_platforms")
    if platforms is not None:
        if not isinstance(platforms, dict) or any(
                not isinstance(h, str) or not re.fullmatch(r"[a-z0-9.-]+(:\d+)?", h) or
                v not in ("gitlab", "azure_devops", "none") for h, v in platforms.items()):
            raise KeyError("git_platforms maps hosts (e.g. git.bank.local) to gitlab, azure_devops or none")
    branch = values.get("monolith_branch")
    if branch is not None and branch != "" and not valid_branch(branch):
        raise KeyError("The base branch must be a git branch or tag name, e.g. main or release/2.4")


def update_global(values: dict[str, Any]) -> dict[str, Any]:
    _check(values, GLOBAL_DEFAULTS, "global")
    with session_scope() as s:
        for key, value in values.items():
            s.merge(Setting(project=GLOBAL, key=key, value=value))
    return get_global()


def update_project(project: str, values: dict[str, Any]) -> dict[str, Any]:
    _check(values, PROJECT_DEFAULTS, "project")
    with session_scope() as s:
        for key, value in values.items():
            s.merge(Setting(project=project, key=key, value=value))
    return get_project(project)

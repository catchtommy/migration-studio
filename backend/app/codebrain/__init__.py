"""The Studio's side of the Code Brain (code graph): the port every caller uses (port.CodeBrain), its types
(models) and the providers that implement it. `get_codebrain(project)` returns the project's provider, chosen by
its `codebrain_provider` setting:

- "none": no graph (null.NullCodeBrain); the agents search the code, as before there was one.
- "http": a Code Brain service at the project's `codebrain_url`, answering the contract in
  contracts/codebrain/v1 (http.HttpCodeBrain): our own, or a third party's that answers the same contract.

A third party with an API of its own plugs in through PROVIDERS as an adapter. Nothing else in the Studio changes
when one is added, swapped or removed."""

import logging
from collections.abc import Callable

from app.codebrain.http import NAME as HTTP
from app.codebrain.http import HttpCodeBrain
from app.codebrain.null import NAME as NONE
from app.codebrain.null import NullCodeBrain
from app.codebrain.port import CodeBrain

log = logging.getLogger(__name__)

# provider name -> factory(project settings) -> CodeBrain. The names are the setting's allowed values.
PROVIDERS: dict[str, Callable[[dict], CodeBrain]] = {
    NONE: lambda settings: NullCodeBrain(),
    HTTP: lambda settings: HttpCodeBrain(settings.get("codebrain_url") or "", _token()),
}


def _token() -> str:
    """The service token the Studio presents to the Code Brain (STUDIO_CODEBRAIN_TOKEN, environment or .env)."""
    from app.config import settings
    return settings.codebrain_token


def get_codebrain(project: str | None = None) -> CodeBrain:
    """The project's Code Brain (the current project when None). Never raises: a provider that can't be set up is
    logged, and the stage goes on without a graph."""
    from app import projects, settings_store

    project = project or projects.current()
    settings = settings_store.get_project(project)
    name = settings.get("codebrain_provider") or NONE
    factory = PROVIDERS.get(name)
    if factory is None:
        log.warning("Project %s names an unknown code graph provider %r: working without one", project, name)
        return NullCodeBrain(f"The code graph provider {name!r} isn't available: the agents search the code "
                             "themselves")
    try:
        return factory(settings)
    except Exception as e:  # noqa: BLE001 - a misconfigured provider must not stop a run
        log.exception("Setting up the code graph provider %r for project %s failed", name, project)
        return NullCodeBrain(f"The code graph ({name}) couldn't be set up ({e}): the agents search the code "
                             "themselves")


__all__ = ["CodeBrain", "HttpCodeBrain", "NullCodeBrain", "PROVIDERS", "get_codebrain"]

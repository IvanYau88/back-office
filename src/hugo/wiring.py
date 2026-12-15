"""How commands build the model and mail clients from the config, in one place."""

from hugo.brain.store import Brain
from hugo.config import AppConfig
from hugo.mail.imap import MailClient, connect
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.prompt import load_boundary_key
from hugo.model.trace import TraceWriter
from hugo.secrets_env import yahoo_account


def model_client(config: AppConfig, brain: Brain) -> ModelClient:
    return ModelClient(
        make_backend(config.model),
        max_retries=config.limits.max_retries,
        boundary_key=load_boundary_key(config.paths.boundary_key),
        brain=brain,
        traces=TraceWriter(config.paths.traces_dir),
    )


def mail_client(config: AppConfig, *, live: bool) -> MailClient:
    account = yahoo_account(config.paths.env_file)
    return connect(account, host=config.mail.host, live=live, timeout=config.mail.timeout_s)

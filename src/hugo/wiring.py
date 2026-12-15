"""How commands build the model and mail clients from the config, in one place."""

from hugo.brain.store import Brain
from hugo.config import AppConfig, NotifyChannel
from hugo.mail.imap import MailClient, connect
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.prompt import load_boundary_key
from hugo.model.trace import TraceWriter
from hugo.notify.discord import DiscordSender
from hugo.notify.policy import check_webhook
from hugo.secrets_env import SecretsError, read_env, yahoo_account

DISCORD_WEBHOOK_URL = "DISCORD_WEBHOOK_URL"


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


def discord_sender(config: AppConfig) -> DiscordSender | None:
    """The Discord sender, or None when notifications are off or `.env` has no webhook.
    A webhook that is not a Discord webhook is refused (`NotifyPolicyError`)."""
    if config.notify.channel is not NotifyChannel.DISCORD:
        return None
    try:
        url = read_env(config.paths.env_file).get(DISCORD_WEBHOOK_URL)
    except SecretsError:
        return None
    if url is None:
        return None
    return DiscordSender(check_webhook(url), timeout=config.notify.timeout_s)

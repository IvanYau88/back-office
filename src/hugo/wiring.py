"""How commands build the model and mail clients from the config, in one place."""

from hugo.brain.store import Brain
from hugo.config import AppConfig, NotifyChannel
from hugo.mail.imap import MailClient, connect
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.prompt import load_boundary_key
from hugo.model.trace import TraceWriter
from hugo.notify.discord import DiscordBot
from hugo.notify.policy import check_bot_token
from hugo.secret import Secret
from hugo.secrets_env import SecretsError, read_env, yahoo_account

DISCORD_BOT_TOKEN = "DISCORD_BOT_TOKEN"
DISCORD_OWNER_ID = "DISCORD_OWNER_ID"
DISCORD_CHANNEL_ID = "DISCORD_CHANNEL_ID"
BOARD_TOKEN = "HUGO_BOARD_TOKEN"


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


def discord_bot(config: AppConfig) -> DiscordBot | None:
    """Hugo's Discord bot, or None when notifications are off or `.env` lacks one of its three
    values. A value of the wrong shape is refused (`NotifyPolicyError`)."""
    if config.notify.channel is not NotifyChannel.DISCORD:
        return None
    try:
        values = read_env(config.paths.env_file)
    except SecretsError:
        return None
    keys = (DISCORD_BOT_TOKEN, DISCORD_OWNER_ID, DISCORD_CHANNEL_ID)
    if any(key not in values for key in keys):
        return None
    return DiscordBot(
        check_bot_token(values[DISCORD_BOT_TOKEN]),
        channel=values[DISCORD_CHANNEL_ID].reveal(),
        owner=values[DISCORD_OWNER_ID].reveal(),
        timeout=config.notify.timeout_s,
    )


def board_token(config: AppConfig) -> Secret | None:
    """The board's login token from `.env`, or None if it has none."""
    try:
        return read_env(config.paths.env_file).get(BOARD_TOKEN)
    except SecretsError:
        return None

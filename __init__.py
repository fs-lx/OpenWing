"""Register the OpenWing provider without starting OpenCode during discovery."""

import os

from providers import register_provider
from providers.base import ProviderProfile

from .wing.catalog import DEFAULT, MODELS


class OpenWing(ProviderProfile):
    def create_client(self, **kwargs):
        from .wing.client import Client

        command = kwargs.get("command") or os.environ.get("OPENWING_COMMAND") or "opencode"
        return Client(argv=[command, "acp"], timeout=kwargs.get("timeout"))

    def build_api_kwargs_extras(self, *, reasoning_config=None, session_id=None, **context):
        reason = reasoning_config or {}
        level = "none" if reason.get("enabled") is False else reason.get("effort")
        return {}, dict(wing_session=session_id, reasoning_effort=level)

    def supported_reasoning_efforts(self, model):
        return MODELS.get(model, ())

    def fetch_models(self, *, timeout=8, **kwargs):
        from .wing.acp import Peer
        from .wing.client import deadline

        try:
            with Peer(
                [os.environ.get("OPENWING_COMMAND") or "opencode", "acp"], deadline(timeout)
            ) as peer:
                return peer.models
        except (OSError, RuntimeError, ValueError):
            return None


register_provider(
    OpenWing(
        name="openwing",
        display_name="OpenWing",
        description="OpenCode Free · Hermes tools",
        base_url="process://openwing",
        auth_type="external_process",
        process_command="opencode",
        process_args=("acp",),
        process_command_env_vars=("OPENWING_COMMAND",),
        supports_health_check=False,
        supports_streaming=True,
        supports_vision_tool_messages=False,
        fallback_models=tuple(MODELS),
        default_aux_model=DEFAULT,
        setup_reasoning_efforts=lambda model: MODELS.get(model, ()),
    )
)
